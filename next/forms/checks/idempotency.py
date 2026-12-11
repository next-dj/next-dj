"""System checks for the `FORM_IDEMPOTENCY` settings of keyed form submissions."""

from collections.abc import Mapping
from typing import Final

from django.conf import settings
from django.core.cache.backends.dummy import DummyCache
from django.core.checks import CheckMessage

from next.checks import NEXT, register
from next.checks.common import raw_scope
from next.conf.checks import error_for_misfit
from next.conf.imports import import_backend_class
from next.conf.shapes import misfits
from next.forms.codes import (
    E_FORMS_IDEMPOTENCY_CACHE_MISSING,
    W_FORMS_IDEMPOTENCY_CACHE_DUMMY,
)
from next.forms.idempotency import SCOPE, SHAPE, idempotency_settings


PREFIX: Final = f"NEXT_FRAMEWORK[{SCOPE!r}]"


@register(NEXT)
def check_form_idempotency_settings(
    *args: object, **kwargs: object
) -> list[CheckMessage]:
    """Validate the keys and shapes of `FORM_IDEMPOTENCY` (`next.conf.E001`, `E005`)."""
    scope = raw_scope(SCOPE)
    if scope is None:
        return []
    return [error_for_misfit(PREFIX, misfit) for misfit in misfits(scope, SHAPE)]


def _dummy(config: Mapping[str, object]) -> bool:
    """Whether a `CACHES` entry names `DummyCache` or a subclass of it."""
    backend = config.get("BACKEND")
    if not isinstance(backend, str):
        return False
    try:
        klass = import_backend_class(backend)
    except ImportError:
        return False
    return issubclass(klass, DummyCache)


@register(NEXT)
def check_form_idempotency_cache(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Report a cache alias that is missing (`E031`) or keeps nothing (`W020`)."""
    scope = raw_scope(SCOPE)
    if scope is not None and misfits(scope, SHAPE):
        return []
    alias = idempotency_settings().cache_alias
    config = settings.CACHES.get(alias)
    where = f"{PREFIX}['CACHE_ALIAS'] {alias!r}"
    if not isinstance(config, Mapping):
        return [
            E_FORMS_IDEMPOTENCY_CACHE_MISSING.emit(
                f"{where} names no entry of CACHES, so every keyed form submission "
                "raises InvalidCacheBackendError.",
                hint="Name a configured cache alias.",
                obj=settings,
            )
        ]
    if _dummy(config):
        return [
            W_FORMS_IDEMPOTENCY_CACHE_DUMMY.emit(
                f"{where} is a DummyCache, which keeps no key, so each resend of a "
                "submission runs the action again.",
                hint="Name a cache every worker shares.",
                obj=settings,
            )
        ]
    return []


__all__ = ["check_form_idempotency_cache", "check_form_idempotency_settings"]
