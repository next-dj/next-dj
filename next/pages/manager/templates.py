"""The per-page template layers and the source mtimes that date them."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from next.caches import PageCache
from next.pages.loaders import build_registered_loaders
from next.stamps import all_fresh, snapshot
from next.utils import template_edits_watched


if TYPE_CHECKING:
    from django.template import Template

    from next.pages.loaders import BoundaryChain, LayoutTemplateLoader


# Mtimes of every source behind one composition, keyed by its page path.
type SourceMtimes = PageCache[Path, dict[Path, int]]


class PageTemplateCache:
    """Hold the composed source of a page, its compiled form, and its layout skeleton.

    Each layer carries its own bound, so unbounded page paths evict rather than grow.
    """

    def __init__(self, layout_loader: LayoutTemplateLoader) -> None:
        """Start empty, composing through `layout_loader` when a layer is rebuilt."""
        self.composed: PageCache[Path, str] = PageCache()
        self.compiled: PageCache[Path, Template] = PageCache()
        self.skeleton: PageCache[Path, str] = PageCache()
        self.composed_chains: PageCache[Path, BoundaryChain] = PageCache()
        self.skeleton_chains: PageCache[Path, BoundaryChain] = PageCache()
        # Keyed by the source it compiled, so a rebuilt skeleton compiles again.
        self.skeleton_compiled: PageCache[Path, tuple[str, Template]] = PageCache()
        # The skeleton keeps its own snapshot, or a composed refresh hides layout edits.
        self.composed_sources: SourceMtimes = PageCache()
        self.skeleton_sources: SourceMtimes = PageCache()
        self._layout_loader = layout_loader

    def clear(self) -> None:
        """Drop every layer and the snapshots behind them."""
        self.composed.clear()
        self.compiled.clear()
        self.skeleton.clear()
        self.composed_chains.clear()
        self.skeleton_chains.clear()
        self.skeleton_compiled.clear()
        self.composed_sources.clear()
        self.skeleton_sources.clear()

    def forget_composed(self, file_path: Path) -> None:
        """Drop the composed source of one page and the snapshot behind it."""
        self.composed.pop(file_path)
        self.composed_chains.pop(file_path)
        self.composed_sources.pop(file_path)

    def record_composed(self, file_path: Path) -> None:
        """Snapshot the sources the composed layer of `file_path` was built from."""
        self._record(file_path, self.composed_sources)

    def record_skeleton(self, file_path: Path) -> None:
        """Snapshot the sources the layout skeleton of `file_path` was built from."""
        self.skeleton_sources.pop(file_path)
        self._record(file_path, self.skeleton_sources)

    def composed_is_stale(self, file_path: Path) -> bool:
        """Whether a source behind the composed layer of `file_path` moved."""
        return self._is_stale(file_path, self.composed_sources)

    def skeleton_is_stale(self, file_path: Path) -> bool:
        """Whether a source behind the layout skeleton of `file_path` moved."""
        return self._is_stale(file_path, self.skeleton_sources)

    def source_paths(self, file_path: Path) -> list[Path]:
        """Return every path whose change alters the composition of this page.

        Directories come too, since a new `layout.djx` moves no file mtime.
        """
        paths: list[Path] = []
        for loader in build_registered_loaders():
            source = loader.source_path(file_path)
            if source is not None:
                paths.append(source)
        layout_files, watched_dirs = self._layout_loader.layout_sources(file_path)
        paths += layout_files
        paths += watched_dirs
        return paths

    def _record(self, file_path: Path, store: SourceMtimes) -> None:
        """Snapshot mtimes of the template sources of `file_path` into `store`.

        Taken even with the watch off, since a later check needs something to compare.
        """
        paths = self.source_paths(file_path)
        if not paths:
            return
        mtimes: dict[Path, int] = {}
        for source in paths:
            mtime = snapshot(source)
            if mtime is not None:
                mtimes[source] = mtime
        if mtimes:
            # Bounded like the layer it tracks, so an evicted page leaves no snapshot.
            store[file_path] = mtimes

    def _is_stale(self, file_path: Path, store: SourceMtimes) -> bool:
        """Return whether any source tracked in `store` changed on disk.

        Compared for inequality, so an mtime moving backwards or a lost source counts.
        """
        if not template_edits_watched():
            return False
        stored = store.get(file_path)
        if not stored:
            return False
        return not all_fresh(stored.items())


__all__ = ["PageTemplateCache", "SourceMtimes"]
