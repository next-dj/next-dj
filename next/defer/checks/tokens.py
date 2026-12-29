"""The checks of the boundary token seams, secrets, caches and lifetimes."""

import re
from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType
from typing import Final

from django.apps import apps
from django.conf import settings
from django.core.cache import DEFAULT_CACHE_ALIAS
from django.core.checks import CheckMessage
from django.core.exceptions import ImproperlyConfigured

from next.checks import NEXT, CheckCode, register
from next.checks.common import CacheFault, cache_fault, raw_scope
from next.conf.defer import SCOPE, defer_option
from next.conf.imports import import_backend_class
from next.defer.codes import (
    E_DEFER_BINDING_NEEDS_SESSIONS,
    E_DEFER_SEAL_LIBRARY_MISSING,
    E_DEFER_SEAL_PROTECTS_NOTHING,
    E_DEFER_SECRET_KEY_TOO_SHORT,
    E_DEFER_TOKEN_CACHE_LOCMEM,
    E_DEFER_TOKEN_CACHE_MISSING,
    E_DEFER_TOKEN_CACHE_SHARES_SESSIONS,
    W_DEFER_BINDING_BINDS_NOBODY,
    W_DEFER_MAX_AGE_BELOW_SHELL_CACHE,
    W_DEFER_TOKEN_CACHE_DUMMY,
    W_DEFER_TOKEN_CACHE_UNPICKLE_RISK,
)
from next.defer.connections.settle import AUTHENTICATION
from next.defer.tokens import CacheStorage, TokenSeal
from next.defer.tokens.binding import BINDINGS
from next.identity import SubjectBinding
from next.pages.checks.responses import shared_page_paths
from next.pages.loaders import load_python_module_memo
from next.pages.protocol import page_protocol
from next.pages.responses import cache_control
from next.utils import middleware_installed

from .calls import mints_tokens
from .settings import shipped, value_at, where


MIN_KEY_LENGTH: Final = 32
"""The fewest characters a token signing key holds."""

_SEAL: Final = ("TOKENS", "OPTIONS", "SEAL")
_BINDING: Final = ("TOKENS", "OPTIONS", "BINDING")
_ALIAS: Final = ("TOKENS", "OPTIONS", "CACHE_ALIAS")
_SESSIONS_APP: Final = "django.contrib.sessions"
_CACHE_SESSIONS: Final = frozenset(
    {
        "django.contrib.sessions.backends.cache",
        "django.contrib.sessions.backends.cached_db",
    }
)


def _shipped_backend() -> bool:
    """Whether the merged settings name the shipped token backend."""
    return defer_option("TOKENS", "BACKEND") == shipped(("TOKENS", "BACKEND"))


def _token_option(name: str) -> object:
    """Return a merged token option of the shipped backend, `None` for another one."""
    if not _shipped_backend():
        return None
    return defer_option("TOKENS", "OPTIONS", name)


def _token_class(name: str) -> type | None:
    """Return the class a token option names, `None` when it names none."""
    dotted = _token_option(name)
    if not isinstance(dotted, str):
        return None
    if name == "BINDING" and dotted in BINDINGS:
        return BINDINGS[dotted]
    try:
        klass = import_backend_class(dotted)
    except ImportError:
        return None
    return klass if isinstance(klass, type) else None


def _names(name: str, root: type) -> bool:
    klass = _token_class(name)
    return klass is not None and issubclass(klass, root)


def _cache_storage() -> str | None:
    """Return the cache alias the token storage writes to, `None` for none."""
    alias = _token_option("CACHE_ALIAS")
    if not _names("STORAGE", CacheStorage) or not isinstance(alias, str):
        return None
    return alias


def _missing(
    path: tuple[str, ...], root: type, code: CheckCode, hint: str
) -> CheckMessage:
    """Return the error for a seam whose library does not import in this process."""
    return code.emit(
        f"{where(path)} names {root.__name__}, whose library does not import, so no "
        "boundary token can be minted.",
        hint=hint,
        obj=settings,
    )


def _seal_errors() -> list[CheckMessage]:
    """Report a seal that seals nothing in production or misses its library."""
    errors: list[CheckMessage] = []
    klass = _token_class("SEAL")
    if klass is None or not issubclass(klass, TokenSeal):
        return errors
    if not klass.protects and not settings.DEBUG:
        errors.append(
            E_DEFER_SEAL_PROTECTS_NOTHING.emit(
                f"{where(_SEAL)} names {klass.__name__}, which protects nothing, while "
                "DEBUG is off, so anyone can forge a boundary token with any props.",
                hint="Use next.defer.SignedSeal or next.defer.EncryptedSeal.",
                obj=settings,
            )
        )
    if not klass.available():
        hint = (
            "Install the package the seal needs, the next-dj[crypto] extra for "
            "EncryptedSeal, or use SignedSeal."
        )
        errors.append(_missing(_SEAL, klass, E_DEFER_SEAL_LIBRARY_MISSING, hint))
    return errors


