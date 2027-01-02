"""Cross-area helpers for paths, `DIRS` entries, page trees, middleware and edits.

It sits below the subpackages that share it, so no shared object closes a cycle.
"""

from __future__ import annotations

import importlib.machinery
import importlib.util
import logging
import os
from contextlib import suppress
from dataclasses import dataclass
from enum import Enum
from importlib import import_module
from itertools import groupby
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, NamedTuple, cast, override
from urllib.parse import unquote_to_bytes

from django.apps import apps
from django.conf import settings
from django.core.exceptions import AppRegistryNotReady, DisallowedRedirect
from django.core.handlers.exception import response_for_exception
from django.http import HttpResponse, HttpResponseRedirect
from django.template.base import NodeList
from django.utils.cache import patch_vary_headers
from django.utils.encoding import repercent_broken_unicode
from django.utils.functional import Promise
from django.utils.module_loading import import_string, module_has_submodule
from django.utils.safestring import SafeString

from next.caches import (
    DEFAULT_CACHE_SIZE,
    FRAMEWORK,
    ROUTES,
    SETTINGS,
    BoundedCache,
    IdentityMemo,
    memo,
    pure_cache,
)
from next.errors import InvalidDirsError
from next.grammar import (
    ROUTE_BRACKET_PATTERN,
    ROUTE_GROUP_PATTERN,
    InterceptPage,
    is_intercept_name,
    join_trail,
    parse_intercept,
    resolve_intercept,
)
from next.stamps import fresh, settled, snapshot


if TYPE_CHECKING:
    import types
    from collections.abc import Callable, Generator, Iterable, Iterator, Mapping

    from django.dispatch import Signal
    from django.http import HttpRequest
    from django.http.response import HttpResponseBase
    from django.template.base import Node

    from next.urlconfs import Urlconf


logger = logging.getLogger(__name__)


# The bound every ancestor walk shares, so none reaches the filesystem root.
MAX_ANCESTOR_WALK_DEPTH = 64

WEB_SCHEMES: Final[frozenset[str]] = frozenset({"http", "https"})
"""The URL schemes a page, a head tag or a sitemap may point a crawler at."""

_REDIRECTS: Final = range(300, 400)


def text_of(value: object) -> str | None:
    """Return the text of a string or a lazy string, `None` for any other value.

    A lazy object reports `str` as its class, yet `json` and `urllib` refuse it.
    """
    if type(value) is str or type(value) is SafeString:
        return value
    if isinstance(value, str) and issubclass(type(value), str):
        # The text itself, where `str()` of a mixed-in enum member gives its name.
        return str.__str__(value)
    return str(value) if isinstance(value, str | Promise) else None


def decode_url_path(path: str) -> str:
    """Return a percent-encoded URL path decoded the way Django builds `request.path`.

    Decoded only once split from its query, so an encoded `?` stays in its segment.
    """
    return repercent_broken_unicode(unquote_to_bytes(path)).decode()


@pure_cache()
def meta_key(name: str) -> str:
    """Return the WSGI `META` key of a header name."""
    return "HTTP_" + name.upper().replace("-", "_")


def request_header(request: HttpRequest, name: str) -> str | None:
    """Return a request header value from `META`, skipping the parsed headers map."""
    return request.META.get(meta_key(name))


@pure_cache(256)
def _varied(held: str | None, names: tuple[str, ...]) -> str:
    """Return the `Vary` value `patch_vary_headers` leaves a response holding `held`."""
    carrier = HttpResponse()
    if held is not None:
        carrier.headers["Vary"] = held
    patch_vary_headers(carrier, names)
    return carrier.headers["Vary"]


def vary_on(response: HttpResponseBase, names: tuple[str, ...]) -> None:
    """Add `names` to `Vary` as `patch_vary_headers` does, each merge computed once."""
    headers = response.headers
    held = headers.get("Vary")
    merged = _varied(held, names)
    if merged != held:
        headers["Vary"] = merged


@memo(SETTINGS, ROUTES, maxsize=DEFAULT_CACHE_SIZE)
def resolved_tree(path: Path) -> Path:
    """Return the resolved form of a page tree, again once settings or routes move."""
    return path.resolve()


