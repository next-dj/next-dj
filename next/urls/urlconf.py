"""Walk of the served URLconfs for each include of `next.urls` or a `pages()` tree."""

from __future__ import annotations

from abc import abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import chain
from types import ModuleType
from typing import TYPE_CHECKING, Final, overload, override

from django.conf import settings
from django.core.exceptions import AppRegistryNotReady
from django.urls import URLPattern, URLResolver, get_resolver
from django.urls.resolvers import RegexPattern
from django.utils import translation

from next.caches import ROUTES, SETTINGS, KeyedMemo, LruCache, Unkept
from next.grammar import join_trail, prefix_trail, regex_trail
from next.urlconfs import Urlconf, dotted_path, served_urlconfs, walk
from next.utils import TreeMount


if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator
    from pathlib import Path

    from next.utils import PageRoot

    from .backends import PageBackend


type _Served = tuple[tuple[Urlconf, URLResolver], ...]


@dataclass(frozen=True, slots=True)
class Mount:
    """An application page tree a `pages()` call mounts, read when its URLconf ran."""

    app: str
    name: str
    subdir: str
    path: Path


class MountedPatterns(Sequence["URLPattern | URLResolver"]):
    """A lazy pattern sequence the walk records without iterating it."""

    mount: Mount | None = None

    @abstractmethod
    def _patterns(self) -> Sequence[URLPattern | URLResolver]:
        """Return the patterns, building them on the first read."""

    def owner(self, entry: URLPattern | URLResolver) -> PageBackend | None:
        """Return the page backend that built `entry`, `None` for any other entry."""
        del entry
        return None

    @override
    def __iter__(self) -> Iterator[URLPattern | URLResolver]:
        return iter(self._patterns())

    @override
    def __reversed__(self) -> Iterator[URLPattern | URLResolver]:
        return reversed(self._patterns())

    @override
    def __len__(self) -> int:
        return len(self._patterns())

    @overload
    def __getitem__(self, key: int, /) -> URLPattern | URLResolver: ...

    @overload
    def __getitem__(self, key: slice, /) -> list[URLPattern | URLResolver]: ...

    @override
    def __getitem__(
        self, key: int | slice, /
    ) -> URLPattern | URLResolver | list[URLPattern | URLResolver]:
        if isinstance(key, slice):
            return list(self._patterns()[key])
        return self._patterns()[key]


@dataclass(frozen=True, slots=True)
class MountPoint:
    """One include the walk met, of a `pages()` tree or of `next.urls` with no mount."""

    at: TreeMount
    mount: Mount | None = None


@dataclass(frozen=True, slots=True)
class ProjectMounts:
    """Every include of every served URLconf, in the order the routes resolve.

    `includes` holds the addresses of `next.urls`, and `claimed` the app and directory
    of each `pages()` tree. An incomplete walk met a URLconf that is still importing.
    """

    points: tuple[MountPoint, ...] = ()
    includes: tuple[TreeMount, ...] = ()
    claimed: frozenset[tuple[str, str]] = frozenset()
    complete: bool = True


def qualified(namespace: str, name: str) -> str:
    """Return `name` inside `namespace`, either of which may be empty."""
    return ":".join(part for part in (namespace, name) if part)


def _captured(resolver: URLResolver) -> frozenset[str]:
    """Return the kwargs an include hands on, its captured groups and its extra ones."""
    return frozenset(resolver.pattern.regex.groupindex) | frozenset(
        resolver.default_kwargs
    )


def _join_route(head: str, tail: str) -> str:
    """Join two routes the way Django joins a resolver match, dropping a second `^`."""
    return tail if not head else head + tail.removeprefix("^")


def _route_trail(pattern: object) -> str:
    """Return the trail an include route adds, a regex one as Django reverses it."""
    if isinstance(pattern, RegexPattern):
        return regex_trail(str(pattern))
    return prefix_trail(str(pattern))


def _held(resolver: URLResolver) -> object:
    """Return the patterns of an include unread, its module while that has none yet."""
    source = resolver.urlconf_module
    return getattr(source, "urlpatterns", source)


def _under(at: TreeMount, include: URLResolver) -> TreeMount:
    """Return the address `include` opens below `at`."""
    return TreeMount(
        urlconf=at.urlconf,
        route=_join_route(at.route, str(include.pattern)),
        trail=join_trail(at.trail, _route_trail(include.pattern)),
        namespace=qualified(at.namespace, include.namespace or ""),
        kwargs=at.kwargs | _captured(include),
    )


