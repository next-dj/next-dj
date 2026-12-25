import os
import threading
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from django.test import override_settings
from django.utils.autoreload import StatReloader, WatchmanReloader, file_changed

from next.server.autoreload import (
    RouteObserver,
    _tree_dir_signature,
    remove_sentinel_directory,
    sentinel_directory,
)
from next.stamps import RACY_MTIME_WINDOW_NS
from tests.support import TICK_NS, file_router_config_entry
from tests.support.waits import WAIT, until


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


class _Watching:
    """One reloader and the observer threads that watch it, stopped as one."""

    def __init__(self) -> None:
        self.reloader = StatReloader()
        self.threads: list[threading.Thread] = []

    def watch(self, observer: RouteObserver) -> threading.Thread | None:
        thread = observer.watch(self.reloader)
        if thread is not None:
            self.threads.append(thread)
        return thread

    def stop(self) -> None:
        self.reloader.stop()
        for thread in self.threads:
            thread.join(timeout=WAIT)


@pytest.fixture()
def watching() -> Iterator[_Watching]:
    """Stop the reloader and join every observer thread, whatever the test asserted."""
    held = _Watching()
    try:
        yield held
    finally:
        held.stop()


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


class TestPoll:
    """A polled reloader restarts through a sentinel in the directory of its parent."""

    def test_the_reloader_watches_the_parent_s_sentinel_and_the_stop_removes_it(
        self, tmp_path: Path, watching: _Watching
    ) -> None:
        root = tmp_path / "shell"
        root.mkdir()
        with _routed(root):
            thread = watching.watch(RouteObserver())
            (directory,) = watching.reloader.directory_globs
            watched = set(watching.reloader.watched_files())
            watching.stop()

        assert thread is not None
        assert not thread.is_alive()
        assert directory == sentinel_directory(os.getppid())
        assert directory.name == f"next-routes-{os.getppid()}"
        assert directory / "routes" in watched
        assert not directory.exists()

    def test_a_restarted_child_reuses_the_directory(
        self, tmp_path: Path, watching: _Watching
    ) -> None:
        root = tmp_path / "shell"
        root.mkdir()
        left = sentinel_directory(os.getppid())
        left.mkdir(mode=0o700)
        (left / "routes").write_text("")
        with _routed(root):
            thread = watching.watch(RouteObserver())
            (directory,) = watching.reloader.directory_globs

        assert thread is not None
        assert directory == left
        assert (left / "routes").exists()

    def test_the_directory_goes_at_exit_until_the_stop_removed_it(
        self, tmp_path: Path, watching: _Watching
    ) -> None:
        root = tmp_path / "shell"
        root.mkdir()
        observer = RouteObserver()
        with _routed(root), patch("next.server.autoreload.atexit") as hooks:
            watching.watch(observer)
            (directory,) = watching.reloader.directory_globs
            (registered,) = hooks.register.call_args.args
            registered()
            assert not directory.exists()
            watching.stop()

        hooks.unregister.assert_called_once_with(registered)

    def test_a_path_that_is_no_directory_watches_nothing(
        self, tmp_path: Path, watching: _Watching, caplog: pytest.LogCaptureFixture
    ) -> None:
        root = tmp_path / "shell"
        root.mkdir()
        planted = sentinel_directory(os.getppid())
        planted.write_text("")
        with _routed(root):
            assert watching.watch(RouteObserver()) is None

        assert not watching.reloader.directory_globs
        assert planted.is_file()
        assert str(planted) in caplog.text

    def test_a_directory_of_another_user_watches_nothing(
        self, tmp_path: Path, watching: _Watching
    ) -> None:
        root = tmp_path / "shell"
        root.mkdir()
        planted = sentinel_directory(os.getppid())
        planted.mkdir()
        stranger = planted.stat().st_uid + 1
        with _routed(root), patch("next.server.autoreload.os.getuid", lambda: stranger):
            assert watching.watch(RouteObserver()) is None

        assert not watching.reloader.directory_globs
        assert planted.is_dir()

    def test_a_page_that_appears_restarts_the_stat_reloader(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, watching: _Watching
    ) -> None:
        root = tmp_path / "shell"
        root.mkdir()
        reloader = watching.reloader
        reloader.SLEEP_TIME = 0
        notified: list[Path] = []
        monkeypatch.setattr(
            reloader, "notify_file_changed", lambda p: notified.append(Path(p))
        )
        observer = RouteObserver()
        observer.SLEEP_TIME = 0.01
        with _routed(root):
            watching.watch(observer)
            (directory,) = reloader.directory_globs
            sentinel = directory / "routes"
            seen = sentinel.stat().st_mtime_ns
            ticks = reloader.tick()
            next(ticks)
            (tmp_path / "hello").mkdir()
            (tmp_path / "hello" / "page.py").write_text("#")
            (tmp_path / "hello").rename(root / "hello")
            until(lambda: sentinel.stat().st_mtime_ns > seen)
            next(ticks)
            watching.stop()

        assert notified == [sentinel]

    def test_an_unchanged_route_set_leaves_the_sentinel_alone(
        self, tmp_path: Path, watching: _Watching
    ) -> None:
        root = tmp_path / "shell"
        (root / "hello").mkdir(parents=True)
        (root / "hello" / "page.py").write_text("#")
        observer = RouteObserver()
        observer.SLEEP_TIME = 0.01
        passes = MagicMock(wraps=observer.changed)
        with _routed(root), patch.object(observer, "changed", passes):
            watching.watch(observer)
            (directory,) = watching.reloader.directory_globs
            seen = (directory / "routes").stat().st_mtime_ns
            until(lambda: passes.call_count > 2)
            moved = (directory / "routes").stat().st_mtime_ns
            watching.stop()

        assert moved == seen

    def test_a_sentinel_removed_under_the_thread_ends_it(
        self, tmp_path: Path, watching: _Watching
    ) -> None:
        """An exit removes the directory while the daemon thread may still touch it."""
        observer = RouteObserver()
        observer.SLEEP_TIME = 0.01
        page = tmp_path / "page.py"
        with (
            _routed(tmp_path),
            patch.object(observer, "changed", return_value=page),
            patch("next.server.autoreload._touch", side_effect=FileNotFoundError),
        ):
            thread = watching.watch(observer)
            assert thread is not None
            thread.join(timeout=WAIT)

        assert not thread.is_alive()
        assert not sentinel_directory(os.getppid()).exists()


