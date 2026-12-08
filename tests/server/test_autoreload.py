from __future__ import annotations

import os
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from django.test import override_settings
from django.utils.autoreload import StatReloader

from next.server.autoreload import RouteObserver, _tree_dir_signature
from tests.support import file_router_config_entry


def _paths_matched_by_reloader_globs(reloader: StatReloader) -> set[Path]:
    """Paths returned by ``Path.glob`` for each registered ``watch_dir`` pair."""
    out: set[Path] = set()
    for directory, patterns in reloader.directory_globs.items():
        for pattern in patterns:
            out.update(p.resolve() for p in directory.glob(pattern))
    return out


def _routed(root: Path) -> override_settings:
    """Route the file router over ``root`` alone."""
    return override_settings(
        NEXT_FRAMEWORK={"PAGE_BACKENDS": [file_router_config_entry(pages_dir=root)]}
    )


def _until(condition, timeout: float = 5.0) -> bool:
    """Poll ``condition`` until it holds or ``timeout`` seconds pass."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.01)
    return condition()


class TestRouteObserver:
    """A pass compares the route set and the component trees with the last one."""

    def test_boundary_files_are_read_only_once_a_tree_changed_shape(
        self, tmp_path: Path
    ) -> None:
        """A component `error.djx` that appears is read on the next pass alone."""
        pages = tmp_path / "pages"
        card = tmp_path / "components" / "card"
        pages.mkdir()
        card.mkdir(parents=True)
        observer = RouteObserver()
        with (
            patch(
                "next.server.autoreload.get_pages_directories_for_watch",
                return_value=[pages],
            ),
            patch(
                "next.server.autoreload.component_watch_roots",
                return_value=[card.parent],
            ),
            patch("next.server.autoreload.refresh_component_files") as refresh,
        ):
            observer.changed()
            observer.changed()
            assert refresh.call_count == 1
            (card / "error.djx").write_text("failed")
            os.utime(card, (card.stat().st_atime, card.stat().st_mtime + 5))
            observer.changed()
            observer.changed()
            assert refresh.call_count == 2

    def test_unread_page_trees_refresh_the_boundary_files_every_pass(self) -> None:
        observer = RouteObserver()
        with (
            patch(
                "next.server.autoreload.get_pages_directories_for_watch",
                side_effect=OSError("unreadable"),
            ),
            patch("next.server.autoreload.refresh_component_files") as refresh,
        ):
            assert observer.changed() is None
            assert observer.changed() is None

        assert refresh.call_count == 2

    @pytest.mark.parametrize(
        ("reloader_tick_scenario", "passes"),
        [
            pytest.param("route_set_grows", 2, id="route_set_grows"),
            pytest.param("no_notify_first_tick", 1, id="no_notify_first_tick"),
            pytest.param("route_set_unchanged", 2, id="route_set_unchanged"),
            pytest.param("watch_raises", 1, id="watch_raises"),
        ],
        indirect=["reloader_tick_scenario"],
    )
    def test_a_pass_names_the_page_the_scenario_moves(
        self, reloader_tick_scenario, passes: int
    ) -> None:
        observer, expected = reloader_tick_scenario
        found = [observer.changed() for _ in range(passes)]
        assert found[-1] == expected


class TestWatch:
    """The observer restarts any reloader through a sentinel file it watches."""

    def test_the_reloader_watches_the_sentinel_and_the_stop_removes_it(
        self, tmp_path: Path
    ) -> None:
        root = tmp_path / "shell"
        root.mkdir()
        reloader = StatReloader()
        with _routed(root):
            thread = RouteObserver().watch(reloader)
            (directory,) = reloader.directory_globs
            watched = set(reloader.watched_files())
            reloader.stop()
            thread.join(timeout=5)

        assert not thread.is_alive()
        assert directory / "routes" in watched
        assert not directory.exists()

    def test_a_page_that_appears_restarts_the_stat_reloader(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        root = tmp_path / "shell"
        root.mkdir()
        reloader = StatReloader()
        reloader.SLEEP_TIME = 0
        notified: list[Path] = []
        monkeypatch.setattr(
            reloader, "notify_file_changed", lambda p: notified.append(Path(p))
        )
        observer = RouteObserver()
        observer.SLEEP_TIME = 0.01
        with _routed(root):
            thread = observer.watch(reloader)
            (directory,) = reloader.directory_globs
            sentinel = directory / "routes"
            seen = sentinel.stat().st_mtime_ns
            ticks = reloader.tick()
            next(ticks)
            (root / "hello").mkdir()
            (root / "hello" / "page.py").write_text("#")
            moved = _until(lambda: sentinel.stat().st_mtime_ns > seen)
            next(ticks)
            reloader.stop()
            thread.join(timeout=5)

        assert moved
        assert notified == [sentinel]

    def test_an_unchanged_route_set_leaves_the_sentinel_alone(
        self, tmp_path: Path
    ) -> None:
        root = tmp_path / "shell"
        (root / "hello").mkdir(parents=True)
        (root / "hello" / "page.py").write_text("#")
        reloader = StatReloader()
        observer = RouteObserver()
        observer.SLEEP_TIME = 0.01
        passes = MagicMock(wraps=observer.changed)
        with _routed(root), patch.object(observer, "changed", passes):
            thread = observer.watch(reloader)
            (directory,) = reloader.directory_globs
            seen = (directory / "routes").stat().st_mtime_ns
            assert _until(lambda: passes.call_count > 2)
            moved = (directory / "routes").stat().st_mtime_ns
            reloader.stop()
            thread.join(timeout=5)

        assert moved == seen


class TestTreeDirSignature:
    """`_tree_dir_signature` skips unreadable entries without raising."""

    def test_missing_root_returns_zero_signature(self, tmp_path: Path) -> None:
        """A root path that cannot be stat'd yields `(0.0, 0)`."""
        assert _tree_dir_signature(tmp_path / "missing") == (0.0, 0)

    def test_file_root_counts_itself_only(self, tmp_path: Path) -> None:
        """Scandir on a regular file raises, so nothing is recursed into."""
        file_root = tmp_path / "file.txt"
        file_root.write_text("x")
        latest, count = _tree_dir_signature(file_root)
        assert count == 1
        assert latest > 0

    def test_is_dir_oserror_skips_entry(self, tmp_path: Path) -> None:
        """A `DirEntry.is_dir` that raises is silently skipped."""
        (tmp_path / "inner").mkdir()

        def raising_scandir(path):
            class _CM:
                def __enter__(self) -> object:
                    entry = MagicMock()
                    entry.is_dir.side_effect = OSError
                    return iter([entry])

                def __exit__(self, *args) -> bool:
                    return False

            return _CM()

        with patch("next.server.autoreload.os.scandir", side_effect=raising_scandir):
            latest, count = _tree_dir_signature(tmp_path)
        assert count == 1
        assert latest > 0

    def test_a_directory_inside_a_group_changes_the_signature(
        self, tmp_path: Path
    ) -> None:
        (tmp_path / "(app)").mkdir()
        before = _tree_dir_signature(tmp_path)

        (tmp_path / "(app)" / "dash").mkdir()

        assert _tree_dir_signature(tmp_path)[1] == before[1] + 1

    def test_adding_an_intercept_directory_changes_the_signature(
        self, tmp_path: Path
    ) -> None:
        (tmp_path / "feed").mkdir()
        before = _tree_dir_signature(tmp_path)

        (tmp_path / "feed" / "(.)photo").mkdir()

        assert _tree_dir_signature(tmp_path)[1] == before[1] + 1

    def test_removing_an_intercept_directory_changes_the_signature(
        self, tmp_path: Path
    ) -> None:
        (tmp_path / "feed" / "(.)photo" / "[id]").mkdir(parents=True)
        before = _tree_dir_signature(tmp_path)

        (tmp_path / "feed" / "(.)photo" / "[id]").rmdir()
        (tmp_path / "feed" / "(.)photo").rmdir()

        assert _tree_dir_signature(tmp_path)[1] == before[1] - 2


