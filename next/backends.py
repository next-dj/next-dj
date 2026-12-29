"""Shared loading and lazy management of the settings-driven backend families."""

import inspect
import logging
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterable, Mapping
from typing import Any, Protocol, cast, runtime_checkable

from django.core.exceptions import ImproperlyConfigured
from django.dispatch import Signal

from next.caches import lock, rlock
from next.conf import import_class_cached, next_framework_settings
from next.conf.defaults import DEFAULTS
from next.conf.imports import protocol_methods
from next.conf.scopes import scope_value
from next.errors import (
    AbstractBackendError,
    BackendImportError,
    BackendNotSubclassError,
    BackendPathError,
    SettingBuildError,
    SettingImportError,
    SettingNotSubclassError,
)


logger = logging.getLogger(__name__)

# An abstract family root cannot pass as `type[T]`, so `_root_class` narrows it back.
type BackendRoot[T] = Callable[..., T]


def _root_class[T](base: BackendRoot[T]) -> type[T]:
    """Return the family root as the class every family declares it to be."""
    return cast("type[T]", base)


def _abstract_methods(klass: type) -> frozenset[str]:
    """Return the abstract methods a class leaves unimplemented."""
    return frozenset(getattr(klass, "__abstractmethods__", ()))


def resolve_backend_class[T](
    config: Mapping[str, Any], *, base: BackendRoot[T], default: str | None = None
) -> type[T]:
    """Return the class named by `config['BACKEND']`, checked against `base`."""
    root = _root_class(base)
    dotted = config.get("BACKEND", default)
    if not isinstance(dotted, str) or not dotted:
        raise BackendPathError(root.__name__, config)
    klass: type[Any] = import_class_cached(dotted)
    if not (isinstance(klass, type) and issubclass(klass, root)):
        raise BackendNotSubclassError(dotted, root.__name__)
    if inspect.isabstract(klass):
        # A settings entry most likely names an abstract root by mistake.
        raise AbstractBackendError(dotted, _abstract_methods(klass))
    return klass


def _setting_value(setting: str, scope: str | None) -> tuple[object, str]:
    """Return the value one dotted-path key holds and the default it falls back to."""
    if scope is None:
        return getattr(next_framework_settings, setting), DEFAULTS[setting]
    return scope_value(scope, setting), DEFAULTS[scope][setting]


def resolve_setting_class[T](
    setting: str,
    *,
    base: BackendRoot[T],
    shipped: BackendRoot[T],
    base_path: str,
    scope: str | None = None,
) -> type[T]:
    """Return the class named by one dotted-path setting, checked against `base`.

    The shipped default skips the import, since its package may still be importing.
    """
    root = _root_class(base)
    dotted, default = _setting_value(setting, scope)
    if dotted == default:
        klass: object = shipped
    elif not isinstance(dotted, str):
        raise SettingNotSubclassError(setting, dotted, base_path, scope=scope)
    else:
        try:
            klass = import_class_cached(dotted)
        except ImportError as exc:
            raise SettingImportError(setting, dotted, exc, scope=scope) from exc
    if not isinstance(klass, type) or not issubclass(klass, root):
        raise SettingNotSubclassError(
            setting, dotted, base_path, scope=scope, methods=protocol_methods(root)
        )
    if inspect.isabstract(klass):
        raise AbstractBackendError(str(dotted), _abstract_methods(klass))
    return klass


def build_setting[T](
    setting: str,
    *,
    base: BackendRoot[T],
    shipped: BackendRoot[T],
    base_path: str,
    scope: str | None = None,
) -> T:
    """Build the class one dotted-path setting names, which takes no argument.

    A constructor that raises is named with its key, as a path that does not import is.
    """
    klass = resolve_setting_class(
        setting, base=base, shipped=shipped, base_path=base_path, scope=scope
    )
    try:
        return klass()
    except Exception as exc:
        dotted, _default = _setting_value(setting, scope)
        raise SettingBuildError(setting, dotted, exc, scope=scope) from exc


def instantiate_backend[T](klass: type[T], config: Mapping[str, Any]) -> T:
    """Build one backend from the config entry its family takes as one argument."""
    factory = cast("Callable[[Mapping[str, Any]], T]", klass)
    return factory(config)


def backend_entries(setting: str) -> list[dict[str, Any]]:
    """Return the dict entries under one list-valued framework settings key."""
    raw = getattr(next_framework_settings, setting, [])
    return [entry for entry in raw if isinstance(entry, dict)]


def load_backends[T](
    configs: Iterable[Mapping[str, Any]],
    *,
    base: BackendRoot[T],
    default: str | None = None,
    signal: Signal | None = None,
) -> list[T]:
    """Instantiate every configured backend, skipping the misconfigured entries.

    Anything but a bad path or `ImproperlyConfigured` is a bug and propagates.
    """
    name = _root_class(base).__name__
    backends: list[T] = []
    for config in configs:
        try:
            klass = resolve_backend_class(config, base=base, default=default)
        except (ImproperlyConfigured, ImportError):
            logger.exception("error resolving %s from config %s", name, config)
            continue
        try:
            instance = instantiate_backend(klass, config)
        except ImproperlyConfigured:
            logger.exception("error creating %s from config %s", name, config)
            continue
        if signal is not None:
            signal.send(sender=klass, config=dict(config), instance=instance)
        backends.append(instance)
    return backends


