import importlib
import os
import sys
from enum import Enum
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from django.apps import apps
from django.conf import settings
from django.core.exceptions import (
    AppRegistryNotReady,
    BadRequest,
    PermissionDenied,
    SuspiciousOperation,
)
from django.core.signals import got_request_exception
from django.http import Http404, HttpResponse
from django.http.multipartparser import MultiPartParserError
from django.middleware.locale import LocaleMiddleware
from django.template import Template
from django.test import override_settings
from django.utils.cache import patch_vary_headers
from django.utils.functional import SimpleLazyObject, lazy
from django.utils.module_loading import import_string
from django.utils.safestring import SafeString, mark_safe

from next.caches import FRAMEWORK, SETTINGS
from next.conf import next_framework_settings
from next.errors import InvalidDirsError
from next.grammar import InterceptPage
from next.partial.headers import VARY_HEADERS
from next.testing import capture_signals, of_request
from next.urls.dispatcher import scan_pages_tree
from next.utils import (
    PageRoot,
    TreeMount,
    TreeSource,
    app_holding,
    child_nodelists,
    classify_dirs_entries,
    exception_response,
    exec_module_file,
    import_app_modules,
    is_framework_app,
    is_middleware,
    is_within,
    load_tree_source,
    middleware_installed,
    middleware_listed,
    missing_dirs_trees,
    page_roots_shape_error,
    redirect_or_fallback,
    redirects,
    resolve_base_dir,
    template_edits_watched,
    text_of,
    vary_on,
    walk_page_tree,
)
from tests.support import rewrite_in_tick, write_page
from tests.support.apps import fake_app_configs, throwaway_apps


_OVERSIZE_TARGET = "/search/?q=" + "\u044f" * 3000


_Mixed = Enum("_Mixed", {"ONE": "one"}, type=str)


class TestVaryOn:
    """`vary_on` leaves the `Vary` value `patch_vary_headers` leaves, computed once."""

    @pytest.mark.parametrize(
        "held", [None, "", "Cookie", "cookie, ACCEPT", "*", "Accept-Encoding,Cookie"]
    )
    @pytest.mark.parametrize(
        "names", [("Cookie",), ("Accept", "X-Next-Origin"), ("*",), VARY_HEADERS]
    )
    def test_it_merges_as_django_does(
        self, held: str | None, names: tuple[str, ...]
    ) -> None:
        fast, slow = HttpResponse(), HttpResponse()
        if held is not None:
            fast["Vary"] = slow["Vary"] = held
        vary_on(fast, names)
        patch_vary_headers(slow, names)
        assert fast["Vary"] == slow["Vary"]

    def test_a_repeated_merge_is_not_computed_again(self) -> None:
        names = ("X-Vary-On-Once",)
        vary_on(HttpResponse(), names)
        with patch("next.utils.patch_vary_headers") as merged:
            response = HttpResponse()
            vary_on(response, names)
        merged.assert_not_called()
        assert response["Vary"] == "X-Vary-On-Once"

    def test_a_held_value_is_not_written_again(self) -> None:
        response = HttpResponse()
        vary_on(response, ("Cookie",))
        response.headers = MagicMock(wraps=response.headers)
        vary_on(response, ("Cookie",))
        response.headers.__setitem__.assert_not_called()


class TestTextOf:
    """`text_of` answers a plain string where the value is one, lazy or not."""

    @pytest.mark.parametrize(
        ("build", "expected"),
        [
            pytest.param(lambda: "one", "one", id="text"),
            pytest.param(lambda: _Mixed.ONE, "one", id="enum-member"),
            pytest.param(lazy(lambda: "one", str), "one", id="lazy-text"),
            pytest.param(lambda: SimpleLazyObject(lambda: "one"), "one", id="object"),
        ],
    )
    def test_a_text(self, build, expected) -> None:
        text = text_of(build())
        assert text == expected
        assert type(text) is str

    def test_a_safe_string_stays_safe(self) -> None:
        assert type(text_of(mark_safe("<b>"))) is SafeString

    @pytest.mark.parametrize("value", [None, 5, b"one", ["one"]])
    def test_any_other_value_is_no_text(self, value) -> None:
        assert text_of(value) is None


class TestIsWithin:
    """Tests for ``is_within``."""

    def test_a_path_under_the_root_is_within_it(self, tmp_path) -> None:
        assert is_within(tmp_path / "a" / "b", tmp_path) is True

    def test_the_root_itself_is_within_it(self, tmp_path) -> None:
        assert is_within(tmp_path, tmp_path) is True

    def test_a_sibling_sharing_a_name_prefix_is_not_within(self, tmp_path) -> None:
        assert is_within(tmp_path / "site-two", tmp_path / "site") is False

    def test_a_parent_of_the_root_is_not_within_it(self, tmp_path) -> None:
        assert is_within(tmp_path, tmp_path / "a") is False


