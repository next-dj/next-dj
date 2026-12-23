from __future__ import annotations

import logging
import os
from contextlib import contextmanager
from datetime import UTC
from io import StringIO
from pathlib import Path
from typing import TYPE_CHECKING
from unittest import mock

import pytest
from django.contrib.staticfiles.finders import AppDirectoriesFinder, get_finders
from django.core.management import call_command
from django.test import override_settings

from next.assets import AssetCollector, AssetDiscovery, NextStaticFilesFinder
from next.assets.discovery import default_stems
from next.assets.finders import (
    SCAN_SETTLE_SECONDS,
    _MappedSourceStorage,
    _scan_directories,
    _ScanRoots,
    scan_colocated_assets,
)
from next.assets.signals import asset_unresolved
from next.components import ComponentInfo
from next.conf import next_framework_settings
from next.stamps import RACY_MTIME_WINDOW_NS, trusted
from next.testing import ManualClock, capture_signals
from tests.support import (
    NESTED_ROOT_CASES,
    TEMPLATE_AND_COMPONENT_SOURCES,
    TEST_ROOT_KEY,
    TICK_NS,
    AssetProvider,
    MalformedRootsRouter,
    NestedRootCase,
    RaisingRootsRouter,
    WatchSourcesCase,
    file_router_config_entry,
    patched_watch_sources,
    restored_asset_registries,
    rewrite_in_tick,
)
from tests.support.logs import logged


if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterable, Iterator

    from next.assets import AssetBackend
    from next.testing import SignalEvent


_TEMPLATE_AND_LAYOUT = WatchSourcesCase(
    templates=("about/template.djx",), layouts=("layout.djx",)
)
_TEMPLATE_ONLY = WatchSourcesCase(templates=("about/template.djx",))
_NOTHING_WATCHED = WatchSourcesCase()
_UNROOTED_TEMPLATE = WatchSourcesCase(rooted=False, templates=("about/template.djx",))
# Two sources of one component folder, which is what makes the walk skip the second.
_ONE_COMPONENT_FOLDER_TWICE = WatchSourcesCase(
    components=("_components/widget/component.py", "_components/widget/component.djx")
)


@pytest.fixture()
def pages_tree(tmp_path: Path) -> Path:
    """Build a minimal page tree with template + layout + colocated assets."""
    (tmp_path / "layout.djx").write_text("")
    (tmp_path / "layout.css").write_text("")
    (tmp_path / "layout.js").write_text("")
    about = tmp_path / "about"
    about.mkdir()
    (about / "template.djx").write_text("")
    (about / "template.css").write_text("")
    (about / "template.js").write_text("")
    return tmp_path


@pytest.fixture()
def watched_tree(request: pytest.FixtureRequest, pages_tree: Path) -> Iterator[Path]:
    """Patch the four watch seams the row names, template-only without one."""
    sources: WatchSourcesCase = getattr(request, "param", _TEMPLATE_ONLY)
    with patched_watch_sources(
        pages=[pages_tree] if sources.rooted else [],
        templates={pages_tree / rel for rel in sources.templates},
        layouts={pages_tree / rel for rel in sources.layouts},
        components={pages_tree / rel for rel in sources.components},
    ):
        yield pages_tree


