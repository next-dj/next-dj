"""`manage.py permissions`, the access rule of every endpoint the project answers."""

from argparse import ArgumentParser
from pathlib import Path
from typing import Any, override

from django.core.management.base import BaseCommand, CommandError

from next.checks.urlconfs import in_urlconf, several_urlconfs
from next.conf import next_framework_settings
from next.management.endpoints import (
    Endpoint,
    ViewEndpoint,
    endpoints,
    resolve_page,
    resolve_view,
    view_endpoints,
)
from next.management.options import add_urlconf_option, chosen_urlconf
from next.management.table import relative, write_table
from next.permissions.access import login_middleware
from next.utils import resolve_base_dir


_HEADER = ("Kind", "Endpoint", "Access", "Sources")


class Command(BaseCommand):
    """Print the rule of each endpoint and where its requirements come from."""

    help = (
        "List the access rule of every page, action and component that declares one "
        "and of every other view, or of what one URL answers with."
    )

    @override
    def add_arguments(self, parser: ArgumentParser) -> None:
        """Take an optional URL that narrows the table to one page or view."""
        parser.add_argument(
            "url", nargs="?", help="The path of one page or view, as /notes/1/."
        )
        add_urlconf_option(parser)

    @override
    def handle(self, *args: Any, **options: Any) -> None:
        """Write one aligned row per endpoint under a header.

        The URLconf column joins only when the project serves several.
        """
        base_dir = resolve_base_dir()
        middleware = _middleware_name()
        default = _default_name(middleware)
        found, views = _listed(options["url"], options["urlconf"])
        rows = [
            *((item.urlconf, _row(item, base_dir, default)) for item in found),
            *((view.urlconf, _view_row(view, middleware)) for view in views),
        ]
        if several_urlconfs():
            write_table(
                self,
                ("URLconf", *_HEADER),
                [(urlconf or "-", *cells) for urlconf, cells in rows],
            )
        else:
            write_table(self, _HEADER, [cells for _urlconf, cells in rows])


def _listed(
    url: str | None, named: str | None
) -> tuple[tuple[Endpoint, ...], tuple[ViewEndpoint, ...]]:
    """Return the endpoints and the views to list, all of them without a URL.

    `named` is the URLconf the URL resolves in, and it picks nothing without one.
    """
    if url is None:
        if named is not None:
            msg = "--urlconf names where a URL resolves, so pass the URL too."
            raise CommandError(msg)
        return endpoints(), view_endpoints()
    urlconf = chosen_urlconf(named)
    page_path = resolve_page(url, urlconf)
    if page_path is not None:
        return endpoints(page_path, urlconf), ()
    view = resolve_view(url, urlconf)
    if view is None:
        msg = f"No page or view answers the URL {url!r}{in_urlconf(urlconf)}."
        raise CommandError(msg)
    return (), (view,)


def _middleware_name() -> str:
    """Return the class name of the listed login middleware, the source it closes by."""
    entry = login_middleware()
    return "-" if entry is None else entry.rpartition(".")[2]


def _default_name(middleware: str) -> str:
    """Return what turns the default login on, the setting before the middleware."""
    if next_framework_settings.LOGIN_REQUIRED:
        return "LOGIN_REQUIRED"
    return middleware


def _row(endpoint: Endpoint, base_dir: Path | None, default: str) -> tuple[str, ...]:
    """Return the cells of a page, intercept, action or component.

    An action carries its file, since one name may be declared by several pages.
    """
    name = endpoint.name
    if endpoint.kind == "action":
        name = f"{name} ({relative(endpoint.file, base_dir)})"
    sources = ", ".join(str(relative(path, base_dir)) for path in endpoint.sources)
    if sources and endpoint.access == "public":
        sources = f"public ({sources})"
    elif not sources and endpoint.closed:
        sources = default
    return (endpoint.kind, name, endpoint.access, sources or "-")


def _view_row(view: ViewEndpoint, middleware: str) -> tuple[str, ...]:
    """Return the cells of a view, the dotted view standing for the file of a page."""
    if view.deferred is not None:
        sources = f"see the {view.deferred} rows"
    elif view.open:
        sources = f"public ({view.view})"
    elif view.exempt:
        sources = f"login_not_required ({view.view})"
    elif view.closed:
        sources = middleware
    else:
        sources = view.view
    return ("view", view.route, view.access, sources)