def is_within(path: Path, root: Path) -> bool:
    """Return whether the resolved `path` is `root` or lies under it, by parts.

    It is far cheaper than `Path.is_relative_to` on a hot path.
    """
    return path.parts[: len(root.parts)] == root.parts


class _SourceLoader(importlib.machinery.SourceFileLoader):
    """Validate the cached bytecode of a source on its nanosecond mtime.

    Whole-second checks serve a stale `.pyc` after a same-size rewrite in one second.
    """

    @override
    def path_stats(self, path: str) -> Mapping[str, Any]:
        """Return the mtime in nanoseconds, refusing one still in its racy window.

        The refusal makes `get_code` compile the source and write no `.pyc` for it.
        """
        stat = Path(path).stat()
        if not settled(stat.st_mtime_ns):
            msg = f"{path} was written within the racy mtime window"
            raise OSError(msg)
        return {"mtime": stat.st_mtime_ns, "size": stat.st_size}


def exec_module_file(path: Path, name: str) -> types.ModuleType | None:
    """Execute the file at `path` as a fresh module, raising whatever its body raises.

    `None` means importlib knows no loader for the suffix of `path`.
    """
    source = path.suffix in importlib.machinery.SOURCE_SUFFIXES
    loader = _SourceLoader(name, str(path)) if source else None
    spec = importlib.util.spec_from_file_location(name, path, loader=loader)
    if spec is None or spec.loader is None:
        return None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@dataclass(frozen=True, slots=True)
class TreeSource[E: Exception]:
    """One Python file at the top of a page tree, with its executed module or failure.

    `stamp` is the snapshot before execution, so a watched process reruns an edit.
    """

    path: Path
    module: types.ModuleType | None = None
    error: E | None = None
    stamp: int | None = None

    def stale(self) -> bool:
        """Return whether the file was deleted or rewritten since it ran."""
        return not fresh(self.stamp, self.path)


def load_tree_source[E: Exception](
    path: Path, module_name: str, error: Callable[[Path], E]
) -> TreeSource[E] | None:
    """Execute the file at `path` as `module_name`, `None` when there is no file.

    An exception it raises is logged and kept as the `__cause__` of `error(path)`.
    """
    if not path.is_file():
        return None
    stamp = snapshot(path)
    try:
        module = exec_module_file(path, module_name)
    except Exception as exc:
        logger.exception("%s failed to import, so it declares nothing", path)
        failure = error(path)
        failure.__cause__ = exc
        return TreeSource(path, error=failure, stamp=stamp)
    return TreeSource(path, module, stamp=stamp)


@dataclass(frozen=True, slots=True)
class TreeMount:
    """One address of a page tree, the include of one URLconf it answers under.

    `route` is in Django's spelling and `trail` in the bracket one. The namespace and
    the kwargs join those of every include on the way.
    """

    urlconf: Urlconf
    route: str = ""
    trail: str = ""
    namespace: str = ""
    kwargs: frozenset[str] = frozenset()

    def route_trail(self, trail: str = "") -> str:
        """Return the trail of the route a page at the tree-relative `trail` answers."""
        return join_trail(self.trail, trail)


@dataclass(frozen=True, slots=True)
class PageRoot:
    """A page tree a router routes, with the label a report names it by.

    The key names the tree in co-located static names, and none serves no assets. The
    mounts are its `pages()` includes, and a tree without any routes with `next.urls`.
    """

    path: Path
    label: str
    key: str | None = None
    mounts: tuple[TreeMount, ...] = ()


def page_roots_shape_error(source: str, roots: list[Any]) -> str | None:
    """Return why `roots` is no list of page trees, or `None` when it is one."""
    for root in roots:
        if not isinstance(root, PageRoot):
            return (
                f"{source} reported {type(root).__name__} instead of a "
                "next.urls.PageRoot page tree"
            )
        # Widened from `Path`, as a dataclass validates no field.
        tree: object = root.path
        if not isinstance(tree, Path):
            return (
                f"{source} reported a page tree whose path is "
                f"{type(tree).__name__} instead of pathlib.Path"
            )
    return None


def resolve_base_dir() -> Path | None:
    """Return ``settings.BASE_DIR`` as a ``pathlib.Path``, or ``None``."""
    raw = getattr(settings, "BASE_DIR", None)
    if isinstance(raw, Path):
        return raw
    if isinstance(raw, str):
        return Path(raw)
    return None