class TestClassifyDirsEntries:
    """Tests for ``classify_dirs_entries``."""

    def test_segment_when_relative_name_only(self) -> None:
        """A bare name becomes a segment when it is not a path under base_dir."""
        roots, segs = classify_dirs_entries(["extras"], Path("/nonexistent"))
        assert roots == []
        assert "extras" in segs

    def test_resolves_existing_dir_under_base(self, tmp_path: Path) -> None:
        """A relative path that exists under base_dir is classified as a path root."""
        sub = tmp_path / "nest"
        sub.mkdir()
        roots, _segs = classify_dirs_entries([Path("nest")], tmp_path)
        assert roots == [sub.resolve()]

    def test_resolves_nested_relative_path(self, tmp_path: Path) -> None:
        """A path string with a slash can resolve under base_dir when it exists."""
        nested = tmp_path / "x" / "y"
        nested.mkdir(parents=True)
        roots, _segs = classify_dirs_entries([Path("x/y")], tmp_path)
        assert roots == [nested.resolve()]

    def test_a_relative_entry_is_resolved_before_it_is_probed(
        self, tmp_path: Path
    ) -> None:
        """A `..` reaching past a missing directory still names the tree it means."""
        pages = tmp_path / "pages"
        pages.mkdir()
        roots, segs = classify_dirs_entries(["missing/../pages"], tmp_path)
        assert roots == [pages.resolve()]
        assert segs == frozenset()

    @pytest.mark.parametrize(
        "entry",
        [
            pytest.param("/srv/missing/pages", id="absolute"),
            pytest.param("missing/pages", id="relative"),
            pytest.param("drafts\\hidden", id="backslashed"),
            pytest.param("/srv/app\\pages", id="absolute_backslashed"),
            pytest.param("\\", id="separator_alone"),
        ],
    )
    def test_a_path_that_names_no_directory_is_no_segment(
        self, tmp_path: Path, entry: str
    ) -> None:
        """An entry spelled as a path never falls back to a segment name."""
        assert classify_dirs_entries([entry], tmp_path) == ([], frozenset())
        assert missing_dirs_trees([entry], tmp_path) == [entry]

    def test_a_path_that_names_a_file_is_missing(self, tmp_path: Path) -> None:
        """A slashed entry naming a file is no tree, so it is missing as well."""
        f = tmp_path / "a" / "b"
        f.parent.mkdir(parents=True)
        f.write_text("x")
        assert classify_dirs_entries([Path("a/b")], tmp_path) == ([], frozenset())
        assert missing_dirs_trees([Path("a/b")], tmp_path) == [Path("a/b")]

    def test_a_relative_path_without_a_base_dir_is_missing(self) -> None:
        """Without a base dir a slashed entry names nothing it could resolve."""
        assert missing_dirs_trees(["src/pages"], None) == ["src/pages"]

    def test_trees_and_bare_names_are_never_missing(self, tmp_path: Path) -> None:
        """Only a path naming no directory is missing, a bare name is a segment."""
        assert missing_dirs_trees([tmp_path, "shop", None, ""], tmp_path) == []

    def test_a_relative_entry_without_a_base_dir_becomes_a_segment(self) -> None:
        """Without a base dir a bare name can only name a URL segment."""
        roots, segs = classify_dirs_entries(["shop"], None)
        assert roots == []
        assert segs == frozenset({"shop"})

    def test_a_bare_name_that_names_a_file_stays_a_segment(
        self, tmp_path: Path
    ) -> None:
        """Only a directory makes a bare name a tree, any other name is a segment."""
        (tmp_path / "shop").write_text("x")
        roots, segs = classify_dirs_entries(["shop"], tmp_path)
        assert roots == []
        assert segs == frozenset({"shop"})

    def test_skips_empty_and_dot_entries(self) -> None:
        """Empty strings and dot entries are ignored."""
        roots, segs = classify_dirs_entries(["", ".", "./", None], Path("/tmp"))
        assert roots == []
        assert segs == frozenset()

    @pytest.mark.parametrize(
        "entries",
        [
            pytest.param(5, id="scalar"),
            pytest.param("src/pages", id="string"),
            pytest.param(b"src/pages", id="bytes"),
        ],
    )
    def test_a_value_that_is_no_sequence_of_trees(self, entries: object) -> None:
        """A string splits into characters, so it is refused with the scalars."""
        with pytest.raises(InvalidDirsError):
            classify_dirs_entries(entries, Path("/tmp"))


class TestTemplateEditsWatched:
    """Tests for ``template_edits_watched``."""

    def test_the_gate_follows_the_debug_setting(self, watched_template_edits) -> None:
        """The predicate is read per call, so an override takes effect at once."""
        assert template_edits_watched() is True
        with override_settings(DEBUG=False):
            assert template_edits_watched() is False
        assert template_edits_watched() is True

    def test_a_first_read_inside_an_override_reads_the_override(self) -> None:
        with override_settings(DEBUG=True):
            assert template_edits_watched() is True
            with override_settings(DEBUG=False):
                assert template_edits_watched() is False
            assert template_edits_watched() is True

    def test_the_answer_holds_until_the_settings_move(self, monkeypatch) -> None:
        """A write without `setting_changed` is read once `SETTINGS` moves."""
        with override_settings(DEBUG=True):
            assert template_edits_watched() is True
            monkeypatch.setattr(settings, "DEBUG", False)
            assert template_edits_watched() is True
            SETTINGS.move()
            assert template_edits_watched() is False
            monkeypatch.undo()
            SETTINGS.move()
            assert template_edits_watched() is True

    def test_a_framework_reload_reads_the_setting_again(self, monkeypatch) -> None:
        with override_settings(DEBUG=True):
            assert template_edits_watched() is True
            monkeypatch.setattr(settings, "DEBUG", False)
            next_framework_settings.reload()
            assert template_edits_watched() is False
            monkeypatch.undo()
            next_framework_settings.reload()
            assert template_edits_watched() is True