class TestDiscoverColocatedAssets:
    @pytest.mark.parametrize(
        "watched_tree", [_TEMPLATE_AND_LAYOUT], indirect=["watched_tree"]
    )
    def test_picks_up_template_and_layout_assets(self, watched_tree: Path) -> None:
        mapping = scan_colocated_assets().mapping

        assert "next/site/about.css" in mapping
        assert "next/site/about.js" in mapping
        assert "next/site/layout.css" in mapping
        assert "next/site/layout.js" in mapping
        assert mapping["next/site/about.css"] == (
            (watched_tree / "about" / "template.css").resolve()
        )

    def test_a_symlinked_asset_is_named_by_its_target(self, watched_tree: Path) -> None:
        """Request-time discovery spells the target, so the finder has to agree."""
        target = watched_tree / "shared.css"
        target.write_text("body{}")
        link = watched_tree / "about" / "template.css"
        link.unlink()
        link.symlink_to(target)

        mapping = scan_colocated_assets().mapping

        assert mapping["next/site/about.css"] == target.resolve()

    @pytest.mark.parametrize(
        "watched_tree", [_UNROOTED_TEMPLATE], indirect=["watched_tree"]
    )
    def test_missing_page_root_is_skipped(self, watched_tree: Path) -> None:
        assert (watched_tree / "about" / "template.css").exists()
        assert scan_colocated_assets().mapping == {}

    @pytest.mark.parametrize(
        "watched_tree", [TEMPLATE_AND_COMPONENT_SOURCES], indirect=["watched_tree"]
    )
    def test_a_component_folder_contributes_its_colocated_assets(
        self, watched_tree: Path
    ) -> None:
        """The logical name is the folder, while the probed stem stays `component`."""
        mapping = scan_colocated_assets().mapping

        assert mapping["next/components/site/widget.css"] == (
            (watched_tree / "_components" / "widget" / "component.css").resolve()
        )
        assert "next/site/about.css" in mapping

    @pytest.mark.parametrize(
        "watched_tree", [_ONE_COMPONENT_FOLDER_TWICE], indirect=["watched_tree"]
    )
    def test_a_component_folder_named_twice_is_scanned_once(
        self, watched_tree: Path
    ) -> None:
        """Two sources of one folder answer one logical name, not a duplicate scan."""
        mapping = scan_colocated_assets().mapping

        assert [name for name in mapping if name.startswith("next/components/")] == [
            "next/components/site/widget.css"
        ]
        assert mapping["next/components/site/widget.css"] == (
            (watched_tree / "_components" / "widget" / "component.css").resolve()
        )


class TestNextStaticFilesFinderFind:
    def test_find_returns_path_for_known_asset(self, watched_tree: Path) -> None:
        result = NextStaticFilesFinder().find("next/site/about.css")

        assert result == str((watched_tree / "about" / "template.css").resolve())

    @pytest.mark.parametrize(
        "watched_tree", [_NOTHING_WATCHED], indirect=["watched_tree"]
    )
    def test_find_answers_an_empty_list_for_an_unknown_asset(
        self, watched_tree: Path
    ) -> None:
        assert NextStaticFilesFinder().find("next/missing.css") == []

    def test_find_all_returns_list(self, watched_tree: Path) -> None:
        found = NextStaticFilesFinder().find("next/site/about.css", find_all=True)

        assert found == [str((watched_tree / "about" / "template.css").resolve())]


class TestNextStaticFilesFinderList:
    @pytest.mark.parametrize(
        "watched_tree", [_TEMPLATE_AND_LAYOUT], indirect=["watched_tree"]
    )
    def test_list_yields_all_discovered_assets(self, watched_tree: Path) -> None:
        items = dict(NextStaticFilesFinder().list(ignore_patterns=None))

        assert set(items) == {
            "next/site/about.css",
            "next/site/about.js",
            "next/site/layout.css",
            "next/site/layout.js",
        }
        storage = items["next/site/about.css"]
        assert storage.path("next/site/about.css") == str(
            (watched_tree / "about" / "template.css").resolve()
        )

    def test_list_respects_ignore_patterns(self, watched_tree: Path) -> None:
        items = dict(NextStaticFilesFinder().list(ignore_patterns=["*.js"]))

        assert set(items) == {"next/site/about.css"}