def _binding_errors() -> list[CheckMessage]:
    """Report a binding that reads the session in a project without the sessions app."""
    klass = _token_class("BINDING")
    if (
        klass is None
        or not issubclass(klass, SubjectBinding)
        or not klass.needs_sessions
        or apps.is_installed(_SESSIONS_APP)
    ):
        return []
    return [
        E_DEFER_BINDING_NEEDS_SESSIONS.emit(
            f"{where(_BINDING)} {_token_option('BINDING')!r} reads the session, but "
            f"{_SESSIONS_APP} is not installed, so no bound boundary token can be "
            "minted.",
            hint="Add django.contrib.sessions to INSTALLED_APPS or bind otherwise.",
            obj=settings,
        )
    ]


def _store(alias: str) -> tuple[object, tuple[str, ...]] | None:
    """Return the backend class and the locations a cache alias stores in."""
    config = settings.CACHES.get(alias)
    if not isinstance(config, Mapping):
        return None
    backend = config.get("BACKEND")
    try:
        resolved = import_backend_class(backend) if isinstance(backend, str) else None
    except ImportError:
        resolved = None
    location: object = config.get("LOCATION", "")
    places: list[object]
    if isinstance(location, str):
        places = list(re.split("[;,]", location))
    elif isinstance(location, list | tuple):
        places = list(location)
    else:
        places = [location]
    return resolved or backend, tuple(sorted(str(place).strip() for place in places))


def _session_cache_errors() -> list[CheckMessage]:
    """Report a token cache that stores where the session engine stores sessions."""
    alias = _cache_storage()
    engine = settings.SESSION_ENGINE
    if alias is None or engine not in _CACHE_SESSIONS:
        return []
    sessions = settings.SESSION_CACHE_ALIAS
    store = _store(alias)
    if alias != sessions and (store is None or store != _store(sessions)):
        return []
    return [
        E_DEFER_TOKEN_CACHE_SHARES_SESSIONS.emit(
            f"{where(_ALIAS)} is {alias!r}, which stores in the cache the session "
            "engine keeps sessions in, so token entries and sessions evict and expose "
            "each other.",
            hint="Give boundary tokens a cache alias of their own.",
            obj=settings,
        )
    ]


def _shared_cache_warnings() -> list[CheckMessage]:
    """Warn about token claims stored in the default cache nobody chose for them."""
    alias = _cache_storage()
    chosen = value_at(raw_scope(SCOPE) or {}, _ALIAS)
    if alias != DEFAULT_CACHE_ALIAS or chosen is not None:
        return []
    return [
        W_DEFER_TOKEN_CACHE_UNPICKLE_RISK.emit(
            f"{where(_ALIAS)} is left at {alias!r} while the token storage keeps "
            "claims in a cache. Django unpickles a cache entry before any MAC is "
            "checked, so whoever can write that cache can run code in every process.",
            hint=(
                "Set CACHE_ALIAS to a cache whose writers are trusted exactly like "
                "those of the session cache."
            ),
            obj=settings,
        )
    ]


def _shell_lifetimes() -> list[tuple[Path, int]]:
    """Return each page a shared cache may store with its tokens, and its lifetime."""
    lifetimes: list[tuple[Path, int]] = []
    for path in filter(page_protocol, shared_page_paths()):
        control = cache_control(getattr(load_python_module_memo(path), "cache", None))
        seconds = None if control is None else control.seconds
        if seconds is not None:
            lifetimes.append((path, seconds))
    return lifetimes


def _lifetime_warnings() -> list[CheckMessage]:
    """Warn about a token lifetime below the shared cache lifetime of a shell."""
    age = _token_option("MAX_AGE")
    if not isinstance(age, int):
        return []
    short = [str(path) for path, seconds in _shell_lifetimes() if seconds > age]
    if not short:
        return []
    return [
        W_DEFER_MAX_AGE_BELOW_SHELL_CACHE.emit(
            f"The boundary token MAX_AGE of {age} seconds is below the shared cache "
            f"lifetime of {', '.join(short)}, so a cached shell hands out expired "
            "tokens.",
            hint="Raise MAX_AGE to the longest shell lifetime.",
            obj=settings,
        )
    ]