class TestResolveBaseDir:
    """Tests for ``resolve_base_dir``."""

    def test_returns_path_when_base_dir_is_path(self) -> None:
        """``BASE_DIR`` already a ``Path`` is returned unchanged."""
        p = Path("/some/project")
        with patch("next.utils.settings") as mock_settings:
            mock_settings.BASE_DIR = p
            result = resolve_base_dir()
        assert result == p
        assert isinstance(result, Path)

    def test_returns_path_when_base_dir_is_string(self) -> None:
        """String ``BASE_DIR`` is converted to a ``Path``."""
        with patch("next.utils.settings") as mock_settings:
            mock_settings.BASE_DIR = "/some/project"
            result = resolve_base_dir()
        assert result == Path("/some/project")

    def test_returns_none_when_base_dir_is_neither_path_nor_str(self) -> None:
        """When ``BASE_DIR`` is neither Path nor str, return None."""
        with patch("next.utils.settings") as mock_settings:
            mock_settings.BASE_DIR = object()
            assert resolve_base_dir() is None

    def test_returns_none_when_base_dir_attribute_missing(self) -> None:
        """When ``BASE_DIR`` is not configured at all, return None."""
        with patch("next.utils.settings") as mock_settings:
            del mock_settings.BASE_DIR
            assert resolve_base_dir() is None


class TestPageTreeAddress:
    """A tree answers routes under the trail of the include that mounts it."""

    @pytest.mark.parametrize(
        ("head", "trail", "route"),
        [
            ("", "ops", "ops"),
            ("", "", ""),
            ("org/[int:org]/audit", "log", "org/[int:org]/audit/log"),
            ("staff", "", "staff"),
        ],
        ids=["root", "root_index", "included", "included_index"],
    )
    def test_route_trails(self, head: str, trail: str, route: str) -> None:
        at = TreeMount("site_urls", "ignored/", head)

        assert at.route_trail(trail) == route

    def test_a_root_of_a_path_and_a_label_alone_is_well_shaped(self) -> None:
        root = PageRoot(Path(), "Third party")

        assert (root.key, root.mounts) == (None, ())
        assert page_roots_shape_error("Router", [root]) is None


class TestPrivateDirectories:
    """A directory whose name starts with `_` is a private folder, never a route."""

    def _tree(self, root: Path) -> None:
        for trail in ("", "about", "_drafts/wip", "about/_notes/x", "_components/card"):
            write_page(root, trail)

    def test_a_private_folder_routes_none_of_its_pages(self, tmp_path: Path) -> None:
        self._tree(tmp_path)

        assert [trail for trail, _page in walk_page_tree(tmp_path)] == ["", "about"]

    def test_every_private_folder_is_reported_where_it_sits(
        self, tmp_path: Path
    ) -> None:
        self._tree(tmp_path)
        skipped: list[tuple[str, Path, str]] = []

        list(
            walk_page_tree(
                tmp_path,
                on_skipped_dir=lambda folder, root, trail: skipped.append(
                    (folder.name, root, trail)
                ),
            )
        )

        assert sorted(skipped) == [
            ("_components", tmp_path, ""),
            ("_drafts", tmp_path, ""),
            ("_notes", tmp_path, "about"),
        ]

    def test_a_named_skip_and_a_private_folder_report_alike(
        self, tmp_path: Path
    ) -> None:
        self._tree(tmp_path)
        write_page(tmp_path, "drafts/wip")
        skipped: list[str] = []

        routes = [
            trail
            for trail, _page in walk_page_tree(
                tmp_path,
                {"drafts"},
                on_skipped_dir=lambda folder, _root, _trail: skipped.append(
                    folder.name
                ),
            )
        ]

        assert routes == ["", "about"]
        assert sorted(skipped) == ["_components", "_drafts", "_notes", "drafts"]

    def test_the_components_folder_still_registers(self, tmp_path: Path) -> None:
        self._tree(tmp_path)
        registered: list[tuple[str, Path, str]] = []

        with patch(
            "next.urls.dispatcher.register_components_folder_from_router_walk",
            lambda folder, root, trail: registered.append((folder.name, root, trail)),
        ):
            routes = [
                trail
                for trail, _page in scan_pages_tree(tmp_path, register_components=True)
            ]

        assert routes == ["", "about"]
        assert registered == [("_components", tmp_path, "")]


