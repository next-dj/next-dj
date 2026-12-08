"""The configured consent backend and the consent each request carries."""

import logging
from collections.abc import Mapping, Sequence
from typing import Final, Literal, TypeGuard

from django.conf import settings
from django.http import HttpRequest

from next.assets.runtime import CONSENT_PAYLOAD_KEY
from next.backends import SingleBackendManager
from next.caches import FRAMEWORK, memo
from next.conf.defaults import AUTO, DEFAULTS, USER_SETTING
from next.conf.scopes import scope_setting
from next.conf.settings import fail_loudly
from next.diagnostics import FailureLog, mark_degraded
from next.pages.responses import shared_render
from next.requests import next_of

from .backends import ConsentBackend
from .markers import NECESSARY, UNDECIDED, Consent
from .signals import consent_backend_loaded


logger = logging.getLogger(__name__)

_failures = FailureLog(logger)

_BACKEND: Final = "NEXT_FRAMEWORK['CONSENT']['BACKEND']"
_LOAD_KEY: Final = ("load",)

_FALLBACK: Final = (
    "every visitor reads as undecided and every category but necessary stays denied "
    "until it is fixed"
)

CONSENT_KEYS: Final = frozenset(DEFAULTS["CONSENT"])
"""The keys a `NEXT_FRAMEWORK["CONSENT"]` mapping may carry."""

consent_backend_manager: SingleBackendManager[ConsentBackend] = SingleBackendManager(
    "CONSENT",
    base=ConsentBackend,
    default=str(DEFAULTS["CONSENT"]["BACKEND"]),
    signal=consent_backend_loaded,
)


@memo(FRAMEWORK)
def consent_configured() -> bool:
    """Whether the project sets `CONSENT`, so every page sends `$consent`."""
    raw = getattr(settings, USER_SETTING, None)
    return isinstance(raw, dict) and "CONSENT" in raw


def category_names(value: object) -> TypeGuard[Sequence[str]]:
    """Whether a `CATEGORIES` value is a list or a tuple of non-empty names."""
    return isinstance(value, list | tuple) and all(
        isinstance(name, str) and name for name in value
    )


def categories_usable(value: object) -> TypeGuard[Sequence[str]]:
    """Whether a `CATEGORIES` value lists names, `necessary` among them."""
    return category_names(value) and NECESSARY in value


def render_mode(value: object) -> TypeGuard[bool | Literal["auto"]]:
    """Whether a `SERVER_RENDER` value is `"auto"`, `True` or `False`."""
    return isinstance(value, bool) or value == AUTO


@memo(FRAMEWORK)
def consent_categories() -> tuple[str, ...]:
    """Return the configured categories, `necessary` first."""
    names = scope_setting(
        "CONSENT",
        "CATEGORIES",
        categories_usable,
        f"a list of category names that holds {NECESSARY!r}",
    )
    return tuple(dict.fromkeys((NECESSARY, *names)))


@memo(FRAMEWORK)
def server_render() -> bool | None:
    """Return the `SERVER_RENDER` mode, `None` for `"auto"`."""
    mode = scope_setting(
        "CONSENT", "SERVER_RENDER", render_mode, "'auto', True or False"
    )
    return None if mode == AUTO else mode


def get_consent(request: HttpRequest | None) -> Consent:
    """Return the consent `request` carries, read once and limited to the categories.

    Anything other than an `HttpRequest` reads as an undecided visitor.
    """
    if not isinstance(request, HttpRequest):
        return UNDECIDED
    namespace = next_of(request)
    held = namespace.consent
    if held is not None:
        return held
    backend = _backend()
    read = UNDECIDED if backend is None else _read(backend, request)
    categories = consent_categories()
    consent = Consent(
        frozenset(name for name in read.granted if name in categories) | {NECESSARY},
        decided=read.decided,
    )
    namespace.consent = consent
    return consent


def _backend() -> ConsentBackend | None:
    """Return the configured backend, `None` where it cannot be built.

    A failure is memoised too, so a broken entry is not imported on every render.
    """
    backend, failed = _built_backend()
    if failed:
        mark_degraded()
        _failures.warn(_LOAD_KEY, "%s still fails to load, so %s.", _BACKEND, _FALLBACK)
    return backend


