"""Trie-backed URL resolver that narrows resolve() to a few candidates.

Candidates come in O(depth) in pattern order, and Django resolves among them.
"""

from __future__ import annotations

from types import MappingProxyType
from typing import TYPE_CHECKING, Final, cast, override

from django.conf import settings
from django.urls import Resolver404, URLPattern, URLResolver
from django.urls.resolvers import RoutePattern

from next.bridge.routes import (
    anchored_end,
    require_route_contract,
    route_language,
    translated_route,
)
from next.caches import BoundedCache, lock
from next.forms.manager import form_action_manager

from .regex import PARAMETER, slashless


if TYPE_CHECKING:
    import re
    from collections.abc import Iterable, Mapping

    from django.urls.resolvers import ResolverMatch
    from django.utils.functional import Promise


_SLASH: Final = "/"
_INSIDE: Final = "<>"
_ACROSS: Final = "<*>"
_OPEN: Final = "<"
_NARROWED: Final = 1024

# Serialises the publish of a new index, so no build of one language drops another's.
_PUBLISH: Final = lock()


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
        exact = anchored_end(pattern)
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

    __slots__ = (
        "_always",
        "_root",
        "_static",
        "fixed",
        "narrowed",
        "patterns",
        "routes",
        "translated",
    )

    def __init__(self, patterns: Iterable[URLPattern | URLResolver]) -> None:
        require_route_contract()
        self.patterns = tuple(patterns)
        self.narrowed = BoundedCache[tuple[int, ...], URLResolver](_NARROWED)
        self.fixed: dict[str, URLResolver] = {}
        self._root = _Node()
        self._static: dict[str, int] = {}
        always: list[int] = []
        routes: list[str] = []
        translated = False
        for index, entry in enumerate(self.patterns):
            endpoint = _endpoint(entry)
            if endpoint is not None:
                translated = translated or translated_route(endpoint)
                routes.append(_marked(endpoint))
                self._add(index, routes[-1])
            else:
                always.append(index)
        self._always = always + self._root.across
        self.routes = tuple(routes)
        self.translated = translated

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

    def static(self, path: str) -> bool:
        """Return whether `path` is the route of a static endpoint."""
        return path in self._static


class TrieURLResolver(URLResolver):
    """URLResolver that hands `resolve()` only the patterns a route trie leaves.

    The index follows `version_token()`, and a sequence without one is indexed once.
    """

    _indexes: (
        tuple[tuple[int, ...], _RouteIndex | None, Mapping[str | None, _RouteIndex]]
        | None
    ) = None

    def _current_token(self) -> tuple[int, ...]:
        source = getattr(self.url_patterns, "version_token", None)
        if source is None:
            return ()
        return cast("tuple[int, ...]", source())

    def _route_index(self) -> _RouteIndex:
        """Return the index of the patterns, one per language for translated routes.

        Each publish swaps in a new mapping, so a reader never sees one being written.
        """
        held = self._indexes
        if held is not None and held[0] == self._current_token():
            if held[1] is not None:
                return held[1]
            found = held[2].get(route_language(translated=True))
            if found is not None:
                return found
        built = _RouteIndex(self.url_patterns)
        # Read after the build, since building lazy patterns can move the token.
        token = self._current_token()
        language = route_language(translated=built.translated)
        with _PUBLISH:
            held = self._indexes
            indexes = {} if held is None or held[0] != token else dict(held[2])
            same = (found for found in indexes.values() if found.routes == built.routes)
            index = indexes[language] = next(same, built)
            plain = None if built.translated else index
            self._indexes = (token, plain, MappingProxyType(indexes))
        return index

    @override
    def _populate(self) -> None:
        """Populate the reverse data with every action route checked once at the end.

        A page module the populate loads registers its actions, which must not drop it.
        """
        with form_action_manager.holding_routes():
            super()._populate()

    def _narrowed(self, index: _RouteIndex, path: str) -> URLResolver:
        """Return the resolver over the candidates of `path`, kept for a static path."""
        key = index.candidates(path)
        among = index.narrowed.get(key)
        if among is None:
            among = index.narrowed[key] = URLResolver(
                self.pattern,
                [index.patterns[at] for at in key],
                self.default_kwargs,
                self.app_name,
                self.namespace,
            )
        if index.static(path):
            index.fixed[path] = among
        return among

    @override
    def resolve(self, path: str | Promise) -> ResolverMatch:
        """Resolve `path` among the candidates of the trie, the way Django does.

        Under `DEBUG` a miss is checked by the full scan, which names every route tried.
        """
        path = str(path)
        match = self.pattern.match(path)
        if match is None:
            return super().resolve(path)
        index = self._route_index()
        tail = match[0]
        among = index.fixed.get(tail)
        if among is None:
            among = self._narrowed(index, tail)
        try:
            return among.resolve(path)
        except Resolver404 as narrowed:
            if not settings.DEBUG:
                raise
            found = super().resolve(path)
            msg = (
                f"The route index missed {path!r}, which the full scan resolves to "
                f"{found.route!r}. The trie dropped a candidate, a bug of next.dj."
            )
            raise RuntimeError(msg) from narrowed


__all__ = ["TrieURLResolver"]