class TestRouteGroupWalk:
    """A group page and children merge into the URL level of the folder holding it."""

    def _walk(self, root: Path, *skip: str) -> list[str]:
        return [trail for trail, _page in walk_page_tree(root, skip)]

    def test_a_group_at_the_root_serves_the_root_url(self, tmp_path: Path) -> None:
        write_page(tmp_path, "(app)")
        write_page(tmp_path, "(app)/dash")

        assert self._walk(tmp_path) == ["", "dash"]

    def test_a_group_page_yields_its_own_file_at_the_parent_trail(
        self, tmp_path: Path
    ) -> None:
        write_page(tmp_path, "docs")
        grouped = write_page(tmp_path, "docs/(g)")

        assert list(walk_page_tree(tmp_path)) == [
            ("docs", tmp_path / "docs" / "page.py"),
            ("docs", grouped),
        ]

    def test_a_lone_template_in_a_group_is_a_page_at_the_parent_trail(
        self, tmp_path: Path
    ) -> None:
        (tmp_path / "(g)").mkdir()
        (tmp_path / "(g)" / "template.djx").write_text("hi")

        assert list(walk_page_tree(tmp_path)) == [("", tmp_path / "(g)" / "page.py")]

    def test_nested_groups_flatten(self, tmp_path: Path) -> None:
        write_page(tmp_path, "(a)/(b)/bbb")
        write_page(tmp_path, "(a)/(b)")
        write_page(tmp_path, "(a)/(c)/ccc")

        assert self._walk(tmp_path) == ["", "bbb", "ccc"]

    def test_a_parameter_below_a_group_and_a_group_below_a_parameter(
        self, tmp_path: Path
    ) -> None:
        write_page(tmp_path, "(app)/[int:id]")
        write_page(tmp_path, "[slug]/(g)/edit")

        assert self._walk(tmp_path) == ["[int:id]", "[slug]/edit"]

    def test_a_private_folder_hides_the_groups_inside_it(self, tmp_path: Path) -> None:
        write_page(tmp_path, "_private/(x)/page")
        write_page(tmp_path, "about")

        assert self._walk(tmp_path) == ["about"]

    def test_a_private_folder_inside_a_group_is_skipped(self, tmp_path: Path) -> None:
        write_page(tmp_path, "(x)/_private/page")
        write_page(tmp_path, "(x)/about")
        skipped: list[str] = []

        routes = [
            trail
            for trail, _page in walk_page_tree(
                tmp_path,
                on_skipped_dir=lambda folder, _root, _trail: skipped.append(
                    folder.name
                ),
            )
        ]

        assert routes == ["about"]
        assert skipped == ["_private"]

    def test_the_merged_level_ranks_a_literal_before_a_parameter(
        self, tmp_path: Path
    ) -> None:
        write_page(tmp_path, "(app)/[id]")
        write_page(tmp_path, "new")

        assert self._walk(tmp_path) == ["new", "[id]"]

    def test_equal_names_follow_the_group_name_order_after_the_own_folder(
        self, tmp_path: Path
    ) -> None:
        own = write_page(tmp_path, "item")
        beta = write_page(tmp_path, "(beta)/item")
        alpha = write_page(tmp_path, "(alpha)/item")

        assert [page for _trail, page in walk_page_tree(tmp_path)] == [own, alpha, beta]

    @pytest.mark.parametrize(
        ("static", "dynamic"),
        [("(admin)/shop/new", "shop/[slug]"), ("shop/new", "(admin)/shop/[slug]")],
    )
    def test_a_segment_split_across_groups_ranks_its_children_together(
        self, tmp_path: Path, static: str, dynamic: str
    ) -> None:
        write_page(tmp_path, dynamic)
        write_page(tmp_path, static)

        assert self._walk(tmp_path) == ["shop/new", "shop/[slug]"]

    def test_a_catch_all_below_a_split_segment_ranks_last(self, tmp_path: Path) -> None:
        write_page(tmp_path, "docs/[[rest]]")
        write_page(tmp_path, "(a)/docs/[slug]")
        write_page(tmp_path, "(b)/docs/intro")

        assert self._walk(tmp_path) == ["docs/intro", "docs/[slug]", "docs/[[rest]]"]

    def test_a_segment_split_across_nested_groups_merges_at_every_depth(
        self, tmp_path: Path
    ) -> None:
        write_page(tmp_path, "shop/item/[id]")
        write_page(tmp_path, "(a)/(b)/shop/item/new")
        write_page(tmp_path, "(a)/shop/(c)/item/latest")

        assert self._walk(tmp_path) == [
            "shop/item/latest",
            "shop/item/new",
            "shop/item/[id]",
        ]

    def test_the_pages_of_a_split_segment_keep_the_folder_order(
        self, tmp_path: Path
    ) -> None:
        own = write_page(tmp_path, "shop")
        alpha = write_page(tmp_path, "(alpha)/shop")
        beta = write_page(tmp_path, "(beta)/shop")
        inner = write_page(tmp_path, "shop/(g)")

        assert list(walk_page_tree(tmp_path)) == [
            ("shop", own),
            ("shop", inner),
            ("shop", alpha),
            ("shop", beta),
        ]

    def test_a_split_segment_reports_each_skipped_folder_with_its_own_trail(
        self, tmp_path: Path
    ) -> None:
        write_page(tmp_path, "shop/new")
        write_page(tmp_path, "(admin)/shop/[slug]")
        for folder in ("shop/_components", "(admin)/shop/_components"):
            (tmp_path / folder).mkdir()
        skipped: list[str] = []

        list(
            walk_page_tree(
                tmp_path,
                on_skipped_dir=lambda _folder, _root, trail: skipped.append(trail),
            )
        )

        assert skipped == ["shop", "(admin)/shop"]

    def test_an_intercept_in_a_split_segment_targets_the_url_trail(
        self, tmp_path: Path
    ) -> None:
        write_page(tmp_path, "feed/photo")
        source = tmp_path / "(app)" / "feed" / "(.)photo"
        page = write_page(tmp_path, "(app)/feed/(.)photo")
        found: list[InterceptPage] = []

        list(walk_page_tree(tmp_path, on_intercept=found.append))

        assert found == [InterceptPage("feed/photo", page, source, "(.)")]

    def test_groups_without_anything_in_them_add_nothing(self, tmp_path: Path) -> None:
        write_page(tmp_path, "about")
        (tmp_path / "(empty)").mkdir()
        (tmp_path / "(other)" / "(inner)").mkdir(parents=True)

        assert self._walk(tmp_path) == ["about"]

    def test_a_tree_without_groups_keeps_its_order(self, tmp_path: Path) -> None:
        for trail in ("", "zeta", "[id]", "alpha", "alpha/[slug]", "alpha/new"):
            write_page(tmp_path, trail)

        assert self._walk(tmp_path) == [
            "",
            "alpha",
            "alpha/new",
            "alpha/[slug]",
            "zeta",
            "[id]",
        ]

    def test_a_skipped_folder_is_reported_with_its_file_system_trail(
        self, tmp_path: Path
    ) -> None:
        write_page(tmp_path, "(app)/dash")
        for folder in ("(app)/_components", "(app)/dash/_components"):
            (tmp_path / folder).mkdir()
        skipped: list[tuple[Path, str]] = []

        list(
            walk_page_tree(
                tmp_path,
                on_skipped_dir=lambda folder, root, trail: skipped.append(
                    (folder.relative_to(root), trail)
                ),
            )
        )

        assert sorted(skipped) == [
            (Path("(app)/_components"), "(app)"),
            (Path("(app)/dash/_components"), "(app)/dash"),
        ]