class TestRemoveSentinelDirectory:
    """The reloading parent removes the directory its children shared."""

    def test_the_directory_of_the_process_goes(self) -> None:
        directory = sentinel_directory(4321)
        directory.mkdir()
        (directory / "routes").write_text("")
        remove_sentinel_directory(4321)
        assert not directory.exists()

    def test_a_missing_directory_is_no_error(self) -> None:
        remove_sentinel_directory(4321)
        assert not sentinel_directory(4321).exists()

    def test_a_link_in_its_place_is_left_alone(self, tmp_path: Path) -> None:
        target = tmp_path / "target"
        target.mkdir()
        (target / "kept").write_text("")
        sentinel_directory(4321).symlink_to(target)
        remove_sentinel_directory(4321)
        assert (target / "kept").exists()


class _Watchman:
    """A Watchman reloader over a fake client, as Django's own reloader tests drive it."""

    def __init__(self) -> None:
        self.reloader = WatchmanReloader()
        self.results: dict[str, list[dict[str, object]]] = {}
        self.reloader.__dict__["client"] = MagicMock(
            getSubscription=lambda name: self.results.pop(name, None)
        )

    def report(self, root: Path, *files: str) -> None:
        """Deliver `files` under `root` through the subscription the glob opened."""
        name = f"glob:{root}"
        self.results[name] = [{"subscription": name, "files": list(files)}]
        self.reloader._check_subscription(name)


