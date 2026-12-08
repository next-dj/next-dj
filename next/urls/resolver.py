"""Trie-backed URL resolver that narrows resolve() to a few candidates.

Candidates come in O(depth) in pattern order, and Django resolves among them.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final, cast, override

from django.conf import settings
from django.urls import Resolver404, URLPattern, URLResolver
from django.urls.resolvers import RoutePattern
from django.utils.translation import get_language

from next.caches import BoundedCache

from .regex import PARAMETER, slashless


if TYPE_CHECKING:
    import re
    from collections.abc import Iterable

    from django.urls.resolvers import ResolverMatch


_SLASH: Final = "/"
_INSIDE: Final = "<>"
_ACROSS: Final = "<*>"
_OPEN: Final = "<"
_NARROWED: Final = 1024
_END: Final = r"\Z"


def _marked(pattern: RoutePattern) -> str:
    """Return the route of `pattern` with each parameter cut to a mark.

    The mark tells whether the converter may cross a slash, read off its regex.
    """

    def mark(found: re.Match[str]) -> str:
        regex = pattern.converters[found["parameter"]].regex
        return _INSIDE if slashless(regex) else _ACROSS

    return PARAMETER.sub(mark, str(pattern))


def _endpoint(entry: URLPattern | URLResolver) -> RoutePattern | None:
    """Return the route of a `path()` endpoint, the one pattern the trie reads exactly.

    A static route asks `match`, so its regex stays unbuilt as Django's match keeps it.
    """
    if type(entry) is not URLPattern:
        return None
    pattern = entry.pattern
    if type(pattern) is not RoutePattern:
        return None
    if pattern.converters:
        exact = pattern.regex.pattern.endswith(_END)
    else:
        exact = pattern.match(f"{pattern}{_SLASH}") is None
    return pattern if exact else None


class _Node:
    """A segment of the trie, its edges, the routes it ends and those it opens wide."""

    __slots__ = ("across", "ends", "literals", "param")

    def __init__(self) -> None:
        self.literals: dict[str, _Node] = {}
        self.param: _Node | None = None
        self.ends: list[int] = []
        self.across: list[int] = []


class _RouteIndex:
    """The patterns of one build, a map of the static routes and a trie of the rest.

    Only a plain `path()` endpoint is indexed, and any other pattern is always tried.
    """

    __slots__ = ("_always", "_root", "_static", "narrowed", "patterns", "routes")

    def __init__(self, patterns: Iterable[URLPattern | URLResolver]) -> None:
        self.patterns = tuple(patterns)
        self.narrowed = BoundedCache[tuple[int, ...], URLResolver](_NARROWED)
        self._root = _Node()
        self._static: dict[str, int] = {}
        always: list[int] = []
        routes: list[str] = []
        for index, entry in enumerate(self.patterns):
            endpoint = _endpoint(entry)
            if endpoint is not None:
                routes.append(_marked(endpoint))
                self._add(index, routes[-1])
            else:
                always.append(index)
        self._always = always + self._root.across
        self.routes = tuple(routes)

    def _add(self, index: int, route: str) -> None:
        if _OPEN not in route:
            self._static.setdefault(route, index)
            return
        node = self._root
        for segment in route.split(_SLASH):
            if _ACROSS in segment:
                node.across.append(index)
                return
            if _OPEN in segment:
                if node.param is None:
                    node.param = _Node()
                node = node.param
            else:
                node = node.literals.setdefault(segment, _Node())
        node.ends.append(index)

    def candidates(self, path: str) -> tuple[int, ...]:
        """Return the index of every pattern that may match `path`, in pattern order."""
        found = list(self._always)
        static = self._static.get(path)
        if static is not None:
            found.append(static)
        nodes = [self._root]
        for segment in path.split(_SLASH):
            reached: list[_Node] = []
            for node in nodes:
                literal = node.literals.get(segment)
                if literal is not None:
                    reached.append(literal)
                    found += literal.across
                if node.param is not None:
                    reached.append(node.param)
                    found += node.param.across
            nodes = reached
            if not nodes:
                break
        for node in nodes:
            found += node.ends
        found.sort()
        return tuple(found)


class TrieURLResolver(URLResolver):
    """URLResolver that hands `resolve()` only the patterns a route trie leaves.

    The index follows `version_token()`, and a sequence without one is indexed once.
    """

    _indexes: tuple[tuple[int, ...], dict[str | None, _RouteIndex]] | None = None

    def _current_token(self) -> tuple[int, ...]:
        source = getattr(self.url_patterns, "version_token", None)
        if source is None:
            return ()
        return cast("tuple[int, ...]", source())

    def _route_index(self) -> _RouteIndex:
        """Return the index of the patterns as the active language reads their routes.

        The token is read after a build, since building lazy patterns can move it.
        """
        held = self._indexes
        language = get_language()
        if held is not None and held[0] == self._current_token():
            found = held[1].get(language)
            if found is not None:
                return found
        built = _RouteIndex(self.url_patterns)
        token = self._current_token()
        held = self._indexes
        if held is None or held[0] != token:
            held = self._indexes = (token, {})
        same = (index for index in held[1].values() if index.routes == built.routes)
        index = held[1][language] = next(same, built)
        return index

    @override
    def resolve(self, path: str) -> ResolverMatch:
        """Resolve `path` among the candidates of the trie, the way Django does.

        Under `DEBUG` a miss is raised by the full scan, so `tried` names every route.
        """
        path = str(path)
        match = self.pattern.match(path)
        if match is None:
            return super().resolve(path)
        index = self._route_index()
        key = index.candidates(match[0])
        among = index.narrowed.get(key)
        if among is None:
            among = index.narrowed[key] = URLResolver(
                self.pattern,
                [index.patterns[at] for at in key],
                self.default_kwargs,
                self.app_name,
                self.namespace,
            )
        try:
            return among.resolve(path)
        except Resolver404:
            if settings.DEBUG:
                super().resolve(path)
            raise


__all__ = ["TrieURLResolver"]