class TestScanDirectorySnapshot:
    """What the snapshot records, tree by tree."""

    def test_a_tree_that_does_not_stat_is_recorded_as_none(
        self, tmp_path: Path
    ) -> None:
        missing = tmp_path / "gone"

        assert _scan_directories(_ScanRoots(((missing, None),), ())) == (
            (missing, None),
        )

    @pytest.mark.parametrize(
        ("tick", "settled"),
        [(0, False), (RACY_MTIME_WINDOW_NS, True)],
        ids=["same-tick", "settled"],
        indirect=["tick"],
    )
    def test_a_tree_in_the_tick_of_the_snapshot_is_not_trusted(
        self, tmp_path: Path, tick: list[int], *, settled: bool
    ) -> None:
        """A folder written in the tick the scan shares rebuilds the next lookup."""
        rewrite_in_tick(tmp_path)

        ((path, recorded),) = _scan_directories(_ScanRoots(((tmp_path, None),), ()))

        assert path == tmp_path
        assert trusted(recorded) is settled
        assert (recorded == TICK_NS) is settled

    def test_a_root_that_holds_no_directory_ends_the_walk(self, tmp_path: Path) -> None:
        leaf = tmp_path / "notes.txt"
        leaf.write_text("")

        recorded = _scan_directories(_ScanRoots((), (leaf,)))

        assert [path for path, _ in recorded] == [leaf]

    def test_a_tree_reached_twice_is_recorded_once(self, tmp_path: Path) -> None:
        """A page tree a components `DIRS` names again is no reason to stat twice."""
        (tmp_path / "inner").mkdir()

        walked = [
            path
            for path, _ in _scan_directories(
                _ScanRoots(((tmp_path, None),), (tmp_path,))
            )
        ]

        assert walked.count(tmp_path) == 1
        assert walked.count(tmp_path / "inner") == 1

    def test_a_tree_that_never_stats_is_recorded_once(self, tmp_path: Path) -> None:
        missing = tmp_path / "gone"

        recorded = _scan_directories(_ScanRoots(((missing, None),), (missing,)))

        assert recorded == ((missing, None),)

    def test_a_symlinked_tree_is_recorded_but_descended_once(
        self, tmp_path: Path
    ) -> None:
        """Two spellings of one tree are two snapshot entries and one walk."""
        real = tmp_path / "real"
        real.mkdir()
        (real / "inner").mkdir()
        link = tmp_path / "link"
        link.symlink_to(real)

        walked = [
            path
            for path, _ in _scan_directories(
                _ScanRoots(((real, None), (link, None)), ())
            )
        ]

        assert walked == [link, link / "inner", real]

    def test_a_component_tree_is_recorded_one_level_deep(self, tmp_path: Path) -> None:
        """A component sits right in its root, so nothing below its folder is read."""
        (tmp_path / "card" / "parts").mkdir(parents=True)
        (tmp_path / ".venv" / "lib").mkdir(parents=True)

        walked = {path for path, _ in _scan_directories(_ScanRoots((), (tmp_path,)))}

        assert walked == {tmp_path, tmp_path / "card", tmp_path / ".venv"}

    def test_a_bytecode_cache_alone_stays_out(self, tmp_path: Path) -> None:
        for name in ("__pycache__", ".well-known", "about"):
            (tmp_path / name).mkdir()

        walked = {
            path for path, _ in _scan_directories(_ScanRoots(((tmp_path, None),), ()))
        }

        assert walked == {tmp_path, tmp_path / ".well-known", tmp_path / "about"}


