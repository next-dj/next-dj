"""System checks for the caches that hold form runs and wizard drafts."""

import logging
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final

from django.conf import settings
from django.core.checks import CheckMessage
from django.core.exceptions import ImproperlyConfigured

from next.backends import SingleBackendManager, instantiate_backend
from next.checks import NEXT, CheckCode, register
from next.checks.common import DEFAULT_CEILING, CacheFault, cache_ceiling, cache_fault
from next.conf import next_framework_settings
from next.errors import SettingShapeError
from next.forms.codes import (
    E_FORMS_CACHE_MISSING,
    W_FORMS_CACHE_DUMMY,
    W_FORMS_CACHE_NOT_SHARED,
    W_FORMS_CACHE_SMALL,
)
from next.forms.drafts import WIZARD_OPTIONS, CacheFormWizardBackend
from next.forms.runs import (
    RUN_BACKEND_KEY,
    RUN_OPTIONS,
    CacheFormRunBackend,
    run_backend_manager,
)
from next.forms.wizard import WIZARD_BACKEND_KEY, wizard_backend_manager

from .sources import iter_registered_actions


logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class CacheUse:
    """One setting that names a cache, and what each fault of that cache leads to."""

    where: str
    alias: str
    consequences: Mapping[CacheFault, str]


_CLAIMS: Final[Mapping[CacheFault, str]] = MappingProxyType(
    {
        CacheFault.MISSING: (
            "names no entry of CACHES, so every submitted form and every last step of "
            "a wizard raises InvalidCacheBackendError."
        ),
        CacheFault.DUMMY: (
            "is a DummyCache, which keeps no key, so a form submitted twice runs its "
            "action twice and a wizard can finish twice."
        ),
        CacheFault.PROCESS_LOCAL: (
            "is a locmem cache, which keeps its keys inside one process, so with "
            "several workers a form submitted twice can run its action twice and a "
            "wizard can finish twice."
        ),
        CacheFault.TWO_STEP_ADD: (
            "is a file cache, which looks for a key and then writes it, so two "
            "requests at once can both run the action or finish the wizard."
        ),
    }
)

_DRAFTS: Final[Mapping[CacheFault, str]] = MappingProxyType(
    {
        CacheFault.MISSING: (
            "names no entry of CACHES, so every submitted step of a wizard raises "
            "InvalidCacheBackendError."
        ),
        CacheFault.DUMMY: (
            "is a DummyCache, which keeps no draft, so a wizard of several steps never "
            "reaches done."
        ),
        CacheFault.PROCESS_LOCAL: (
            "is a locmem cache, which keeps its drafts inside one process, so with "
            "several workers a step saved by one is missing in another."
        ),
        CacheFault.TWO_STEP_ADD: (
            "is a file cache, which looks for a lock and then writes it, so two saves "
            "at once can lose a step."
        ),
    }
)

_UNUSABLE: Final[Mapping[CacheFault, tuple[CheckCode, str]]] = MappingProxyType(
    {
        CacheFault.MISSING: (E_FORMS_CACHE_MISSING, "Name a configured cache alias."),
        CacheFault.DUMMY: (W_FORMS_CACHE_DUMMY, "Name a cache every worker shares."),
    }
)

_SHARED_HINT: Final = (
    "Point CACHE_ALIAS at a cache every process shares, such as Redis, Memcached or "
    f"the database cache, or list {W_FORMS_CACHE_NOT_SHARED.id} in "
    "SILENCED_SYSTEM_CHECKS for a single-process deployment."
)

_NOT_SHARED: Final[Mapping[CacheFault, tuple[CheckCode, str]]] = MappingProxyType(
    {
        CacheFault.PROCESS_LOCAL: (W_FORMS_CACHE_NOT_SHARED, _SHARED_HINT),
        CacheFault.TWO_STEP_ADD: (W_FORMS_CACHE_NOT_SHARED, _SHARED_HINT),
    }
)


type _Caching = type[CacheFormRunBackend | CacheFormWizardBackend]


def _alias_of[T](
    manager: SingleBackendManager[T], setting: str, base: _Caching
) -> str | None:
    """Return the alias the backend under `setting` caches in, `None` for no `base`.

    A subclass may name its cache by itself, so the one configured is built and asked.
    """
    try:
        klass = manager.backend_class()
    except ImproperlyConfigured:
        return None
    if not issubclass(klass, base):
        return None
    try:
        return instantiate_backend(
            klass, getattr(next_framework_settings, setting)
        ).cache_alias
    except SettingShapeError:
        return None
    except Exception:
        logger.exception("%s names no cache of its own to check", klass.__name__)
        return None


def _claim_alias() -> str | None:
    """Return the alias the runs of the forms are claimed in, `None` for no cache."""
    return _alias_of(run_backend_manager, RUN_BACKEND_KEY, CacheFormRunBackend)


def _cache_uses() -> Iterator[CacheUse]:
    """Yield each cache the subsystem takes claims in or keeps drafts in.

    The settings are read as the server reads them, so one it refuses yields nothing.
    """
    claims = _claim_alias()
    if claims is not None:
        yield CacheUse(RUN_OPTIONS, claims, _CLAIMS)
    drafts = _alias_of(
        wizard_backend_manager, WIZARD_BACKEND_KEY, CacheFormWizardBackend
    )
    if drafts is not None:
        yield CacheUse(WIZARD_OPTIONS, drafts, _DRAFTS)


def _reports(codes: Mapping[CacheFault, tuple[CheckCode, str]]) -> list[CheckMessage]:
    """Return a message for each cache whose fault `codes` covers."""
    reports: list[CheckMessage] = []
    for use in _cache_uses():
        fault = cache_fault(use.alias)
        if fault is None or fault not in codes:
            continue
        code, hint = codes[fault]
        message = f"{use.where}['CACHE_ALIAS'] {use.alias!r} {use.consequences[fault]}"
        reports.append(code.emit(message, hint=hint, obj=settings))
    return reports


@register(NEXT)
def check_form_caches(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Report a cache alias that is missing (`E031`) or keeps nothing (`W020`)."""
    return _reports(_UNUSABLE)


@register(NEXT, deploy=True)
def check_form_claims(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Warn about a cache that can hand one claim to two requests (`W024`)."""
    reports = _reports(_NOT_SHARED)
    if not reports or next(iter_registered_actions(), None) is None:
        return []
    return reports


@register(NEXT, deploy=True)
def check_form_claim_room(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Warn about a cache too small for the claims of a busy site (`W025`)."""
    alias = _claim_alias()
    ceiling = None if alias is None else cache_ceiling(alias)
    if ceiling is None or ceiling > DEFAULT_CEILING:
        return []
    if next(iter_registered_actions(), None) is None:
        return []
    message = (
        f"{RUN_OPTIONS}['CACHE_ALIAS'] {alias!r} is a cache that keeps no more than "
        f"{ceiling} entries and drops live ones past that, so a form submitted twice "
        "can run its action twice."
    )
    hint = (
        f"Raise OPTIONS['MAX_ENTRIES'] of CACHES[{alias!r}] above the forms submitted "
        "within TIMEOUT, or point CACHE_ALIAS at Redis or Memcached."
    )
    return [W_FORMS_CACHE_SMALL.emit(message, hint=hint, obj=settings)]


__all__ = ["check_form_caches", "check_form_claim_room", "check_form_claims"]
