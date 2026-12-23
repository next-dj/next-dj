"""The Django staticfiles finder for next-dj co-located assets."""

from __future__ import annotations

import logging
import os
from datetime import UTC, datetime
from itertools import chain
from pathlib import Path
from typing import TYPE_CHECKING, Final, NamedTuple, override

from django.conf import settings
from django.contrib.staticfiles.finders import BaseFinder
from django.contrib.staticfiles.utils import matches_patterns
from django.core.files import File
from django.core.files.storage import Storage

from next.caches import FRAMEWORK
from next.components import component_watch_roots
from next.components.watch import get_component_infos_for_watch
from next.discovery import (
    get_layout_djx_paths_for_watch,
    get_page_root_keys_for_watch,
    get_template_djx_paths_for_watch,
    require_page_roots,
)
from next.ports import current_clock
from next.stamps import all_fresh, stamp_of
from next.utils import BYTECODE_DIR, is_directory, template_edits_watched

from .assets import StaticNamespace, default_kinds
from .discovery import (
    PageRootKeys,
    PathResolver,
    component_directory,
    default_stems,
    find_role_files,
)
from .signals import asset_unresolved


if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator


logger = logging.getLogger(__name__)


class ColocatedScan(NamedTuple):
    """The co-located page-tree and component assets by logical path, and the clashes.

    Each collision holds the logical path, the file kept and the file dropped.
    """

    mapping: dict[str, Path]
    collisions: tuple[tuple[str, Path, Path], ...]


def _add_stem_static_files(
    out: dict[str, Path], directory: Path, logical_name: str, role: str
) -> list[tuple[str, Path, Path]]:
    """Add the `{stem}.<kind>` files of a role directory, the first name winning.

    The probe is the one request-time discovery runs, so a logical name means one file.
    """
    dropped: list[tuple[str, Path, Path]] = []
    for found in find_role_files(
        directory, logical_name=logical_name, role=role, stems=default_stems
    ):
        suffix = default_kinds.extension(found.kind)
        logical_path = f"{StaticNamespace.NEXT}/{found.logical_name}{suffix}"
        kept = out.setdefault(logical_path, found.source_path)
        if kept != found.source_path:
            dropped.append((logical_path, kept, found.source_path))
    return dropped


def _page_tree_sources(resolver: PathResolver) -> Iterator[tuple[Path, str, str]]:
    """Yield the directory, logical name and role of every page-tree asset source.

    Paths are visited sorted, so a shared name always goes to the same file.
    """
    roles = (
        (
            "template",
            get_template_djx_paths_for_watch,
            resolver.logical_name_for_template,
        ),
        ("layout", get_layout_djx_paths_for_watch, resolver.logical_name_for_layout),
    )
    for role, paths_for_watch, name_for in roles:
        for path in sorted(paths_for_watch()):
            page_root = resolver.find_page_root(path)
            if page_root is None:
                continue
            directory = path.parent.resolve()
            logical_name = name_for(directory, page_root)
            if logical_name is not None:
                yield directory, logical_name, role


def _component_sources(resolver: PathResolver) -> Iterator[tuple[Path, str, str]]:
    """Yield the folder, logical name and role of every component, in a stable order."""
    for info in get_component_infos_for_watch():
        directory = component_directory(info)
        if directory is not None:
            yield directory, resolver.logical_name_for_component(info), "component"


def scan_colocated_assets() -> ColocatedScan:
    """Map the co-located assets of every page tree and component to their sources.

    The names come from the `PathResolver` request-time discovery names them by.
    """
    out: dict[str, Path] = {}
    collisions: list[tuple[str, Path, Path]] = []
    # Resolved already, because that is what the watch layer promises.
    page_roots = tuple(get_page_root_keys_for_watch())
    resolver = PathResolver(lambda: page_roots)
    for directory, logical_name, role in chain(
        _page_tree_sources(resolver), _component_sources(resolver)
    ):
        for logical_path, kept, lost in _add_stem_static_files(
            out, directory, logical_name, role
        ):
            logger.warning(
                "%s and %s share the static name %s, so only the first is served.",
                kept,
                lost,
                logical_path,
            )
            collisions.append((logical_path, kept, lost))
    return ColocatedScan(out, tuple(collisions))


class _MappedSourceStorage(Storage):
    """Storage wrapper that serves files from an explicit path mapping."""

    def __init__(self, mapping: dict[str, Path]) -> None:
        """Store the explicit logical-path to absolute-path mapping."""
        self._mapping = mapping

    def _resolve(self, name: str) -> Path:
        if name not in self._mapping:
            msg = f"Unknown static file: {name}"
            raise FileNotFoundError(msg)
        return self._mapping[name]

    @override
    def exists(self, name: str) -> bool:
        """Return True when the logical name maps to a regular file, not a directory."""
        source = self._mapping.get(name)
        return source is not None and source.is_file()

    @override
    def open(self, name: str, mode: str = "rb") -> File[bytes]:
        """Open the file behind the logical name for reading."""
        path = self._resolve(name)
        return File(path.open(mode))

    @override
    def path(self, name: str) -> str:
        """Return the absolute filesystem path behind the logical name."""
        return str(self._resolve(name))

    @override
    def get_modified_time(self, name: str) -> datetime:
        """Return the mtime of the source file the way `FileSystemStorage` spells it.

        Without it `collectstatic` deletes and recopies the whole namespace every run.
        """
        stamp = self._resolve(name).stat().st_mtime
        return datetime.fromtimestamp(stamp, tz=UTC if settings.USE_TZ else None)

    @override
    def size(self, name: str) -> int:
        """Return the byte size of the source file behind the logical name."""
        return self._resolve(name).stat().st_size