_app_holding_cache: BoundedCache[tuple[str, bool], tuple[str, str] | None] = (
    BoundedCache(depends=(SETTINGS,))
)
_MISS: Final = object()


@memo(SETTINGS)
def _resolved_app_roots() -> tuple[tuple[str, Path], ...]:
    """Return each installed app label with its resolved root, deepest root first."""
    roots = [(c.label, Path(c.path).resolve()) for c in apps.get_app_configs()]
    return tuple(sorted(roots, key=lambda item: len(item[1].parts), reverse=True))


def app_holding(path: str | Path, *, resolved: bool = False) -> tuple[str, str] | None:
    """Return the label and posix subpath of the deepest installed app holding `path`.

    Symlinks resolve first unless `resolved` says so, and the answer is memoised.
    """
    raw = str(path)
    key = (raw, resolved)
    held = _app_holding_cache.get(key, _MISS)
    if held is not _MISS:
        return cast("tuple[str, str] | None", held)
    try:
        roots = _resolved_app_roots()
    except AppRegistryNotReady:
        return None
    real = Path(raw) if resolved else Path(raw).resolve()
    found = next(
        (
            (label, real.relative_to(root).as_posix())
            for label, root in roots
            if real.is_relative_to(root)
        ),
        None,
    )
    _app_holding_cache[key] = found
    return found


_FRAMEWORK_ROOTS: Final = ("django", "next")


def is_framework_app(app_name: str) -> bool:
    """Whether the dotted app name belongs to Django or to next itself."""
    return any(
        app_name == root or app_name.startswith(f"{root}.") for root in _FRAMEWORK_ROOTS
    )


def import_app_modules(name: str) -> None:
    """Import the `name` submodule of every installed app outside Django and next.

    A module of that name in Django or a framework package is no project declaration.
    """
    for config in apps.get_app_configs():
        if is_framework_app(config.name) or config.module is None:
            continue
        if module_has_submodule(config.module, name):
            import_module(f"{config.name}.{name}")


@memo(SETTINGS)
def template_edits_watched() -> bool:
    """Whether the caches revalidate snapshots, since autoreload misses `.djx` edits.

    The answer holds until `SETTINGS` moves, so a direct write reads after a move only.
    """
    return bool(settings.DEBUG)


def _dir_entry_candidate(item: Path, base_dir: Path | None) -> Path | None:
    """Return the path a ``DIRS`` entry could name, before it is resolved.

    Only ``BASE_DIR`` can resolve a relative entry, so without one it names no tree.
    """
    if item.is_absolute():
        return item
    return None if base_dir is None else base_dir / item


def _spelled_as_path(item: Path) -> bool:
    """Return whether a ``DIRS`` entry is absolute or holds a separator of any OS."""
    return item.is_absolute() or any(sep in str(item) for sep in ("/", "\\"))


def _iter_dir_entries(
    entries: Iterable[Any] | None,
) -> Generator[tuple[object, Path], None, None]:
    """Yield every ``DIRS`` entry that names anything, as given and as a path."""
    for raw in entries or ():
        if raw is None:
            continue
        item = Path(raw) if not isinstance(raw, Path) else raw
        # `Path("")` spells itself ".", so the one test covers the empty entry.
        if str(item) != ".":
            yield raw, item


def _classified(
    entries: Iterable[Any] | None, base_dir: Path | None
) -> list[tuple[object, Path, Path | None]]:
    """Return each ``DIRS`` entry as given, as a path, and as the tree it names."""
    if isinstance(entries, str | bytes):
        raise InvalidDirsError(entries)
    try:
        items = list(_iter_dir_entries(entries))
    except TypeError as exc:
        raise InvalidDirsError(entries) from exc
    found: list[tuple[object, Path, Path | None]] = []
    for raw, item in items:
        candidate = _dir_entry_candidate(item, base_dir)
        # Resolved before the probe, so `..` past a missing directory still resolves.
        resolved = None if candidate is None else resolved_tree(candidate)
        tree = resolved if resolved is not None and resolved.is_dir() else None
        found.append((raw, item, tree))
    return found