@memo(FRAMEWORK)
def _built_backend() -> tuple[ConsentBackend | None, bool]:
    """Build the configured backend once, with whether the build failed."""
    guard = _failures.guard(
        _LOAD_KEY,
        "%s failed to load, so %s. Name a next.consent.ConsentBackend subclass that "
        "imports and builds from its CONSENT entry.",
        _BACKEND,
        _FALLBACK,
    )
    with guard:
        return consent_backend_manager.get(), False
    return None, guard.error is not None


def _read(backend: ConsentBackend, request: HttpRequest) -> Consent:
    """Return what `backend` reads from `request`, undecided when the read fails."""
    source = type(backend).__qualname__
    guard = _failures.guard(
        ("read", source), "%s.read() of %s raised, so %s.", source, _BACKEND, _FALLBACK
    )
    with guard:
        read: object = backend.read(request)
    if guard.failed:
        return UNDECIDED
    if isinstance(read, Consent):
        return read
    message = (
        f"{source}.read() of {_BACKEND} answered {type(read).__name__!r}, not a "
        f"next.consent.Consent, so {_FALLBACK}. Return a Consent, UNDECIDED for a "
        "visitor who has not chosen."
    )
    if fail_loudly():
        raise TypeError(message)
    _failures.warn(("type", source), message)
    return UNDECIDED


def _backend_config() -> Mapping[str, object]:
    """Return what the configured backend adds to `$consent`, read once per backend.

    A render reading a memoised failure is degraded and logged at the `FailureLog` rate.
    """
    backend = _backend()
    if backend is None:
        return {}
    config, failed = _built_config(backend)
    if failed:
        source = type(backend).__qualname__
        mark_degraded()
        _failures.warn(
            ("client_config", source),
            "%s.client_config() of %s still raises, so the runtime writes its "
            "consent cookie under the default name and age.",
            source,
            _BACKEND,
        )
    return config


@memo(FRAMEWORK)
def _built_config(backend: ConsentBackend) -> tuple[Mapping[str, object], bool]:
    """Read what `backend` adds to `$consent` once, with whether the call raised."""
    source = type(backend).__qualname__
    guard = _failures.guard(
        ("client_config", source),
        "%s.client_config() of %s raised, so the runtime writes its consent cookie "
        "under the default name and age.",
        source,
        _BACKEND,
    )
    with guard:
        config: object = backend.client_config()
    if guard.error is not None:
        return {}, True
    return _client_config(source, config), False


def _client_config(source: str, config: object) -> Mapping[str, object]:
    """Return `config` when it is a mapping, nothing otherwise."""
    if isinstance(config, Mapping):
        return config
    _failures.warn(
        ("client_config", source),
        "%s.client_config() of %s answered %r, not a mapping, so %s carries "
        "none of its entries.",
        source,
        _BACKEND,
        type(config).__name__,
        CONSENT_PAYLOAD_KEY,
    )
    return {}


def server_mode(request: HttpRequest | None) -> bool:
    """Whether the server applies the consent cookie to this render, not the runtime.

    Under `"auto"` a render a shared cache may store does not read the cookie.
    """
    mode = server_render()
    if mode is not None:
        return mode
    return not shared_render(request)


def consent_payload(consent: Consent) -> dict[str, object]:
    """Return the `$consent` entry for the runtime, the backend's own entries included.

    The choice overrides a backend entry of the same name.
    """
    categories = consent_categories()
    payload: dict[str, object] = dict(_backend_config())
    payload.update(
        categories=list(categories),
        decided=consent.decided,
        granted=[name for name in categories if consent.allows(name)],
    )
    return payload


FRAMEWORK.attach(consent_backend_manager.reset)


__all__ = [
    "CONSENT_KEYS",
    "categories_usable",
    "category_names",
    "consent_backend_manager",
    "consent_categories",
    "consent_configured",
    "consent_payload",
    "get_consent",
    "render_mode",
    "server_mode",
    "server_render",
]
