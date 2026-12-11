from __future__ import annotations

import os
import shutil
from operator import attrgetter
from pathlib import Path
from typing import TYPE_CHECKING
from unittest import mock

import pytest
from django.test import override_settings

from next.assets import (
    AssetCollector,
    AssetDiscovery,
    AssetNotFoundError,
    CollectedAsset,
    StaticFilesBackend,
    default_kinds,
    discovery as asset_discovery,
)
from next.assets.collector import HashContentDedup, default_placeholders
from next.assets.discovery import PathResolver, StemRegistry, _url_suffix, default_stems
from next.assets.signals import asset_registered, asset_unresolved
from next.caches import BoundedCache
from next.components import ComponentInfo
from next.pages.placeholder import ROOT_MARKER
from next.stamps import RACY_MTIME_WINDOW_NS, trusted
from next.testing import capture_signals
from tests.support import (
    TEST_ROOT_KEY,
    TICK_NS,
    AssetProvider,
    RecordingAssetBackend,
    assert_bounded_by_insert_age,
    component_info,
    file_router_config_entry,
    page_naming_one_style,
    record_path_calls,
    restored_asset_registries,
    rewrite_in_tick,
    static_names_resolved_by,
    touch_later,
)
from tests.support.cases.assets import LOGICAL_NAME_CASES


if TYPE_CHECKING:
    from next.assets import AssetBackend
    from next.assets.discovery import _AssetPlan
    from tests.support.cases.assets import LogicalNameCase


class TestStemRegistryDefaults:
    def test_default_roles(self) -> None:
        reg = StemRegistry()
        assert reg.stems("template") == ("template",)
        assert reg.stems("layout") == ("layout",)
        assert reg.stems("component") == ("component",)

    def test_unknown_role_returns_empty(self) -> None:
        reg = StemRegistry()
        assert reg.stems("ghost") == ()


class TestStemRegistryRegister:
    def test_add_stem_to_existing_role(self) -> None:
        reg = StemRegistry()
        reg.register("template", "page")
        assert reg.stems("template") == ("template", "page")

    def test_add_stem_creates_role(self) -> None:
        reg = StemRegistry()
        reg.register("meta", "head")
        assert reg.stems("meta") == ("head",)

    def test_register_is_idempotent(self) -> None:
        reg = StemRegistry()
        reg.register("template", "page")
        reg.register("template", "page")
        assert reg.stems("template") == ("template", "page")


class TestDefaultStems:
    def test_is_stem_registry(self) -> None:
        assert isinstance(default_stems, StemRegistry)

    def test_preserves_core_roles(self) -> None:
        assert default_stems.stems("template") == ("template",)
        assert default_stems.stems("layout") == ("layout",)
        assert default_stems.stems("component") == ("component",)


class TestPathResolverRootKey:
    def test_keys_a_known_root_and_not_an_unknown_one(self, tmp_path: Path) -> None:
        root = tmp_path.resolve()
        resolver = PathResolver(lambda: ((root, "site"),))
        assert resolver.root_key(root) == "site"
        assert resolver.root_key(Path(str(root))) == "site"
        assert resolver.root_key(root / "other") is None


class TestPathResolverFindPageRoot:
    def test_returns_matching_root(self, tmp_path: Path) -> None:
        (tmp_path / "page.djx").write_text("<div/>")
        resolver = PathResolver(lambda: ((tmp_path.resolve(), "site"),))
        assert resolver.find_page_root(tmp_path / "page.djx") == tmp_path.resolve()

    def test_returns_none_when_outside(self, tmp_path: Path) -> None:
        elsewhere = tmp_path.parent
        resolver = PathResolver(lambda: ((tmp_path.resolve() / "other", "site"),))
        assert resolver.find_page_root(elsewhere / "x.djx") is None

    def test_picks_the_deepest_matching_root(self, tmp_path: Path) -> None:
        a = tmp_path / "a"
        a.mkdir()
        b = tmp_path / "b"
        b.mkdir()
        resolver = PathResolver(lambda: ((a.resolve(), "a"), (b.resolve(), "b")))
        (a / "p.djx").write_text("")
        assert resolver.find_page_root(a / "p.djx") == a.resolve()

    def test_a_warm_miss_is_answered_without_consulting_the_roots(
        self, tmp_path: Path
    ) -> None:
        """A cached `None` answers from the memo, so the roots are read once."""
        reads: list[int] = []

        def roots() -> tuple[tuple[Path, str | None], ...]:
            reads.append(1)
            return ((tmp_path.resolve() / "other", "site"),)

        resolver = PathResolver(roots)
        outside = tmp_path / "x.djx"

        assert resolver.find_page_root(outside) is None
        assert resolver.find_page_root(outside) is None
        assert reads == [1]

    def test_the_memo_holds_the_paths_resolved_last(self, tmp_path: Path) -> None:
        """A full memo drops its oldest insert and a warm lookup reorders nothing."""
        resolver = PathResolver(lambda: ((tmp_path.resolve(), "site"),))

        def install(bound: int) -> tuple[BoundedCache, ...]:
            resolver._find_page_root_cache = BoundedCache(bound)
            return (resolver._find_page_root_cache,)

        assert_bounded_by_insert_age(
            install,
            resolver.find_page_root,
            [tmp_path / f"{name}.djx" for name in ("a", "b", "c")],
        )


class TestPathResolverLogicalName:
    @pytest.mark.parametrize("case", LOGICAL_NAME_CASES, ids=attrgetter("id"))
    def test_logical_name_for_directory_gives_the_expected_name(
        self, tmp_path: Path, case: LogicalNameCase
    ) -> None:
        root = tmp_path.resolve()
        resolver = PathResolver(lambda: ((root, "site"),))
        directory = Path("/elsewhere") if case.rel is None else root / case.rel
        page_root = root if case.root_key else None
        name_for = getattr(resolver, f"logical_name_for_{case.method}")

        assert name_for(directory, page_root) == case.expected


class TestAssetDiscoveryPageTemplate:
    """template.css/js are collected from the page directory."""

    def test_collects_template_css_and_js(
        self, tmp_path: Path, file_backend: AssetBackend
    ) -> None:
        (tmp_path / "template.css").write_text("body{}")
        (tmp_path / "template.js").write_text("/* js */")
        page_path = tmp_path / "page.djx"
        page_path.write_text("")
        provider = AssetProvider(file_backend, (tmp_path.resolve(),))
        discovery = AssetDiscovery(provider)

        collector = AssetCollector()
        discovery.discover_page_assets(page_path, collector)

        style_urls = [a.url for a in collector.assets_in_slot("styles")]
        script_urls = [a.url for a in collector.assets_in_slot("scripts")]
        assert style_urls == ["/static/next/site/index.css"]
        assert script_urls == ["/static/next/site/index.js"]

    def test_missing_files_are_skipped(
        self, tmp_path: Path, file_backend: AssetBackend
    ) -> None:
        page_path = tmp_path / "page.djx"
        page_path.write_text("")
        provider = AssetProvider(file_backend, (tmp_path.resolve(),))
        discovery = AssetDiscovery(provider)

        collector = AssetCollector()
        discovery.discover_page_assets(page_path, collector)
        assert collector.assets_in_slot("styles") == ()
        assert collector.assets_in_slot("scripts") == ()


class TestAssetDiscoveryLayoutChain:
    """Outer-most layout is collected before inner layouts and template."""

    def test_layouts_come_before_template(
        self, tmp_path: Path, file_backend: AssetBackend
    ) -> None:
        (tmp_path / "layout.djx").write_text("")
        (tmp_path / "layout.css").write_text("")
        nested = tmp_path / "section"
        nested.mkdir()
        (nested / "layout.djx").write_text("")
        (nested / "layout.css").write_text("")
        page_dir = nested / "post"
        page_dir.mkdir()
        (page_dir / "template.css").write_text("")
        page_path = page_dir / "page.djx"
        page_path.write_text("")

        provider = AssetProvider(file_backend, (tmp_path.resolve(),))
        discovery = AssetDiscovery(provider)

        collector = AssetCollector()
        discovery.discover_page_assets(page_path, collector)
        urls = [a.url for a in collector.assets_in_slot("styles")]
        assert urls == [
            "/static/next/site/layout.css",
            "/static/next/site/section/layout.css",
            "/static/next/site/section/post.css",
        ]


class TestAssetDiscoveryModuleLists:
    """styles/scripts list vars in page.py are appended to the collector."""

    def test_reads_styles_and_scripts(
        self, tmp_path: Path, file_backend: AssetBackend
    ) -> None:
        page_dir = tmp_path / "about"
        page_dir.mkdir()
        page_path = page_dir / "page.py"
        page_path.write_text(
            'styles = ["https://cdn.example.com/x.css"]\n'
            'scripts = ["https://cdn.example.com/x.js"]\n'
        )

        provider = AssetProvider(file_backend, (tmp_path.resolve(),))
        discovery = AssetDiscovery(provider)

        collector = AssetCollector()
        discovery.discover_page_assets(page_path, collector)
        assert [a.url for a in collector.assets_in_slot("styles")] == [
            "https://cdn.example.com/x.css"
        ]
        assert [a.url for a in collector.assets_in_slot("scripts")] == [
            "https://cdn.example.com/x.js"
        ]

    def test_off_debug_an_edited_module_list_stays_invisible(
        self, tmp_path: Path, file_backend: AssetBackend
    ) -> None:
        """The plan holding the module URLs is what freezes them, not a reader."""
        page_dir = tmp_path / "cached"
        page_dir.mkdir()
        page_path = page_dir / "page.py"
        page_path.write_text('styles = ["https://c.example/a.css"]\n')

        provider = AssetProvider(file_backend, (tmp_path.resolve(),))
        discovery = AssetDiscovery(provider)

        collector = AssetCollector()
        discovery.discover_page_assets(page_path, collector)

        page_path.write_text('styles = ["https://c.example/changed.css"]\n')

        collector2 = AssetCollector()
        discovery.discover_page_assets(page_path, collector2)
        assert [a.url for a in collector2.assets_in_slot("styles")] == [
            "https://c.example/a.css"
        ]

    def test_debug_reads_an_edited_module_list_on_the_rebuild(
        self, tmp_path: Path, file_backend: AssetBackend
    ) -> None:
        """A `styles` list edited under a live server is read with the new plan."""
        page_dir = tmp_path / "edited"
        page_dir.mkdir()
        page_path = page_dir / "page.py"
        page_path.write_text('styles = ["https://c.example/a.css"]\n')

        provider = AssetProvider(file_backend, (tmp_path.resolve(),))
        discovery = AssetDiscovery(provider)

        with override_settings(DEBUG=True):
            discovery.discover_page_assets(page_path, AssetCollector())

            page_path.write_text('styles = ["https://c.example/changed.css"]\n')
            # A rewrite moves neither the directory mtime nor the file past the memo.
            _bump(page_path)
            _bump(page_dir)

            collector = AssetCollector()
            discovery.discover_page_assets(page_path, collector)
        assert [a.url for a in collector.assets_in_slot("styles")] == [
            "https://c.example/changed.css"
        ]

    def test_a_module_that_does_not_execute_contributes_nothing(
        self, tmp_path: Path, file_backend: AssetBackend
    ) -> None:
        """A `page.py` that fails to import leaves the page with no module URLs."""
        broken_dir = tmp_path / "broken"
        broken_dir.mkdir()
        broken_page = broken_dir / "page.py"
        broken_page.write_text("this is not valid python =====\n")

        provider = AssetProvider(file_backend, (tmp_path.resolve(),))
        discovery = AssetDiscovery(provider)

        collector = AssetCollector()
        discovery.discover_page_assets(broken_page, collector)
        assert collector.assets_in_slot("styles") == ()
        assert discovery._page_plan_cache[broken_page].module_assets == ()