def classify_dirs_entries(
    entries: Iterable[Any] | None, base_dir: Path | None
) -> tuple[list[Path], frozenset[str]]:
    """Split ``DIRS`` into directory roots and URL segment names (file router).

    Only a bare name skips a segment, so a path that names no directory is neither.
    """
    path_roots: list[Path] = []
    segments: set[str] = set()
    for _raw, item, tree in _classified(entries, base_dir):
        if tree is not None:
            path_roots.append(tree)
        elif not _spelled_as_path(item):
            segments.add(item.name)
    return path_roots, frozenset(segments)


def missing_dirs_trees(
    entries: Iterable[Any] | None, base_dir: Path | None
) -> list[object]:
    """Return each ``DIRS`` entry, as given, spelled as a path that names no tree."""
    return [
        raw
        for raw, item, tree in _classified(entries, base_dir)
        if tree is None and _spelled_as_path(item)
    ]


PAGE_FILES: Final = frozenset({"page.py", "template.djx"})
"""The files that make a directory a page, a `template.djx` alone a virtual one."""

LAYOUT_TEMPLATE: Final = "layout.djx"
"""The template that wraps every page of its directory and the directories below."""

BYTECODE_DIR: Final = "__pycache__"
"""The directory the interpreter keeps bytecode in, never part of a project tree."""


def walk_page_tree(
    tree_root: Path,
    skip_dir_names: Iterable[str] = (),
    *,
    on_skipped_dir: Callable[[Path, Path, str], None] | None = None,
    on_intercept: Callable[[InterceptPage], None] | None = None,
) -> Generator[tuple[str, Path], None, None]:
    """Yield `(url_path, page_file)` for every page under `tree_root`, groups left out.

    A group joins the level holding it, and an intercept page goes to `on_intercept`.
    """
    walk = _PageTreeWalk(
        tree_root, frozenset(skip_dir_names), on_skipped_dir, on_intercept
    )
    yield from walk.visit(((tree_root, ""),), "")


_CONVERTER_RANK: Final[dict[str, int]] = {"int": 0, "uuid": 0, "slug": 1, "path": 3}
"""How much a converter matches, narrowest first, `str` and the bare form at 2.

A converter a project registers is read as `slug`, narrower than `str`.
"""


def _route_rank(name: str) -> tuple[int, int, int, str]:
    """Rank a directory among its siblings, the most specific route first.

    Static, then parameter, then catch-all, then more literal text, narrower converter.
    """
    param = wildcard = False
    width = 0
    for match in ROUTE_BRACKET_PATTERN.finditer(name):
        wild = match.group("wild")
        param = True
        wildcard = wildcard or wild is not None
        label, typed, _name = (wild or match.group("param")).partition(":")
        converter = label if typed else ("path" if wild is not None else "str")
        width += _CONVERTER_RANK.get(converter, 2 if converter == "str" else 1)
    literal = len(ROUTE_BRACKET_PATTERN.sub("", name))
    return wildcard + param, -literal, width, name


class PageDir(NamedTuple):
    """One listing of a page-tree directory, its file names and its subdirectories."""

    files: frozenset[str]
    children: tuple[Path, ...]


def is_directory(entry: os.DirEntry[str]) -> bool:
    """Return whether `entry` is a directory, a link that does not resolve being none.

    `DirEntry.is_dir` raises on a link loop, which would end the walk of a whole tree.
    """
    try:
        return entry.is_dir()
    except OSError:
        return False


def read_page_dir(directory: Path) -> PageDir:
    """List `directory` once, its subdirectories in `_route_rank` order."""
    with os.scandir(directory) as scan:
        entries = list(scan)
    files: set[str] = set()
    children: list[Path] = []
    for entry in entries:
        if is_directory(entry):
            children.append(Path(entry.path))
        else:
            files.add(entry.name)
    children.sort(key=lambda child: _route_rank(child.name))
    return PageDir(frozenset(files), tuple(children))


def list_page_dir(directory: Path) -> PageDir:
    """List `directory` once, empty when it does not list."""
    try:
        return read_page_dir(directory)
    except OSError as e:
        logger.debug("Cannot list directory %s: %s", directory, e)
        return PageDir(frozenset(), ())


def routes_into(name: str, skip_dir_names: frozenset[str]) -> bool:
    """Return whether the router descends into a directory named `name`."""
    return not name.startswith("_") and name not in skip_dir_names