def _enter(at: TreeMount, include: URLResolver) -> TreeMount | None:
    """Return the address inside a plain list, `None` for patterns to leave unread."""
    return _under(at, include) if isinstance(_held(include), list | tuple) else None


def _unread(
    urlconf: Urlconf, resolver: URLResolver
) -> Iterator[tuple[TreeMount, object]]:
    """Yield what each include of `urlconf` holds that is no plain list, unread."""
    start = TreeMount(urlconf)
    held = _held(resolver)
    if not isinstance(held, list | tuple):
        yield start, held
        return
    for at, entry in walk(resolver, start, _enter):
        if isinstance(entry, URLResolver):
            yield _under(at, entry), _held(entry)


_walks: Final[KeyedMemo[_Served, ProjectMounts]] = KeyedMemo(depends=())


def _walked(served: _Served) -> ProjectMounts | Unkept[ProjectMounts]:
    """Walk each URLconf, the answer kept only once every include it names imports.

    A failed import propagates, since a tree it claims would route with `next.urls`.
    """
    points: list[MountPoint] = []
    complete = True
    try:
        with translation.override(settings.LANGUAGE_CODE):
            for urlconf, resolver in served:
                for at, held in _unread(urlconf, resolver):
                    if isinstance(held, MountedPatterns):
                        points.append(MountPoint(at, held.mount))
                    complete = complete and not isinstance(held, ModuleType)
    except AppRegistryNotReady:
        complete = False
    found = ProjectMounts(
        points=tuple(points),
        includes=tuple(point.at for point in points if point.mount is None),
        claimed=frozenset(
            (point.mount.name, point.mount.subdir)
            for point in points
            if point.mount is not None
        ),
        complete=complete,
    )
    return found if complete else Unkept(found)


def project_mounts() -> ProjectMounts:
    """Return where the served URLconfs mount page trees, walked once per resolver set.

    One key holds every URLconf, so reads from two of them share the one answer.
    """
    served = tuple((urlconf, get_resolver(urlconf)) for urlconf in served_urlconfs())
    return _walks.get(served, _walked)


APP_NAME: Final = "next"
"""The application name of `next.urls`, and its namespace unless an include sets one."""

NOWHERE: Final = TreeMount("")
"""The address of a tree no URLconf includes, whose pages route by their own trail."""


def tree_mounts(root: PageRoot) -> tuple[TreeMount, ...]:
    """Return every address of `root`, the ones of `next.urls` for a tree it routes."""
    return root.mounts or project_mounts().includes


_other_walks: Final[LruCache[URLResolver, ProjectMounts]] = LruCache(
    64, depends=(ROUTES, SETTINGS)
)
"""The walks of URLconfs no setting names, bounded as a request may bring its own."""


def _other_mounts(urlconf: Urlconf) -> ProjectMounts:
    """Return where a URLconf no setting names mounts trees, walked per resolver."""
    resolver = get_resolver(urlconf)
    held = _other_walks.get(resolver)
    if held is not None:
        return held
    found = _walked(((urlconf, resolver),))
    if isinstance(found, Unkept):
        return found.value
    _other_walks[resolver] = found
    return found


def _addresses(root: PageRoot, urlconf: Urlconf) -> Iterable[TreeMount]:
    """Return every address of `root` in `urlconf`, one made per request included."""
    wanted = dotted_path(urlconf)
    if wanted in map(dotted_path, served_urlconfs()):
        return (at for at in tree_mounts(root) if dotted_path(at.urlconf) == wanted)
    other = _other_mounts(urlconf)
    placed = [
        point.at
        for point in other.points
        if point.mount is not None and point.mount.path == root.path
    ]
    return placed if placed or root.mounts else other.includes


def mount_in(root: PageRoot, urlconf: Urlconf | None) -> TreeMount | None:
    """Return the address of `root` in `urlconf`, `None` where it has none.

    The first include wins, but for a tree of `next.urls` the one under the plain
    `next` namespace, by which its pages reverse. A module names its dotted path.
    """
    if urlconf is None:
        return None
    found = tuple(_addresses(root, urlconf))
    plain = () if root.mounts else (at for at in found if at.namespace == APP_NAME)
    return next(chain(plain, found), None)


__all__ = [
    "APP_NAME",
    "NOWHERE",
    "Mount",
    "MountPoint",
    "MountedPatterns",
    "ProjectMounts",
    "mount_in",
    "project_mounts",
    "qualified",
    "tree_mounts",
]