class TestAssetDiscoveryPagePlanCache:
    """The per-page plan is walked once and re-probed only under `DEBUG`."""

    @staticmethod
    def _page_with_layout(tmp_path: Path) -> Path:
        (tmp_path / "layout.djx").write_text("")
        page_dir = tmp_path / "section"
        page_dir.mkdir()
        page_path = page_dir / "page.djx"
        page_path.write_text("")
        return page_path

    def test_an_asset_added_later_stays_invisible_off_debug(
        self, tmp_path: Path, file_backend: AssetBackend
    ) -> None:
        page_path = self._page_with_layout(tmp_path)
        provider = AssetProvider(file_backend, (tmp_path.resolve(),))
        discovery = AssetDiscovery(provider)
        discovery.discover_page_assets(page_path, AssetCollector())

        (page_path.parent / "template.css").write_text("body{}")

        collector = AssetCollector()
        discovery.discover_page_assets(page_path, collector)
        assert collector.assets_in_slot("styles") == ()

    def test_debug_notices_an_asset_that_appeared(
        self, tmp_path: Path, file_backend: AssetBackend
    ) -> None:
        page_path = self._page_with_layout(tmp_path)
        provider = AssetProvider(file_backend, (tmp_path.resolve(),))
        discovery = AssetDiscovery(provider)
        with override_settings(DEBUG=True):
            discovery.discover_page_assets(page_path, AssetCollector())

            (page_path.parent / "template.css").write_text("body{}")
            moved = page_path.parent.stat().st_mtime + 10
            os.utime(page_path.parent, (moved, moved))

            collector = AssetCollector()
            discovery.discover_page_assets(page_path, collector)
        assert [a.url for a in collector.assets_in_slot("styles")] == [
            "/static/next/site/section.css"
        ]

    def test_debug_keeps_the_plan_while_no_directory_moves(
        self, tmp_path: Path, file_backend: AssetBackend
    ) -> None:
        page_path = self._page_with_layout(tmp_path)
        (page_path.parent / "template.css").write_text("body{}")
        provider = AssetProvider(file_backend, (tmp_path.resolve(),))
        discovery = AssetDiscovery(provider)
        with override_settings(DEBUG=True):
            discovery.discover_page_assets(page_path, AssetCollector())
            collector = AssetCollector()
            discovery.discover_page_assets(page_path, collector)
        assert [a.url for a in collector.assets_in_slot("styles")] == [
            "/static/next/site/section.css"
        ]

    def test_debug_rebuilds_when_a_directory_mtime_moves_backwards(
        self, tmp_path: Path, file_backend: AssetBackend
    ) -> None:
        """A tree restored from a backup carries older mtimes than the plan holds."""
        page_path = self._page_with_layout(tmp_path)
        provider = AssetProvider(file_backend, (tmp_path.resolve(),))
        discovery = AssetDiscovery(provider)
        with override_settings(DEBUG=True):
            discovery.discover_page_assets(page_path, AssetCollector())

            (page_path.parent / "template.css").write_text("body{}")
            _rewind(page_path.parent)

            collector = AssetCollector()
            discovery.discover_page_assets(page_path, collector)
        assert [a.url for a in collector.assets_in_slot("styles")] == [
            "/static/next/site/section.css"
        ]

    def test_debug_rebuilds_when_the_page_tree_is_gone(
        self, tmp_path: Path, file_backend: AssetBackend
    ) -> None:
        page_path = self._page_with_layout(tmp_path)
        (page_path.parent / "template.css").write_text("body{}")
        provider = AssetProvider(file_backend, (tmp_path.resolve(),))
        discovery = AssetDiscovery(provider)
        with override_settings(DEBUG=True):
            discovery.discover_page_assets(page_path, AssetCollector())
            # The layout directory keeps its mtime, so the walk finds the page gone.
            held = tmp_path.stat().st_mtime
            shutil.rmtree(page_path.parent)
            os.utime(tmp_path, (held, held))

            collector = AssetCollector()
            discovery.discover_page_assets(page_path, collector)
        assert collector.assets_in_slot("styles") == ()

    def test_the_plan_cache_holds_the_pages_rendered_last(
        self, tmp_path: Path, file_backend: AssetBackend
    ) -> None:
        """A full cache drops its oldest insert and a warm render reorders nothing."""
        provider = AssetProvider(file_backend, (tmp_path.resolve(),))
        discovery = AssetDiscovery(provider)

        def install(bound: int) -> tuple[BoundedCache, ...]:
            discovery._page_plan_cache = BoundedCache(bound)
            return (discovery._page_plan_cache,)

        pages = []
        for name in ("a", "b", "c"):
            page_dir = tmp_path / name
            page_dir.mkdir()
            page_path = page_dir / "page.djx"
            page_path.write_text("")
            pages.append(page_path)

        assert_bounded_by_insert_age(
            install,
            lambda page: discovery.discover_page_assets(page, AssetCollector()),
            pages,
        )

    def test_a_warm_render_does_not_walk_the_disk_again(
        self, tmp_path: Path, file_backend: AssetBackend, monkeypatch
    ) -> None:
        page_path = self._page_with_layout(tmp_path)
        (page_path.parent / "template.css").write_text("body{}")
        provider = AssetProvider(file_backend, (tmp_path.resolve(),))
        discovery = AssetDiscovery(provider)
        discovery.discover_page_assets(page_path, AssetCollector())

        builds: list[Path] = []
        walk_disk = discovery._build_page_asset_plan

        def _record(file_path: Path) -> _AssetPlan:
            builds.append(file_path)
            return walk_disk(file_path)

        monkeypatch.setattr(discovery, "_build_page_asset_plan", _record)
        collector = AssetCollector()
        discovery.discover_page_assets(page_path, collector)
        assert builds == []
        assert [a.url for a in collector.assets_in_slot("styles")] == [
            "/static/next/site/section.css"
        ]

    def test_a_rebuilt_plan_keeps_the_age_of_its_first_insert(
        self, tmp_path: Path, file_backend: AssetBackend, monkeypatch
    ) -> None:
        provider = AssetProvider(file_backend, (tmp_path.resolve(),))
        discovery = AssetDiscovery(provider)
        discovery._page_plan_cache = BoundedCache(2)
        pages: list[Path] = []
        for name in ("first", "second", "third"):
            page_dir = tmp_path / name
            page_dir.mkdir()
            page_path = page_dir / "page.djx"
            page_path.write_text("")
            pages.append(page_path)

        with override_settings(DEBUG=True):
            discovery.discover_page_assets(pages[0], AssetCollector())
            discovery.discover_page_assets(pages[1], AssetCollector())
            _bump(pages[0].parent)
            discovery.discover_page_assets(pages[0], AssetCollector())
            discovery.discover_page_assets(pages[2], AssetCollector())

        assert list(discovery._page_plan_cache) == [pages[1], pages[2]]

    def test_a_warm_hit_leaves_a_full_cache_in_insert_order(
        self, tmp_path: Path, file_backend: AssetBackend, monkeypatch
    ) -> None:
        provider = AssetProvider(file_backend, (tmp_path.resolve(),))
        discovery = AssetDiscovery(provider)
        discovery._page_plan_cache = BoundedCache(2)
        pages: list[Path] = []
        for name in ("first", "second", "third"):
            page_dir = tmp_path / name
            page_dir.mkdir()
            page_path = page_dir / "page.djx"
            page_path.write_text("")
            pages.append(page_path)

        discovery.discover_page_assets(pages[0], AssetCollector())
        discovery.discover_page_assets(pages[1], AssetCollector())
        discovery.discover_page_assets(pages[0], AssetCollector())
        discovery.discover_page_assets(pages[2], AssetCollector())

        assert list(discovery._page_plan_cache) == [pages[1], pages[2]]

    def test_a_nested_render_cannot_push_the_cache_past_its_limit(
        self, tmp_path: Path, file_backend: AssetBackend, monkeypatch
    ) -> None:
        provider = AssetProvider(file_backend, (tmp_path.resolve(),))
        discovery = AssetDiscovery(provider)
        discovery._page_plan_cache = BoundedCache(1)
        pages: list[Path] = []
        for name in ("outer", "inner"):
            page_dir = tmp_path / name
            page_dir.mkdir()
            (page_dir / "template.css").write_text("body{}")
            page_path = page_dir / "page.djx"
            page_path.write_text("")
            pages.append(page_path)
        nested: list[int] = []

        def render_the_other_page(sender, **kwargs) -> None:
            if not nested:
                nested.append(1)
                discovery.discover_page_assets(pages[1], AssetCollector())

        asset_registered.connect(render_the_other_page)
        try:
            discovery.discover_page_assets(pages[0], AssetCollector())
        finally:
            asset_registered.disconnect(render_the_other_page)

        assert nested == [1]
        assert len(discovery._page_plan_cache) == 1


class TestAssetDiscoveryWatchedDirectories:
    """A plan watches the directories it read, and stats them before reading."""

    @staticmethod
    def _watched(discovery: AssetDiscovery, page_path: Path) -> list[Path]:
        plan = discovery._page_plan_cache[page_path]
        return [directory for directory, _ in plan.directory_mtimes]

    def test_a_page_outside_every_tree_watches_only_its_own_directory(
        self, tmp_path: Path, file_backend: AssetBackend
    ) -> None:
        page_dir = tmp_path / "a" / "b" / "c"
        page_dir.mkdir(parents=True)
        page_path = page_dir / "page.djx"
        page_path.write_text("")
        discovery = AssetDiscovery(AssetProvider(file_backend, ()))

        discovery.discover_page_assets(page_path, AssetCollector())
        assert self._watched(discovery, page_path) == [page_dir]

    def test_a_layout_above_an_untracked_page_is_watched(
        self, tmp_path: Path, file_backend: AssetBackend
    ) -> None:
        holder = tmp_path / "holder"
        page_dir = holder / "empty" / "leaf"
        page_dir.mkdir(parents=True)
        (holder / "layout.djx").write_text("")
        page_path = page_dir / "page.djx"
        page_path.write_text("")
        discovery = AssetDiscovery(AssetProvider(file_backend, ()))

        discovery.discover_page_assets(page_path, AssetCollector())
        assert self._watched(discovery, page_path) == [holder, page_dir]

    def test_the_walk_stops_at_the_shared_ancestor_bound(
        self, tmp_path: Path, file_backend: AssetBackend
    ) -> None:
        current = tmp_path
        levels: list[Path] = []
        for depth in range(70):
            current = current / f"d{depth}"
            current.mkdir()
            levels.append(current)
        for depth in (5, 6):
            (levels[depth] / "layout.djx").write_text("")
            (levels[depth] / "layout.css").write_text("body{}")
        page_path = levels[-1] / "page.djx"
        page_path.write_text("")
        discovery = AssetDiscovery(AssetProvider(file_backend, ()))

        collector = AssetCollector()
        discovery.discover_page_assets(page_path, collector)
        assert [a.url for a in collector.assets_in_slot("styles")] == [
            "/static/next/d6/layout.css"
        ]

    @pytest.mark.usefixtures("tick")
    def test_a_file_written_during_the_walk_shows_up_on_the_next_render(
        self, tmp_path: Path, file_backend: AssetBackend, monkeypatch
    ) -> None:
        page_dir = tmp_path / "section"
        page_dir.mkdir()
        page_path = page_dir / "page.djx"
        page_path.write_text("")
        provider = AssetProvider(file_backend, (tmp_path.resolve(),))
        discovery = AssetDiscovery(provider)
        probe = asset_discovery.find_role_files
        rewrite_in_tick(page_dir)

        def _write_while_reading(
            directory: Path, *, logical_name: str, role: str, stems: StemRegistry
        ) -> list[object]:
            found = probe(directory, logical_name=logical_name, role=role, stems=stems)
            rewrite_in_tick(page_dir / "template.css", "body{}", folder=True)
            return found

        with override_settings(DEBUG=True):
            monkeypatch.setattr(
                asset_discovery, "find_role_files", _write_while_reading
            )
            discovery.discover_page_assets(page_path, AssetCollector())
            monkeypatch.setattr(asset_discovery, "find_role_files", probe)
            collector = AssetCollector()
            discovery.discover_page_assets(page_path, collector)

        assert [a.url for a in collector.assets_in_slot("styles")] == [
            "/static/next/site/section.css"
        ]