def routed_directories(
    tree_root: Path, skip_dir_names: frozenset[str]
) -> Iterator[tuple[Path, PageDir]]:
    """Yield `tree_root` and every directory below it the router enters, each listed.

    A search for a file of the page trees reads it, so none enters a private folder.
    """
    listing = list_page_dir(tree_root)
    yield tree_root, listing
    for child in listing.children:
        if routes_into(child.name, skip_dir_names):
            yield from routed_directories(child, skip_dir_names)


class _ChildKind(Enum):
    """How the walk treats one subdirectory of a page-tree directory."""

    ROUTED = "routed"
    GROUP = "group"
    INTERCEPT = "intercept"
    SKIPPED = "skipped"


def _child_kind(name: str, skip_dir_names: frozenset[str]) -> _ChildKind:
    """Classify the subdirectory `name`, the one place the walk reads a child name."""
    if not routes_into(name, skip_dir_names):
        return _ChildKind.SKIPPED
    if name[:1] != "(":
        return _ChildKind.ROUTED
    if is_intercept_name(name):
        return _ChildKind.INTERCEPT
    if ROUTE_GROUP_PATTERN.fullmatch(name) is not None:
        return _ChildKind.GROUP
    return _ChildKind.ROUTED


@dataclass(frozen=True, slots=True)
class _PageTreeWalk:
    """One walk of a page tree and what every directory of it shares.

    A skipped folder is reported with its file-system trail, as component scope reads.
    """

    tree_root: Path
    skip_dir_names: frozenset[str]
    on_skipped_dir: Callable[[Path, Path, str], None] | None
    on_intercept: Callable[[InterceptPage], None] | None

    def visit(
        self, directories: tuple[tuple[Path, str], ...], url_trail: str
    ) -> Generator[tuple[str, Path], None, None]:
        """Yield the pages of one URL level, then descend into its routed children.

        The same-named children of its directories descend together, ranked as one.
        """
        pages: list[Path] = []
        kids: list[tuple[Path, str]] = []
        marked: list[tuple[Path, str]] = []
        merged = len(directories) > 1
        for directory, raw_trail in directories:
            merged = self.flatten(directory, raw_trail, pages, kids, marked) or merged
        for page in pages:
            yield url_trail, page
        for source, source_raw in marked:
            self.intercept(source, url_trail, source_raw)
        if merged:
            kids.sort(key=lambda kid: _route_rank(kid[0].name))
        for name, segment in groupby(kids, key=lambda kid: kid[0].name):
            yield from self.visit(tuple(segment), join_trail(url_trail, name))

    def flatten(
        self,
        directory: Path,
        raw_trail: str,
        pages: list[Path],
        kids: list[tuple[Path, str]],
        marked: list[tuple[Path, str]] | None,
    ) -> bool:
        """Collect the page, routed children and intercepts of `directory` and groups.

        It returns whether a group contributed, and `marked=None` drops an intercept.
        """
        listing = list_page_dir(directory)
        if not listing.files.isdisjoint(PAGE_FILES):
            pages.append(directory / "page.py")
        groups: list[Path] = []
        for child in listing.children:
            kind = _child_kind(child.name, self.skip_dir_names)
            if kind is _ChildKind.ROUTED:
                kids.append((child, join_trail(raw_trail, child.name)))
            elif kind is _ChildKind.GROUP:
                groups.append(child)
            elif kind is _ChildKind.INTERCEPT:
                if marked is not None:
                    marked.append((child, join_trail(raw_trail, child.name)))
            elif self.on_skipped_dir is not None:
                self.on_skipped_dir(child, self.tree_root, raw_trail)
        if not groups:
            return False
        groups.sort(key=lambda group: group.name)
        for group in groups:
            self.flatten(group, join_trail(raw_trail, group.name), pages, kids, marked)
        return True

    def intercept(self, source: Path, scope_trail: str, raw_trail: str) -> None:
        """Walk the intercept directory `source` when its name resolves to a target.

        A malformed name or a `(..)` past the root is left for the system checks.
        """
        if self.on_intercept is None and self.on_skipped_dir is None:
            return
        parsed = parse_intercept(source.name)
        if parsed is None:
            return
        marker, rest = parsed
        target_trail = resolve_intercept(scope_trail, marker, rest)
        if target_trail is not None:
            self.mark(source, source, marker, target_trail, raw_trail)

    def mark(
        self,
        directory: Path,
        source: Path,
        marker: str,
        target_trail: str,
        raw_trail: str,
    ) -> None:
        """Report the pages under one directory of an intercept, never routing them."""
        pages: list[Path] = []
        kids: list[tuple[Path, str]] = []
        self.flatten(directory, raw_trail, pages, kids, None)
        if self.on_intercept is not None:
            for page in pages:
                self.on_intercept(InterceptPage(target_trail, page, source, marker))
        for child, child_raw in kids:
            child_trail = join_trail(target_trail, child.name)
            self.mark(child, source, marker, child_trail, child_raw)