@register(NEXT)
def check_defer_tokens(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Report token seams that forge, fail or expire.

    It also warns about a shared token cache and a short lifetime.
    """
    return [
        *_seal_errors(),
        *_binding_errors(),
        *_session_cache_errors(),
        *_shared_cache_warnings(),
        *_lifetime_warnings(),
    ]


@register(NEXT)
def check_token_keys(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Refuse a project secret too short to seal boundary tokens (`next.defer.E008`).

    A declaration only a lazy backend loads at render meets the refusal at mint instead.
    """
    if not _shipped_backend():
        return []
    try:
        keys = (settings.SECRET_KEY, *settings.SECRET_KEY_FALLBACKS)
    except ImproperlyConfigured:
        return []
    if all(isinstance(key, str) and len(key) >= MIN_KEY_LENGTH for key in keys):
        return []
    if not mints_tokens():
        return []
    return [
        E_DEFER_SECRET_KEY_TOO_SHORT.emit(
            f"SECRET_KEY or an entry of SECRET_KEY_FALLBACKS is shorter than "
            f"{MIN_KEY_LENGTH} characters, and boundary tokens are signed and "
            "verified with it, so anyone could forge one.",
            hint="Generate each secret with secrets.token_urlsafe(32).",
            obj=settings,
        )
    ]


_UNUSABLE: Final[Mapping[CacheFault, tuple[CheckCode, str, str]]] = MappingProxyType(
    {
        CacheFault.MISSING: (
            E_DEFER_TOKEN_CACHE_MISSING,
            (
                "names no entry of CACHES, so a page that stores a boundary token "
                "there raises InvalidCacheBackendError."
            ),
            "Name a configured cache alias.",
        ),
        CacheFault.DUMMY: (
            W_DEFER_TOKEN_CACHE_DUMMY,
            (
                "is a DummyCache, which keeps no token entry, so every reload of a "
                "boundary whose token lies there is refused."
            ),
            "Name a cache every worker shares.",
        ),
    }
)


@register(NEXT)
def check_token_store(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Report a token cache that is missing (`E012`) or keeps nothing (`W019`)."""
    alias = _cache_storage()
    fault = None if alias is None else cache_fault(alias)
    if fault is None or fault not in _UNUSABLE:
        return []
    code, consequence, hint = _UNUSABLE[fault]
    message = f"{where(_ALIAS)} {alias!r} {consequence}"
    return [code.emit(message, hint=hint, obj=settings)]


@register(NEXT, deploy=True)
def check_token_cache(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Refuse a process-local token cache for a deployment (`next.defer.E003`)."""
    alias = _cache_storage()
    if alias is None or cache_fault(alias) is not CacheFault.PROCESS_LOCAL:
        return []
    return [
        E_DEFER_TOKEN_CACHE_LOCMEM.emit(
            f"{where(_ALIAS)} {alias!r} is a locmem cache, which keeps token entries "
            "inside one process, so with several workers or hosts a redeem misses the "
            "entry another process wrote.",
            hint=(
                "Point CACHE_ALIAS at a shared cache such as Redis, or list "
                f"{E_DEFER_TOKEN_CACHE_LOCMEM.id} in SILENCED_SYSTEM_CHECKS for a "
                "single-process deployment."
            ),
            obj=settings,
        )
    ]


@register(NEXT)
def check_token_binding(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Warn when accounts exist but tokens bind to nobody (`next.defer.W014`)."""
    klass = _token_class("BINDING")
    if not isinstance(klass, type) or not issubclass(klass, SubjectBinding):
        return []
    if klass.binds or not middleware_installed(AUTHENTICATION) or not mints_tokens():
        return []
    return [
        W_DEFER_BINDING_BINDS_NOBODY.emit(
            f"{where(_BINDING)} {_token_option('BINDING')!r} binds nobody, in a "
            "project running AuthenticationMiddleware, so a boundary token minted for "
            "one signed-in user also opens the boundary for any client that obtains "
            "it until it expires.",
            hint=(
                'Drop BINDING for "auto", set it to "user" or "session", or list '
                f"{W_DEFER_BINDING_BINDS_NOBODY.id} in SILENCED_SYSTEM_CHECKS when "
                "every client-trip boundary shows public content."
            ),
            obj=settings,
        )
    ]


__all__ = [
    "check_defer_tokens",
    "check_token_binding",
    "check_token_cache",
    "check_token_keys",
    "check_token_store",
]
