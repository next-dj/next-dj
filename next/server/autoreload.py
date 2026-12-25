"""Restart the development server when a page joins or leaves the route set.

A `.djx` edit re-reads on render, so only a template that appears or goes restarts.
"""

from __future__ import annotations

import atexit
import logging
import os
import shutil
import stat
import tempfile
import threading
import time
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, Final

from django.utils.autoreload import WatchmanReloader, file_changed, trigger_reload

from next.components import component_watch_roots, refresh_component_files
from next.discovery import get_pages_directories_for_watch
from next.pages.loaders import has_body
from next.stamps import stamp_of
from next.urls.dispatcher import scan_pages_tree

from .watcher import iter_all_autoreload_watch_specs


if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence

    from django.utils.autoreload import BaseReloader

    from next.grammar import InterceptPage


logger = logging.getLogger(__name__)

type _Signatures = dict[Path, tuple[int, int]]
type _Routes = set[tuple[str, Path, bool]]

_PREFIX: Final = "next-routes-"
_SENTINEL: Final = "routes"
_DIALECT: Final = "**/*.djx"
_STEP_NS: Final = 1_000_000_000


def _tree_dir_signature(root: Path) -> tuple[int, int]:
    """Return the stamp of the latest mtime and the count of the directories of a tree.

    The count catches two renames that preserve the latest mtime, and the stamp of a
    tree written in this clock tick equals no other, as more may land in the same tick.
    """
    try:
        root_st = root.stat()
    except OSError:
        return (0, 0)
    mtimes = [root_st.st_mtime_ns]
    stack: list[str] = [str(root)]
    while stack:
        current = stack.pop()
        try:
            scanner = os.scandir(current)
        except OSError:
            continue
        with scanner as it:
            for entry in it:
                try:
                    if not entry.is_dir(follow_symlinks=False):
                        continue
                    st = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                mtimes.append(st.st_mtime_ns)
                stack.append(entry.path)
    return (stamp_of(max(mtimes)), len(mtimes))


def _scan_with_intercepts(pages_path: Path) -> Iterator[tuple[str, Path]]:
    """Yield the routed pages of a tree, then its intercept pages by target trail."""
    found: list[InterceptPage] = []
    yield from scan_pages_tree(pages_path, on_intercept=found.append)
    for hit in found:
        yield hit.target_trail, hit.file


def sentinel_directory(pid: int) -> Path:
    """Return the sentinel directory every server child of the process `pid` shares."""
    return Path(tempfile.gettempdir()) / f"{_PREFIX}{pid}"


def remove_sentinel_directory(pid: int) -> None:
    """Remove the sentinel directory of the process `pid`, leaving a link alone."""
    shutil.rmtree(sentinel_directory(pid), ignore_errors=True)


def _claim(directory: Path) -> bool:
    """Create `directory` for this user alone, or reuse the one a child left.

    A path of a fixed name in a shared temporary directory must not be another user's.
    """
    try:
        directory.mkdir(mode=0o700)
    except FileExistsError:
        held = directory.lstat()
        if not stat.S_ISDIR(held.st_mode) or (
            os.name == "posix" and held.st_uid != os.getuid()
        ):
            logger.warning(
                "%s is not a directory of this user, so no page that appears "
                "restarts the server. Remove it and start the server again.",
                directory,
            )
            return False
    return True


def _touch(sentinel: Path) -> None:
    """Move the mtime of `sentinel` a second ahead, past any filesystem resolution."""
    stamp = sentinel.stat().st_mtime_ns + _STEP_NS
    os.utime(sentinel, ns=(stamp, stamp))