@pytest.fixture()
def watchman(monkeypatch: pytest.MonkeyPatch) -> _Watchman:
    """Yield a fake Watchman, the receivers it connects dropped with the test."""
    monkeypatch.setattr(file_changed, "receivers", list(file_changed.receivers))
    return _Watchman()


@pytest.fixture()
def reloads() -> Iterator[list[tuple[str, str]]]:
    """Record each restart, the observer's own and the one Django falls back to."""
    seen: list[tuple[str, str]] = []
    with (
        patch(
            "next.server.autoreload.trigger_reload",
            lambda path: seen.append(("next", str(path))),
        ),
        patch(
            "django.utils.autoreload.trigger_reload",
            lambda path: seen.append(("django", str(path))),
        ),
    ):
        yield seen


class TestWatchman:
    """Watchman reports the `.djx` files of the trees, and the pass judges each one."""

    def test_it_watches_the_templates_of_the_trees_without_a_thread(
        self, tmp_path: Path, watchman: _Watchman
    ) -> None:
        root = tmp_path / "shell"
        root.mkdir()
        with _routed(root):
            assert RouteObserver().watch(watchman.reloader) is None

        assert watchman.reloader.directory_globs == {root.absolute(): {"**/*.djx"}}
        assert not sentinel_directory(os.getppid()).exists()

    def test_a_template_that_adds_a_page_restarts(
        self, tmp_path: Path, watchman: _Watchman, reloads: list[tuple[str, str]]
    ) -> None:
        root = tmp_path / "shell"
        root.mkdir()
        with _routed(root):
            RouteObserver().watch(watchman.reloader)
            (root / "hello").mkdir()
            (root / "hello" / "template.djx").write_text("<p/>")
            watchman.report(root.absolute(), "hello/template.djx")

        assert reloads[0] == ("next", str(root.absolute() / "hello" / "template.djx"))

    def test_an_edit_to_a_template_is_claimed(
        self, tmp_path: Path, watchman: _Watchman, reloads: list[tuple[str, str]]
    ) -> None:
        root = tmp_path / "shell"
        (root / "hello").mkdir(parents=True)
        (root / "hello" / "page.py").write_text("#")
        template = root / "hello" / "template.djx"
        template.write_text("a")
        with _routed(root):
            RouteObserver().watch(watchman.reloader)
            template.write_text("b")
            watchman.report(root.absolute(), "hello/template.djx")

        assert reloads == []

    @pytest.mark.parametrize(
        ("folder", "name"),
        [("shell", "page.py"), ("elsewhere", "template.djx")],
        ids=["python", "outside"],
    )
    def test_a_change_the_pass_does_not_own_is_left_to_django(
        self,
        tmp_path: Path,
        watchman: _Watchman,
        reloads: list[tuple[str, str]],
        folder: str,
        name: str,
    ) -> None:
        root = tmp_path / "shell"
        root.mkdir()
        observer = RouteObserver()
        with _routed(root):
            observer.watch(watchman.reloader)
            with patch.object(observer, "changed") as passes:
                watchman.report((tmp_path / folder).absolute(), name)

        passes.assert_not_called()
        assert reloads == [("django", str((tmp_path / folder).absolute() / name))]


class TestTreeDirSignature:
    """`_tree_dir_signature` skips unreadable entries without raising."""

    def test_missing_root_returns_zero_signature(self, tmp_path: Path) -> None:
        """A root path that cannot be stat'd yields `(0, 0)`."""
        assert _tree_dir_signature(tmp_path / "missing") == (0, 0)

    def test_a_tree_written_in_this_tick_equals_no_earlier_one(
        self, tmp_path: Path, tick: list[int]
    ) -> None:
        root = tmp_path / "tree"
        root.mkdir()
        os.utime(root, ns=(TICK_NS, TICK_NS))
        assert _tree_dir_signature(root) != _tree_dir_signature(root)
        tick[0] += RACY_MTIME_WINDOW_NS
        assert _tree_dir_signature(root) == _tree_dir_signature(root)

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
            return RouteObserver()._collect_routes(
                [pages], {pages: _tree_dir_signature(pages)}
            )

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