_MIDDLEWARE_CLASSES: BoundedCache[str, type | None] = BoundedCache(depends=(FRAMEWORK,))


def _middleware_class(path: str) -> type | None:
    """Import a `MIDDLEWARE` entry once per settings load, `None` when it is no class.

    A failure is remembered too, so a streamed request never retries a broken import.
    """
    try:
        return _MIDDLEWARE_CLASSES[path]
    except KeyError:
        pass
    try:
        found = import_string(path)
    except ImportError:
        found = None
    resolved = found if isinstance(found, type) else None
    _MIDDLEWARE_CLASSES[path] = resolved
    return resolved


def is_middleware(entry: object, base: str) -> bool:
    """Whether a `MIDDLEWARE` entry names the class `base` or a subclass of it.

    An entry or a base that does not import still matches by its dotted path.
    """
    if not isinstance(entry, str):
        return False
    if entry == base:
        return True
    found = _middleware_class(entry)
    parent = _middleware_class(base)
    return found is not None and parent is not None and issubclass(found, parent)


def middleware_listed(middleware: Iterable[object], base: str) -> bool:
    """Whether `middleware` lists the class `base` or a subclass of it."""
    return any(is_middleware(entry, base) for entry in middleware)


class _Installed:
    """What `settings.MIDDLEWARE` lists, each answer held while the list stays the one.

    An override or a reload sets another list, so the held answers need no receiver.
    """

    __slots__ = ("_answers",)

    def __init__(self) -> None:
        """Start before the first read."""
        self._answers: IdentityMemo[dict[str, bool]] = IdentityMemo()

    def lists(self, base: str) -> bool:
        """Return whether the list held now names `base` or a subclass of it."""
        middleware = settings.MIDDLEWARE
        answers = self._answers.get(middleware, dict)
        found = answers.get(base)
        if found is None:
            found = answers[base] = middleware_listed(middleware or (), base)
        return found

    def forget(self) -> None:
        """Drop the answers, which also follow the classes the entries import to."""
        self._answers.forget()


_installed: Final = _Installed()
FRAMEWORK.attach(_installed.forget)


def middleware_installed(base: str) -> bool:
    """Whether `settings.MIDDLEWARE` lists `base` or a subclass, asked once per list."""
    return _installed.lists(base)


def exception_response(request: HttpRequest, exc: Exception) -> HttpResponse:
    """Return the response Django's handler answers `exc` with, a 404, 403, 400 or 500.

    The Django function is undocumented, so this is its one import site in the core.
    """
    return response_for_exception(request, exc)


def child_nodelists(node: Node) -> Iterator[NodeList]:
    """Yield each child node list a node declares on `child_nodelists`."""
    for attr in node.child_nodelists:
        nodelist = getattr(node, attr, None)
        if isinstance(nodelist, NodeList):
            yield nodelist


def redirect_or_fallback(
    target: str, fallback: str, *, status: int = 302
) -> HttpResponseRedirect:
    """Redirect to `target`, or to `fallback` when Django refuses it as a Location.

    A handler has already run by now, so a target past the length cap is not a 400.
    """
    with suppress(DisallowedRedirect):
        return HttpResponseRedirect(target, status=status)
    return HttpResponseRedirect(fallback, status=status)


def announce(signal: Signal, sender: object, **kwargs: object) -> None:
    """Send `signal` to every receiver, a raising one logged by Django and passed over.

    A signal tells what the framework decided, so no receiver changes the answer.
    """
    if signal.has_listeners(sender):
        signal.send_robust(sender=sender, **kwargs)


def redirects(response: HttpResponseBase) -> bool:
    """Whether `response` is a redirect with a `Location` the client's fetch follows."""
    return response.status_code in _REDIRECTS and response.has_header("Location")