class RouteObserver:
    """Compare the route set and the component trees from one pass to the next.

    Watchman reports the `.djx` changes the pass judges, another reloader is polled.
    """

    SLEEP_TIME: ClassVar[float] = 1

    def __init__(self) -> None:
        """Start before the first pass, which takes the route set to compare against."""
        self._previous_routes: _Routes | None = None
        self._page_signatures: _Signatures = {}
        self._cached_routes: _Routes | None = None
        self._component_shape: _Signatures | None = None
        self._roots: tuple[Path, ...] = ()

    def changed(self) -> Path | None:
        """Return a page that joined or left the route set since the last pass.

        A pass walks each watched tree once and swaps in the component boundary files.
        """
        try:
            pages = get_pages_directories_for_watch()
            roots = dict.fromkeys((*pages, *component_watch_roots()))
            signatures = {root: _tree_dir_signature(root) for root in roots}
            routes = self._collect_routes(pages, signatures)
        except (OSError, ImportError, ValueError) as e:
            logger.debug("next route set check skipped: %s", e)
            self._refresh_components(None)
            return None
        page = self._diff(routes)
        self._refresh_components(signatures)
        return page

    def watch(self, reloader: BaseReloader) -> threading.Thread | None:
        """Restart `reloader` once the route set moves, from the next pass on.

        The first pass runs here, so a page that appears once the reloader runs counts.
        Watchman needs no thread, so only a polled reloader gets one back.
        """
        if isinstance(reloader, WatchmanReloader):
            self._subscribe(reloader)
            return None
        return self._poll(reloader)

    def on_file_changed(self, file_path: Path, **kwargs: object) -> bool:
        """Restart on a `.djx` change that moves the route set, else claim the change.

        A claimed change restarts nothing, since a template re-reads on render.
        """
        path = Path(file_path)
        if path.suffix != ".djx" or not any(map(path.is_relative_to, self._roots)):
            return False
        page = self.changed()
        if page is None:
            return True
        logger.info("%s joined or left the route set.", page)
        trigger_reload(str(path))
        return False

    def _subscribe(self, reloader: WatchmanReloader) -> None:
        """Have Watchman report the `.djx` files of the watched trees to the pass."""
        pages = get_pages_directories_for_watch()
        roots = dict.fromkeys((*pages, *component_watch_roots()))
        self._roots = tuple(root.absolute() for root in roots)
        for root in self._roots:
            reloader.watch_dir(root, _DIALECT)
        self.changed()
        file_changed.connect(self.on_file_changed, sender=reloader, weak=False)

    def _poll(self, reloader: BaseReloader) -> threading.Thread | None:
        """Have `reloader` watch a sentinel, then touch it from a thread on a change.

        The directory is the parent process's, so a restarted child reuses it.
        """
        directory = sentinel_directory(os.getppid())
        if not _claim(directory):
            return None
        sentinel = directory / _SENTINEL
        sentinel.touch()
        reloader.watch_dir(directory, _SENTINEL)
        release = partial(shutil.rmtree, directory, ignore_errors=True)
        atexit.register(release)
        self.changed()
        thread = threading.Thread(
            target=self._run,
            args=(reloader, sentinel, release),
            name="next-route-observer",
            daemon=True,
        )
        thread.start()
        return thread

    def _run(
        self, reloader: BaseReloader, sentinel: Path, release: Callable[[], None]
    ) -> None:
        try:
            while not reloader.should_stop:
                time.sleep(self.SLEEP_TIME)
                page = self.changed()
                if page is None:
                    continue
                logger.info("%s joined or left the route set.", page)
                try:
                    _touch(sentinel)
                except FileNotFoundError:
                    return
        finally:
            atexit.unregister(release)
            release()

    def _diff(self, current: _Routes) -> Path | None:
        """Return a page of the difference from the previous set, none on the first."""
        prev = self._previous_routes
        self._previous_routes = current
        if prev is None or current == prev:
            return None
        diff = (current - prev) or (prev - current)
        return next(iter(diff))[1]

    def _collect_routes(
        self, pages: Sequence[Path], signatures: _Signatures
    ) -> _Routes:
        """Return the routes and their loader bodies, cached while the trees match.

        A body in `page.py` changes with the file, which the `.py` watch restarts on.
        """
        page_signatures = {page: signatures[page] for page in pages}
        if self._cached_routes is not None and page_signatures == self._page_signatures:
            return self._cached_routes
        routes = {
            (url_path, file_path.resolve(), has_body(file_path, None))
            for pages_path in pages
            for url_path, file_path in _scan_with_intercepts(pages_path)
        }
        self._page_signatures = page_signatures
        self._cached_routes = routes
        return routes

    def _refresh_components(self, signatures: _Signatures | None) -> None:
        """Swap in the component boundary files once a watched tree changed shape.

        A boundary file that appears or goes moves the mtime of its directory.
        """
        if signatures is not None and signatures == self._component_shape:
            return
        self._component_shape = signatures
        refresh_component_files()


def watch_next_filesystem(sender: BaseReloader, **kwargs: object) -> None:
    """Hand a starting reloader the next-dj watch specs and a route observer.

    Both ride `autoreload_started`, so any reloader Django picks serves them.
    """
    for path, glob in iter_all_autoreload_watch_specs():
        sender.watch_dir(path, glob)
    RouteObserver().watch(sender)


__all__ = [
    "RouteObserver",
    "remove_sentinel_directory",
    "sentinel_directory",
    "watch_next_filesystem",
]