class TestRouteSetHoldsInterceptPages:
    """An intercept page is part of the route set the observer compares."""

    @staticmethod
    def _routes(pages: Path) -> set[tuple[str, Path, bool]]:
        with patch(
            "next.server.autoreload.get_pages_directories_for_watch",
            return_value=[pages],
        ):
            return RouteObserver()._collect_routes()

    def test_a_template_only_intercept_joins_the_route_set(
        self, tmp_path: Path
    ) -> None:
        pages = tmp_path / "pages"
        (pages / "feed" / "photo").mkdir(parents=True)
        (pages / "feed" / "photo" / "template.djx").write_text("<p/>")
        before = self._routes(pages)

        (pages / "feed" / "(.)photo").mkdir()
        (pages / "feed" / "(.)photo" / "template.djx").write_text("<p/>")
        added = self._routes(pages) - before

        assert {(trail, path.parent.name) for trail, path, _body in added} == {
            ("feed/photo", "(.)photo")
        }

    def test_a_vanished_intercept_page_is_named(self, tmp_path: Path) -> None:
        pages = tmp_path / "pages"
        zone = pages / "feed" / "(.)photo"
        zone.mkdir(parents=True)
        (zone / "template.djx").write_text("<p/>")
        observer = RouteObserver()

        with patch(
            "next.server.autoreload.get_pages_directories_for_watch",
            return_value=[pages],
        ):
            assert observer.changed() is None
            (zone / "template.djx").unlink()
            zone.rmdir()
            page = observer.changed()

        assert page is not None
        assert page.parent.name == "(.)photo"


