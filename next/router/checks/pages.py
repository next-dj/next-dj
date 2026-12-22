"""System checks for the cache and the `page.router()` call of a routed page."""

from __future__ import annotations

from itertools import chain
from typing import TYPE_CHECKING, Final

from next.checks import NEXT, register
from next.checks.common import DeclaringCall, misplaced_errors
from next.conf.router import router_enabled
from next.pages.checks.intercepts import routed_trails
from next.pages.loaders import PAGE_MODULE, load_python_module_memo
from next.pages.responses import cache_control
from next.router.codes import E_ROUTER_OUTSIDE_PAGE, W_ROUTER_PAGE_NO_STORE
from next.router.declarations import router_declaration


if TYPE_CHECKING:
    from django.core.checks import CheckMessage


@register(NEXT)
def check_no_store_pages(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Warn about a routed page whose cache forbids any store (`next.router.W003`)."""
    if not router_enabled():
        return []
    warnings: list[CheckMessage] = []
    trees = routed_trails().values()
    # A tree nested in another names its pages twice.
    for file_path in dict.fromkeys(chain(*(trails.values() for trails in trees))):
        module = load_python_module_memo(file_path)
        control = cache_control(getattr(module, "cache", None))
        if control is not None and not control.stores:
            warnings.append(
                W_ROUTER_PAGE_NO_STORE.emit(
                    f"{file_path} declares Cache-Control: no-store, so the browser "
                    "keeps no back-forward copy of the page the client router "
                    "restores from.",
                    hint="Prefer no_cache, which revalidates and keeps the copy.",
                    obj=str(file_path),
                )
            )
    return warnings


_ROUTER_CALL: Final = DeclaringCall(
    "page.router()", E_ROUTER_OUTSIDE_PAGE, PAGE_MODULE, "page"
)


@register(NEXT)
def check_router_declarations(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Report a `page.router()` call made outside a `page.py` (`next.router.E001`)."""
    return misplaced_errors(_ROUTER_CALL, router_declaration.outside())


__all__ = ["check_no_store_pages", "check_router_declarations"]