class TestInterceptWalk:
    """An intercept page is reported with the trail it serves over and never routed."""

    @staticmethod
    def _scan(
        root: Path, *skip: str
    ) -> tuple[list[tuple[str, Path]], list[InterceptPage]]:
        found: list[InterceptPage] = []
        routes = list(walk_page_tree(root, skip, on_intercept=found.append))
        return routes, found

    def test_a_page_below_an_intercept_targets_the_resolved_trail(
        self, tmp_path: Path
    ) -> None:
        feed = write_page(tmp_path, "feed")
        photo = write_page(tmp_path, "feed/(.)photo/[id]")

        routes, found = self._scan(tmp_path)

        assert routes == [("feed", feed)]
        assert found == [
            InterceptPage(
                "feed/photo/[id]", photo, tmp_path / "feed" / "(.)photo", "(.)"
            )
        ]

    def test_the_intercept_directory_page_targets_the_resolved_trail(
        self, tmp_path: Path
    ) -> None:
        own = write_page(tmp_path, "feed/(.)photo")

        routes, found = self._scan(tmp_path)

        assert routes == []
        assert found == [
            InterceptPage("feed/photo", own, tmp_path / "feed" / "(.)photo", "(.)")
        ]

    def test_a_virtual_page_inside_an_intercept_is_reported(
        self, tmp_path: Path
    ) -> None:
        folder = tmp_path / "feed" / "(.)photo"
        folder.mkdir(parents=True)
        (folder / "template.djx").write_text("hi")

        routes, found = self._scan(tmp_path)

        assert routes == []
        assert found == [InterceptPage("feed/photo", folder / "page.py", folder, "(.)")]

    @pytest.mark.parametrize(
        ("trail", "marker", "target"),
        [
            ("a/b/(..)x", "(..)", "a/x"),
            ("a/b/c/(..)(..)x", "(..)(..)", "a/x"),
            ("a/b/c/(...)x", "(...)", "x"),
            ("(.)x", "(.)", "x"),
            ("(...)x", "(...)", "x"),
        ],
    )
    def test_every_marker_resolves_from_its_directory(
        self, tmp_path: Path, trail: str, marker: str, target: str
    ) -> None:
        file = write_page(tmp_path, trail)

        _routes, found = self._scan(tmp_path)

        assert found == [InterceptPage(target, file, tmp_path / trail, marker)]

    def test_a_group_inside_an_intercept_flattens(self, tmp_path: Path) -> None:
        own = write_page(tmp_path, "feed/(.)photo/(g)")
        deep = write_page(tmp_path, "feed/(.)photo/(g)/(h)/[id]")

        _routes, found = self._scan(tmp_path)

        source = tmp_path / "feed" / "(.)photo"
        assert sorted(found, key=lambda hit: hit.target_trail) == [
            InterceptPage("feed/photo", own, source, "(.)"),
            InterceptPage("feed/photo/[id]", deep, source, "(.)"),
        ]

    @pytest.mark.parametrize(
        "trail", ["(app)/feed/(.)photo", "feed/(g)/(.)photo", "(app)/feed/(g)/(.)photo"]
    )
    def test_an_intercept_inside_a_group_leaves_the_group_out_of_the_scope(
        self, tmp_path: Path, trail: str
    ) -> None:
        write_page(tmp_path, trail)

        _routes, found = self._scan(tmp_path)

        assert [hit.target_trail for hit in found] == ["feed/photo"]

    def test_an_intercept_inside_a_root_group_resolves_from_the_root(
        self, tmp_path: Path
    ) -> None:
        write_page(tmp_path, "(g)/(..)x")
        write_page(tmp_path, "(g)/(.)y")

        _routes, found = self._scan(tmp_path)

        assert [hit.target_trail for hit in found] == ["y"]

    def test_a_nested_intercept_is_dropped(self, tmp_path: Path) -> None:
        own = write_page(tmp_path, "feed/(.)photo")
        write_page(tmp_path, "feed/(.)photo/(.)inner")
        write_page(tmp_path, "feed/(.)photo/[id]/(...)deep")
        write_page(tmp_path, "feed/(.)photo/(g)/(.)other")

        routes, found = self._scan(tmp_path)

        assert routes == []
        assert [hit.file for hit in found] == [own]

    def test_a_malformed_name_and_a_marker_past_the_root_are_dropped(
        self, tmp_path: Path
    ) -> None:
        write_page(tmp_path, "(.)")
        write_page(tmp_path, "(..)x")
        write_page(tmp_path, "(.)(..)x")
        write_page(tmp_path, "feed/(..)(..)x")

        routes, found = self._scan(tmp_path)

        assert routes == []
        assert found == []

    def test_a_parenthesised_name_that_is_no_group_is_routed(
        self, tmp_path: Path
    ) -> None:
        odd = write_page(tmp_path, "(1x)")
        spaced = write_page(tmp_path, "(a b)")

        routes, found = self._scan(tmp_path)

        assert sorted(routes) == [("(1x)", odd), ("(a b)", spaced)]
        assert found == []

    def test_without_a_callback_an_intercept_is_never_routed(
        self, tmp_path: Path
    ) -> None:
        about = write_page(tmp_path, "about")
        write_page(tmp_path, "feed/(.)photo/[id]")
        write_page(tmp_path, "(.)")

        assert list(walk_page_tree(tmp_path)) == [("about", about)]

    def test_a_skipped_folder_inside_an_intercept_keeps_the_file_system_trail(
        self, tmp_path: Path
    ) -> None:
        write_page(tmp_path, "feed/(.)photo/(g)/[id]")
        for folder in (
            "feed/(.)photo/_components",
            "feed/(.)photo/(g)/_components",
            "feed/(.)photo/(g)/[id]/_components",
        ):
            (tmp_path / folder).mkdir(parents=True, exist_ok=True)
        skipped: list[tuple[Path, str]] = []

        for callbacks in ({"on_intercept": lambda _hit: None}, {}):
            skipped.clear()
            list(
                walk_page_tree(
                    tmp_path,
                    ("_components",),
                    on_skipped_dir=lambda folder, root, trail: skipped.append(
                        (folder.relative_to(root), trail)
                    ),
                    **callbacks,
                )
            )

            assert sorted(skipped) == [
                (Path("feed/(.)photo/(g)/[id]/_components"), "feed/(.)photo/(g)/[id]"),
                (Path("feed/(.)photo/(g)/_components"), "feed/(.)photo/(g)"),
                (Path("feed/(.)photo/_components"), "feed/(.)photo"),
            ]

    def test_a_malformed_intercept_reports_nothing_but_the_walk_goes_on(
        self, tmp_path: Path
    ) -> None:
        write_page(tmp_path, "(.)")
        (tmp_path / "(.)" / "_components").mkdir()
        skipped: list[Path] = []

        list(
            walk_page_tree(
                tmp_path,
                ("_components",),
                on_skipped_dir=lambda folder, _root, _trail: skipped.append(folder),
            )
        )

        assert skipped == []

    def test_intercepts_do_not_change_the_sibling_order(self, tmp_path: Path) -> None:
        for trail in ("zeta", "[id]", "alpha", "alpha/new", "alpha/[slug]"):
            write_page(tmp_path, trail)
        plain = [trail for trail, _page in walk_page_tree(tmp_path)]
        for trail in ("(.)a", "(..)b", "(...)c", "alpha/(.)new/[x]", "(g)/(.)q"):
            write_page(tmp_path, trail)

        routes, _found = self._scan(tmp_path)

        assert [trail for trail, _page in routes] == plain


