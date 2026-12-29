"""System checks for the `PARTIAL_BACKENDS` entries and what they ask of staticfiles."""

from typing import Final

from django.conf import settings
from django.contrib.staticfiles.storage import ManifestFilesMixin
from django.core.checks import CheckMessage
from django.core.exceptions import ImproperlyConfigured

from next.checks import NEXT, register
from next.conf import import_class_cached, next_framework_settings
from next.conf.checks import error_for_unusable_path
from next.conf.imports import class_problem
from next.conf.settings import user_settings
from next.conf.shapes import options_given
from next.partial.backends import PartialProtocolBackend
from next.partial.codes import (
    E_BACKEND_NOT_BUILT,
    E_BACKEND_STREAM_DATA_ABSTRACT,
    E_BACKEND_WITHOUT_PATH,
    E_BACKENDS_NOT_A_SEQUENCE,
    E_SSE_OPTION_INVALID,
    W_ASSET_VERSION_FROZEN,
    W_MANIFEST_VERSION_NO_STORAGE,
    W_TOO_MANY_BACKENDS,
)
from next.partial.manager import (
    MANIFEST_VERSION,
    PARTIAL_BACKENDS_KEY,
    VERSION_OPTION,
    partial_backend_manager,
)
from next.partial.sse import (
    HEARTBEAT_OPTION,
    RETRY_OPTION,
    SSE_OPTION,
    heartbeat_seconds_valid,
    retry_ms_valid,
    sse_options_valid,
)


_STATICFILES_ALIAS: Final = "staticfiles"
_STREAM_HOOK: Final = "stream_data"


def partial_backend_configs() -> list[object]:
    """Return PARTIAL_BACKENDS as a list, tolerating any malformed shape."""
    configs = getattr(next_framework_settings, PARTIAL_BACKENDS_KEY, ())
    if isinstance(configs, list | tuple):
        return list(configs)
    return []


def partial_backends_active() -> bool:
    """Return True when at least one partial protocol backend is configured."""
    return any(isinstance(config, dict) for config in partial_backend_configs())


@register(NEXT)
def check_partial_backends_is_a_list(
    *args: object, **kwargs: object
) -> list[CheckMessage]:
    """Error when `PARTIAL_BACKENDS` is no list or tuple (`next.partial.E020`).

    The settings merge keeps the default for a non-list value, so only this names it.
    """
    raw = user_settings()
    if raw is None or isinstance(raw.get(PARTIAL_BACKENDS_KEY, ()), list | tuple):
        return []
    return [
        E_BACKENDS_NOT_A_SEQUENCE.emit(
            f"NEXT_FRAMEWORK[{PARTIAL_BACKENDS_KEY!r}] must be a list or a tuple. The "
            "settings keep the default protocol backend and every page and action "
            "request raises ImproperlyConfigured until it is fixed.",
            obj=settings,
        )
    ]