class TestFinderFreshness:
    """The held answer is rebuilt when what it was read from moves, and not before."""

    @contextmanager
    def _counted_scan(self) -> Generator[mock.MagicMock]:
        with mock.patch(
            "next.assets.finders.scan_colocated_assets", wraps=scan_colocated_assets
        ) as scan:
            yield scan

    @staticmethod
    def _move_mtime(directory: Path) -> None:
        """Push the directory mtime forward, past any filesystem granularity."""
        moved = directory.stat().st_mtime + 10
        os.utime(directory, (moved, moved))

    @pytest.mark.usefixtures("watched_tree")
    def test_an_unmoved_tree_is_walked_once(self) -> None:
        finder = NextStaticFilesFinder()
        with override_settings(DEBUG=True), self._counted_scan() as scan:
            finder.find("next/site/about.css")
            finder.find("next/site/about.js")
            list(finder.list(None))

        assert scan.call_count == 1

    def test_an_asset_that_appeared_is_found(self, watched_tree: Path) -> None:
        asset = watched_tree / "about" / "template.js"
        asset.unlink()
        with override_settings(DEBUG=True), ManualClock() as clock:
            finder = NextStaticFilesFinder()
            assert finder.find("next/site/about.js") == []

            asset.write_text("//")
            self._move_mtime(asset.parent)
            clock.advance(SCAN_SETTLE_SECONDS)

            assert finder.find("next/site/about.js") == str(asset.resolve())

    def test_an_asset_that_appeared_in_a_dot_directory_is_found(
        self, pages_tree: Path
    ) -> None:
        template = pages_tree / ".well-known" / "template.djx"
        template.parent.mkdir()
        template.write_text("")
        with (
            patched_watch_sources(pages=[pages_tree], templates={template}),
            override_settings(DEBUG=True),
            ManualClock() as clock,
        ):
            finder = NextStaticFilesFinder()
            assert finder.find("next/site/.well-known.js") == []

            asset = template.with_name("template.js")
            asset.write_text("//")
            self._move_mtime(asset.parent)
            clock.advance(SCAN_SETTLE_SECONDS)

            assert finder.find("next/site/.well-known.js") == str(asset.resolve())

    def test_a_lookup_inside_the_settle_window_walks_no_tree(
        self, watched_tree: Path
    ) -> None:
        """A burst of lookups trusts the walk it started with, so an edit waits."""
        asset = watched_tree / "about" / "template.js"
        asset.unlink()
        with override_settings(DEBUG=True), ManualClock() as clock:
            finder = NextStaticFilesFinder()
            assert finder.find("next/site/about.js") == []

            asset.write_text("//")
            self._move_mtime(asset.parent)
            clock.advance(SCAN_SETTLE_SECONDS / 2)

            assert finder.find("next/site/about.js") == []

    @pytest.mark.usefixtures("watched_tree")
    def test_a_registered_stem_rebuilds_the_answer(self) -> None:
        finder = NextStaticFilesFinder()
        finder.find("next/site/about.css")

        with restored_asset_registries(), self._counted_scan() as scan:
            default_stems.register("template", "styles")
            finder.find("next/site/about.css")

        assert scan.call_count == 1

    def test_a_reported_page_tree_rebuilds_the_answer(self, watched_tree: Path) -> None:
        finder = NextStaticFilesFinder()
        with override_settings(DEBUG=True):
            finder.find("next/site/about.css")

        with (
            override_settings(DEBUG=True),
            mock.patch(
                "next.assets.finders.get_page_root_keys_for_watch",
                return_value=[
                    (watched_tree, TEST_ROOT_KEY),
                    (watched_tree / "about", TEST_ROOT_KEY),
                ],
            ),
            self._counted_scan() as scan,
        ):
            finder.find("next/site/about.css")

        assert scan.call_count == 1

    def test_a_component_tree_rebuilds_the_answer(self, watched_tree: Path) -> None:
        finder = NextStaticFilesFinder()
        finder.find("next/site/about.css")

        with (
            mock.patch(
                "next.assets.finders.component_watch_roots", return_value=[watched_tree]
            ),
            self._counted_scan() as scan,
        ):
            finder.find("next/site/about.css")

        assert scan.call_count == 1

    @pytest.mark.usefixtures("watched_tree")
    def test_a_settings_reload_rebuilds_the_answer(self) -> None:
        finder = NextStaticFilesFinder()
        finder.find("next/site/about.css")

        with self._counted_scan() as scan:
            next_framework_settings.reload()
            finder.find("next/site/about.css")

        assert scan.call_count == 1

    def test_a_process_watching_no_edit_holds_the_answer(
        self, watched_tree: Path
    ) -> None:
        asset = watched_tree / "about" / "template.js"
        asset.unlink()
        with override_settings(DEBUG=False):
            finder = NextStaticFilesFinder()
            assert finder.find("next/site/about.js") == []

            asset.write_text("//")
            self._move_mtime(asset.parent)

            assert finder.find("next/site/about.js") == []

    def test_an_answer_read_without_watching_goes_when_watching_starts(
        self, watched_tree: Path
    ) -> None:
        asset = watched_tree / "about" / "template.js"
        asset.unlink()
        finder = NextStaticFilesFinder()
        with override_settings(DEBUG=False):
            assert finder.find("next/site/about.js") == []

        asset.write_text("//")
        with override_settings(DEBUG=True):
            assert finder.find("next/site/about.js") == str(asset)

    def test_a_process_watching_no_edit_still_follows_the_trees(
        self, watched_tree: Path
    ) -> None:
        with override_settings(DEBUG=False):
            finder = NextStaticFilesFinder()
            finder.find("next/site/about.css")

            with (
                mock.patch(
                    "next.assets.finders.get_page_root_keys_for_watch", return_value=[]
                ),
                self._counted_scan() as scan,
            ):
                assert finder.find("next/site/about.css") == []

            assert scan.call_count == 1


