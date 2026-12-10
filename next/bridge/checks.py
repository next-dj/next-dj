"""The checks of the installed asgiref and Django, whose private surfaces it reads."""

from django.conf import settings
from django.core.checks import CheckMessage

from next.bridge.atomic import atomic_contract
from next.bridge.hops import TESTED, verdict
from next.bridge.querysets import queryset_contract
from next.bridge.routes import end_contract, raw_contract, regex_contract
from next.checks import NEXT, register
from next.checks.common import raw_scope
from next.conf.bridge import SCOPE, SHAPE
from next.conf.checks import error_for_misfit
from next.conf.shapes import misfits

from .codes import (
    E_BRIDGE_ASGIREF_UNUSABLE,
    E_BRIDGE_ATOMIC_UNREADABLE,
    E_BRIDGE_QUERYSET_UNREADABLE,
    E_BRIDGE_REGEX_UNREADABLE,
    E_BRIDGE_ROUTE_END_UNREADABLE,
    E_BRIDGE_ROUTE_UNREADABLE,
    W_BRIDGE_ASGIREF_UNTESTED,
)


_SUPPORTED = "Install a supported Django release."

_PIN = f"asgiref>={TESTED[0][0]}.{TESTED[0][1]},<{TESTED[1][0]}.{TESTED[1][1]}"


@register(NEXT)
def check_asgiref_release(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Report an asgiref the hops cannot use, or one the contract tests never ran on.

    A served request refuses the first case with the same text, where no check runs.
    """
    found = verdict()
    if found.error is not None:
        return [
            E_BRIDGE_ASGIREF_UNUSABLE.emit(
                found.error, hint=f"Install {_PIN}.", obj=settings
            )
        ]
    if found.warning is not None:
        return [
            W_BRIDGE_ASGIREF_UNTESTED.emit(
                found.warning,
                hint=f"Pin {_PIN} until next.dj lists the release as tested.",
                obj=settings,
            )
        ]
    return []


@register(NEXT)
def check_route_surface(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Report a Django whose URL patterns no longer read as the resolver reads them.

    The end anchor is read off a built regex, so it is probed once the raw route holds.
    """
    found: list[CheckMessage] = []
    code, problem = E_BRIDGE_ROUTE_UNREADABLE, raw_contract()
    if problem is None:
        code, problem = E_BRIDGE_ROUTE_END_UNREADABLE, end_contract()
    if problem is not None:
        found.append(code.emit(problem, hint=_SUPPORTED, obj=settings))
    problem = regex_contract()
    if problem is not None:
        found.append(
            E_BRIDGE_REGEX_UNREADABLE.emit(problem, hint=_SUPPORTED, obj=settings)
        )
    return found


@register(NEXT)
def check_queryset_surface(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Report a Django whose querysets no longer keep their rows where they are read."""
    problem = queryset_contract()
    if problem is None:
        return []
    return [E_BRIDGE_QUERYSET_UNREADABLE.emit(problem, hint=_SUPPORTED, obj=settings)]


@register(NEXT)
def check_atomic_surface(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Report a Django whose atomic blocks no longer carry the test case mark."""
    problem = atomic_contract()
    if problem is None:
        return []
    return [E_BRIDGE_ATOMIC_UNREADABLE.emit(problem, hint=_SUPPORTED, obj=settings)]


@register(NEXT)
def check_bridge_settings(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Validate the keys and the value shapes of the `BRIDGE` scope."""
    scope = raw_scope(SCOPE)
    if scope is None:
        return []
    prefix = f"NEXT_FRAMEWORK[{SCOPE!r}]"
    return [error_for_misfit(prefix, misfit) for misfit in misfits(scope, SHAPE)]


__all__ = [
    "check_asgiref_release",
    "check_atomic_surface",
    "check_bridge_settings",
    "check_queryset_surface",
    "check_route_surface",
]
