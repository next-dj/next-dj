from __future__ import annotations

from contextlib import contextmanager
from typing import TYPE_CHECKING

import pytest
from django.test import RequestFactory

from next.pages.manager import page as page_singleton
from next.partial import render_zone


if TYPE_CHECKING:
    from collections.abc import Generator
    from pathlib import Path

    from next.pages import Page


_ZONE_BODY = "<p>{{{{ v_{i} }}}}</p>"
_PLAIN_PARTS = "".join(f"<section>{_ZONE_BODY.format(i=i)}</section>" for i in range(5))
_ZONED_PARTS = "".join(
    f'{{% zone "z_{i}" %}}{_ZONE_BODY.format(i=i)}{{% endzone %}}' for i in range(5)
)
_PLAIN_TEMPLATE = f"<main>{_PLAIN_PARTS}</main>"
_ZONED_DJX = f"<main>{_ZONED_PARTS}</main>"
_KWARGS = {f"v_{i}": f"val_{i}" for i in range(5)}


def _write_zoned_page(directory: Path, body: str) -> Path:
    """Materialise a page.py plus template.djx and return the page path."""
    page_file = directory / "page.py"
    page_file.write_text("x = 1\n")
    (directory / "template.djx").write_text(body)
    return page_file


_PROVIDER_COUNT = 10
# Sized so the ten providers outweigh the render and the filter delta shows.
_PROVIDER_WORK = 2000
_PRICED_ZONES = "".join(
    f'{{% zone "z_{i}" %}}<p>{{{{ k_{i} }}}}</p>{{% endzone %}}'
    for i in range(_PROVIDER_COUNT)
)
_PRICED_DJX = f"<main>{_PRICED_ZONES}</main>"


def _priced_provider() -> str:
    """Context provider standing in for a query of a controlled price."""
    return str(sum(range(_PROVIDER_WORK)))


@contextmanager
def _priced_page(directory: Path, *, inherited: bool) -> Generator[Path]:
    """Build a ten-zone page whose providers it declares or inherits from above.

    The registrations go into the module-level page singleton, so teardown undoes them.
    """
    leaf = directory / "leaf"
    leaf.mkdir()
    page_file = _write_zoned_page(leaf, _PRICED_DJX)
    owner = directory / "page.py" if inherited else page_file
    owner.touch()
    registry = page_singleton._context_manager
    for i in range(_PROVIDER_COUNT):
        registry.register_context(
            owner, f"k_{i}", _priced_provider, inherit_context=inherited
        )
    # Seed the composed-template cache so the timed loop measures the render.
    page_singleton.composed_template_for(page_file)
    try:
        yield page_file
    finally:
        registry._context_registry.pop(owner, None)


class TestBenchFiveZonePageAgainstBaseline:
    """Full render of a five-zone page against an equivalent plain page.

    The zone wrapper is concatenation only, so the gap is the per-zone overhead.
    """

    @pytest.mark.benchmark(group="partial.full_render")
    def test_render_plain(self, tmp_path: Path, page_instance: Page, benchmark) -> None:
        page_path = tmp_path / "page.py"
        page_path.write_text("x = 1\n")
        page_instance.register_template(page_path, _PLAIN_TEMPLATE)
        benchmark(page_instance.render, page_path, None, _KWARGS)

    @pytest.mark.benchmark(group="partial.full_render")
    def test_render_five_zones(
        self, tmp_path: Path, page_instance: Page, benchmark
    ) -> None:
        page_path = _write_zoned_page(tmp_path, _ZONED_DJX)
        benchmark(page_instance.render, page_path, None, _KWARGS)


class TestBenchSingleZoneRender:
    """Standalone render of one zone over the full page context."""

    @pytest.mark.benchmark(group="partial.zone_render")
    def test_render_one_zone(self, tmp_path: Path, benchmark) -> None:
        page_file = _write_zoned_page(tmp_path, _ZONED_DJX)
        # render_zone uses the page singleton, so seed its template cache before timing.
        page_singleton.composed_template_for(page_file)
        request = RequestFactory().get("/")
        benchmark(render_zone, page_file, ("z_0",), request, url_kwargs=_KWARGS)


class TestBenchZoneGetProviderScope:
    """One zone GET over ten priced providers, the zone reading one of them.

    The pair weighs the selection by reads over the page's own and inherited callables.
    """

    @pytest.mark.benchmark(group="partial.zone_get")
    def test_zone_get_with_unread_own_providers(
        self, tmp_path: Path, benchmark
    ) -> None:
        request = RequestFactory().get("/")
        with _priced_page(tmp_path, inherited=False) as page_file:
            benchmark(render_zone, page_file, ("z_0",), request)

    @pytest.mark.benchmark(group="partial.zone_get")
    def test_zone_get_with_unread_inherited_providers(
        self, tmp_path: Path, benchmark
    ) -> None:
        request = RequestFactory().get("/")
        with _priced_page(tmp_path, inherited=True) as page_file:
            benchmark(render_zone, page_file, ("z_0",), request)