class TestMappedSourceStorage:
    def test_exists(self, tmp_path: Path) -> None:
        src = tmp_path / "a.css"
        src.write_text("")
        storage = _MappedSourceStorage({"next/a.css": src, "next/dir.css": tmp_path})
        assert storage.exists("next/a.css")
        assert not storage.exists("next/missing.css")
        assert not storage.exists("next/dir.css")

    def test_open_reads_source(self, tmp_path: Path) -> None:
        src = tmp_path / "a.css"
        src.write_text("body{}")
        storage = _MappedSourceStorage({"next/a.css": src})
        with storage.open("next/a.css") as handle:
            assert handle.read() == b"body{}"

    def test_path_returns_string(self, tmp_path: Path) -> None:
        src = tmp_path / "a.css"
        src.write_text("")
        storage = _MappedSourceStorage({"next/a.css": src})
        assert storage.path("next/a.css") == str(src)

    def test_an_unmapped_name_is_a_missing_file(self, tmp_path: Path) -> None:
        storage = _MappedSourceStorage({})
        with pytest.raises(FileNotFoundError):
            storage.path("next/a.css")

    def test_size_reports_the_source_bytes(self, tmp_path: Path) -> None:
        src = tmp_path / "a.css"
        src.write_text("body{}")
        storage = _MappedSourceStorage({"next/a.css": src})
        assert storage.size("next/a.css") == len("body{}")

    def test_modified_time_is_aware_under_use_tz(self, tmp_path: Path) -> None:
        """`collectstatic` compares this against what the target storage answers."""
        src = tmp_path / "a.css"
        src.write_text("")
        storage = _MappedSourceStorage({"next/a.css": src})

        with override_settings(USE_TZ=True):
            stamped = storage.get_modified_time("next/a.css")

        assert stamped.tzinfo is UTC
        assert stamped.timestamp() == pytest.approx(src.stat().st_mtime)

    def test_modified_time_is_naive_without_use_tz(self, tmp_path: Path) -> None:
        src = tmp_path / "a.css"
        src.write_text("")
        storage = _MappedSourceStorage({"next/a.css": src})

        with override_settings(USE_TZ=False):
            stamped = storage.get_modified_time("next/a.css")

        assert stamped.tzinfo is None


class TestMalformedRouterSurvival:
    """The static paths read routers through the guard, so a wrong shape is inert.

    Real discovery runs against a backend returning bare paths instead of `PageRoot`.
    """

    @contextmanager
    def _malformed_router(self, tree: Path) -> Generator[None]:
        with (
            override_settings(
                NEXT_FRAMEWORK={"PAGE_BACKENDS": [{"BACKEND": "broken.Backend"}]}
            ),
            mock.patch(
                "next.urls.ports.RouteAccessImpl.create_backend",
                return_value=MalformedRootsRouter([tree]),
            ),
        ):
            yield

    def test_find_answers_nothing_instead_of_raising(self, pages_tree: Path) -> None:
        with self._malformed_router(pages_tree):
            assert NextStaticFilesFinder().find("next/site/about.css") == []

    def test_list_answers_nothing_instead_of_raising(self, pages_tree: Path) -> None:
        with self._malformed_router(pages_tree):
            listed = [path for path, _ in NextStaticFilesFinder().list(None)]

        assert listed == []

    def test_collectstatic_dry_run_survives(
        self, pages_tree: Path, tmp_path: Path
    ) -> None:
        static_root = tmp_path / "static_root"
        static_root.mkdir()

        with (
            override_settings(STATIC_ROOT=str(static_root)),
            self._malformed_router(pages_tree),
        ):
            out = StringIO()
            call_command(
                "collectstatic", "--noinput", "--dry-run", "--ignore=*.py", stdout=out
            )

        # The run completes and the malformed backend contributes no co-located assets.
        assert "template.css" not in out.getvalue()


def _list_the_finder() -> None:
    list(NextStaticFilesFinder().list(None))


def _collect_static() -> None:
    call_command("collectstatic", "--noinput", "--dry-run", stdout=StringIO())


