from pathlib import Path
from unittest.mock import patch

import pytest
from django.core.checks import run_checks
from django.test import override_settings

from next.pages.errors import PageMetadataConflictError, PageMetadataShapeError
from next.pages.manager import page
from next.seo import checks
from next.seo.checks import roots as seo_roots
from next.seo.checks.roots import (
    checked_noindex,
    declared_robots,
    declares_sitemap,
    items_trails,
    loaded_seo_roots,
    robots_source,
    serves_robots,
    serves_sitemap,
    sitemap_roots,
)
from next.seo.manager import seo_manager
from next.seo.registry import sitemap_items_registry
from next.testing import reset_framework
from tests.seo.sources import CALLS
from tests.support import POSTS_ITEMS, routed, write_robots, write_tree


COUNTED_SITEMAP = (
    "from tests.seo.sources import CALLS\nCALLS.append('sitemap')\n" + POSTS_ITEMS
)
CHECKS = [getattr(checks, name) for name in checks.__all__]
COUNTED_ROBOTS = "from tests.seo.sources import CALLS\nCALLS.append('robots')\n"


class TestLoadedSeoRoots:
    """The checks read the trees the routes discovered, never a discovery of their own."""

    def test_every_tree_is_read_once(self, tmp_path) -> None:
        root = write_tree(tmp_path / "pages", pages=("", "about"), sitemap="")
        with routed(root, root):
            roots = loaded_seo_roots()
        assert [entry.path for entry in roots] == [root]
        assert set(roots[0].trails) == {"", "about"}
        assert roots[0].section == "pages"

    def test_the_roots_are_the_ones_the_routes_serve(self, tmp_path) -> None:
        root = write_tree(tmp_path / "pages", sitemap="")
        with routed(root):
            assert loaded_seo_roots() is seo_manager.roots()

    def test_a_check_run_executes_each_source_at_most_once(
        self, tmp_path, monkeypatch, client
    ) -> None:
        root = write_tree(
            tmp_path / "pages", pages=("posts/[slug]",), sitemap=COUNTED_SITEMAP
        )
        seo = write_robots(tmp_path, monkeypatch, COUNTED_ROBOTS).seo
        CALLS.clear()
        try:
            with routed(root, **seo):
                run_checks()
                ran = sorted(CALLS)
                entries = sitemap_items_registry.entries_for(root / "sitemap.py")
                run_checks()
                client.get("/sitemap.xml")
                again = sitemap_items_registry.entries_for(root / "sitemap.py")
            assert ran == ["robots", "sitemap"]
            assert sorted(CALLS) == ["robots", "sitemap"]
            assert again == entries
        finally:
            CALLS.clear()

    def test_a_reset_discovers_the_trees_again(self, tmp_path) -> None:
        root = write_tree(tmp_path / "pages", sitemap="")
        with routed(root):
            first = loaded_seo_roots()
            assert loaded_seo_roots() is first
            reset_framework()
            assert loaded_seo_roots() is not first

    def test_a_router_that_fails_to_start_reads_no_tree(self, tmp_path) -> None:
        failed = (None, ["router down"])
        root = write_tree(tmp_path / "pages", sitemap="")
        with (
            routed(root),
            patch.object(seo_roots, "get_route_manager", return_value=failed),
        ):
            assert loaded_seo_roots() == ()
            for check in CHECKS:
                assert check() == [], check.__name__


class TestSourceModules:
    """Only a source that imported is handed to the checks reading its module."""

    def test_imported_sources_are_paired_with_their_modules(
        self, tmp_path, monkeypatch
    ) -> None:
        root = write_tree(
            tmp_path / "pages", pages=("posts/[slug]",), sitemap=POSTS_ITEMS
        )
        robots = write_robots(tmp_path, monkeypatch, "rules = []\n")
        with routed(root, **robots.seo):
            roots = loaded_seo_roots()
            [(sitemap_root, sitemap)] = sitemap_roots(roots)
            declared = declared_robots()
            trails = items_trails(roots[0])
        assert sitemap_root is roots[0]
        assert sitemap.__file__ == str(root / "sitemap.py")
        assert declared is not None
        assert (declared.path, declared.module.rules) == (robots.path, [])
        assert trails == {"posts/[slug]"}

    def test_a_broken_source_holds_its_route_but_yields_no_module(
        self, tmp_path, monkeypatch
    ) -> None:
        root = write_tree(tmp_path / "pages", sitemap="1/0\n")
        seo = write_robots(tmp_path, monkeypatch, "1/0\n").seo
        with routed(root, **seo):
            roots = loaded_seo_roots()
            held = (declares_sitemap(roots), serves_robots())
            declared = declared_robots()
        assert held == (True, True)
        assert list(sitemap_roots(roots)) == []
        assert declared is None


class TestServedRoutes:
    """Each predicate matches the mount decision of the route it describes."""

    def test_a_bare_tree_serves_nothing(self, tmp_path) -> None:
        with routed(write_tree(tmp_path / "pages")):
            roots = loaded_seo_roots()
            served = (declares_sitemap(roots), serves_sitemap(), serves_robots())
        assert served == (False, False, False)

    def test_every_source_serves_its_route(self, tmp_path) -> None:
        root = write_tree(tmp_path / "pages", sitemap="")
        with routed(root, SEO={"ROBOTS": "absent_robots_name"}):
            roots = loaded_seo_roots()
            served = (declares_sitemap(roots), serves_sitemap(), serves_robots())
        assert served == (True, True, True)

    @pytest.mark.parametrize("value", [1, ""], ids=["int", "empty"])
    def test_a_misshapen_robots_value_reads_as_unmounted(self, value) -> None:
        with override_settings(NEXT_FRAMEWORK={"SEO": {"ROBOTS": value}}):
            assert (serves_robots(), robots_source()) == (False, None)


class TestCheckedNoindex:
    """A metadata chain the schema refuses reads as noindex."""

    @pytest.mark.parametrize(
        "error",
        [
            PageMetadataShapeError("page.py", "is bad"),
            PageMetadataConflictError(Path()),
        ],
        ids=["shape", "conflict"],
    )
    def test_a_refused_chain_reads_as_noindex(self, tmp_path, error) -> None:
        with patch.object(page, "metadata_chain", side_effect=error):
            assert checked_noindex(tmp_path / "page.py") is True