class BackendListManager[T](ABC):
    """Holds a settings-driven backend list, loaded on first access."""

    def __init__(self, backends: Iterable[T] | None = None) -> None:
        """Take an explicit list, or leave the settings read to the first access."""
        self._backends: list[T] = list(backends) if backends is not None else []
        self._loaded: bool = bool(self._backends)
        self._lock = rlock()

    @abstractmethod
    def reload(self) -> None:
        """Rebuild the backend list from the current `NEXT_FRAMEWORK` settings."""

    def _ensure_backends(self) -> None:
        """Load the backends once, double-checked under a lock.

        A load that reads its own manager is served the list it holds, never a reload.
        """
        if self._loaded or self._reentered():
            return
        with self._lock:
            if not self._loaded:
                self._load()

    def _load(self) -> None:
        """Build the backends for the first read, a reload by default.

        A manager whose reload tells of a change overrides it, as a read changes none.
        """
        self.reload()

    def _reentered(self) -> bool:
        """Whether this thread is inside a load of this manager, never by default."""
        return False

    def _mark_loaded(self, *, retry_when_empty: bool = False) -> None:
        """Record the load, unless an empty list counts as none."""
        self._loaded = bool(self._backends) or not retry_when_empty


@runtime_checkable
class Closing(Protocol):
    """A backend holding resources that a dropped instance must release."""

    def close(self) -> None:
        """Release the resources from synchronous code."""

    async def aclose(self) -> None:
        """Release the resources from an event loop."""


class SingleBackendManager[T]:
    """Instantiates the single backend named by one framework settings key.

    A misconfigured entry raises out of `get()` since there is no other to fall back to.
    """

    def __init__(
        self,
        setting: str,
        *,
        base: BackendRoot[T],
        default: str | None = None,
        signal: Signal | None = None,
        config: Callable[[], object] | None = None,
    ) -> None:
        """Bind the manager to a settings key, or to the `config` reader, unread."""
        self.setting = setting
        self.base = base
        self._default = default
        self._signal = signal
        self._config = config
        self._lock = lock()
        self._backend: T | None = None

    def forget(self) -> None:
        """Drop the backend without closing it, as a forked child must."""
        self._backend = None

    def _select_config(self) -> Mapping[str, Any]:
        if self._config is None:
            raw = getattr(next_framework_settings, self.setting, None)
        else:
            raw = self._config()
        if isinstance(raw, Mapping):
            return raw
        if isinstance(raw, list | tuple):
            return next((entry for entry in raw if isinstance(entry, Mapping)), {})
        return {}

    def _resolve(self, config: Mapping[str, Any]) -> type[T]:
        try:
            return resolve_backend_class(config, base=self.base, default=self._default)
        except ImportError as exc:
            raise BackendImportError(self.setting, exc) from exc

    def backend_class(self) -> type[T]:
        """Return the class of the configured backend without building one."""
        held = self._backend
        if held is not None:
            return type(held)
        return self._resolve(self._select_config())

    def _built(self, config: Mapping[str, Any]) -> T:
        """Return the backend of `config`, naming the key of one that fails to build."""
        klass = self._resolve(config)
        try:
            return instantiate_backend(klass, config)
        except ImproperlyConfigured:
            raise
        except Exception as exc:
            dotted = config.get("BACKEND", self._default)
            raise SettingBuildError(self.setting, dotted, exc) from exc

    def build(self) -> T:
        """Return a new instance as a check asks for it, kept and announced nowhere."""
        return self._built(self._select_config())

    def get(self) -> T:
        """Return the configured backend, built once under a double-checked lock.

        Its signal goes out once the lock drops, so a receiver may read the backend.
        """
        held = self._backend
        if held is not None:
            return held
        with self._lock:
            held = self._backend
            if held is not None:
                return held
            config = self._select_config()
            held = self._backend = self._built(config)
        if self._signal is not None:
            self._signal.send(sender=type(held), config=dict(config), instance=held)
        return held

    def peek(self) -> T | None:
        """Return the backend without building it, `None` before the first `get()`."""
        return self._backend

    def reset(self) -> T | None:
        """Drop the backend so the next `get()` rereads settings, returning it open."""
        with self._lock:
            held, self._backend = self._backend, None
        return held

    def close(self) -> None:
        """Drop the backend and release it, when it holds resources."""
        held = self.reset()
        if isinstance(held, Closing):
            held.close()

    async def aclose(self) -> None:
        """Drop the backend and release it from the loop, when it holds resources."""
        held = self.reset()
        if isinstance(held, Closing):
            await held.aclose()


__all__ = [
    "BackendListManager",
    "BackendRoot",
    "Closing",
    "SingleBackendManager",
    "backend_entries",
    "build_setting",
    "instantiate_backend",
    "load_backends",
    "resolve_backend_class",
    "resolve_setting_class",
]
