"""`manage.py showmetadata`, naming the source of every metadata key of one page."""

from argparse import ArgumentParser
from pathlib import Path
from typing import Any, override

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.urls import Resolver404, resolve
from django.utils import translation

from next.pages import page
from next.pages.errors import PageMetadataConflictError, PageMetadataShapeError
from next.pages.metadata.chain import metadata_origins
from next.partial.intercept import pick_intercept


class Command(BaseCommand):
    """Show which segment of the chain sets each metadata key of a page."""

    help = "Show which settings tier or page.py sets every metadata key of a URL."

    @override
    def add_arguments(self, parser: ArgumentParser) -> None:
        """Take the URL path of the page to show and a zone naming an intercept."""
        parser.add_argument("path", help="The URL path of the page, like /blog/x/.")
        parser.add_argument(
            "--zone", help="A zone an intercept serves over the page, to show it."
        )

    @override
    def handle(self, *args: Any, **options: Any) -> None:
        """Print the page file and the source of each key, under the path language."""
        path = options["path"]
        language = translation.get_language_from_path(path) or settings.LANGUAGE_CODE
        with translation.override(language):
            self._show(path, options["zone"])

    def _show(self, path: str, zone: str | None) -> None:
        page_path = _page_path(path)
        if zone is not None:
            page_path = _intercept_path(path, page_path, zone)
        try:
            chain = page.metadata_chain(page_path)
        except (PageMetadataShapeError, PageMetadataConflictError) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(str(page_path))
        for origin in metadata_origins(chain):
            self.stdout.write(f"  {origin.key}: {origin.source}")


def _page_path(path: str) -> Path:
    """Return the `page.py` the URL path resolves to, a `CommandError` for no page."""
    try:
        match = resolve(path)
    except Resolver404 as exc:
        msg = f"{path} resolves to no URL"
        raise CommandError(msg) from exc
    page_path = getattr(match.func, "next_page_path", None)
    if not isinstance(page_path, Path):
        msg = f"{path} resolves to {match.view_name}, which is no page"
        raise CommandError(msg)
    return page_path


def _intercept_path(path: str, target: Path, zone: str) -> Path:
    """Return the intercept a zone GET of `zone` on `target` serves, as a view picks."""
    rule = pick_intercept(target, (zone,))
    if rule is None:
        msg = f"No intercept serves the zone {zone!r} over {path}"
        raise CommandError(msg)
    return rule.file