class _SourceError(Exception):
    def __init__(self, path: Path) -> None:
        super().__init__(f"{path} failed")
        self.path = path


class TestLoadTreeSource:
    """A file at the top of a tree runs once, its failure kept on the source."""

    def test_an_absent_file_answers_none(self, tmp_path) -> None:
        assert load_tree_source(tmp_path / "x.py", "probe", _SourceError) is None

    def test_a_module_that_runs_answers_itself_and_its_stamp(self, tmp_path) -> None:
        path = tmp_path / "x.py"
        path.write_text("value = 1\n")
        source = load_tree_source(path, "probe", _SourceError)
        assert source is not None
        assert source.module is not None
        assert source.module.value == 1
        assert source.error is None
        assert source.stamp == path.stat().st_mtime_ns

    def test_a_failure_is_kept_with_its_cause(self, tmp_path, caplog) -> None:
        path = tmp_path / "x.py"
        path.write_text("raise RuntimeError('boom')\n")
        source = load_tree_source(path, "probe", _SourceError)
        assert source is not None
        assert source.module is None
        assert isinstance(source.error, _SourceError)
        assert isinstance(source.error.__cause__, RuntimeError)
        assert f"{path} failed to import" in caplog.text


class TestExecModuleFile:
    """A source file runs as a fresh module, its bytecode cache never older than it."""

    def test_a_same_size_rewrite_within_one_second_runs_the_new_source(
        self, tmp_path
    ) -> None:
        path = tmp_path / "x.py"
        second = path.parent.stat().st_mtime_ns // 10**9 * 10**9
        with patch.object(sys, "dont_write_bytecode", False):
            for value, offset in ((1, 100), (2, 200)):
                path.write_text(f"value = {value}\n")
                os.utime(path, ns=(second + offset, second + offset))
                module = exec_module_file(path, "probe")
                assert module is not None
                assert module.value == value

    @pytest.mark.usefixtures("tick")
    def test_a_same_size_rewrite_in_one_tick_runs_the_new_source(
        self, tmp_path
    ) -> None:
        path = tmp_path / "x.py"
        with patch.object(sys, "dont_write_bytecode", False):
            for value in (1, 2):
                rewrite_in_tick(path, f"value = {value}\n")
                module = exec_module_file(path, "probe")
                assert module is not None
                assert module.value == value
        assert not list(tmp_path.glob("__pycache__/*.pyc"))

    def test_a_suffix_without_a_loader_answers_none(self, tmp_path) -> None:
        path = tmp_path / "x.unknown"
        path.write_text("value = 1\n")
        assert exec_module_file(path, "probe") is None


class TestTreeSource:
    """A source is stale once its file is rewritten or deleted."""

    def test_an_unmoved_file_is_fresh(self, tmp_path) -> None:
        path = tmp_path / "x.py"
        path.write_text("")
        source = TreeSource[Exception](path, stamp=path.stat().st_mtime_ns)
        assert not source.stale()

    def test_a_removed_file_is_stale(self, tmp_path) -> None:
        path = tmp_path / "x.py"
        path.write_text("")
        source = TreeSource[Exception](path, stamp=path.stat().st_mtime_ns)
        path.unlink()
        assert source.stale()


class _Locale(LocaleMiddleware):
    """A project subclass of `LocaleMiddleware`."""


