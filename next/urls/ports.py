"""Route access implementation bound into the `next.ports` slot at app startup.

Importing `next.pages` here would loop, so the watcher and checks read this port.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, override

from next.backends import instantiate_backend, resolve_backend_class
from next.ports import RouteAccess

from .backends import PageBackend
from .manager import RouteManager
from .parser import default_url_parser
from .routes import answers_in, page_routes, publish_intercepts


if TYPE_CHECKING:
    from pathlib import Path

    from next.urlconfs import Urlconf
    from next.utils import PageRoot

    from .parser import URLPatternParser
    from .routes import PageRoute


class RouteAccessImpl(RouteAccess):
    """Builds page backends and route managers straight from the urls area."""

    @override
    def create_backend(self, config: dict[str, Any]) -> PageBackend:
        """Return the page backend one `PAGE_BACKENDS` entry names."""
        return instantiate_backend(
            resolve_backend_class(config, base=PageBackend), config
        )

    @override
    def create_manager(self) -> RouteManager:
        """Return a fresh manager over every configured router."""
        return RouteManager()

    @override
    def url_parser(self) -> URLPatternParser:
        """Return the parser the file router routes bracket segments through."""
        return default_url_parser

    @override
    def page_routes(self, root: PageRoot, trail: str) -> tuple[PageRoute, ...]:
        """Return the route of the page under each address of its tree."""
        return page_routes(root, trail)

    @override
    def answers_in(self, directory: Path, urlconf: Urlconf | None) -> bool:
        """Return whether a page tree over `directory` has an address in `urlconf`."""
        return answers_in(directory, urlconf)

    @override
    def publish_intercepts(self) -> None:
        """Publish the intercepts of every page tree the live routers route."""
        publish_intercepts()


__all__ = ["RouteAccessImpl"]