@pytest.mark.parametrize(
    "publish",
    [
        pytest.param(_list_the_finder, id="finder"),
        pytest.param(_collect_static, id="collectstatic"),
    ],
)
def test_a_router_that_raises_stops_the_listing(
    tmp_path: Path, publish: Callable[[], None]
) -> None:
    with (
        override_settings(
            NEXT_FRAMEWORK={"PAGE_BACKENDS": [{"BACKEND": "broken.Backend"}]},
            STATIC_ROOT=str(tmp_path),
        ),
        mock.patch(
            "next.urls.ports.RouteAccessImpl.create_backend",
            return_value=RaisingRootsRouter(),
        ),
        pytest.raises(RuntimeError, match="database is down"),
    ):
        publish()


class TestCollectstaticIntegration:
    """``collectstatic --dry-run`` enumerates the next-namespace assets."""

    def test_finder_is_registered(self) -> None:
        finders = list(get_finders())
        assert any(isinstance(f, NextStaticFilesFinder) for f in finders)

    @pytest.mark.parametrize(
        "watched_tree", [_TEMPLATE_AND_LAYOUT], indirect=["watched_tree"]
    )
    def test_collectstatic_dry_run_succeeds(
        self, watched_tree: Path, tmp_path: Path
    ) -> None:
        static_root = tmp_path / "static_root"
        static_root.mkdir()

        with override_settings(STATIC_ROOT=str(static_root)):
            out = StringIO()
            call_command(
                "collectstatic", "--noinput", "--dry-run", "--ignore=*.py", stdout=out
            )

        printed = out.getvalue()
        assert "Pretending to copy" in printed
        assert str((watched_tree / "about" / "template.css").resolve()) in printed

    @pytest.mark.usefixtures("watched_tree")
    def test_a_second_run_skips_an_unmodified_asset(self, tmp_path: Path) -> None:
        """The source storage answers a modified time, so nothing is recopied."""
        static_root = tmp_path / "static_root"
        static_root.mkdir()

        with override_settings(STATIC_ROOT=str(static_root)):
            call_command(
                "collectstatic", "--noinput", "--ignore=*.py", stdout=StringIO()
            )
            out = StringIO()
            call_command(
                "collectstatic", "--noinput", "--ignore=*.py", verbosity=2, stdout=out
            )

        assert "Skipping 'next/site/about.css' (not modified)" in out.getvalue()


_FRAMEWORK_APP = "next"


def _python_paths(paths: Iterable[str]) -> list[str]:
    """Return the published paths that name a Python module or its bytecode cache."""
    return [
        path
        for path in paths
        if path.endswith((".py", ".pyc")) or "__pycache__" in Path(path).parts
    ]


class TestFrameworkAppStaticFiles:
    """Django's stock app finder reads the framework app without its Python sources."""

    def test_the_stock_finder_publishes_none_of_the_package_modules(self) -> None:
        finder = AppDirectoriesFinder(app_names=[_FRAMEWORK_APP])
        published = [path for path, _ in finder.list(None)]

        assert _python_paths(published) == []

    def test_collectstatic_copies_no_python_source(self, tmp_path: Path) -> None:
        with override_settings(STATIC_ROOT=str(tmp_path)):
            out = StringIO()
            call_command(
                "collectstatic", "--noinput", "--dry-run", verbosity=2, stdout=out
            )

        copied = [
            line.removeprefix("Pretending to copy ").strip("'")
            for line in out.getvalue().splitlines()
            if line.startswith("Pretending to copy ")
        ]
        assert _python_paths(copied) == []


class TestNoPythonSourceIsCollected:
    """No configured finder offers `collectstatic` a Python module to copy."""

    def test_no_configured_finder_publishes_a_python_path(self) -> None:
        published = [path for finder in get_finders() for path, _ in finder.list(None)]

        assert _python_paths(published) == []


def _write_template(root: Path, rel: str = "about") -> Path:
    """Write a template and its stylesheet under `root` and return the template."""
    directory = root / rel
    directory.mkdir(parents=True)
    (directory / "template.css").write_text("")
    template = directory / "template.djx"
    template.write_text("")
    return template


