import logging
import threading
from pathlib import Path
from types import ModuleType
from unittest.mock import patch

import pytest
from django.test import override_settings

from next.discovery import get_route_manager
from next.pages.loaders import has_load_errors
from next.seo import SeoSourceImportError, discovery as seo_discovery
from next.seo.discovery import (
    SOURCE_NAMES,
    SeoRoot,
    declared_section,
    discover_seo_roots,
    forget_page_tree_roots,
    load_source,
    mounted_roots,
    page_tree_roots,
    section_label,
    source_stamps,
    tree_label,
    unique_labels,
)
from next.seo.manager import seo_manager
from next.seo.registry import sitemap_items_registry
from next.urls.manager import SEO_ROUTES
from next.utils import PageRoot, TreeMount
from tests.support import (
    NAMESPACED_URLCONF,
    POSTS_ITEMS,
    PREFIX_ONLY_URLCONF,
    importable_dir,
    rewrite_in_tick,
    routed,
    write_page,
    write_tree,
)


def _roots() -> tuple[SeoRoot, ...]:
    manager, _errors = get_route_manager()
    assert manager is not None
    return discover_seo_roots(manager)


class TestSectionLabel:
    """A tree takes the section its sitemap declares, else the label of its app."""

    def test_a_tree_under_an_installed_app_takes_the_app_label(self, tmp_path) -> None:
        app = tmp_path / "seo_app"
        (app / "pages").mkdir(parents=True)
        (app / "__init__.py").write_text("")
        with (
            importable_dir(tmp_path),
            override_settings(INSTALLED_APPS=["django.contrib.staticfiles", "seo_app"]),
        ):
            assert section_label(app / "pages") == "seo_app"

    def test_a_tree_outside_every_app_takes_its_slugified_name(self, tmp_path) -> None:
        assert section_label(tmp_path / "My Pages") == "my-pages"

    def test_a_name_that_slugifies_to_nothing_reads_as_root(self, tmp_path) -> None:
        assert section_label(tmp_path / "!!!") == "root"

    @pytest.mark.parametrize(
        "apps_order", [["outer", "outer.inner"], ["outer.inner", "outer"]]
    )
    def test_the_innermost_app_labels_a_nested_tree(self, tmp_path, apps_order) -> None:
        inner = tmp_path / "outer" / "inner"
        (inner / "pages").mkdir(parents=True)
        (tmp_path / "outer" / "__init__.py").write_text("")
        (inner / "__init__.py").write_text("")
        with (
            importable_dir(tmp_path),
            override_settings(
                INSTALLED_APPS=["django.contrib.staticfiles", *apps_order]
            ),
        ):
            assert section_label(inner / "pages") == "inner"
            assert section_label(tmp_path / "outer" / "pages") == "outer"

    def test_the_section_a_sitemap_declares_wins(self, tmp_path) -> None:
        module = ModuleType("sitemap")
        module.section = "blog"
        assert section_label(tmp_path / "pages", module) == "blog"

    @pytest.mark.parametrize("value", ["not a slug", "", 3, None])
    def test_a_section_that_is_no_slug_is_ignored(self, tmp_path, value) -> None:
        module = ModuleType("sitemap")
        module.section = value
        assert declared_section(module) is None
        assert section_label(tmp_path / "pages", module) == "pages"