class TestMiddlewareDetection:
    """A `MIDDLEWARE` entry matches its class, a subclass, or its exact dotted path."""

    LOCALE = "django.middleware.locale.LocaleMiddleware"

    @pytest.mark.parametrize(
        ("entry", "matches"),
        [
            (LOCALE, True),
            (f"{__name__}._Locale", True),
            ("django.middleware.common.CommonMiddleware", False),
            ("missing.module.Middleware", False),
            (f"{__name__}.TestMiddlewareDetection.LOCALE", False),
            (42, False),
        ],
        ids=["exact", "subclass", "other", "unimportable", "not_a_class", "not_text"],
    )
    def test_is_middleware(self, entry, matches) -> None:
        assert is_middleware(entry, self.LOCALE) is matches

    def test_a_base_that_does_not_import_matches_by_its_path_alone(self) -> None:
        assert is_middleware("csp.missing.CSPMiddleware", "csp.missing.CSPMiddleware")
        assert not is_middleware(self.LOCALE, "csp.missing.CSPMiddleware")

    def test_an_entry_fixed_after_a_failed_import_matches_after_a_reload(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.syspath_prepend(tmp_path)
        entry = "late_locale_middleware.Late"
        assert not is_middleware(entry, self.LOCALE)
        (tmp_path / "late_locale_middleware.py").write_text(
            "from django.middleware.locale import LocaleMiddleware\n\n"
            "class Late(LocaleMiddleware):\n    pass\n"
        )
        importlib.invalidate_caches()
        assert not is_middleware(entry, self.LOCALE)
        next_framework_settings.reload()
        assert is_middleware(entry, self.LOCALE)
        sys.modules.pop("late_locale_middleware")

    def test_a_failed_import_runs_once_per_settings_load(self) -> None:
        entry = "missing.once.Middleware"
        with patch("next.utils.import_string", wraps=import_string) as imported:
            assert not is_middleware(entry, self.LOCALE)
            assert not is_middleware(entry, self.LOCALE)
        tried = [call for call in imported.call_args_list if call.args == (entry,)]
        assert len(tried) == 1

    def test_a_list_holding_a_match_lists_the_base(self) -> None:
        assert middleware_listed(["a.B", f"{__name__}._Locale"], self.LOCALE)
        assert not middleware_listed(["a.B"], self.LOCALE)
        assert not middleware_listed([], self.LOCALE)


class TestInstalledMiddleware:
    """What `settings.MIDDLEWARE` lists is asked once per list the setting holds."""

    LOCALE = "django.middleware.locale.LocaleMiddleware"

    def test_one_list_is_scanned_once_per_base(self) -> None:
        with override_settings(MIDDLEWARE=[self.LOCALE]):
            assert middleware_installed(self.LOCALE) is True
            with patch("next.utils.middleware_listed") as listed:
                assert middleware_installed(self.LOCALE) is True
            listed.assert_not_called()

    def test_another_list_is_scanned_again(self) -> None:
        with override_settings(MIDDLEWARE=[self.LOCALE]):
            assert middleware_installed(self.LOCALE) is True
            with override_settings(MIDDLEWARE=[]):
                assert middleware_installed(self.LOCALE) is False
            assert middleware_installed(self.LOCALE) is True

    def test_an_unset_list_holds_nothing(self) -> None:
        with override_settings(MIDDLEWARE=None):
            assert middleware_installed(self.LOCALE) is False

    def test_a_framework_settings_reload_scans_again(self) -> None:
        with override_settings(MIDDLEWARE=[self.LOCALE]):
            assert middleware_installed(self.LOCALE) is True
            FRAMEWORK.move()
            with patch("next.utils.middleware_listed", return_value=False) as listed:
                assert middleware_installed(self.LOCALE) is False
            listed.assert_called_once()
            FRAMEWORK.move()


class TestRedirectOrFallback:
    """`redirect_or_fallback` answers the target unless Django refuses the Location."""

    def test_accepted_target_carries_the_status(self) -> None:
        response = redirect_or_fallback("/items/", "/", status=303)
        assert response.status_code == 303
        assert response.url == "/items/"

    def test_default_status_is_found(self) -> None:
        assert redirect_or_fallback("/items/", "/").status_code == 302

    @pytest.mark.usefixtures("cap_redirects")
    def test_refused_target_redirects_to_the_fallback(self) -> None:
        response = redirect_or_fallback(_OVERSIZE_TARGET, "/safe/", status=303)
        assert response.status_code == 303
        assert response.url == "/safe/"

    def test_disallowed_scheme_redirects_to_the_fallback(self) -> None:
        assert redirect_or_fallback("javascript:alert(1)", "/safe/").url == "/safe/"


@pytest.mark.parametrize(
    ("status", "headers", "expected"),
    [
        pytest.param(302, {"Location": "/x/"}, True, id="found"),
        pytest.param(308, {"Location": "/x/"}, True, id="permanent"),
        pytest.param(302, {}, False, id="no-location"),
        pytest.param(201, {"Location": "/x/"}, False, id="created"),
    ],
)
def test_a_redirect_is_a_3xx_with_a_location(
    status: int, headers: dict[str, str], *, expected: bool
) -> None:
    assert redirects(HttpResponse(status=status, headers=headers)) is expected


class TestChildNodelists:
    """A node list on `child_nodelists` is yielded only when the node holds it."""

    def test_a_missing_list_is_skipped(self) -> None:
        (node,) = Template('{% has_perm "a.b" %}x{% endhas_perm %}').nodelist
        node.nodelist_false = None
        assert list(child_nodelists(node)) == [node.nodelist_true]


class TestAppHolding:
    """The deepest installed app holding a path names it, memoised until it moves."""

    @pytest.mark.parametrize(
        "folders",
        [("outer", "outer/inner"), ("outer/inner", "outer")],
        ids=["outer-first", "inner-first"],
    )
    def test_the_deepest_app_wins_in_either_order(self, tmp_path, folders) -> None:
        outer = tmp_path / "outer"
        inner = outer / "inner"
        (inner / "pages").mkdir(parents=True)
        configs = fake_app_configs(*((Path(at).name, tmp_path / at) for at in folders))
        with patch.object(apps, "get_app_configs", return_value=configs):
            assert app_holding(inner / "pages") == ("inner", "pages")
            assert app_holding(outer / "x.py") == ("outer", "x.py")

    def test_a_symlinked_path_resolves_into_its_app(self, tmp_path) -> None:
        app = tmp_path / "app"
        (app / "pages").mkdir(parents=True)
        link = tmp_path / "link"
        link.symlink_to(app)
        with patch.object(
            apps, "get_app_configs", return_value=fake_app_configs(("app", app))
        ):
            assert app_holding(link / "pages") == ("app", "pages")

    def test_a_path_taken_as_resolved_is_answered_apart(self, tmp_path) -> None:
        app = tmp_path / "app"
        (app / "pages").mkdir(parents=True)
        link = tmp_path / "link"
        link.symlink_to(app)
        with patch.object(
            apps, "get_app_configs", return_value=fake_app_configs(("app", app))
        ):
            assert app_holding(link / "pages") == ("app", "pages")
            assert app_holding(link / "pages", resolved=True) is None
            assert app_holding(link / "pages") == ("app", "pages")

    def test_a_path_outside_every_app_is_none(self, tmp_path) -> None:
        with patch.object(apps, "get_app_configs", return_value=[]):
            assert app_holding(tmp_path) is None

    def test_an_unready_registry_answers_none_without_caching(self, tmp_path) -> None:
        app = tmp_path / "app"
        app.mkdir()
        with patch.object(
            apps, "get_app_configs", side_effect=AppRegistryNotReady("early")
        ):
            assert app_holding(app) is None
        with patch.object(
            apps, "get_app_configs", return_value=fake_app_configs(("app", app))
        ):
            assert app_holding(app) == ("app", ".")

    def test_the_answer_is_memoised_until_settings_move(self, tmp_path) -> None:
        app = tmp_path / "app"
        app.mkdir()
        with patch.object(
            apps, "get_app_configs", return_value=fake_app_configs(("app", app))
        ):
            assert app_holding(app) == ("app", ".")
        with patch.object(apps, "get_app_configs", return_value=[]):
            assert app_holding(app) == ("app", ".")
            SETTINGS.move()
            assert app_holding(app) is None


class TestExceptionResponse:
    """`exception_response` answers as Django's handler does on every supported Django."""

    @pytest.mark.parametrize(
        ("exc", "status"),
        [
            pytest.param(Http404("gone"), 404, id="not-found"),
            pytest.param(PermissionDenied("no"), 403, id="denied"),
            pytest.param(BadRequest("bad"), 400, id="bad-request"),
            pytest.param(MultiPartParserError("torn"), 400, id="multipart"),
            pytest.param(SuspiciousOperation("odd"), 400, id="suspicious"),
            pytest.param(ValueError("boom"), 500, id="uncaught"),
        ],
    )
    def test_each_exception_gets_the_status_of_the_handler(
        self, rf, exc: Exception, status: int
    ) -> None:
        assert exception_response(rf.get("/x/"), exc).status_code == status

    def test_a_denial_is_logged_on_the_request_logger(self, rf, caplog) -> None:
        with caplog.at_level("WARNING", logger="django.request"):
            exception_response(rf.get("/x/"), PermissionDenied("no"))
        assert "Forbidden (Permission denied): /x/" in caplog.text

    def test_a_suspicious_request_is_logged_on_the_security_logger(
        self, rf, caplog
    ) -> None:
        request = rf.get("/x/")
        with caplog.at_level("ERROR", logger="django.security"):
            exception_response(request, SuspiciousOperation("odd"))
        assert [
            record.name
            for record in caplog.records
            if getattr(record, "request", None) is request
        ] == ["django.security.SuspiciousOperation"]

    def test_an_uncaught_exception_announces_itself(self, rf) -> None:
        request = rf.get("/x/")
        with capture_signals(
            got_request_exception, where=of_request(request)
        ) as recorder:
            exception_response(request, ValueError("boom"))
        assert len(recorder) == 1

    @override_settings(DEBUG=True)
    def test_a_debug_not_found_is_the_technical_page(self, rf) -> None:
        response = exception_response(rf.get("/x/"), Http404("gone"))
        assert response.status_code == 404
        assert b"Page not found" in response.content


class TestFrameworkApps:
    """Django and next are framework apps, a lookalike third-party name is not."""

    @pytest.mark.parametrize(
        ("app_name", "framework"),
        [
            ("django", True),
            ("django.contrib.auth", True),
            ("next", True),
            ("next.realtime", True),
            ("django_htmx", False),
            ("django_extensions", False),
            ("nextcloud", False),
            ("shop", False),
        ],
    )
    def test_only_django_and_next_packages_count(self, app_name, framework) -> None:
        assert is_framework_app(app_name) is framework


class TestImportAppModules:
    """A conventional module runs from every project and third-party app alone."""

    def test_the_module_of_a_project_app_runs(self, tmp_path: Path) -> None:
        with throwaway_apps(tmp_path, keep_installed=False) as make:
            name = make(hooks="from . import LOADS\nLOADS.append('hooks')\n")
            import_app_modules("hooks")
            assert importlib.import_module(name).LOADS == ["hooks"]

    def test_an_app_without_the_module_is_passed(self, tmp_path: Path) -> None:
        with throwaway_apps(tmp_path, keep_installed=False) as make:
            name = make()
            import_app_modules("hooks")
            assert f"{name}.hooks" not in sys.modules

    def test_django_next_and_moduleless_apps_are_never_walked(self) -> None:
        configs = [
            apps.get_app_config("auth"),
            apps.get_app_config("next"),
            SimpleNamespace(name="shop", module=None),
        ]
        with (
            patch.object(apps, "get_app_configs", return_value=configs),
            patch("next.utils.import_module") as imported,
        ):
            import_app_modules("signals")
        imported.assert_not_called()