class TestDjxNotInStatReloaderGlobMatches:
    """``.djx`` files are not among paths matched by next's ``watch_dir`` globs."""

    def test_glob_matched_paths_exclude_djx_alongside_page_and_components(
        self, tmp_path: Path
    ) -> None:
        """Mimic production globs under a pages root. No ``.djx`` is glob-matched."""
        pages = tmp_path / "pages"
        home = pages / "home"
        home.mkdir(parents=True)
        (home / "page.py").write_text("#")
        (home / "template.djx").write_text("<p/>")
        chip = pages / "_components" / "chip"
        chip.mkdir(parents=True)
        (chip / "component.djx").write_text("<span/>")
        (chip / "component.py").write_text("#")
        (pages / "_components" / "solo.djx").write_text("<div/>")

        reloader = StatReloader()
        reloader.watch_dir(pages, "**/page.py")
        reloader.watch_dir(pages, "**/_components/**/component.py")

        matched = _paths_matched_by_reloader_globs(reloader)
        assert (home / "template.djx").resolve() not in matched
        assert (chip / "component.djx").resolve() not in matched
        assert (pages / "_components" / "solo.djx").resolve() not in matched
        assert (home / "page.py").resolve() in matched
        assert (chip / "component.py").resolve() in matched

    def test_an_edit_to_an_existing_template_names_no_page(
        self, tmp_path: Path
    ) -> None:
        """A ``.djx`` edit moves no route, so nothing restarts."""
        root = tmp_path / "shell"
        page_dir = root / "p"
        page_dir.mkdir(parents=True)
        (page_dir / "page.py").write_text("#")
        djx = page_dir / "template.djx"
        djx.write_text("a")
        observer = RouteObserver()

        with _routed(root):
            observer.changed()
            djx.write_text("changed")
            page = observer.changed()

        assert page is None


class TestPassesReadTheWatchedTrees:
    """A real pass over the real watch helpers, whose routers outlive one pass."""

    def test_a_page_created_between_passes_is_named(self, tmp_path: Path) -> None:
        root = tmp_path / "shell"
        root.mkdir()
        observer = RouteObserver()

        with _routed(root):
            observer.changed()
            (root / "hello").mkdir()
            (root / "hello" / "page.py").write_text("#")
            page = observer.changed()

        assert page == (root / "hello" / "page.py").resolve()

    @pytest.mark.parametrize("before", [False, True], ids=["appears", "goes"])
    def test_a_template_beside_a_page_names_it(
        self, tmp_path: Path, *, before: bool
    ) -> None:
        """A `template.djx` written or removed beside a `page.py` names the page."""
        root = tmp_path / "shell"
        page_dir = root / "hello"
        page_dir.mkdir(parents=True)
        (page_dir / "page.py").write_text("#")
        template = page_dir / "template.djx"
        if before:
            template.write_text("<p>hi</p>")
        observer = RouteObserver()

        with _routed(root):
            observer.changed()
            if before:
                template.unlink()
            else:
                template.write_text("<p>hi</p>")
            stamp = page_dir.stat().st_mtime + 10
            os.utime(page_dir, (stamp, stamp))
            page = observer.changed()

        assert page == (page_dir / "page.py").resolve()

    def test_a_page_created_inside_a_group_is_named(self, tmp_path: Path) -> None:
        root = tmp_path / "shell"
        (root / "(app)").mkdir(parents=True)
        observer = RouteObserver()

        with _routed(root):
            observer.changed()
            (root / "(app)" / "hello").mkdir()
            (root / "(app)" / "hello" / "page.py").write_text("#")
            page = observer.changed()

        assert page == (root / "(app)" / "hello" / "page.py").resolve()