@register(NEXT)
def check_single_partial_backend(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Warn when several partial protocol backends are configured (`next.partial.W005`).

    Only the first valid PARTIAL_BACKENDS entry runs, any other is dead config.
    """
    valid = [config for config in partial_backend_configs() if isinstance(config, dict)]
    if len(valid) <= 1:
        return []
    return [
        W_TOO_MANY_BACKENDS.emit(
            "PARTIAL_BACKENDS has more than one backend entry, but partial "
            "rendering uses a single protocol backend. Only the first entry "
            "runs, the rest are ignored. Keep one PARTIAL_BACKENDS entry."
        )
    ]


@register(NEXT)
def check_partial_backend_names_a_path(
    *args: object, **kwargs: object
) -> list[CheckMessage]:
    """Error on a PARTIAL_BACKENDS entry with no BACKEND path (`next.partial.E008`)."""
    messages: list[CheckMessage] = []
    for index, config in enumerate(partial_backend_configs()):
        if not isinstance(config, dict):
            continue
        if "BACKEND" not in config:
            problem = "has no BACKEND key"
        elif not isinstance(config["BACKEND"], str) or not config["BACKEND"]:
            problem = f"has the BACKEND {config['BACKEND']!r}, which is no dotted path"
        else:
            continue
        messages.append(
            E_BACKEND_WITHOUT_PATH.emit(
                f"PARTIAL_BACKENDS entry {index} {problem}. Every entry names its "
                "protocol backend by dotted path under BACKEND, so set it or drop "
                "the entry."
            )
        )
    return messages


@register(NEXT)
def check_partial_backend_paths(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Report a PARTIAL_BACKENDS entry whose BACKEND names no usable backend."""
    messages: list[CheckMessage] = []
    for index, config in enumerate(partial_backend_configs()):
        dotted = config.get("BACKEND") if isinstance(config, dict) else None
        if not isinstance(dotted, str):
            continue
        problem = class_problem(dotted, PartialProtocolBackend)
        if problem is not None:
            messages.append(
                error_for_unusable_path(
                    f"NEXT_FRAMEWORK[{PARTIAL_BACKENDS_KEY!r}][{index}]['BACKEND']",
                    dotted,
                    problem,
                    "the first partial request raises ImproperlyConfigured",
                    "Name a concrete PartialProtocolBackend subclass, such as "
                    "'next.partial.JsonPartialProtocolBackend'.",
                )
            )
    return messages


@register(NEXT)
def check_partial_backend_builds(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Error when the constructor of the active backend raises (`next.partial.E025`)."""
    valid = (entry for entry in partial_backend_configs() if isinstance(entry, dict))
    config = next(valid, {})
    dotted = config.get("BACKEND")
    if (
        not isinstance(dotted, str)
        or class_problem(dotted, PartialProtocolBackend) is not None
        or not options_given(config.get("OPTIONS"))
    ):
        return []
    try:
        partial_backend_manager.build()
    except ImproperlyConfigured as exc:
        return [
            E_BACKEND_NOT_BUILT.emit(
                f"NEXT_FRAMEWORK[{PARTIAL_BACKENDS_KEY!r}] builds no backend, so the "
                f"first partial request answers 500. {exc}",
                obj=settings,
            )
        ]
    return []


@register(NEXT)
def check_partial_backend_sse_options(
    *args: object, **kwargs: object
) -> list[CheckMessage]:
    """Error when a backend's options hold an unusable value (`next.partial.E021`).

    The backend or the stream raises at its first read, the predicates of which it asks.
    """
    messages: list[CheckMessage] = []
    for index, config in enumerate(partial_backend_configs()):
        if not isinstance(config, dict):
            continue
        options = config.get("OPTIONS")
        if not options_given(options):
            messages.append(
                E_SSE_OPTION_INVALID.emit(
                    f"PARTIAL_BACKENDS entry {index} sets OPTIONS to {options!r}, "
                    "which is not a dict, so the backend raises when it is built.",
                    hint="Set OPTIONS to a dict.",
                )
            )
            continue
        sse = None if options is None else options.get(SSE_OPTION)
        if not sse_options_valid(sse):
            messages.append(
                E_SSE_OPTION_INVALID.emit(
                    f"PARTIAL_BACKENDS entry {index} sets OPTIONS[{SSE_OPTION!r}] "
                    f"to {sse!r}, which is not a dict, so the first stream raises.",
                    hint=f"Set {SSE_OPTION} to a dict of {RETRY_OPTION} and "
                    f"{HEARTBEAT_OPTION}.",
                )
            )
            continue
        if sse is not None:
            messages.extend(_sse_option_errors(index, sse))
    return messages


def _sse_option_errors(index: int, sse: dict[str, object]) -> list[CheckMessage]:
    """Return one error per SSE option of an entry that the stream cannot use."""
    rules = (
        (RETRY_OPTION, retry_ms_valid, "an int of milliseconds from 0"),
        (HEARTBEAT_OPTION, heartbeat_seconds_valid, "a finite number above 0"),
    )
    messages: list[CheckMessage] = []
    for option, valid, expected in rules:
        value = sse.get(option)
        if value is None or valid(value):
            continue
        messages.append(
            E_SSE_OPTION_INVALID.emit(
                f"PARTIAL_BACKENDS entry {index} sets SSE {option} to {value!r}, "
                "so the first stream raises.",
                hint=f"Set SSE {option} to {expected}.",
            )
        )
    return messages


@register(NEXT)
def check_partial_backend_implements_stream_data(
    *args: object, **kwargs: object
) -> list[CheckMessage]:
    """Error on a backend that leaves `stream_data` abstract (`next.partial.E022`)."""
    messages: list[CheckMessage] = []
    for index, config in enumerate(partial_backend_configs()):
        backend_class = _backend_class(config)
        if backend_class is None:
            continue
        if _STREAM_HOOK not in getattr(backend_class, "__abstractmethods__", ()):
            continue
        messages.append(
            E_BACKEND_STREAM_DATA_ABSTRACT.emit(
                f"PARTIAL_BACKENDS entry {index} names "
                f"{backend_class.__qualname__}, which does not implement "
                f"{_STREAM_HOOK}().",
                hint=f"Implement {_STREAM_HOOK}(envelope, meta), which returns the "
                "frame as a JSON object or as the codec's text.",
                obj=backend_class,
            )
        )
    return messages


def _backend_class(config: object) -> type[PartialProtocolBackend] | None:
    """Return the protocol backend class an entry names, or None when it names none."""
    dotted = config.get("BACKEND") if isinstance(config, dict) else None
    if not isinstance(dotted, str) or not dotted:
        return None
    try:
        klass = import_class_cached(dotted)
    except ImportError:
        return None
    if isinstance(klass, type) and issubclass(klass, PartialProtocolBackend):
        return klass
    return None


@register(NEXT)
def check_manifest_version_has_manifest_storage(
    *args: object, **kwargs: object
) -> list[CheckMessage]:
    """Warn when manifest versioning has no manifest storage (`next.partial.W003`).

    Without a hashing storage the guard silently never asks a client to reload.
    """
    if not _manifest_version_requested():
        return []
    if _staticfiles_storage_is_manifest():
        return []
    return [
        W_MANIFEST_VERSION_NO_STORAGE.emit(
            'A partial backend sets VERSION: "manifest", but the staticfiles '
            "storage does not hash files into a manifest. The asset-version "
            "guard stays silent, so a deploy of new assets cannot ask clients "
            "to reload. Use a ManifestStaticFilesStorage, or set an explicit "
            "VERSION string to pin the version yourself."
        )
    ]


@register(NEXT, deploy=True)
def check_asset_version_moves_between_deploys(
    *args: object, **kwargs: object
) -> list[CheckMessage]:
    """Warn when no deploy can move the partial asset version (`next.partial.W006`).

    A development checkout matches by design, so it is a deployment audit only.
    """
    if not partial_backends_active() or _version_option_named():
        return []
    if next_framework_settings.ASSET_VERSION or _staticfiles_storage_is_manifest():
        return []
    return [
        W_ASSET_VERSION_FROZEN.emit(
            "No PARTIAL_BACKENDS entry names a VERSION, ASSET_VERSION is "
            "unset, and the staticfiles storage does not hash files into a "
            "manifest, so every deploy stamps the same asset version and the "
            "guard cannot ask an open client to reload stale assets. Set "
            "ASSET_VERSION to the build id the deploy carries, or use a "
            "ManifestStaticFilesStorage."
        )
    ]


def _configured_versions() -> list[object]:
    """Return the `VERSION` option every well-shaped backend entry names."""
    versions: list[object] = []
    for config in partial_backend_configs():
        if not isinstance(config, dict):
            continue
        options = config.get("OPTIONS")
        options = options if isinstance(options, dict) else {}
        versions.append(options.get(VERSION_OPTION))
    return versions


def _manifest_version_requested() -> bool:
    """Return True when a partial backend names the manifest sentinel itself."""
    return any(version == MANIFEST_VERSION for version in _configured_versions())


def _version_option_named() -> bool:
    """Return True when a partial backend states a version source of its own."""
    return any(isinstance(version, str) for version in _configured_versions())


def _staticfiles_storage_is_manifest() -> bool:
    """Return True when the configured staticfiles storage hashes its files.

    Reads the dotted path, not the proxy, so a missing STATIC_ROOT is safe.
    """
    backend_path = _staticfiles_storage_path()
    if backend_path is None:
        return False
    try:
        storage_class = import_class_cached(backend_path)
    except ImportError:
        return False
    return isinstance(storage_class, type) and issubclass(
        storage_class, ManifestFilesMixin
    )


def _staticfiles_storage_path() -> str | None:
    """Return the dotted path of the configured staticfiles storage backend."""
    storages = getattr(settings, "STORAGES", None)
    if isinstance(storages, dict):
        entry = storages.get(_STATICFILES_ALIAS)
        if isinstance(entry, dict):
            backend = entry.get("BACKEND")
            return backend if isinstance(backend, str) else None
    return None


__all__ = [
    "check_asset_version_moves_between_deploys",
    "check_manifest_version_has_manifest_storage",
    "check_partial_backend_builds",
    "check_partial_backend_implements_stream_data",
    "check_partial_backend_names_a_path",
    "check_partial_backend_paths",
    "check_partial_backend_sse_options",
    "check_partial_backends_is_a_list",
    "check_single_partial_backend",
    "partial_backend_configs",
    "partial_backends_active",
]