class TestDiscoverSeoRoots:
    """Every routed tree is probed once for its `sitemap.py`."""

    def test_probes_the_sitemap_of_every_tree(self, tmp_path) -> None:
        first = write_tree(tmp_path / "a", sitemap="")
        second = write_tree(tmp_path / "b")
        with routed(first, second):
            roots = _roots()
        assert [root.label for root in roots] == ["a", "b"]
        assert roots[0].sitemap is not None
        assert roots[0].sitemap.path == first / "sitemap.py"
        assert roots[0].sitemap_module is roots[0].sitemap.module
        assert roots[0].path == first
        assert roots[1].sitemap_module is None

    def test_a_tree_reported_twice_is_probed_once(self, tmp_path) -> None:
        root = write_tree(tmp_path / "pages", sitemap="")
        with routed(root, root):
            roots = _roots()
        assert [r.path for r in roots] == [root]

    def test_two_trees_named_alike_share_a_label(self, tmp_path) -> None:
        first = write_tree(tmp_path / "a" / "pages")
        second = write_tree(tmp_path / "b" / "pages")
        with routed(first, second):
            roots = _roots()
        assert [root.label for root in roots] == ["pages", "pages"]

    def test_a_declared_section_names_the_tree(self, tmp_path) -> None:
        first = write_tree(tmp_path / "a" / "pages", sitemap="section = 'blog'\n")
        second = write_tree(tmp_path / "b" / "pages", sitemap="")
        with routed(first, second):
            roots = _roots()
        assert [root.label for root in roots] == ["blog", "pages"]

    def test_the_trails_are_walked_at_discovery(self, tmp_path) -> None:
        root = write_tree(tmp_path / "pages", pages=("", "about"))
        with routed(root):
            [seo_root] = _roots()
            write_page(root, "late")
            assert list(seo_root.trails) == ["", "about"]
            [fresh] = _roots()
        assert sorted(fresh.trails) == ["", "about", "late"]

    def test_the_trails_are_sorted_whatever_the_walk_order(self, tmp_path) -> None:
        root = write_tree(tmp_path / "pages", pages=("team", "", "about", "blog"))
        real = seo_discovery.walk_page_tree

        def reversed_walk(*args, **kwargs):
            return reversed(list(real(*args, **kwargs)))

        with routed(root), patch.object(seo_discovery, "walk_page_tree", reversed_walk):
            [seo_root] = _roots()
        assert list(seo_root.trails) == ["", "about", "blog", "team"]

    def test_the_trails_of_a_grouped_tree_are_group_free_and_ordered(
        self, tmp_path
    ) -> None:
        root = write_tree(
            tmp_path / "pages", pages=("", "team", "(app)/dash", "(app)/(x)/stats")
        )
        with routed(root):
            [seo_root] = _roots()
        assert list(seo_root.trails) == ["", "dash", "stats", "team"]

    def test_the_items_entries_are_those_of_the_root_sitemap(self, tmp_path) -> None:
        root = write_tree(
            tmp_path / "pages", pages=("posts/[slug]",), sitemap=POSTS_ITEMS
        )
        with routed(root):
            [seo_root] = _roots()
        assert seo_root.sitemap_path == root / "sitemap.py"
        assert [entry.trail for entry in seo_root.items_entries()] == ["posts/[slug]"]

    def test_the_walk_skip_names_travel_with_the_root(self, tmp_path) -> None:
        root = write_tree(tmp_path / "pages")
        with routed(root):
            roots = _roots()
        assert "_components" in roots[0].skip_names


class TestLoadSource:
    """A source loads through its own loader, a failure kept on the source."""

    def test_an_absent_file_answers_none(self, tmp_path) -> None:
        assert load_source(tmp_path / "missing.py") is None

    def test_a_module_that_imports_answers_itself(self, tmp_path) -> None:
        (tmp_path / "sitemap.py").write_text("cache = 60\n")
        source = load_source(tmp_path / "sitemap.py")
        assert source is not None
        assert source.error is None
        assert source.module is not None
        assert source.module.cache == 60

    def test_a_broken_module_keeps_its_cause_and_logs_it_once(
        self, tmp_path, caplog
    ) -> None:
        path = tmp_path / "sitemap.py"
        path.write_text("raise RuntimeError('boom')\n")
        with caplog.at_level(logging.ERROR, logger="next.seo"):
            source = load_source(path)
        assert source is not None
        assert source.module is None
        assert isinstance(source.error, SeoSourceImportError)
        assert source.error.path == path
        assert isinstance(source.error.__cause__, RuntimeError)
        assert caplog.text.count(f"{path} failed to import") == 1

    def test_a_broken_source_leaves_the_page_health_flag_down(self, tmp_path) -> None:
        root = write_tree(tmp_path / "pages", sitemap="raise RuntimeError('boom')\n")
        with routed(root):
            [seo_root] = _roots()
        assert seo_root.sitemap is not None
        assert seo_root.sitemap.error is not None
        assert has_load_errors() is False

    def test_executing_a_sitemap_again_starts_its_registrations_afresh(
        self, tmp_path
    ) -> None:
        path = tmp_path / "sitemap.py"
        path.write_text(POSTS_ITEMS)
        load_source(path)
        path.write_text("")
        load_source(path)
        assert sitemap_items_registry.entries_for(path) == ()


class TestSourceStamps:
    """A discovered tree reports whether a source file changed since discovery."""

    def test_the_stamps_follow_the_source_names(self, tmp_path) -> None:
        absent = dict(source_stamps(write_tree(tmp_path / "a")))
        root = write_tree(tmp_path / "b", sitemap="")
        stamps = dict(source_stamps(root))
        assert list(stamps) == [root / name for name in SOURCE_NAMES]
        assert stamps[root / "sitemap.py"] is not None
        assert absent[tmp_path / "a" / "sitemap.py"] is None

    def test_a_new_file_makes_the_tree_stale(self, tmp_path) -> None:
        root = write_tree(tmp_path / "pages")
        with routed(root):
            [seo_root] = _roots()
        assert not seo_root.stale()
        (root / "sitemap.py").write_text("")
        assert seo_root.stale()

    @pytest.mark.usefixtures("tick")
    def test_a_same_tick_rewrite_is_stale_while_edits_are_watched(
        self, tmp_path
    ) -> None:
        root = write_tree(tmp_path / "pages", sitemap="section = 'old'\n")
        path = root / "sitemap.py"
        rewrite_in_tick(path)
        with override_settings(DEBUG=True), routed(root):
            [seo_root] = _roots()
            rewrite_in_tick(path, "section = 'new'\n")
            assert seo_root.stale()