class _FailingBackend(StaticFilesBackend):
    def register_file(self, source_path: Path, logical_name: str, kind: str) -> str:
        msg = "cannot resolve"
        raise ValueError(msg)


class _LeakingResolveBackend(RecordingAssetBackend):
    """Third-party shape that lets a raw storage error out of `resolve_url`.

    The bundled backend converts a manifest miss, so only this hits the drop arm.
    """

    def __init__(self, error: type[Exception]) -> None:
        """Bind the error class every reference resolution raises."""
        super().__init__()
        self._error = error

    def resolve_url(self, reference: str) -> str:
        """Raise the raw error instead of the framework's own."""
        msg = f"cannot resolve {reference}"
        raise self._error(msg)


class _CountingResolveBackend(RecordingAssetBackend):
    """Records every reference a render sends through `resolve_url`."""

    def __init__(self) -> None:
        """Start with no recorded resolution."""
        super().__init__()
        self.resolved: list[str] = []

    def resolve_url(self, reference: str) -> str:
        """Record the reference and answer with a deterministic URL."""
        self.resolved.append(reference)
        return f"/resolved/{reference}"


class _ManifestBackend(RecordingAssetBackend):
    """Serves built URLs once a manifest exists, and the default URL until then.

    Models the how-to guide's manifest backend, whose URLs change once a build finishes.
    """

    def __init__(self, manifest: Path) -> None:
        """Bind the manifest path re-checked on every registration."""
        super().__init__()
        self._manifest = manifest

    def register_file(self, source_path: Path, logical_name: str, kind: str) -> str:
        """Return the built URL when the manifest exists, else the default one."""
        if not self._manifest.exists():
            return super().register_file(source_path, logical_name, kind)
        self.calls.append((logical_name, kind))
        return f"/build/{logical_name}{default_kinds.extension(kind)}"


class _CssOnlyFailingBackend(RecordingAssetBackend):
    """Rejects `css` and serves everything else, for the partial-failure case."""

    def register_file(self, source_path: Path, logical_name: str, kind: str) -> str:
        if kind == "css":
            msg = "cannot resolve"
            raise ValueError(msg)
        return super().register_file(source_path, logical_name, kind)


def _probe_counter(discovery: AssetDiscovery, monkeypatch) -> list[Path]:
    """Record every directory the stem probe reads."""
    probes: list[Path] = []
    walk_disk = asset_discovery.find_role_files

    def _record(
        directory: Path, *, logical_name: str, role: str, stems: StemRegistry
    ) -> list[object]:
        probes.append(directory)
        return walk_disk(directory, logical_name=logical_name, role=role, stems=stems)

    monkeypatch.setattr(asset_discovery, "find_role_files", _record)
    return probes


def _module_list_counter(discovery: AssetDiscovery, monkeypatch) -> list[Path]:
    """Record every module the `styles` and `scripts` reader is pointed at."""
    reads: list[Path] = []
    read_lists = discovery._module_lists

    def _record(module_path: Path) -> dict[str, list[str]]:
        reads.append(module_path)
        return read_lists(module_path)

    monkeypatch.setattr(discovery, "_module_lists", _record)
    return reads


def _asset_fields(collector: AssetCollector) -> list[tuple[str, str, str, str | None]]:
    """Return every collected asset as a comparable tuple, in slot order."""
    return [
        (slot, a.url, a.kind, str(a.source_path) if a.source_path else None)
        for slot in ("styles", "scripts")
        for a in collector.assets_in_slot(slot)
    ]


def _tree_with_every_asset_shape(tmp_path: Path) -> Path:
    """Build two layout levels, a template pair, and a page with module lists."""
    (tmp_path / "layout.djx").write_text("")
    (tmp_path / "layout.css").write_text("body{}")
    middle = tmp_path / "middle"
    middle.mkdir()
    (middle / "layout.djx").write_text("")
    (middle / "layout.js").write_text("/* js */")
    page_dir = middle / "post"
    page_dir.mkdir()
    (page_dir / "template.css").write_text("body{}")
    (page_dir / "template.js").write_text("/* js */")
    page_path = page_dir / "page.py"
    page_path.write_text(
        'styles = ["https://cdn.example.com/x.css"]\n'
        'scripts = ["https://cdn.example.com/x.js"]\n'
    )
    return page_path


def _bump(path: Path) -> None:
    """Push a path's mtime forward so a plan built from it goes stale."""
    moved = path.stat().st_mtime + 10
    os.utime(path, (moved, moved))


def _rewind(path: Path) -> None:
    """Pull a path's mtime back, the way restoring a backup over it would."""
    moved = path.stat().st_mtime - 10
    os.utime(path, (moved, moved))