class TestScanPageTreeAssets:
    @pytest.mark.parametrize("reverse", [False, True], ids=["in_order", "reversed"])
    def test_a_shared_name_goes_to_the_first_sorted_path(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture, *, reverse: bool
    ) -> None:
        first = tmp_path / "a"
        second = tmp_path / "b"
        templates = {_write_template(first), _write_template(second)}
        roots = [first, second][:: -1 if reverse else 1]
        name = "next/site/about.css"

        with (
            patched_watch_sources(pages=roots, templates=templates),
            caplog.at_level(logging.WARNING, logger="next.assets.finders"),
        ):
            scan = scan_colocated_assets()
            mapping = scan_colocated_assets().mapping

        kept = first / "about" / "template.css"
        lost = second / "about" / "template.css"
        assert scan.mapping == {name: kept}
        assert scan.collisions == ((name, kept, lost),)
        assert mapping == {name: kept}
        records = logged(caplog, "next.assets.finders")
        warning = records[0].getMessage()
        assert [record.levelno for record in records] == [logging.WARNING] * 2
        assert str(kept) in warning
        assert str(lost) in warning
        assert name in warning

    def test_distinct_names_collide_nowhere(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        about = _write_template(tmp_path, "about")
        blog = _write_template(tmp_path, "blog")

        with (
            patched_watch_sources(pages=[tmp_path], templates={about, blog}),
            caplog.at_level(logging.WARNING, logger="next.assets.finders"),
        ):
            scan = scan_colocated_assets()

        assert set(scan.mapping) == {"next/site/about.css", "next/site/blog.css"}
        assert scan.collisions == ()
        assert logged(caplog, "next.assets.finders") == []

    def test_a_keyless_root_serves_neither_layout_nor_template(
        self, tmp_path: Path
    ) -> None:
        template = _write_template(tmp_path)
        (tmp_path / "layout.css").write_text("")
        layout = tmp_path / "layout.djx"
        layout.write_text("")

        with patched_watch_sources(
            pages=[(tmp_path, None)], templates={template}, layouts={layout}
        ):
            scan = scan_colocated_assets()

        assert scan.mapping == {}
        assert scan.collisions == ()

    def test_components_of_a_keyless_root_are_not_served(self, tmp_path: Path) -> None:
        """A keyless tree names nothing, its components no more than its templates."""
        template = _write_template(tmp_path)
        widget = tmp_path / "_components" / "widget" / "component.py"

        with patched_watch_sources(
            pages=[(tmp_path, None)], templates={template}, components={widget}
        ):
            mapping = scan_colocated_assets().mapping

        assert mapping == {"next/components/widget.css": widget.with_suffix(".css")}


class TestNestedRootsAgree:
    @staticmethod
    def _tree(tmp_path: Path) -> tuple[Path, Path, Path, Path]:
        outer = tmp_path.resolve()
        inner = outer / "inner"
        template = _write_template(inner)
        layout = inner / "layout.djx"
        layout.write_text("")
        (inner / "layout.css").write_text("")
        page = inner / "about" / "page.djx"
        page.write_text("")
        return outer, inner, template, layout

    @pytest.mark.parametrize("case", NESTED_ROOT_CASES, ids=lambda case: case.id)
    def test_discovery_names_a_page_as_the_finders_serve_it(
        self, tmp_path: Path, file_backend: AssetBackend, case: NestedRootCase
    ) -> None:
        outer, inner, _template, _layout = self._tree(tmp_path)
        roots = ((outer, case.outer_key), (inner, case.inner_key))
        collector = AssetCollector()

        AssetDiscovery(AssetProvider(file_backend, roots)).discover_page_assets(
            inner / "about" / "page.djx", collector
        )

        urls = sorted(asset.url for asset in collector.assets_in_slot("styles"))
        assert urls == [f"/static/{name}" for name in case.expected]

    @pytest.mark.parametrize("case", NESTED_ROOT_CASES, ids=lambda case: case.id)
    def test_finders_serve_the_names_discovery_asks_for(
        self, tmp_path: Path, case: NestedRootCase
    ) -> None:
        outer, inner, template, layout = self._tree(tmp_path)
        roots = [(outer, case.outer_key), (inner, case.inner_key)]

        with patched_watch_sources(pages=roots, templates={template}, layouts={layout}):
            mapping = scan_colocated_assets().mapping

        assert sorted(mapping) == list(case.expected)


class TestDirsRootLayoutAgrees:
    """A `DIRS` root layout reached from an app page is named alike in both."""

    def test_discovery_and_finders_name_it_under_its_own_key(
        self, tmp_path: Path, file_backend: AssetBackend
    ) -> None:
        base = tmp_path.resolve()
        app_pages = base / "blog" / "pages"
        shared = base / "site"
        (app_pages / "about").mkdir(parents=True)
        shared.mkdir()
        (shared / "layout.css").write_text("body{}")
        layout = shared / "layout.djx"
        layout.write_text("")
        page = app_pages / "about" / "page.djx"
        page.write_text("")
        roots = [(app_pages, "blog/pages"), (shared, "site")]
        config = [file_router_config_entry(dirs=[shared])]

        with override_settings(NEXT_FRAMEWORK={"PAGE_BACKENDS": config}):
            collector = AssetCollector()
            AssetDiscovery(
                AssetProvider(file_backend, tuple(roots))
            ).discover_page_assets(page, collector)
        with patched_watch_sources(pages=roots, layouts={layout}):
            mapping = scan_colocated_assets().mapping

        assert [a.url for a in collector.assets_in_slot("styles")] == [
            "/static/next/site/layout.css"
        ]
        assert mapping == {"next/site/layout.css": shared / "layout.css"}


class TestScopedComponentNames:
    """The finder names component assets the way request-time discovery does."""

    def test_one_name_in_two_scopes_serves_two_files(self, tmp_path: Path) -> None:
        blog = tmp_path / "blog" / "_components" / "card" / "component.py"
        shop = tmp_path / "shop" / "_components" / "card" / "component.py"
        with patched_watch_sources(pages=[tmp_path], components={blog, shop}):
            scan = scan_colocated_assets()

        assert scan.mapping == {
            "next/components/site/blog/card.css": blog.with_suffix(".css"),
            "next/components/site/shop/card.css": shop.with_suffix(".css"),
        }
        assert scan.collisions == ()

    def test_two_global_roots_sharing_a_name_collide_in_sorted_order(
        self, tmp_path: Path
    ) -> None:
        first = tmp_path / "a" / "card" / "component.py"
        second = tmp_path / "b" / "card" / "component.py"
        with patched_watch_sources(components={second, first}):
            scan = scan_colocated_assets()

        name = "next/components/card.css"
        assert scan.mapping == {name: first.with_suffix(".css")}
        assert scan.collisions == (
            (name, first.with_suffix(".css"), second.with_suffix(".css")),
        )

    def test_a_simple_component_contributes_no_folder(self, tmp_path: Path) -> None:
        simple = ComponentInfo(
            name="badge",
            scope_root=tmp_path,
            scope_relative="",
            template_path=tmp_path / "badge.djx",
            module_path=None,
            is_simple=True,
        )
        with (
            patched_watch_sources(),
            mock.patch(
                "next.assets.finders.get_component_infos_for_watch",
                return_value=[simple],
            ),
        ):
            assert scan_colocated_assets().mapping == {}


_MISSING = "next/site/missing.css"


def _of_reference(reference: str) -> Callable[[SignalEvent], bool]:
    """Keep the misses of `reference` alone."""
    return lambda event: event.kwargs["reference"] == reference


class TestFinderMissSignal:
    """A lookup in the framework namespace that finds nothing is announced."""

    def test_a_miss_under_the_namespace_is_announced(self, watched_tree: Path) -> None:
        with capture_signals(
            asset_unresolved, where=_of_reference(_MISSING)
        ) as recorder:
            assert NextStaticFilesFinder().find(_MISSING) == []
        (event,) = recorder
        assert event.sender is NextStaticFilesFinder
        assert event.kwargs["error"] is None

    def test_a_path_outside_the_namespace_is_not_announced(
        self, watched_tree: Path
    ) -> None:
        with capture_signals(
            asset_unresolved, where=_of_reference("admin/base.css")
        ) as recorder:
            assert NextStaticFilesFinder().find("admin/base.css") == []
        assert recorder.events == []