class _ScanRoots(NamedTuple):
    """The trees one scan reads, page trees first and component trees after.

    A reconfigured tree changes no recorded mtime, so the roots are stored and compared.
    """

    pages: PageRootKeys
    components: tuple[Path, ...]


class _Scan(NamedTuple):
    """One discovery answer, together with what it was read from."""

    mapping: dict[str, Path]
    storage: _MappedSourceStorage
    roots: _ScanRoots
    registries: tuple[int, int, int]
    watched: bool
    directories: tuple[tuple[Path, int | None], ...]


def _registry_generation() -> tuple[int, int, int]:
    """Return the generation of everything a scan reads while it is built."""
    return (default_stems.version, default_kinds.version, FRAMEWORK.version)


def _scan_roots() -> _ScanRoots:
    """Return the page trees and the component trees a scan reads."""
    return _ScanRoots(
        tuple(get_page_root_keys_for_watch()), tuple(component_watch_roots())
    )


def _stat_directory(directory: Path) -> os.stat_result | None:
    """Return the stat of `directory`, or `None` when it does not stat."""
    try:
        return directory.stat()
    except OSError:
        return None


def _stamp(info: os.stat_result | None) -> int | None:
    return None if info is None else stamp_of(info.st_mtime_ns)


def _child_directories(directory: Path) -> list[Path]:
    """Return the directories held directly by `directory` that can hold an asset.

    A bytecode cache is excluded so the scan's own imports cannot stale its answer.
    """
    try:
        with os.scandir(directory) as entries:
            return [
                Path(entry.path)
                for entry in entries
                if entry.name != BYTECODE_DIR and is_directory(entry)
            ]
    except OSError:
        return []


def _scan_directories(roots: _ScanRoots) -> tuple[tuple[Path, int | None], ...]:
    """Snapshot the mtime of every directory a scan of `roots` reads.

    A component tree is read one level deep, since a component sits right in its root.
    A missing directory records as `None`, so one appearing later rebuilds the scan.
    """
    out: dict[Path, int | None] = {}
    seen: set[tuple[int, int]] = set()
    stack = [root for root, _key in roots.pages]
    while stack:
        directory = stack.pop()
        if directory in out:
            continue
        info = _stat_directory(directory)
        out[directory] = _stamp(info)
        if info is None:
            continue
        key = (info.st_dev, info.st_ino)
        if key in seen:
            continue
        seen.add(key)
        stack.extend(_child_directories(directory))
    for root in roots.components:
        for directory in (root, *_child_directories(root)):
            if directory not in out:
                out[directory] = _stamp(_stat_directory(directory))
    return tuple(out.items())


def _build_scan(roots: _ScanRoots) -> _Scan:
    """Discover every co-located asset and note what the answer was read from.

    Generations and snapshot precede the walk, so a change during it stales the scan.
    """
    registries = _registry_generation()
    watched = template_edits_watched()
    directories = _scan_directories(roots) if watched else ()
    mapping = scan_colocated_assets().mapping
    return _Scan(
        mapping, _MappedSourceStorage(mapping), roots, registries, watched, directories
    )


def _scan_stale(scan: _Scan, roots: _ScanRoots, *, walk: bool) -> bool:
    """Whether anything the scan was read from has moved since.

    Directory mtimes are compared only on a `walk` in a process watching template edits.
    """
    if scan.registries != _registry_generation():
        return True
    if scan.roots != roots:
        return True
    watched = template_edits_watched()
    if watched != scan.watched:
        return True
    if not watched or not walk:
        return False
    return not all_fresh(scan.directories)


_NAMESPACE_PREFIX: Final = f"{StaticNamespace.NEXT}/"

SCAN_SETTLE_SECONDS: Final = 0.25
"""How long a scan trusts the trees it stat'd, so a burst of lookups walks them once."""


class NextStaticFilesFinder(BaseFinder):
    """Expose next-dj co-located assets under the `next/` staticfiles namespace."""

    def __init__(self) -> None:
        """Start with no held scan, built on the first lookup."""
        self._scan: _Scan | None = None
        self._walked = -SCAN_SETTLE_SECONDS

    def _current_scan(self) -> _Scan:
        """Return the held scan, rebuilding it when what it read has moved.

        The roots are read once, because reading them builds every configured router.
        """
        roots = _scan_roots()
        scan = self._scan
        now = current_clock().now()
        walk = now - self._walked >= SCAN_SETTLE_SECONDS
        if walk:
            self._walked = now
        if scan is None or _scan_stale(scan, roots, walk=walk):
            scan = _build_scan(roots)
            self._scan = scan
            self._walked = now
        return scan

    @override
    def find(  # type: ignore[override]
        self, path: str, find_all: bool = False
    ) -> str | list[str]:
        """Resolve the logical path to an absolute path, or an empty list on a miss.

        A miss is `[]` whatever `find_all` is, and django-stubs types the result `str`.
        """
        source = self._current_scan().mapping.get(path)
        if source is None:
            if path.startswith(_NAMESPACE_PREFIX) and asset_unresolved.has_listeners(
                NextStaticFilesFinder
            ):
                asset_unresolved.send(
                    sender=NextStaticFilesFinder, reference=path, kind=None, error=None
                )
            return []
        resolved = str(source)
        return [resolved] if find_all else resolved

    @override
    def list(
        self, ignore_patterns: Iterable[str] | None
    ) -> Iterator[tuple[str, Storage]]:
        """Yield logical-path and storage pairs for `collectstatic`.

        A router that cannot list its trees raises, so no incomplete set is published.
        """
        require_page_roots()
        patterns = list(ignore_patterns) if ignore_patterns is not None else []
        scan = self._current_scan()
        for logical_path in sorted(scan.mapping):
            if matches_patterns(logical_path, patterns):
                continue
            yield logical_path, scan.storage