class TestAssetDiscoveryPagePlanWarmRender:
    """A warm page render keeps the disk facts and asks the backend again."""

    def test_a_warm_render_matches_the_first_pass_asset_for_asset(
        self, tmp_path: Path
    ) -> None:
        page_path = _tree_with_every_asset_shape(tmp_path)
        discovery = AssetDiscovery(
            AssetProvider(RecordingAssetBackend(), (tmp_path.resolve(),))
        )

        cold = AssetCollector()
        discovery.discover_page_assets(page_path, cold)
        warm = AssetCollector()
        discovery.discover_page_assets(page_path, warm)

        assert _asset_fields(warm) == _asset_fields(cold)
        assert _asset_fields(cold) != []

    def test_a_warm_render_answers_the_module_names_from_the_memo(
        self, tmp_path: Path
    ) -> None:
        """The plan holds the authored name, and the backend memo holds the URL."""
        page_path = page_naming_one_style(tmp_path)
        discovery = AssetDiscovery(
            AssetProvider(StaticFilesBackend(), (tmp_path.resolve(),))
        )

        with static_names_resolved_by({"css/x.css": "/static/css/x.css"}) as url:
            cold = AssetCollector()
            discovery.discover_page_assets(page_path, cold)
            warm = AssetCollector()
            discovery.discover_page_assets(page_path, warm)

        cold_urls = [a.url for a in cold.assets_in_slot("styles")]
        assert cold_urls == ["/static/css/x.css"]
        assert [a.url for a in warm.assets_in_slot("styles")] == cold_urls
        assert url.call_count == 1

    def test_a_warm_render_registers_every_found_file_again(
        self, tmp_path: Path
    ) -> None:
        page_path = _tree_with_every_asset_shape(tmp_path)
        backend = RecordingAssetBackend()
        discovery = AssetDiscovery(AssetProvider(backend, (tmp_path.resolve(),)))
        discovery.discover_page_assets(page_path, AssetCollector())
        cold_calls = list(backend.calls)

        backend.calls.clear()
        discovery.discover_page_assets(page_path, AssetCollector())
        assert len(cold_calls) == 4
        assert backend.calls == cold_calls

    def test_a_backend_answering_differently_is_seen_next_render(
        self, tmp_path: Path
    ) -> None:
        """The manifest recipe from the docs, with a build that finishes mid-process."""
        page_path = _tree_with_every_asset_shape(tmp_path)
        manifest = tmp_path / "manifest.json"
        backend = _ManifestBackend(manifest)
        discovery = AssetDiscovery(AssetProvider(backend, (tmp_path.resolve(),)))

        fallback = AssetCollector()
        discovery.discover_page_assets(page_path, fallback)
        manifest.write_text("{}")
        built = AssetCollector()
        discovery.discover_page_assets(page_path, built)

        assert [a.url for a in fallback.assets_in_slot("styles")] == [
            "/static/next/site/layout.css",
            "/static/next/site/middle/post.css",
            "https://cdn.example.com/x.css",
        ]
        assert [a.url for a in built.assets_in_slot("styles")] == [
            "/build/site/layout.css",
            "/build/site/middle/post.css",
            "https://cdn.example.com/x.css",
        ]

    def test_a_warm_render_reads_neither_the_folders_nor_the_module(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        page_path = _tree_with_every_asset_shape(tmp_path)
        discovery = AssetDiscovery(
            AssetProvider(RecordingAssetBackend(), (tmp_path.resolve(),))
        )
        probes = _probe_counter(discovery, monkeypatch)
        reads = _module_list_counter(discovery, monkeypatch)

        discovery.discover_page_assets(page_path, AssetCollector())
        cold_probes, cold_reads = list(probes), list(reads)
        discovery.discover_page_assets(page_path, AssetCollector())

        assert len(cold_probes) == 3
        assert len(cold_reads) == 1
        assert probes == cold_probes
        assert reads == cold_reads

    def test_off_debug_a_warm_render_stats_nothing(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        page_path = _tree_with_every_asset_shape(tmp_path)
        discovery = AssetDiscovery(
            AssetProvider(RecordingAssetBackend(), (tmp_path.resolve(),))
        )
        discovery.discover_page_assets(page_path, AssetCollector())

        stats: list[Path] = []
        probes: list[Path] = []
        real_stat = Path.stat
        real_exists = Path.exists

        def _record(self: Path, **kwargs) -> os.stat_result:
            stats.append(self)
            return real_stat(self, **kwargs)

        def _record_exists(self: Path, **kwargs) -> bool:
            probes.append(self)
            return real_exists(self, **kwargs)

        monkeypatch.setattr(Path, "stat", _record)
        monkeypatch.setattr(Path, "exists", _record_exists)
        with override_settings(DEBUG=False):
            collector = AssetCollector()
            discovery.discover_page_assets(page_path, collector)
        assert stats == []
        assert probes == []
        assert [a.url for a in collector.assets_in_slot("styles")] == [
            "/static/next/site/layout.css",
            "/static/next/site/middle/post.css",
            "https://cdn.example.com/x.css",
        ]

    def test_debug_picks_up_a_layout_added_in_a_walked_directory(
        self, tmp_path: Path
    ) -> None:
        """A `layout.djx` created between root and page is visible next request."""
        page_path = _tree_with_every_asset_shape(tmp_path)
        (tmp_path / "middle" / "layout.djx").unlink()
        (tmp_path / "middle" / "layout.js").unlink()
        discovery = AssetDiscovery(
            AssetProvider(RecordingAssetBackend(), (tmp_path.resolve(),))
        )
        with override_settings(DEBUG=True):
            discovery.discover_page_assets(page_path, AssetCollector())

            (tmp_path / "middle" / "layout.djx").write_text("")
            (tmp_path / "middle" / "layout.css").write_text("body{}")
            _bump(tmp_path / "middle")

            collector = AssetCollector()
            discovery.discover_page_assets(page_path, collector)
        assert [a.url for a in collector.assets_in_slot("styles")] == [
            "/static/next/site/layout.css",
            "/static/next/site/middle/layout.css",
            "/static/next/site/middle/post.css",
            "https://cdn.example.com/x.css",
        ]

    def test_debug_drops_an_asset_deleted_between_renders(self, tmp_path: Path) -> None:
        page_path = _tree_with_every_asset_shape(tmp_path)
        discovery = AssetDiscovery(
            AssetProvider(RecordingAssetBackend(), (tmp_path.resolve(),))
        )
        with override_settings(DEBUG=True):
            discovery.discover_page_assets(page_path, AssetCollector())

            (page_path.parent / "template.css").unlink()
            _bump(page_path.parent)

            collector = AssetCollector()
            discovery.discover_page_assets(page_path, collector)
        assert [a.url for a in collector.assets_in_slot("styles")] == [
            "/static/next/site/layout.css",
            "https://cdn.example.com/x.css",
        ]


class TestAssetDiscoveryPlanFreshness:
    """A plan is born describing the disk the pass that built it left behind."""

    def test_importing_the_page_module_does_not_age_its_own_plan(
        self, tmp_path: Path, file_backend: AssetBackend
    ) -> None:
        """The import writes its bytecode before the plan reads an mtime."""
        page_dir = tmp_path / "section"
        page_dir.mkdir()
        (page_dir / "template.css").write_text("body{}")
        page_path = page_dir / "page.py"
        page_path.write_text('styles = ["https://cdn.example.com/x.css"]\n')
        provider = AssetProvider(file_backend, (tmp_path.resolve(),))
        discovery = AssetDiscovery(provider)

        with override_settings(DEBUG=True):
            discovery.discover_page_assets(page_path, AssetCollector())
            plan = discovery._page_plan_cache[page_path]

        assert (page_dir / "__pycache__").exists()
        assert plan.module_assets != ()
        with override_settings(DEBUG=True):
            assert discovery._plan_stale(plan) is False

    def test_importing_a_component_module_does_not_age_its_own_plan(
        self, tmp_path: Path, file_backend: AssetBackend
    ) -> None:
        directory = tmp_path / "widget"
        directory.mkdir()
        module_path = directory / "component.py"
        module_path.write_text('styles = ["https://cdn.example.com/w.css"]\n')
        info = _component_at(directory, "widget", module=module_path)
        discovery = AssetDiscovery(AssetProvider(file_backend, ()))

        with override_settings(DEBUG=True):
            discovery.discover_component_assets(info, AssetCollector())
            plan = discovery._component_plan_cache[_component_key(info)]

            assert (directory / "__pycache__").exists()
            assert discovery._plan_stale(plan) is False


class TestAssetDiscoveryRegistryGeneration:
    """A registration moves no file, so a plan tracks the registries it read."""

    def test_a_stem_registered_later_reaches_a_planned_page(
        self, tmp_path: Path, file_backend: AssetBackend
    ) -> None:
        """Teaching discovery a new stem takes effect with `DEBUG` off too."""
        page_path = tmp_path / "page.djx"
        page_path.write_text("")
        (tmp_path / "hero.css").write_text("body{}")
        provider = AssetProvider(file_backend, (tmp_path.resolve(),))
        discovery = AssetDiscovery(provider)

        cold = AssetCollector()
        discovery.discover_page_assets(page_path, cold)
        with restored_asset_registries():
            default_stems.register("template", "hero")
            warm = AssetCollector()
            discovery.discover_page_assets(page_path, warm)

        assert cold.assets_in_slot("styles") == ()
        assert [a.url for a in warm.assets_in_slot("styles")] == [
            "/static/next/site/index.css"
        ]

    def test_a_kind_registered_later_reaches_a_planned_component(
        self, tmp_path: Path, file_backend: AssetBackend
    ) -> None:
        """A folder file of an unknown extension is no asset until the kind is."""
        directory = tmp_path / "widget"
        directory.mkdir()
        (directory / "component.ts").write_text("export default 1")
        info = _component_at(directory, "widget", module=None)
        discovery = AssetDiscovery(AssetProvider(file_backend, ()))

        cold = AssetCollector()
        discovery.discover_component_assets(info, cold)
        with restored_asset_registries():
            default_kinds.register(
                "ts", extension=".ts", slot="scripts", renderer="render_module_tag"
            )
            warm = AssetCollector()
            discovery.discover_component_assets(info, warm)

        assert cold.assets_in_slot("scripts") == ()
        assert [a.url for a in warm.assets_in_slot("scripts")] == [
            "/static/next/components/widget.ts"
        ]

    def test_a_slot_registered_later_reaches_a_planned_page(
        self, tmp_path: Path, file_backend: AssetBackend
    ) -> None:
        """A module list is named after a slot, so a new one opens a new list."""
        page_dir = tmp_path / "hero"
        page_dir.mkdir()
        page_path = page_dir / "page.py"
        page_path.write_text('preloads = ["https://cdn.example.com/hero.avif"]\n')
        provider = AssetProvider(file_backend, (tmp_path.resolve(),))
        discovery = AssetDiscovery(provider)

        cold = AssetCollector()
        discovery.discover_page_assets(page_path, cold)
        with restored_asset_registries():
            default_placeholders.register("preloads", token="<!-- next:preloads -->")
            default_kinds.register(
                "avif", extension=".avif", slot="preloads", renderer="render_link_tag"
            )
            warm = AssetCollector()
            discovery.discover_page_assets(page_path, warm)

        assert cold.assets_in_slot("preloads") == ()
        assert [a.url for a in warm.assets_in_slot("preloads")] == [
            "https://cdn.example.com/hero.avif"
        ]

    def test_the_generation_reads_the_stem_registry_it_was_handed(
        self, tmp_path: Path, file_backend: AssetBackend
    ) -> None:
        """A caller handing over a stem registry gets plans that track that one."""
        page_path = tmp_path / "page.djx"
        page_path.write_text("")
        (tmp_path / "hero.css").write_text("body{}")
        stems = StemRegistry()
        provider = AssetProvider(file_backend, (tmp_path.resolve(),))
        discovery = AssetDiscovery(provider, stems=stems)

        cold = AssetCollector()
        discovery.discover_page_assets(page_path, cold)
        stems.register("template", "hero")
        warm = AssetCollector()
        discovery.discover_page_assets(page_path, warm)

        assert cold.assets_in_slot("styles") == ()
        assert [a.url for a in warm.assets_in_slot("styles")] == [
            "/static/next/site/index.css"
        ]

    def test_a_stem_registered_during_the_page_probe_is_read_next_render(
        self, tmp_path: Path, file_backend: AssetBackend, monkeypatch
    ) -> None:
        """The generation is read before the probe, as the mtime snapshot is.

        A registration landing during the build would be baked in as seen.
        """
        page_path = tmp_path / "page.djx"
        page_path.write_text("")
        (tmp_path / "hero.css").write_text("body{}")
        stems = StemRegistry()
        provider = AssetProvider(file_backend, (tmp_path.resolve(),))
        discovery = AssetDiscovery(provider, stems=stems)
        probe = asset_discovery.find_role_files

        def _register_while_reading(
            directory: Path, *, logical_name: str, role: str, stems: StemRegistry
        ) -> list[object]:
            found = probe(directory, logical_name=logical_name, role=role, stems=stems)
            stems.register("template", "hero")
            return found

        monkeypatch.setattr(asset_discovery, "find_role_files", _register_while_reading)
        discovery.discover_page_assets(page_path, AssetCollector())

        collector = AssetCollector()
        discovery.discover_page_assets(page_path, collector)
        assert [a.url for a in collector.assets_in_slot("styles")] == [
            "/static/next/site/index.css"
        ]

    def test_a_stem_registered_during_the_component_probe_is_read_next_render(
        self, tmp_path: Path, file_backend: AssetBackend, monkeypatch
    ) -> None:
        """The component builder reads the generation before the probe too."""
        directory = tmp_path / "widget"
        directory.mkdir()
        (directory / "hero.css").write_text(".w{}")
        info = _component_at(directory, "widget", module=None)
        stems = StemRegistry()
        discovery = AssetDiscovery(AssetProvider(file_backend, ()), stems=stems)
        probe = asset_discovery.find_role_files

        def _register_while_reading(
            folder: Path, *, logical_name: str, role: str, stems: StemRegistry
        ) -> list[object]:
            found = probe(folder, logical_name=logical_name, role=role, stems=stems)
            stems.register("component", "hero")
            return found

        monkeypatch.setattr(asset_discovery, "find_role_files", _register_while_reading)
        discovery.discover_component_assets(info, AssetCollector())

        collector = AssetCollector()
        discovery.discover_component_assets(info, collector)
        assert [a.url for a in collector.assets_in_slot("styles")] == [
            "/static/next/components/widget.css"
        ]


class TestRestoredAssetRegistries:
    """The scaffolding puts the state back without putting the counter back."""

    def test_two_blocks_never_share_a_generation(
        self, file_backend: AssetBackend
    ) -> None:
        """A version rolled backwards would let a genuinely stale plan read fresh."""
        discovery = AssetDiscovery(AssetProvider(file_backend, ()))

        with restored_asset_registries():
            default_stems.register("template", "hero")
            first = discovery._registry_generation()
        with restored_asset_registries():
            default_stems.register("template", "gallery")
            second = discovery._registry_generation()

        assert first != second
        assert default_stems.stems("template") == ("template",)


class TestAssetDiscoveryPagePlanFailures:
    """A file the backend rejects is offered to it again on the next render."""

    def test_the_warning_repeats_on_every_render(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        (tmp_path / "template.css").write_text("")
        page_path = tmp_path / "page.djx"
        page_path.write_text("")
        discovery = AssetDiscovery(
            AssetProvider(_FailingBackend(), (tmp_path.resolve(),))
        )

        with caplog.at_level("WARNING", logger="next.assets.discovery"):
            discovery.discover_page_assets(page_path, AssetCollector())
            discovery.discover_page_assets(page_path, AssetCollector())

        failures = [r for r in caplog.records if "Failed to register" in r.getMessage()]
        assert len(failures) == 2

    def test_a_partial_failure_still_collects_what_registered(
        self, tmp_path: Path
    ) -> None:
        (tmp_path / "template.css").write_text("")
        (tmp_path / "template.js").write_text("")
        page_path = tmp_path / "page.djx"
        page_path.write_text("")
        discovery = AssetDiscovery(
            AssetProvider(_CssOnlyFailingBackend(), (tmp_path.resolve(),))
        )

        collector = AssetCollector()
        discovery.discover_page_assets(page_path, collector)
        assert collector.assets_in_slot("styles") == ()
        assert [a.url for a in collector.assets_in_slot("scripts")] == [
            "/static/next/site/index.js"
        ]


class TestAssetDiscoverySourcePaths:
    """Collected assets carry an absolute on-disk path with no extra resolution."""

    def test_page_asset_carries_an_absolute_existing_path(
        self, tmp_path: Path, file_backend: AssetBackend
    ) -> None:
        css = tmp_path / "template.css"
        css.write_text("body{}")
        page_path = tmp_path / "page.djx"
        page_path.write_text("")
        provider = AssetProvider(file_backend, (tmp_path.resolve(),))
        discovery = AssetDiscovery(provider)

        collector = AssetCollector()
        discovery.discover_page_assets(page_path, collector)
        (asset,) = collector.assets_in_slot("styles")
        assert asset.source_path is not None
        assert asset.source_path.is_absolute()
        assert asset.source_path.exists()
        assert asset.source_path == css.resolve()

    def test_component_asset_carries_an_absolute_existing_path(
        self, file_backend: AssetBackend, composite_component: ComponentInfo
    ) -> None:
        provider = AssetProvider(file_backend, ())
        discovery = AssetDiscovery(provider)

        collector = AssetCollector()
        discovery.discover_component_assets(composite_component, collector)
        assert composite_component.template_path is not None
        component_dir = composite_component.template_path.parent
        sources = [
            a.source_path
            for a in collector.assets_in_slot("styles")
            if a.source_path is not None
        ]
        assert sources == [component_dir / "component.css"]
        assert sources[0].is_absolute()
        assert sources[0].exists()

    def test_component_asset_resolves_the_folder_it_was_reached_through(
        self, tmp_path: Path, file_backend: AssetBackend
    ) -> None:
        real_dir = tmp_path / "widget"
        real_dir.mkdir()
        (real_dir / "component.djx").write_text("<div/>")
        (real_dir / "component.css").write_text(".w{}")
        linked_dir = tmp_path / "linked"
        linked_dir.symlink_to(real_dir, target_is_directory=True)
        info = ComponentInfo(
            name="widget",
            scope_root=tmp_path,
            scope_relative="",
            template_path=linked_dir / "component.djx",
            module_path=None,
            is_simple=False,
        )
        discovery = AssetDiscovery(AssetProvider(file_backend, ()))

        collector = AssetCollector()
        discovery.discover_component_assets(info, collector)
        assert [a.source_path for a in collector.assets_in_slot("styles")] == [
            real_dir / "component.css"
        ]

    def test_a_symlinked_asset_file_reports_its_target(
        self, tmp_path: Path, file_backend: AssetBackend
    ) -> None:
        """The staticfiles finder spells a hit resolved, and the two have to agree."""
        shared = tmp_path / "shared"
        shared.mkdir()
        target = shared / "theme.css"
        target.write_text(".shared{}")
        directory = tmp_path / "widget"
        directory.mkdir()
        (directory / "component.css").symlink_to(target)
        info = _component_at(directory, "widget", module=None)
        discovery = AssetDiscovery(AssetProvider(file_backend, ()))

        collector = AssetCollector()
        discovery.discover_component_assets(info, collector)
        assert [a.source_path for a in collector.assets_in_slot("styles")] == [target]

    def test_a_symlinked_page_tree_yields_the_same_urls_and_sources(
        self, tmp_path: Path, file_backend: AssetBackend
    ) -> None:
        real_root = tmp_path / "real"
        page_dir = real_root / "section"
        page_dir.mkdir(parents=True)
        (real_root / "layout.djx").write_text("")
        (real_root / "layout.css").write_text("")
        (page_dir / "template.css").write_text("body{}")
        (page_dir / "page.djx").write_text("")
        linked_root = tmp_path / "link"
        linked_root.symlink_to(real_root, target_is_directory=True)

        provider = AssetProvider(file_backend, (real_root.resolve(),))
        discovery = AssetDiscovery(provider)

        direct = AssetCollector()
        discovery.discover_page_assets(page_dir / "page.djx", direct)
        through_link = AssetCollector()
        discovery.discover_page_assets(
            linked_root / "section" / "page.djx", through_link
        )

        assert [a.url for a in through_link.assets_in_slot("styles")] == [
            a.url for a in direct.assets_in_slot("styles")
        ]
        assert [a.source_path for a in through_link.assets_in_slot("styles")] == [
            a.source_path for a in direct.assets_in_slot("styles")
        ]

    def test_content_dedup_holds_across_path_spellings(
        self, tmp_path: Path, file_backend: AssetBackend
    ) -> None:
        real_dir = tmp_path / "widget"
        real_dir.mkdir()
        (real_dir / "component.djx").write_text("<div/>")
        (real_dir / "component.css").write_text(".shared {}")
        linked_dir = tmp_path / "linked"
        linked_dir.symlink_to(real_dir, target_is_directory=True)

        provider = AssetProvider(file_backend, ())
        discovery = AssetDiscovery(provider)
        dedup = HashContentDedup()
        collector = AssetCollector(dedup=dedup)
        for name, directory in (("widget", real_dir), ("mirror", linked_dir)):
            discovery.discover_component_assets(
                ComponentInfo(
                    name=name,
                    scope_root=tmp_path,
                    scope_relative="",
                    template_path=directory / "component.djx",
                    module_path=None,
                    is_simple=False,
                ),
                collector,
            )

        assert [a.url for a in collector.assets_in_slot("styles")] == [
            "/static/next/components/widget.css"
        ]
        assert len(dedup._cache) == 1


class TestUrlSuffix:
    """The suffix comes from the URL path, never from what rides behind it."""

    @pytest.mark.parametrize(
        ("url", "expected"),
        [
            ("https://cdn.example.com/app.CSS", ".css"),
            ("/static/app.css?v=1", ".css"),
            ("/static/app.css#frag", ".css"),
            ("/static/app.css#frag?v=1", ".css"),
            ("/static/app.css?a=1?b=2", ".css"),
            ("https://cdn.example.com", ""),
            ("/static/v1.2/loader", ""),
        ],
    )
    def test_suffix_of(self, url: str, expected: str) -> None:
        assert _url_suffix(url) == expected


class TestAssetDiscoveryModuleListUrlRouting:
    """`scripts`/`styles` list URLs are dropped when their suffix mismatches."""

    def test_url_without_extension_is_dropped(
        self, tmp_path: Path, file_backend: AssetBackend
    ) -> None:
        page_dir = tmp_path / "noext"
        page_dir.mkdir()
        page_path = page_dir / "page.py"
        page_path.write_text('scripts = ["https://cdn.example.com/loader"]\n')

        provider = AssetProvider(file_backend, (tmp_path.resolve(),))
        discovery = AssetDiscovery(provider)

        collector = AssetCollector()
        discovery.discover_page_assets(page_path, collector)
        assert collector.assets_in_slot("scripts") == ()

    def test_url_with_unregistered_extension_is_dropped(
        self, tmp_path: Path, file_backend: AssetBackend
    ) -> None:
        page_dir = tmp_path / "weird"
        page_dir.mkdir()
        page_path = page_dir / "page.py"
        page_path.write_text('scripts = ["https://cdn.example.com/asset.zzz"]\n')

        provider = AssetProvider(file_backend, (tmp_path.resolve(),))
        discovery = AssetDiscovery(provider)

        collector = AssetCollector()
        discovery.discover_page_assets(page_path, collector)
        assert collector.assets_in_slot("scripts") == ()

    def test_url_with_mismatched_slot_is_dropped(
        self,
        tmp_path: Path,
        file_backend: AssetBackend,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        page_dir = tmp_path / "mismatch"
        page_dir.mkdir()
        page_path = page_dir / "page.py"
        page_path.write_text('scripts = ["https://cdn.example.com/styling.css"]\n')

        provider = AssetProvider(file_backend, (tmp_path.resolve(),))
        discovery = AssetDiscovery(provider)

        collector = AssetCollector()
        with caplog.at_level("DEBUG", logger="next.assets.discovery"):
            discovery.discover_page_assets(page_path, collector)
        assert collector.assets_in_slot("scripts") == ()
        assert collector.assets_in_slot("styles") == ()

        message = next(
            r.getMessage() for r in caplog.records if "styling.css" in r.getMessage()
        )
        assert message == (
            "Module URL 'https://cdn.example.com/styling.css' maps to kind 'css' "
            "in slot 'styles', so the 'scripts' list dropped it"
        )


class TestAssetDiscoveryComponents:
    def test_simple_component_yields_nothing(
        self, file_backend: AssetBackend, simple_component: ComponentInfo
    ) -> None:
        provider = AssetProvider(file_backend, ())
        discovery = AssetDiscovery(provider)

        collector = AssetCollector()
        discovery.discover_component_assets(simple_component, collector)
        assert collector.assets_in_slot("styles") == ()
        assert collector.assets_in_slot("scripts") == ()

    def test_composite_component_picks_up_css_js_and_module_lists(
        self, file_backend: AssetBackend, composite_component: ComponentInfo
    ) -> None:
        provider = AssetProvider(file_backend, ())
        discovery = AssetDiscovery(provider)

        collector = AssetCollector()
        discovery.discover_component_assets(composite_component, collector)

        style_urls = [a.url for a in collector.assets_in_slot("styles")]
        script_urls = [a.url for a in collector.assets_in_slot("scripts")]
        assert "/static/next/components/widget.css" in style_urls
        assert "/static/next/components/widget.js" in script_urls
        assert "https://cdn.example.com/extra.css" in style_urls
        assert "https://cdn.example.com/extra.js" in script_urls


def _component_key(
    info: ComponentInfo,
) -> tuple[Path | None, Path | None, str, Path, str]:
    """Return the cache key the discovery layer files a component plan under."""
    return (
        info.template_path,
        info.module_path,
        info.name,
        info.resolved_scope_root,
        info.scope_relative,
    )


def _component_at(directory: Path, name: str, *, module: Path | None) -> ComponentInfo:
    """Return a composite component whose folder holds a written template."""
    return component_info(
        directory, name=name, module=module, template=f"<div>{name}</div>"
    )


class TestAssetDiscoveryComponentPlanCache:
    """Every extra instance of a component reuses the folder walk of the first."""

    def test_fifty_instances_probe_the_folder_once(
        self,
        file_backend: AssetBackend,
        composite_component: ComponentInfo,
        monkeypatch,
    ) -> None:
        discovery = AssetDiscovery(AssetProvider(file_backend, ()))
        probes = _probe_counter(discovery, monkeypatch)

        collector = AssetCollector()
        for _ in range(50):
            discovery.discover_component_assets(composite_component, collector)

        assert len(probes) == 1
        assert [a.url for a in collector.assets_in_slot("styles")] == [
            "/static/next/components/widget.css",
            "https://cdn.example.com/extra.css",
        ]

    def test_a_warm_instance_registers_every_found_file_again(
        self, composite_component: ComponentInfo
    ) -> None:
        backend = RecordingAssetBackend()
        discovery = AssetDiscovery(AssetProvider(backend, ()))
        discovery.discover_component_assets(composite_component, AssetCollector())
        cold_calls = list(backend.calls)

        backend.calls.clear()
        discovery.discover_component_assets(composite_component, AssetCollector())
        assert len(cold_calls) == 2
        assert backend.calls == cold_calls

    def test_fifty_instances_register_every_found_file_each_time(
        self, composite_component: ComponentInfo
    ) -> None:
        backend = RecordingAssetBackend()
        discovery = AssetDiscovery(AssetProvider(backend, ()))

        collector = AssetCollector()
        for _ in range(50):
            discovery.discover_component_assets(composite_component, collector)

        assert len(backend.calls) == 100

    def test_an_equal_info_from_a_rescan_hits_the_same_entry(
        self, composite_component: ComponentInfo, monkeypatch
    ) -> None:
        """A rescan rebuilding the same component reuses the plan it keyed."""
        discovery = AssetDiscovery(AssetProvider(RecordingAssetBackend(), ()))
        discovery.discover_component_assets(composite_component, AssetCollector())
        probes = _probe_counter(discovery, monkeypatch)

        rescanned = ComponentInfo(
            name=composite_component.name,
            scope_root=composite_component.scope_root,
            scope_relative=composite_component.scope_relative,
            template_path=composite_component.template_path,
            module_path=composite_component.module_path,
            is_simple=False,
        )
        collector = AssetCollector()
        discovery.discover_component_assets(rescanned, collector)

        assert probes == []
        assert len(discovery._component_plan_cache) == 1
        assert [a.url for a in collector.assets_in_slot("styles")] == [
            "/static/next/components/widget.css",
            "https://cdn.example.com/extra.css",
        ]

    def test_a_renamed_component_keys_its_own_entry(
        self, tmp_path: Path, file_backend: AssetBackend
    ) -> None:
        directory = tmp_path / "widget"
        directory.mkdir()
        (directory / "component.css").write_text(".w{}")
        first = _component_at(directory, "widget", module=None)
        renamed = ComponentInfo(
            name="gadget",
            scope_root=first.scope_root,
            scope_relative="",
            template_path=first.template_path,
            module_path=None,
            is_simple=False,
        )
        discovery = AssetDiscovery(AssetProvider(file_backend, ()))

        collector = AssetCollector()
        discovery.discover_component_assets(first, collector)
        discovery.discover_component_assets(renamed, collector)
        assert [a.url for a in collector.assets_in_slot("styles")] == [
            "/static/next/components/widget.css",
            "/static/next/components/gadget.css",
        ]

    def test_debug_notices_a_stylesheet_added_next_to_the_component(
        self, tmp_path: Path, file_backend: AssetBackend
    ) -> None:
        directory = tmp_path / "widget"
        directory.mkdir()
        info = _component_at(directory, "widget", module=None)
        discovery = AssetDiscovery(AssetProvider(file_backend, ()))
        with override_settings(DEBUG=True):
            discovery.discover_component_assets(info, AssetCollector())

            (directory / "component.css").write_text(".w{}")
            _bump(directory)

            collector = AssetCollector()
            discovery.discover_component_assets(info, collector)
        assert [a.url for a in collector.assets_in_slot("styles")] == [
            "/static/next/components/widget.css"
        ]

    def test_off_debug_a_stylesheet_added_later_stays_invisible(
        self, tmp_path: Path, file_backend: AssetBackend
    ) -> None:
        directory = tmp_path / "widget"
        directory.mkdir()
        info = _component_at(directory, "widget", module=None)
        discovery = AssetDiscovery(AssetProvider(file_backend, ()))
        discovery.discover_component_assets(info, AssetCollector())

        (directory / "component.css").write_text(".w{}")
        _bump(directory)

        collector = AssetCollector()
        discovery.discover_component_assets(info, collector)
        assert collector.assets_in_slot("styles") == ()

    def test_a_module_outside_the_component_folder_is_watched_too(
        self, tmp_path: Path, file_backend: AssetBackend
    ) -> None:
        directory = tmp_path / "widget"
        directory.mkdir()
        elsewhere = tmp_path / "lists"
        elsewhere.mkdir()
        module_path = elsewhere / "component.py"
        module_path.write_text('styles = ["https://cdn.example.com/from-away.css"]\n')
        info = _component_at(directory, "widget", module=module_path)
        discovery = AssetDiscovery(AssetProvider(file_backend, ()))

        collector = AssetCollector()
        discovery.discover_component_assets(info, collector)
        plan = discovery._component_plan_cache[_component_key(info)]
        assert [d for d, _ in plan.directory_mtimes] == [directory, elsewhere]
        assert [a.url for a in collector.assets_in_slot("styles")] == [
            "https://cdn.example.com/from-away.css"
        ]

    def test_a_module_that_is_not_on_disk_is_skipped(
        self, tmp_path: Path, file_backend: AssetBackend
    ) -> None:
        directory = tmp_path / "widget"
        directory.mkdir()
        info = _component_at(directory, "widget", module=directory / "component.py")
        discovery = AssetDiscovery(AssetProvider(file_backend, ()))

        collector = AssetCollector()
        discovery.discover_component_assets(info, collector)
        assert collector.assets_in_slot("styles") == ()
        key = _component_key(info)
        assert discovery._component_plan_cache[key].module_assets == ()

    def test_a_folder_that_never_existed_leaves_the_plan_alone(
        self, tmp_path: Path, file_backend: AssetBackend
    ) -> None:
        """A module folder that was missing at build time is no reason to rebuild."""
        directory = tmp_path / "widget"
        directory.mkdir()
        info = _component_at(directory, "widget", module=tmp_path / "gone" / "lists.py")
        discovery = AssetDiscovery(AssetProvider(file_backend, ()))

        with override_settings(DEBUG=True):
            discovery.discover_component_assets(info, AssetCollector())
            plan = discovery._component_plan_cache[_component_key(info)]
            assert discovery._plan_stale(plan) is False

            (tmp_path / "gone").mkdir()
            assert discovery._plan_stale(plan) is True

    def test_a_folder_that_goes_away_makes_the_plan_stale(
        self, tmp_path: Path, file_backend: AssetBackend
    ) -> None:
        """A directory the plan read and can no longer stat rebuilds it."""
        directory = tmp_path / "widget"
        directory.mkdir()
        info = _component_at(directory, "widget", module=None)
        discovery = AssetDiscovery(AssetProvider(file_backend, ()))

        with override_settings(DEBUG=True):
            discovery.discover_component_assets(info, AssetCollector())
            plan = discovery._component_plan_cache[_component_key(info)]
            shutil.rmtree(directory)
            assert discovery._plan_stale(plan) is True

    def test_the_plan_cache_holds_the_components_mounted_last(
        self, tmp_path: Path, file_backend: AssetBackend
    ) -> None:
        """A full cache drops its oldest insert and a warm mount reorders nothing."""
        discovery = AssetDiscovery(AssetProvider(file_backend, ()))

        def install(bound: int) -> tuple[BoundedCache, ...]:
            discovery._component_plan_cache = BoundedCache(bound)
            return (discovery._component_plan_cache,)

        infos = []
        for name in ("first", "second", "third"):
            directory = tmp_path / name
            directory.mkdir()
            infos.append(_component_at(directory, name, module=None))

        assert_bounded_by_insert_age(
            install,
            lambda info: discovery.discover_component_assets(info, AssetCollector()),
            infos,
            key_of=_component_key,
        )

    def test_a_simple_component_is_never_planned(
        self, file_backend: AssetBackend, simple_component: ComponentInfo
    ) -> None:
        discovery = AssetDiscovery(AssetProvider(file_backend, ()))
        collector = AssetCollector()
        discovery.discover_component_assets(simple_component, collector)
        discovery.discover_component_assets(simple_component, collector)
        assert collector.assets_in_slot("styles") == ()
        assert not discovery._component_plan_cache


class TestAssetDiscoveryComponentPlanFolders:
    """A component plan tracks the folder it read, however it spells it."""

    def test_a_folder_that_does_not_stat_is_recorded_as_nothing(
        self, tmp_path: Path, file_backend: AssetBackend
    ) -> None:
        """Nothing rather than a sentinel a pre-epoch mtime could collide with."""
        directory = tmp_path / "widget"
        info = component_info(directory)
        discovery = AssetDiscovery(AssetProvider(file_backend, ()))

        discovery.discover_component_assets(info, AssetCollector())

        plan = discovery._component_plan_cache[_component_key(info)]
        assert plan.directory_mtimes == ((directory.resolve(), None),)

    def test_a_component_without_a_template_resolves_its_folder_once(
        self, tmp_path: Path, file_backend: AssetBackend, monkeypatch
    ) -> None:
        """With no template the folder comes from the module path, derived once."""
        directory = tmp_path / "widget"
        directory.mkdir()
        module_path = directory / "component.py"
        module_path.write_text("")
        (directory / "component.css").write_text(".w{}")
        info = ComponentInfo(
            name="widget",
            scope_root=tmp_path,
            scope_relative="",
            template_path=None,
            module_path=module_path,
            is_simple=False,
        )
        resolved = directory.resolve()
        discovery = AssetDiscovery(AssetProvider(file_backend, ()))
        seen = record_path_calls(monkeypatch, "resolve", keep=lambda p: p == directory)

        collector = AssetCollector()
        discovery.discover_component_assets(info, collector)

        plan = discovery._component_plan_cache[_component_key(info)]
        assert seen == [directory]
        assert [folder for folder, _ in plan.directory_mtimes] == [resolved]
        assert [a.url for a in collector.assets_in_slot("styles")] == [
            "/static/next/components/widget.css"
        ]

    def test_a_plan_read_over_a_missing_folder_rebuilds_when_it_appears(
        self, tmp_path: Path, file_backend: AssetBackend
    ) -> None:
        directory = tmp_path / "widget"
        info = component_info(directory)
        discovery = AssetDiscovery(AssetProvider(file_backend, ()))
        with override_settings(DEBUG=True):
            discovery.discover_component_assets(info, AssetCollector())

            directory.mkdir()
            (directory / "component.css").write_text(".w{}")

            collector = AssetCollector()
            discovery.discover_component_assets(info, collector)
        assert [a.url for a in collector.assets_in_slot("styles")] == [
            "/static/next/components/widget.css"
        ]

    def test_a_folder_that_will_not_resolve_keeps_its_own_spelling(
        self, tmp_path: Path, file_backend: AssetBackend, monkeypatch
    ) -> None:
        """A folder that will not resolve is read under the name it was reached by.

        A render is no place to raise over the spelling of a directory.
        """
        real_dir = tmp_path / "widget"
        real_dir.mkdir()
        (real_dir / "component.css").write_text(".w{}")
        linked_dir = tmp_path / "linked"
        linked_dir.symlink_to(real_dir, target_is_directory=True)
        info = _component_at(linked_dir, "widget", module=None)
        discovery = AssetDiscovery(AssetProvider(file_backend, ()))
        resolve = Path.resolve

        def _refuse_the_folder(self: Path, **kwargs) -> Path:
            if self == linked_dir:
                msg = "the working directory is gone"
                raise OSError(msg)
            return resolve(self, **kwargs)

        monkeypatch.setattr(Path, "resolve", _refuse_the_folder)
        collector = AssetCollector()
        discovery.discover_component_assets(info, collector)

        plan = discovery._component_plan_cache[_component_key(info)]
        assert [directory for directory, _ in plan.directory_mtimes] == [linked_dir]
        assert [a.url for a in collector.assets_in_slot("styles")] == [
            "/static/next/components/widget.css"
        ]

    @pytest.mark.usefixtures("tick")
    def test_a_file_written_during_the_probe_shows_up_on_the_next_render(
        self, tmp_path: Path, file_backend: AssetBackend, monkeypatch
    ) -> None:
        directory = tmp_path / "widget"
        directory.mkdir()
        info = _component_at(directory, "widget", module=None)
        discovery = AssetDiscovery(AssetProvider(file_backend, ()))
        probe = asset_discovery.find_role_files
        rewrite_in_tick(directory)

        def _write_while_reading(
            folder: Path, *, logical_name: str, role: str, stems: StemRegistry
        ) -> list[object]:
            found = probe(folder, logical_name=logical_name, role=role, stems=stems)
            rewrite_in_tick(directory / "component.css", ".w{}", folder=True)
            return found

        with override_settings(DEBUG=True):
            monkeypatch.setattr(
                asset_discovery, "find_role_files", _write_while_reading
            )
            discovery.discover_component_assets(info, AssetCollector())
            monkeypatch.setattr(asset_discovery, "find_role_files", probe)
            collector = AssetCollector()
            discovery.discover_component_assets(info, collector)

        assert [a.url for a in collector.assets_in_slot("styles")] == [
            "/static/next/components/widget.css"
        ]

    @pytest.mark.parametrize(
        ("tick", "settled"),
        [(0, False), (RACY_MTIME_WINDOW_NS, True)],
        ids=["same-tick", "settled"],
        indirect=["tick"],
    )
    def test_a_snapshot_is_trusted_only_past_the_tick_of_the_folder(
        self, tmp_path: Path, file_backend: AssetBackend, tick, *, settled: bool
    ) -> None:
        directory = tmp_path / "widget"
        directory.mkdir()
        info = _component_at(directory, "widget", module=None)
        discovery = AssetDiscovery(AssetProvider(file_backend, ()))
        rewrite_in_tick(directory)

        with override_settings(DEBUG=True):
            discovery.discover_component_assets(info, AssetCollector())
            plan = discovery._component_plan_cache[_component_key(info)]

            ((path, recorded),) = plan.directory_mtimes
            assert path == directory.resolve()
            assert trusted(recorded) is settled
            assert (recorded == TICK_NS) is settled
            assert discovery._plan_stale(plan) is not settled

    def test_a_simple_info_does_not_read_the_composite_plan(
        self, tmp_path: Path, file_backend: AssetBackend
    ) -> None:
        directory = tmp_path / "widget"
        directory.mkdir()
        (directory / "component.css").write_text(".w{}")
        composite = _component_at(directory, "widget", module=None)
        simple = component_info(directory, is_simple=True)
        discovery = AssetDiscovery(AssetProvider(file_backend, ()))

        composite_collector = AssetCollector()
        discovery.discover_component_assets(composite, composite_collector)
        simple_collector = AssetCollector()
        discovery.discover_component_assets(simple, simple_collector)

        assert [a.url for a in composite_collector.assets_in_slot("styles")] == [
            "/static/next/components/widget.css"
        ]
        assert simple_collector.assets_in_slot("styles") == ()
        assert list(discovery._component_plan_cache) == [_component_key(composite)]


class TestAssetDiscoveryCacheSwitch:
    """`ASSET_DISCOVERY_CACHE` bypasses the plan caches without changing output."""

    @staticmethod
    def _discovery(
        backend: AssetBackend, roots: tuple[Path, ...] = ()
    ) -> AssetDiscovery:
        """Build a discovery instance the way the static manager does."""
        return AssetDiscovery(AssetProvider(backend, roots))

    def test_the_default_caches_plans(self, file_backend: AssetBackend) -> None:
        """A project that sets nothing keeps the planning cache."""
        assert self._discovery(file_backend)._cache_plans is True

    def test_turning_the_key_off_reaches_the_instance(
        self, file_backend: AssetBackend
    ) -> None:
        """The switch is read when the discovery is built, not per render."""
        with override_settings(NEXT_FRAMEWORK={"ASSET_DISCOVERY_CACHE": False}):
            discovery = self._discovery(file_backend)
        assert discovery._cache_plans is False

    def test_an_instance_built_before_the_override_keeps_its_answer(
        self, file_backend: AssetBackend
    ) -> None:
        """A live discovery never rereads the key, so a render does no lookup."""
        discovery = self._discovery(file_backend)
        with override_settings(NEXT_FRAMEWORK={"ASSET_DISCOVERY_CACHE": False}):
            assert discovery._cache_plans is True

    def test_an_uncached_page_render_stores_no_plan(self, tmp_path: Path) -> None:
        """Nothing accumulates in the page plan cache while the key is off."""
        page_path = _tree_with_every_asset_shape(tmp_path)
        with override_settings(NEXT_FRAMEWORK={"ASSET_DISCOVERY_CACHE": False}):
            discovery = self._discovery(RecordingAssetBackend(), (tmp_path.resolve(),))
        for _ in range(3):
            discovery.discover_page_assets(page_path, AssetCollector())
        assert not discovery._page_plan_cache

    def test_an_uncached_page_render_walks_the_disk_every_time(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """Every render probes the role directories again, which is the whole cost."""
        page_path = _tree_with_every_asset_shape(tmp_path)
        with override_settings(NEXT_FRAMEWORK={"ASSET_DISCOVERY_CACHE": False}):
            discovery = self._discovery(RecordingAssetBackend(), (tmp_path.resolve(),))
        probes = _probe_counter(discovery, monkeypatch)
        reads = _module_list_counter(discovery, monkeypatch)

        for _ in range(3):
            discovery.discover_page_assets(page_path, AssetCollector())

        assert len(probes) == 9
        assert len(reads) == 3

    def test_an_uncached_component_render_stores_no_plan(
        self, composite_component: ComponentInfo
    ) -> None:
        """Nothing accumulates in the component plan cache while the key is off."""
        with override_settings(NEXT_FRAMEWORK={"ASSET_DISCOVERY_CACHE": False}):
            discovery = self._discovery(RecordingAssetBackend())
        for _ in range(3):
            discovery.discover_component_assets(composite_component, AssetCollector())
        assert not discovery._component_plan_cache

    def test_fifty_uncached_instances_probe_the_folder_each_time(
        self, composite_component: ComponentInfo, monkeypatch
    ) -> None:
        """Each instance walks the component folder again with the key off."""
        with override_settings(NEXT_FRAMEWORK={"ASSET_DISCOVERY_CACHE": False}):
            discovery = self._discovery(RecordingAssetBackend())
        probes = _probe_counter(discovery, monkeypatch)

        collector = AssetCollector()
        for _ in range(50):
            discovery.discover_component_assets(composite_component, collector)

        assert len(probes) == 50

    def test_a_simple_component_is_still_skipped(
        self, simple_component: ComponentInfo, monkeypatch
    ) -> None:
        """The folderless early return sits ahead of the switch either way."""
        with override_settings(NEXT_FRAMEWORK={"ASSET_DISCOVERY_CACHE": False}):
            discovery = self._discovery(RecordingAssetBackend())
        probes = _probe_counter(discovery, monkeypatch)

        discovery.discover_component_assets(simple_component, AssetCollector())

        assert probes == []


class TestAssetDiscoveryCacheSwitchAgrees:
    """Both settings of the key produce the same assets, only at a different cost."""

    @staticmethod
    def _collect_page(
        page_path: Path, roots: tuple[Path, ...], *, cache: bool, renders: int
    ) -> tuple[list[tuple[str, str, str, str | None]], list[tuple[str, str, str]]]:
        """Discover one page `renders` times and report the assets and backend calls."""
        backend = RecordingAssetBackend()
        with override_settings(NEXT_FRAMEWORK={"ASSET_DISCOVERY_CACHE": cache}):
            discovery = AssetDiscovery(AssetProvider(backend, roots))
        collector = AssetCollector()
        for _ in range(renders):
            discovery.discover_page_assets(page_path, collector)
        return _asset_fields(collector), list(backend.calls)

    @staticmethod
    def _collect_component(
        info: ComponentInfo, *, cache: bool, renders: int
    ) -> tuple[list[tuple[str, str, str, str | None]], list[tuple[str, str, str]]]:
        """Discover one component `renders` times and report assets and calls."""
        backend = RecordingAssetBackend()
        with override_settings(NEXT_FRAMEWORK={"ASSET_DISCOVERY_CACHE": cache}):
            discovery = AssetDiscovery(AssetProvider(backend, ()))
        collector = AssetCollector()
        for _ in range(renders):
            discovery.discover_component_assets(info, collector)
        return _asset_fields(collector), list(backend.calls)

    @pytest.mark.parametrize("renders", [1, 3], ids=["cold", "warm"])
    def test_a_page_yields_the_same_assets_either_way(
        self, tmp_path: Path, renders: int
    ) -> None:
        """A page tree with every asset shape agrees asset for asset."""
        page_path = _tree_with_every_asset_shape(tmp_path)
        roots = (tmp_path.resolve(),)

        cached_assets, cached_calls = self._collect_page(
            page_path, roots, cache=True, renders=renders
        )
        uncached_assets, uncached_calls = self._collect_page(
            page_path, roots, cache=False, renders=renders
        )

        assert uncached_assets == cached_assets
        assert uncached_calls == cached_calls
        assert cached_assets != []

    @pytest.mark.parametrize("renders", [1, 3], ids=["cold", "warm"])
    def test_a_component_yields_the_same_assets_either_way(
        self, composite_component: ComponentInfo, renders: int
    ) -> None:
        """A composite component agrees asset for asset and call for call."""
        cached_assets, cached_calls = self._collect_component(
            composite_component, cache=True, renders=renders
        )
        uncached_assets, uncached_calls = self._collect_component(
            composite_component, cache=False, renders=renders
        )

        assert uncached_assets == cached_assets
        assert uncached_calls == cached_calls
        assert cached_assets != []

    def test_a_page_outside_every_tree_agrees_too(self, tmp_path: Path) -> None:
        """The unbounded-walk branch answers the same with the cache off."""
        page_dir = tmp_path / "loose"
        page_dir.mkdir()
        (page_dir / "layout.djx").write_text("")
        (page_dir / "layout.css").write_text("body{}")
        (page_dir / "template.js").write_text("/* js */")
        page_path = page_dir / "page.py"
        page_path.write_text("")

        cached_assets, _ = self._collect_page(page_path, (), cache=True, renders=2)
        uncached_assets, _ = self._collect_page(page_path, (), cache=False, renders=2)

        assert uncached_assets == cached_assets
        assert cached_assets != []

    def test_an_asset_added_later_is_seen_without_the_cache(
        self, tmp_path: Path
    ) -> None:
        """Off DEBUG the cached plan hides a late file and the bypass does not."""
        (tmp_path / "template.js").write_text("/* js */")
        page_path = tmp_path / "page.py"
        page_path.write_text("")
        roots = (tmp_path.resolve(),)

        with override_settings(NEXT_FRAMEWORK={"ASSET_DISCOVERY_CACHE": False}):
            uncached = AssetDiscovery(AssetProvider(RecordingAssetBackend(), roots))
        cached = AssetDiscovery(AssetProvider(RecordingAssetBackend(), roots))

        for discovery in (cached, uncached):
            discovery.discover_page_assets(page_path, AssetCollector())

        (tmp_path / "template.css").write_text("body{}")

        cached_second = AssetCollector()
        uncached_second = AssetCollector()
        with override_settings(DEBUG=False):
            cached.discover_page_assets(page_path, cached_second)
            uncached.discover_page_assets(page_path, uncached_second)

        assert cached_second.assets_in_slot("styles") == ()
        assert [a.url for a in uncached_second.assets_in_slot("styles")] == [
            "/static/next/site/index.css"
        ]


class TestAssetDiscoveryErrorHandling:
    def test_warning_logged_on_value_error(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        (tmp_path / "template.css").write_text("")
        page_path = tmp_path / "page.djx"
        page_path.write_text("")

        provider = AssetProvider(_FailingBackend(), (tmp_path.resolve(),))
        discovery = AssetDiscovery(provider)

        collector = AssetCollector()
        with caplog.at_level("WARNING", logger="next.assets.discovery"):
            discovery.discover_page_assets(page_path, collector)

        assert collector.assets_in_slot("styles") == ()
        assert any("Failed to register asset" in r.getMessage() for r in caplog.records)


class TestAssetDiscoveryCustomStems:
    def test_custom_template_stem_is_picked_up(
        self, tmp_path: Path, file_backend: AssetBackend
    ) -> None:
        stems = StemRegistry()
        stems.register("template", "page")
        (tmp_path / "page.css").write_text("")
        page_path = tmp_path / "page.djx"
        page_path.write_text("")

        provider = AssetProvider(file_backend, (tmp_path.resolve(),))
        discovery = AssetDiscovery(provider, stems=stems)

        collector = AssetCollector()
        discovery.discover_page_assets(page_path, collector)
        assert [a.url for a in collector.assets_in_slot("styles")] == [
            "/static/next/site/index.css"
        ]


class TestAssetDiscoveryModuleListNames:
    """A name in a module list is resolved the same way as a co-located file."""

    def test_a_bare_name_reaches_the_collector_as_a_public_url(
        self, tmp_path: Path
    ) -> None:
        page_path = page_naming_one_style(tmp_path)
        discovery = AssetDiscovery(
            AssetProvider(StaticFilesBackend(), (tmp_path.resolve(),))
        )

        collector = AssetCollector()
        with static_names_resolved_by({"css/x.css": "/static/css/x.css"}):
            discovery.discover_page_assets(page_path, collector)
        assert [a.url for a in collector.assets_in_slot("styles")] == [
            "/static/css/x.css"
        ]

    def test_the_plan_keeps_the_resolved_asset(self, tmp_path: Path) -> None:
        page_path = page_naming_one_style(tmp_path)
        discovery = AssetDiscovery(
            AssetProvider(StaticFilesBackend(), (tmp_path.resolve(),))
        )

        with static_names_resolved_by({"css/x.css": "/static/css/x.css"}):
            discovery.discover_page_assets(page_path, AssetCollector())
        assert discovery._page_plan_cache[page_path].module_assets == (
            CollectedAsset(url="/static/css/x.css", kind="css"),
        )

    def test_the_backend_is_asked_once_per_plan(self, tmp_path: Path) -> None:
        page_path = page_naming_one_style(tmp_path)
        backend = _CountingResolveBackend()
        discovery = AssetDiscovery(AssetProvider(backend, (tmp_path.resolve(),)))

        discovery.discover_page_assets(page_path, AssetCollector())
        warm = AssetCollector()
        discovery.discover_page_assets(page_path, warm)

        assert backend.resolved == ["css/x.css"]
        assert [a.url for a in warm.assets_in_slot("styles")] == ["/resolved/css/x.css"]

    def test_the_kind_is_read_from_the_authored_suffix(self, tmp_path: Path) -> None:
        page_path = page_naming_one_style(tmp_path)
        discovery = AssetDiscovery(
            AssetProvider(StaticFilesBackend(), (tmp_path.resolve(),))
        )

        collector = AssetCollector()
        with static_names_resolved_by({"css/x.css": "/static/css/x.4f2a1b"}):
            discovery.discover_page_assets(page_path, collector)
        assert [a.kind for a in collector.assets_in_slot("styles")] == ["css"]

    def test_a_manifest_miss_leaves_the_render(self, tmp_path: Path) -> None:
        page_path = page_naming_one_style(tmp_path)
        discovery = AssetDiscovery(
            AssetProvider(StaticFilesBackend(), (tmp_path.resolve(),))
        )

        with static_names_resolved_by({}), pytest.raises(AssetNotFoundError) as excinfo:
            discovery.discover_page_assets(page_path, AssetCollector())
        assert excinfo.value.path == "css/x.css"

    @pytest.mark.parametrize(
        "error", [OSError, ValueError], ids=["oserror", "valueerror"]
    )
    def test_a_backend_leaking_a_raw_error_drops_the_asset(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture, error: type[Exception]
    ) -> None:
        page_path = page_naming_one_style(tmp_path)
        discovery = AssetDiscovery(
            AssetProvider(_LeakingResolveBackend(error), (tmp_path.resolve(),))
        )

        collector = AssetCollector()
        with caplog.at_level("WARNING", logger="next.assets.discovery"):
            discovery.discover_page_assets(page_path, collector)

        (record,) = [
            r
            for r in caplog.records
            if "Failed to resolve module asset 'css/x.css'" in r.getMessage()
        ]
        assert collector.assets_in_slot("styles") == ()
        assert record.reference == "css/x.css"
        assert record.kind == "css"


def _layout_with_style(directory: Path, source: str = "") -> Path:
    """Write a `layout.djx` beside a `layout.css` and return the layout."""
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "layout.css").write_text("body{}")
    layout = directory / "layout.djx"
    layout.write_text(source)
    return layout


def _style_urls(discovery: AssetDiscovery, page_path: Path) -> list[str]:
    collector = AssetCollector()
    discovery.discover_page_assets(page_path, collector)
    return [asset.url for asset in collector.assets_in_slot("styles")]


class TestAssetDiscoveryRootLayoutCut:
    """The layouts a page is wrapped in are the ones that contribute assets."""

    @staticmethod
    def _embedded_page(root: Path, *, marker: bool = True) -> Path:
        _layout_with_style(root)
        _layout_with_style(root / "embed", ROOT_MARKER if marker else "")
        page_path = root / "embed" / "x" / "page.djx"
        page_path.parent.mkdir()
        page_path.write_text("")
        return page_path

    def test_a_layout_cut_by_a_root_marker_contributes_no_asset(
        self, tmp_path: Path, file_backend: AssetBackend
    ) -> None:
        root = tmp_path.resolve()
        page_path = self._embedded_page(root)
        discovery = AssetDiscovery(AssetProvider(file_backend, (root,)))

        assert _style_urls(discovery, page_path) == [
            "/static/next/site/embed/layout.css"
        ]

    def test_without_a_marker_both_layouts_contribute_outermost_first(
        self, tmp_path: Path, file_backend: AssetBackend
    ) -> None:
        root = tmp_path.resolve()
        page_path = self._embedded_page(root, marker=False)
        discovery = AssetDiscovery(AssetProvider(file_backend, (root,)))

        assert _style_urls(discovery, page_path) == [
            "/static/next/site/layout.css",
            "/static/next/site/embed/layout.css",
        ]

    def test_a_layout_above_every_root_contributes_no_asset(
        self, tmp_path: Path, file_backend: AssetBackend
    ) -> None:
        root = tmp_path.resolve() / "site" / "pages"
        _layout_with_style(root.parent)
        _layout_with_style(root)
        page_path = root / "page.djx"
        page_path.write_text("")
        discovery = AssetDiscovery(AssetProvider(file_backend, ((root, "site/pages"),)))

        assert _style_urls(discovery, page_path) == [
            "/static/next/site/pages/layout.css"
        ]

    def test_a_dirs_root_layout_reaches_an_app_page_under_its_own_key(
        self, tmp_path: Path, file_backend: AssetBackend
    ) -> None:
        base = tmp_path.resolve()
        app_pages = base / "blog" / "pages"
        shared = base / "next-site"
        _layout_with_style(shared)
        (app_pages / "about").mkdir(parents=True)
        (app_pages / "about" / "template.css").write_text("body{}")
        page_path = app_pages / "about" / "page.djx"
        page_path.write_text("")
        provider = AssetProvider(
            file_backend, ((app_pages, "blog/pages"), (shared, "site"))
        )
        config = [file_router_config_entry(dirs=[shared])]

        with override_settings(NEXT_FRAMEWORK={"PAGE_BACKENDS": config}):
            urls = _style_urls(AssetDiscovery(provider), page_path)

        assert urls == [
            "/static/next/site/layout.css",
            "/static/next/blog/pages/about.css",
        ]

    @pytest.mark.usefixtures("watched_template_edits")
    def test_a_style_added_beside_a_dirs_root_layout_makes_the_plan_stale(
        self, tmp_path: Path, file_backend: AssetBackend
    ) -> None:
        base = tmp_path.resolve()
        app_pages = base / "blog" / "pages"
        shared = base / "next-site"
        shared.mkdir()
        (shared / "layout.djx").write_text("{% template %}")
        app_pages.mkdir(parents=True)
        page_path = app_pages / "page.djx"
        page_path.write_text("")
        provider = AssetProvider(
            file_backend, ((app_pages, "blog/pages"), (shared, "site"))
        )
        config = [file_router_config_entry(dirs=[shared])]
        discovery = AssetDiscovery(provider)

        with override_settings(NEXT_FRAMEWORK={"PAGE_BACKENDS": config}):
            assert _style_urls(discovery, page_path) == []
            (shared / "layout.css").write_text("body{}")
            _bump(shared)

            assert _style_urls(discovery, page_path) == ["/static/next/site/layout.css"]

    @pytest.mark.usefixtures("watched_template_edits")
    def test_a_style_added_beside_a_layout_between_nested_roots_shows(
        self, tmp_path: Path, file_backend: AssetBackend
    ) -> None:
        outer = tmp_path.resolve() / "site"
        inner = outer / "section" / "admin"
        inner.mkdir(parents=True)
        (outer / "section" / "layout.djx").write_text("{% template %}")
        page_path = inner / "page.djx"
        page_path.write_text("")
        discovery = AssetDiscovery(
            AssetProvider(file_backend, ((outer, "site"), (inner, "admin")))
        )
        assert _style_urls(discovery, page_path) == []

        (outer / "section" / "layout.css").write_text("body{}")
        _bump(outer / "section")

        assert _style_urls(discovery, page_path) == [
            "/static/next/site/section/layout.css"
        ]

    def test_a_page_outside_every_root_keeps_the_fallback_names(
        self, tmp_path: Path, file_backend: AssetBackend
    ) -> None:
        root = tmp_path.resolve()
        _layout_with_style(root / "section")
        page_path = root / "section" / "page.djx"
        page_path.write_text("")
        discovery = AssetDiscovery(AssetProvider(file_backend, ()))

        assert _style_urls(discovery, page_path) == ["/static/next/section/layout.css"]

    @pytest.mark.usefixtures("watched_template_edits")
    def test_toggling_a_marker_in_a_chain_layout_makes_the_plan_stale(
        self, tmp_path: Path, file_backend: AssetBackend
    ) -> None:
        root = tmp_path.resolve()
        page_path = self._embedded_page(root, marker=False)
        discovery = AssetDiscovery(AssetProvider(file_backend, (root,)))
        assert len(_style_urls(discovery, page_path)) == 2

        touch_later(root / "embed" / "layout.djx", ROOT_MARKER)

        assert _style_urls(discovery, page_path) == [
            "/static/next/site/embed/layout.css"
        ]

    @pytest.mark.usefixtures("watched_template_edits")
    def test_an_edit_above_the_cut_keeps_the_plan_fresh(
        self, tmp_path: Path, file_backend: AssetBackend
    ) -> None:
        root = tmp_path.resolve()
        page_path = self._embedded_page(root)
        discovery = AssetDiscovery(AssetProvider(file_backend, (root,)))
        _style_urls(discovery, page_path)
        held = discovery._page_plan_cache[page_path]

        touch_later(root / "layout.djx", "<p>edited</p>")
        _style_urls(discovery, page_path)

        assert discovery._page_plan_cache[page_path] is held

    @pytest.mark.usefixtures("watched_template_edits")
    def test_the_plan_records_the_mtime_of_each_chain_layout(
        self, tmp_path: Path, file_backend: AssetBackend
    ) -> None:
        root = tmp_path.resolve()
        page_path = self._embedded_page(root)
        discovery = AssetDiscovery(AssetProvider(file_backend, (root,)))
        _style_urls(discovery, page_path)

        plan = discovery._page_plan_cache[page_path]

        assert [path for path, _mtime in plan.file_mtimes] == [
            root / "embed" / "layout.djx"
        ]


def _scoped_component(
    root: Path, scope: str, name: str = "card", *, css: str = ""
) -> ComponentInfo:
    """Write a composite component under `root/scope/_components` with a stylesheet."""
    folder = (
        root / scope / "_components" / name if scope else root / "_components" / name
    )
    folder.mkdir(parents=True)
    template = folder / "component.djx"
    template.write_text("<div/>")
    (folder / "component.css").write_text(css)
    return ComponentInfo(
        name=name,
        scope_root=root,
        scope_relative=scope,
        template_path=template,
        module_path=None,
        is_simple=False,
    )


class TestPathResolverLogicalNameForComponent:
    """A component is named by its tree key and scope, a global one by name alone."""

    def test_a_scoped_component_carries_key_and_scope(self, tmp_path: Path) -> None:
        root = tmp_path.resolve()
        resolver = PathResolver(lambda: ((root, "site"),))
        info = _scoped_component(root, "blog")
        assert resolver.logical_name_for_component(info) == "components/site/blog/card"

    def test_a_root_scope_component_carries_the_key(self, tmp_path: Path) -> None:
        root = tmp_path.resolve()
        resolver = PathResolver(lambda: ((root, "site"),))
        info = _scoped_component(root, "")
        assert resolver.logical_name_for_component(info) == "components/site/card"

    def test_a_keyless_tree_leaves_the_key_out(self, tmp_path: Path) -> None:
        root = tmp_path.resolve()
        resolver = PathResolver(lambda: ((root, None),))
        info = _scoped_component(root, "blog")
        assert resolver.logical_name_for_component(info) == "components/blog/card"

    def test_a_global_component_is_named_by_name(self, tmp_path: Path) -> None:
        resolver = PathResolver(lambda: ())
        info = _scoped_component(tmp_path, "")
        assert resolver.logical_name_for_component(info) == "components/card"


class TestScopedComponentAssets:
    """Two components of one name in two scopes register their own assets."""

    def test_each_scope_registers_its_own_name(
        self, tmp_path: Path, file_backend: RecordingAssetBackend
    ) -> None:
        root = tmp_path.resolve()
        discovery = AssetDiscovery(AssetProvider(file_backend, (root,)))
        blog = _scoped_component(root, "blog")
        shop = _scoped_component(root, "shop")

        discovery.discover_component_assets(blog, AssetCollector())
        discovery.discover_component_assets(shop, AssetCollector())

        assert file_backend.calls == [
            (f"components/{TEST_ROOT_KEY}/blog/card", "css"),
            (f"components/{TEST_ROOT_KEY}/shop/card", "css"),
        ]

    def test_a_keyless_tree_registers_without_the_key(
        self, tmp_path: Path, file_backend: RecordingAssetBackend
    ) -> None:
        root = tmp_path.resolve()
        discovery = AssetDiscovery(AssetProvider(file_backend, ((root, None),)))
        discovery.discover_component_assets(
            _scoped_component(root, "blog"), AssetCollector()
        )
        assert file_backend.calls == [("components/blog/card", "css")]


class TestAssetUnresolvedSignal:
    """A reference the backend cannot answer is announced with its error."""

    def test_a_file_the_backend_refuses_is_announced(self, tmp_path: Path) -> None:
        backend = mock.Mock()
        backend.register_file.side_effect = ValueError("refused")
        discovery = AssetDiscovery(AssetProvider(backend, (tmp_path.resolve(),)))
        info = _scoped_component(tmp_path.resolve(), "blog")
        with capture_signals(asset_unresolved) as recorder:
            discovery.discover_component_assets(info, AssetCollector())
        event = recorder.first_for(asset_unresolved)
        assert event.sender is AssetDiscovery
        assert event.kwargs["kind"] == "css"
        assert event.kwargs["reference"].endswith("component.css")
        assert isinstance(event.kwargs["error"], ValueError)

    def test_a_module_reference_the_backend_refuses_is_announced(self) -> None:
        backend = mock.Mock()
        backend.resolve_url.side_effect = OSError("gone")
        discovery = AssetDiscovery(AssetProvider(backend))
        with capture_signals(asset_unresolved) as recorder:
            assert discovery._module_asset("/static/a.css", "styles") is None
        event = recorder.first_for(asset_unresolved)
        assert event.kwargs["reference"] == "/static/a.css"
        assert isinstance(event.kwargs["error"], OSError)
