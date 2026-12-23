"""System check for a `ROUTER["EXCLUDE"]` prefix that no route serves."""

from __future__ import annotations

from typing import TYPE_CHECKING

from django.conf import settings
from django.core.checks import CheckMessage, Tags
from django.urls import get_script_prefix

from next.checks import NEXT, register
from next.checks.urlconfs import several_urlconfs
from next.conf.router import router_enabled, router_settings
from next.router.codes import W_ROUTER_EXCLUDE_PREFIX_UNSERVED
from next.router.manager import asset_prefixes
from next.urlconfs import served_urlconfs
from next.urls.scope import route_rows

from .settings import PREFIX


if TYPE_CHECKING:
    from collections.abc import Sequence

    from next.urlconfs import Urlconf
    from next.urls.scope import ScopeRow


def _serves_under(rest: str, rows: Sequence[ScopeRow]) -> bool:
    """Return whether some route may serve a path that starts with `rest`."""
    return any(
        head.startswith(rest) or (not row.spelled and rest.startswith(head))
        for row in rows
        for head in row.heads
    )


def _serving(served: Sequence[Urlconf]) -> str:
    """Return the served URLconfs as the message names them, the only one unnamed."""
    if not several_urlconfs():
        return "the URLconf serves"
    return f"the URLconfs {', '.join(map(repr, served))} serve"


@register(Tags.urls, NEXT)
def check_exclude_prefixes(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Warn about a `ROUTER["EXCLUDE"]` prefix no route serves (`next.router.W005`).

    A converter or a regex group past the literal start of a route serves anything.
    """
    written = router_settings().exclude
    if not router_enabled() or not written:
        return []
    script = get_script_prefix()
    assets = asset_prefixes()
    served = served_urlconfs()
    rows = [row for urlconf in served for row in route_rows(urlconf)]
    return [
        W_ROUTER_EXCLUDE_PREFIX_UNSERVED.emit(
            f"{PREFIX}['EXCLUDE'] holds {prefix!r}, which starts no path "
            f"{_serving(served)}, so it keeps nothing out of the client router.",
            hint="Correct the prefix to the path of a route, or drop it. Silence "
            f"{W_ROUTER_EXCLUDE_PREFIX_UNSERVED.id} for a prefix that a server "
            "outside Django answers.",
            obj=settings,
        )
        for prefix in written
        if prefix.startswith(script)
        and not any(prefix.startswith(a) or a.startswith(prefix) for a in assets)
        and not _serves_under(prefix.removeprefix(script), rows)
    ]


__all__ = ["check_exclude_prefixes"]