def _seo_root(name: str, label: str, *mounts: TreeMount) -> SeoRoot:
    root = PageRoot(Path(name), name, mounts=mounts)
    return SeoRoot(root=root, label=label, trails={})


class TestMountedRoots:
    """A URLconf holds the trees with an address in it, numbered among them alone."""

    @pytest.mark.parametrize(
        ("urlconf", "expected"),
        [
            pytest.param(
                NAMESPACED_URLCONF,
                [
                    ("shop", "shop/", "pages"),
                    ("site", "", "pages-2"),
                    ("both", "main/", "docs"),
                ],
                id="root",
            ),
            pytest.param(
                PREFIX_ONLY_URLCONF,
                [
                    ("press", "press/", "pages"),
                    ("site", "prefix/", "pages-2"),
                    ("both", "sub/", "docs"),
                ],
                id="listed",
            ),
            pytest.param(None, [], id="none"),
        ],
    )
    def test_the_first_address_and_the_section(self, urlconf, expected) -> None:
        main, sub = NAMESPACED_URLCONF, PREFIX_ONLY_URLCONF
        roots = (
            _seo_root("shop", "pages", TreeMount(main, "shop/")),
            _seo_root("press", "pages", TreeMount(sub, "press/")),
            _seo_root("site", "pages"),
            _seo_root(
                "both",
                "docs",
                TreeMount(main, "main/"),
                TreeMount(main, "again/"),
                TreeMount(sub, "sub/"),
            ),
        )

        with override_settings(ROOT_URLCONF=main, NEXT_FRAMEWORK={"URLCONFS": [sub]}):
            found = mounted_roots(roots, urlconf)

        assert [
            (tree.root.path.name, tree.at.route, tree.section) for tree in found
        ] == expected


class TestPageTreeRoots:
    """The routed trees are discovered once until the manager forgets them."""

    def test_the_trees_are_memoised_until_forgotten(self, tmp_path) -> None:
        root = write_tree(tmp_path / "pages", sitemap="")
        with routed(root):
            first = page_tree_roots()
            assert page_tree_roots() is first
            forget_page_tree_roots()
            assert page_tree_roots() is not first

    def test_a_manager_reset_forgets_the_trees(self, tmp_path) -> None:
        root = write_tree(tmp_path / "pages", sitemap="")
        with routed(root):
            first = page_tree_roots()
            seo_manager.reset()
            assert page_tree_roots() is not first

    def test_concurrent_callers_discover_once(self, tmp_path) -> None:
        entered = threading.Event()
        release = threading.Event()
        calls: list[int] = []

        def slow_discover(manager):
            calls.append(1)
            entered.set()
            release.wait(5)
            return ()

        root = write_tree(tmp_path / "pages", sitemap="")
        with (
            routed(root),
            patch.object(seo_discovery, "discover_seo_roots", slow_discover),
        ):
            forget_page_tree_roots()
            first = threading.Thread(target=page_tree_roots)
            second = threading.Thread(target=page_tree_roots)
            first.start()
            assert entered.wait(5)
            second.start()
            second.join(0.1)
            release.set()
            first.join(5)
            second.join(5)
            forget_page_tree_roots()
        assert calls == [1]

    def test_trees_found_during_a_reset_are_not_kept(self, tmp_path) -> None:
        calls: list[int] = []

        def discover_across_a_reset(manager):
            calls.append(1)
            if len(calls) == 1:
                SEO_ROUTES.move()
            return ()

        root = write_tree(tmp_path / "pages", sitemap="")
        with (
            routed(root),
            patch.object(seo_discovery, "discover_seo_roots", discover_across_a_reset),
        ):
            forget_page_tree_roots()
            page_tree_roots()
            page_tree_roots()
            page_tree_roots()
            forget_page_tree_roots()
        assert calls == [1, 1]


class TestTreeLabels:
    """A page tree is named by its app, else its directory, and made unique."""

    def test_a_repeated_label_takes_a_numeric_suffix(self) -> None:
        assert unique_labels(["pages"] * 3) == ["pages", "pages-2", "pages-3"]

    def test_a_suffix_never_takes_the_label_of_another_tree(self) -> None:
        assert unique_labels(["blog", "blog", "blog-2"]) == ["blog", "blog-3", "blog-2"]
        assert unique_labels(["blog-2", "blog", "blog"]) == ["blog-2", "blog", "blog-3"]

    def test_every_tree_is_labelled_in_order(self, tmp_path: Path) -> None:
        roots = [tmp_path / "a" / "pages", tmp_path / "b" / "Pages", tmp_path / "!"]
        assert [tree_label(root) for root in roots] == ["pages", "pages", "root"]
