"""The page routes of the URLconf as the table the client router matches a link by.

Each row is a regex over the path past the script prefix, a page or a route that is no
page, in resolution order. The router owns a link only when a page row matches it first.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import re
from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from functools import cached_property
from operator import itemgetter
from pathlib import Path
from typing import TYPE_CHECKING, Final

from django.conf import settings
from django.http import Http404, HttpResponse
from django.urls import (
    LocalePrefixPattern,
    NoReverseMatch,
    URLPattern,
    URLResolver,
    get_resolver,
    get_script_prefix,
    reverse,
)
from django.urls.converters import (
    IntConverter,
    PathConverter,
    SlugConverter,
    StringConverter,
    UUIDConverter,
)
from django.urls.resolvers import RegexPattern, RoutePattern
from django.utils import translation
from django.utils.cache import patch_cache_control

from next.backends import resolve_setting_class
from next.bridge.routes import require_route_contract, route_language, translated_route
from next.caches import FRAMEWORK, ROUTES, SETTINGS, BoundedCache, LruCache, Memo, memo
from next.conf.router import RouterScope, router_settings
from next.pages.access import access_stamp
from next.permissions.access import open_view
from next.urlconfs import Urlconf, admin_site, current_urlconf, in_protocol, walk
from next.utils import middleware_installed

from .backends import PageRuleVisibility, RouteVisibility
from .regex import PARAMETER, translate
from .urlconf import MountedPatterns


if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Sequence

    from django.http import HttpRequest

    from next.pages.access import AccessStamp

    from .backends import PageBackend, RowGate


type _Profile = frozenset[frozenset[str]]
"""The sets of the gates a visitor holds, which decide every row they see."""


SCOPE_URL_NAME: Final = "routes"
"""The URL name of the endpoint serving the route table, under the `next` namespace."""

PAGE_ROW: Final = "+"
"""The mark opening a row of the table the router owns, a page or a backend's guess."""

OTHER_ROW: Final = "-"
"""The mark opening a row of a route that is no page, which loads as a document."""

LONGEST: Final = 512
"""The longest path, script prefix included, the table decides, a longer one is none."""

_WORDED: Final = (RoutePattern, RegexPattern)
"""The patterns whose text a `gettext_lazy` call may translate per language."""

_ANY: Final = PathConverter.regex
_STOPS: Final[dict[str, re.Pattern[str] | None]] = {
    StringConverter.regex: re.compile("[^/]"),
    IntConverter.regex: re.compile("[0-9]"),
    SlugConverter.regex: re.compile("[-a-zA-Z0-9_]"),
    UUIDConverter.regex: re.compile("[-0-9a-f]"),
    PathConverter.regex: None,
}
_SPECIAL: Final = re.compile(r"[\\^$.|?*+()[\]{}]")
_GLOB_SPECIAL: Final = re.compile(r"[\\:*?+(){}#]")
_APART: Final = re.compile("[\x00-\x1f\x7f-\x9f\u2028\u2029]")
_SEGMENT: Final = "\x00"
_GROUP: Final = re.compile(_SEGMENT)
_WILD: Final = "*"
_SLASH: Final = "/"
_ENDS: Final = frozenset({"", "$", r"\Z"})
_STARTS: Final = ("^", "\\A")
_END: Final = "$"
_SPANS: Final = 2
_DIGEST: Final = 8
_COMMON: Final = "django.middleware.common.CommonMiddleware"
_IMMUTABLE: Final = 31536000
_OURS: Final = "next."
_ADMIN: Final = "admin"
_VISITORS: Final = 128


def _escape(text: str) -> str:
    """Escape the characters JavaScript and Python regexes both read as syntax."""
    return _SPECIAL.sub(r"\\\g<0>", text)


def _glob_escape(text: str) -> str:
    """Escape the characters a URL pattern reads as syntax."""
    return _GLOB_SPECIAL.sub(r"\\\g<0>", text)


def regex_head(regex: str) -> tuple[str, str]:
    """Return the literal start of a URL pattern regex and the rest after it."""
    if "|" in regex:
        return "", regex
    text = (
        regex.removeprefix("^") if regex.startswith("^") else regex.removeprefix("\\A")
    )
    head: list[str] = []
    index = 0
    while index < len(text):
        char = text[index]
        escaped = char == "\\" and not text[index + 1 : index + 2].isalnum()
        if char in ".^$*+?{}[]()|" or (char == "\\" and not escaped):
            break
        step = 2 if escaped else 1
        if text[index + step : index + step + 1] in {"?", "*", "{"}:
            break
        head.append(text[index + step - 1])
        index += step
    return "".join(head), text[index:]


@dataclass(frozen=True, slots=True)
class _Part:
    """A stretch of a route, its regex and URL pattern, its literal starts, its reach.

    An inexact stretch is cut to its literal start.
    """

    source: str = ""
    glob: str = ""
    route: str = ""
    heads: tuple[str, ...] = ("",)
    growing: bool = True
    literal: bool = True
    exact: bool = True
    bounded: bool = True
    closed: bool = False
    wild: bool = False
    spans: int = 0

    def then(self, part: _Part) -> _Part:
        """Return this stretch followed by `part`."""
        heads = self.heads
        if self.growing:
            heads = tuple(head + more for head in heads for more in part.heads)
        return _Part(
            source=self.source + part.source,
            glob=self.glob + part.glob,
            route=self.route + part.route,
            heads=heads,
            growing=self.growing and part.growing,
            literal=self.literal and part.literal,
            exact=self.exact and part.exact,
            bounded=part.bounded,
            closed=part.closed,
            wild=part.wild or (self.wild and not part.glob),
            spans=self.spans + part.spans,
        )

    def cut(self) -> _Part:
        """Return the literal start alone, past which the route is not read."""
        return _loose(self.heads[0], self.route)


def _loose(head: str, route: str) -> _Part:
    """Return a stretch read no further than its literal start `head`."""
    return _Part(
        _escape(head),
        _glob_escape(head),
        route,
        (head,),
        growing=False,
        literal=False,
        exact=False,
        bounded=False,
    )


def _stopped(stop: re.Pattern[str] | None, text: str) -> bool:
    """Return whether `text` opens with a character the converter class `stop` lacks."""
    return stop is not None and bool(text) and stop.fullmatch(text[0]) is None


def _route_part(pattern: RoutePattern) -> _Part:
    """Return a `path()` route, a converter of its own carried only once translated.

    A prefix is bounded while each converter is followed by a literal its class lacks.
    """
    route = str(pattern)
    pieces: list[str] = []
    globs: list[str] = []
    head = ""
    literal = bounded = True
    stop: re.Pattern[str] | None = None
    at = spans = 0
    for match in PARAMETER.finditer(route):
        text = route[at : match.start()]
        bounded = bounded and (literal or _stopped(stop, text))
        pieces.append(_escape(text))
        globs.append(_glob_escape(text))
        if literal:
            head += text
        literal = False
        regex = pattern.converters[match["parameter"]].regex
        if regex in _STOPS:
            stop = _STOPS[regex]
            spans += regex == _ANY
            pieces.append(regex)
            globs.append(_WILD if regex == _ANY else _SEGMENT)
        else:
            found = translate(regex)
            if found is None or found.start or found.end:
                return _loose(head, route)
            stop = None
            spans += found.spans
            pieces.append(f"(?:{found.source})")
            globs.append(_WILD)
        at = match.end()
    tail = route[at:]
    pieces.append(_escape(tail))
    globs.append(_glob_escape(tail))
    return _Part(
        "".join(pieces),
        "".join(globs),
        route,
        (head + tail if literal else head,),
        growing=literal,
        literal=literal,
        bounded=bounded and (literal or _stopped(stop, tail)),
        closed=True,
        wild=not (literal or tail) and globs[-2] == _WILD,
        spans=spans,
    )


def _regex_part(pattern: RegexPattern, *, endpoint: bool) -> _Part:
    """Return a `re_path()` route, carried once translated and read from its start.

    An endpoint whose regex ends with `$` is matched whole, the rest from the start on.
    """
    regex = str(pattern)
    anchored = regex.startswith(_STARTS) or (endpoint and regex.endswith(_END))
    head, rest = regex_head(regex) if anchored else ("", regex)
    found = translate(regex)
    if found is None or not anchored:
        return _loose(head, regex)
    literal = rest in _ENDS
    return _Part(
        found.source,
        _glob_escape(head) + ("" if literal else _WILD),
        regex,
        (head,),
        growing=literal,
        literal=literal,
        bounded=literal and not found.end,
        closed=found.end,
        wild=not literal,
        spans=found.spans,
    )


def _locale_part(pattern: LocalePrefixPattern) -> _Part:
    """Return the language prefix as each prefix the active language may give it.

    The language a path names is the one Django reads it by, so a lookahead fixes it.
    """
    codes = {settings.LANGUAGE_CODE, *(code for code, _name in settings.LANGUAGES)}
    prefixes = sorted(
        ""
        if code == settings.LANGUAGE_CODE and not pattern.prefix_default_language
        else f"{code}/"
        for code in codes
    )
    named = [prefix for prefix in prefixes if prefix]
    choices = "|".join(map(_escape, named))
    languages = "(" + "|".join(_escape(prefix[:-1]) for prefix in named) + ")"
    if not named:
        source = glob = ""
    elif "" in prefixes:
        source, glob = f"(?=({choices}|))\\1", f"{{{languages}/}}?"
    else:
        source, glob = f"(?:{choices})", f"{languages}/"
    return _Part(source, glob, str(pattern), tuple(prefixes), literal=False)


def _part(entry: URLPattern | URLResolver) -> _Part:
    """Return the stretch one entry adds to the route above it."""
    pattern = entry.pattern
    if isinstance(pattern, LocalePrefixPattern):
        return _locale_part(pattern)
    if isinstance(pattern, RoutePattern):
        return _route_part(pattern)
    return _regex_part(pattern, endpoint=isinstance(entry, URLPattern))


@dataclass(frozen=True)
class ScopeRow:
    """One row of the table, its regex past the script prefix and whether it is a page.

    `exact` holds while the regex matches what Django matches, `spelled` while `heads`
    are every path it matches. `files` holds the `page.py` of each route or nothing.
    A row that is not `listed` stays with the checks, as no table may name its address.
    """

    source: str
    glob: str
    route: str
    heads: tuple[str, ...]
    literal: bool
    whole: bool
    spelled: bool
    exact: bool
    page: bool
    framework: bool = False
    listed: bool = True
    lost: tuple[str, ...] = ()
    files: tuple[Path, ...] = ()

    @cached_property
    def regex(self) -> re.Pattern[str]:
        """Return the regex, compiled on the first match, as most rows never need it."""
        return re.compile(self.source)

    def matches(self, path: str) -> bool:
        """Return whether the row matches `path`, read past the script prefix."""
        return self.regex.match(path) is not None

    def encoded(self) -> str:
        """Return the row as the client reads it, its mark and then its regex."""
        return (PAGE_ROW if self.page else OTHER_ROW) + self.source


def _row(
    part: _Part,
    *,
    page: bool,
    lost: tuple[str, ...] = (),
    framework: bool = False,
    listed: bool = True,
    files: tuple[Path, ...] = (),
) -> ScopeRow:
    """Return the row of a route that ends at `part`, closed when the route is whole."""
    whole = part.exact and part.closed
    source = part.source + (_END if whole else "")
    names = itertools.count()
    glob = _GROUP.sub(lambda _found: f"{{:p{next(names)}}}", part.glob)
    return ScopeRow(
        source=source,
        glob=glob if whole or part.wild else glob + _WILD,
        route=part.route,
        heads=part.heads,
        literal=part.literal,
        whole=whole,
        spelled=whole and part.growing,
        exact=part.exact,
        page=page,
        framework=framework,
        listed=listed,
        lost=lost,
        files=files,
    )


def _ours(entry: URLPattern) -> bool:
    """Return whether the view of `entry` is one next.dj serves, a page included."""
    module = getattr(entry.callback, "__module__", None) or ""
    return module.startswith(_OURS)


def _mounts_admin(include: URLResolver) -> bool:
    """Return whether `include` mounts an `AdminSite`, whatever its name or class.

    Every site answers under one application namespace and marks the views it wraps.
    """
    return include.app_name == _ADMIN and any(
        isinstance(entry, URLPattern) and admin_site(entry.callback) is not None
        for entry in include.url_patterns
    )


def _page_file(entry: URLPattern) -> Path | None:
    """Return the `page.py` the view of `entry` renders, `None` for another view."""
    found = getattr(entry.callback, "next_page_path", None)
    return found if isinstance(found, Path) else None


def _serves(entry: URLPattern, backend: PageBackend | None) -> bool:
    """Return whether the router owns `entry`, a guess of its backend counted as yes."""
    if backend is not None:
        return backend.serves_page(entry) is not False
    return getattr(entry.callback, "next_page_path", None) is not None


def _files(found: Sequence[Path | None]) -> tuple[Path, ...]:
    """Return the page files of the routes a row stands for, none while one lacks it."""
    return () if None in found else tuple(file for file in found if file is not None)


@dataclass(frozen=True, slots=True)
class _Above:
    """What the includes over an entry add up to, the patterns it is in and their owner.

    `backend` is the page backend that built the innermost of the includes one built,
    and `admin` holds once one of the includes mounts an admin site.
    """

    part: _Part
    source: object = None
    backend: PageBackend | None = None
    admin: bool = False

    def owner(self, entry: URLPattern | URLResolver) -> PageBackend | None:
        """Return the backend that built `entry`, else the one around it."""
        if isinstance(self.source, MountedPatterns):
            return self.source.owner(entry) or self.backend
        return self.backend

    def stretch(self, entry: URLPattern | URLResolver) -> _Part:
        """Return what `entry` adds, cut where the route would backtrack too far."""
        part = _part(entry)
        return part.cut() if self.part.spans + part.spans > _SPANS else part

    def under(self, include: URLResolver, part: _Part) -> _Above:
        """Return what stands over the entries of `include`, which adds `part`."""
        return _Above(
            self.part.then(part),
            include.urlconf_name,
            self.owner(include),
            admin=self.admin or _mounts_admin(include),
        )

    def lists(self, entry: URLPattern) -> bool:
        """Return whether a table may name the address of `entry`."""
        return not self.admin and in_protocol(entry.callback)


def _enter(above: _Above, include: URLResolver) -> _Above | None:
    """Return what stands over the entries of `include`, `None` for one to cut."""
    part = above.stretch(include)
    return above.under(include, part) if part.exact and part.bounded else None


def _through(above: _Above, include: URLResolver) -> _Above:
    """Return what stands over the entries of a cut include, its route read alone."""
    return above.under(include, _Part(route=str(include.pattern)))


def _cut_row(above: _Above, include: URLResolver) -> ScopeRow:
    """Return the row of a cut include, which stands for the views it lists alone.

    An include whose views are all unlisted is unlisted itself.
    """
    held = [
        (inner, entry)
        for inner, entry in walk(include, _through(above, include), _through)
        if isinstance(entry, URLPattern)
    ]
    shown = [(inner, entry) for inner, entry in held if inner.lists(entry)]
    pages = [
        (inner.part.route + str(entry.pattern), _page_file(entry))
        if _serves(entry, inner.owner(entry))
        else None
        for inner, entry in shown
    ]
    return _row(
        above.part.then(above.stretch(include).cut()),
        page=False,
        framework=bool(held) and all(_ours(entry) for _inner, entry in held),
        listed=bool(shown) or not held,
        lost=tuple(found[0] for found in pages if found is not None),
        files=_files([None if found is None else found[1] for found in pages]),
    )


def _view_row(above: _Above, entry: URLPattern) -> ScopeRow:
    """Return the row of one view, a page only while the table may name it."""
    part = above.stretch(entry)
    listed = above.lists(entry)
    page = listed and _serves(entry, above.owner(entry))
    return _row(
        above.part.then(part if part.exact else part.cut()),
        page=page and part.exact,
        framework=_ours(entry),
        listed=listed,
        lost=(above.part.route + part.route,) if page and not part.exact else (),
        files=_files([_page_file(entry) if page else None]),
    )


def _walk(resolver: URLResolver) -> Iterator[ScopeRow]:
    """Yield the rows of `resolver` in resolution order, each route one row.

    A route the table cannot carry, or one that backtracks past a square, is cut to its
    literal start as a row that is no page, an include standing for all it holds.
    """
    for above, entry in walk(resolver, _Above(_Part()), _enter):
        if isinstance(entry, URLResolver):
            yield _cut_row(above, entry)
        else:
            yield _view_row(above, entry)


class _Starts:
    """Rows by their literal starts, so a row finds each one it may share a path with.

    A path a row matches opens with a start of the row, so two rows neither of whose
    starts is a prefix of a start of the other match no path in common.
    """

    def __init__(self, rows: Iterable[tuple[int, ScopeRow]]) -> None:
        """Index `rows`, each with its place in the resolution order."""
        self._at: dict[str, list[tuple[int, ScopeRow]]] = {}
        for index, row in rows:
            for head in row.heads:
                self._at.setdefault(head, []).append((index, row))
        self._order = sorted(self._at)

    def _related(self, head: str) -> Iterator[str]:
        """Yield each start that is a prefix of `head` or opens with it."""
        yield from (head[:end] for end in range(len(head)) if head[:end] in self._at)
        # Sorted text keeps every start that opens with `head` in one run.
        opened = map(
            self._order.__getitem__,
            range(bisect_left(self._order, head), len(self._order)),
        )
        yield from itertools.takewhile(lambda start: start.startswith(head), opened)

    def near(self, row: ScopeRow, *, past: int = -1) -> Iterator[tuple[int, ScopeRow]]:
        """Yield each row past the place `past` that may match a path `row` matches.

        A row of several starts may come more than once.
        """
        for start in itertools.chain.from_iterable(map(self._related, row.heads)):
            found = self._at[start]
            yield from found[bisect_right(found, past, key=itemgetter(0)) :]


def _bare(row: ScopeRow, *, slash: bool) -> bool:
    """Return whether the server may add a slash to a path `row` matches."""
    return slash and not (row.whole and row.source.endswith(_SLASH + _END))


def _takes(other: ScopeRow, page: ScopeRow, *, later: bool, bare: bool) -> bool:
    """Return whether `page` may answer a path `other` matches, `True` where unknown.

    A later page is asked of the path itself, and any page of its slashed form once
    `other` is `bare`, since the server then redirects the path that lacks a slash.
    """
    if other.literal and other.whole:
        head = other.heads[0]
        return (later and page.matches(head)) or (bare and page.matches(head + _SLASH))
    if page.literal and page.whole:
        head = page.heads[0]
        return (later and other.matches(head)) or (
            bare and head.endswith(_SLASH) and other.matches(head[:-1])
        )
    return True


def _pruned(rows: Sequence[ScopeRow], pages: _Starts, *, slash: bool) -> list[ScopeRow]:
    """Keep the pages and each other row one of `pages` could take a path from."""
    kept: list[ScopeRow] = []
    for index, row in enumerate(rows):
        bare = _bare(row, slash=slash)
        if row.page or any(
            _takes(row, page, later=at > index, bare=bare)
            for at, page in pages.near(row, past=-1 if bare else index)
        ):
            kept.append(row)
    return kept


def _shares(other: ScopeRow, page: ScopeRow) -> bool:
    """Return whether a link the URL pattern of `page` matches may reach `other`."""
    return not (page.literal and page.whole) or other.matches(page.heads[0])


def _others(
    rows: Sequence[ScopeRow], pages: _Starts, *, slash: bool
) -> tuple[str, ...]:
    """Return the URL pattern of each route that is no page a page pattern may reach.

    A page pattern is wider than its regex, so the routes come from every row by their
    literal starts, and a slash the server appends is matched as well.
    """
    found = [
        row.glob
        for row in rows
        if not row.page and any(_shares(row, page) for _at, page in pages.near(row))
    ]
    if slash and any(
        row.page and not (row.glob.endswith(_SLASH) or (row.literal and row.whole))
        for row in rows
    ):
        found += [glob[:-1] for glob in found if glob.endswith(_SLASH)]
    return tuple(dict.fromkeys(found))


@dataclass(frozen=True, slots=True)
class RouteScope:
    """The route table of one URLconf under one script prefix, encoded once.

    The digest names the body, so its URL is cached for good and moves with the routes.
    """

    rows: tuple[ScopeRow, ...]
    others: tuple[str, ...]
    base: str
    slash: bool
    body: bytes
    digest: str

    def owns(self, path: str) -> bool:
        """Return whether the client router owns `path`, read past the script prefix.

        A path no row matches is read again with a slash where `APPEND_SLASH` adds one.
        """
        if len(self.base) + len(path) > LONGEST or _APART.search(path):
            return False
        slashed = self.slash and not path.endswith(_SLASH)
        for candidate in (path, path + _SLASH) if slashed else (path,):
            for row in self.rows:
                if row.matches(candidate):
                    return row.page
        return False

    def patterns(self, *, page: bool) -> list[str]:
        """Return the URL pattern of each page, or of each route a page one reaches."""
        base = _glob_escape(self.base)
        globs = [row.glob for row in self.rows if row.page] if page else self.others
        return [base + glob for glob in globs]


@dataclass(frozen=True, slots=True)
class Stranded:
    """A page that loads as a document, and the route that may take its paths if any."""

    route: str
    by: str | None = None


def _slashed() -> bool:
    """Return whether `CommonMiddleware` redirects a path that lacks its slash."""
    return bool(settings.APPEND_SLASH) and middleware_installed(_COMMON)


def _worded(entry: URLPattern | URLResolver) -> bool:
    """Return whether the route or the regex of `entry` is translated."""
    pattern = entry.pattern
    return isinstance(pattern, _WORDED) and translated_route(pattern)


@memo(SETTINGS, ROUTES, maxsize=64)
def _translated_urlconf(urlconf: Urlconf | None) -> bool:
    """Return whether a route of the URLconf `urlconf` names reads per language."""
    require_route_contract()
    # A translated include decides by itself, so the walk stops at it.
    routes = walk(
        get_resolver(urlconf),
        (),
        lambda state, include: None if _worded(include) else state,
    )
    return any(_worded(entry) for _state, entry in routes)


@memo(SETTINGS, ROUTES, maxsize=64)
def moves_with_language(urlconf: Urlconf | None) -> bool:
    """Return whether an address of `urlconf` differs between the active languages.

    Django takes a language prefix at the top of a URLconf alone.
    """
    top = get_resolver(urlconf).url_patterns
    prefixed = any(isinstance(entry.pattern, LocalePrefixPattern) for entry in top)
    return prefixed or _translated_urlconf(urlconf)


def _language(urlconf: Urlconf | None) -> str | None:
    """Return the language the routes of `urlconf` read in, the key the trie shares."""
    return route_language(translated=_translated_urlconf(urlconf))


@memo(SETTINGS, ROUTES, maxsize=64)
def _walked(urlconf: Urlconf | None, language: str | None) -> tuple[ScopeRow, ...]:
    """Return every row of the URLconf in `language`, held until the routes move."""
    if language is None:
        return tuple(_walk(get_resolver(urlconf)))
    with translation.override(language):
        return tuple(_walk(get_resolver(urlconf)))


@memo(SETTINGS, ROUTES, maxsize=64)
def _listed(urlconf: Urlconf | None, language: str | None) -> tuple[ScopeRow, ...]:
    """Return the rows a table of the URLconf in `language` may name."""
    return tuple(row for row in _walked(urlconf, language) if row.listed)


def _table(prefix: str, every: Sequence[ScopeRow]) -> RouteScope:
    """Build the table of `every` row under the script prefix, pruned and encoded."""
    slash = _slashed()
    pages = _Starts((index, row) for index, row in enumerate(every) if row.page)
    rows = _pruned(every, pages, slash=slash)
    table = {"base": prefix, "slash": slash, "routes": [row.encoded() for row in rows]}
    body = json.dumps(table, separators=(",", ":")).encode()
    digest = hashlib.sha256(body).hexdigest()[:_DIGEST]
    return RouteScope(
        rows=tuple(rows),
        others=_others(every, pages, slash=slash),
        base=prefix,
        slash=slash,
        body=body,
        digest=digest,
    )


@memo(SETTINGS, ROUTES, maxsize=64)
def _scope(prefix: str, urlconf: Urlconf | None, language: str | None) -> RouteScope:
    """Build the table of the URLconf in `language` under the script prefix."""
    return _table(prefix, _listed(urlconf, language))


@dataclass(frozen=True, slots=True)
class _Gates:
    """The rows of a URLconf with the gate of each, read under one access stamp.

    `public` holds when every row shows to everyone, so no visitor needs reading.
    """

    rows: tuple[ScopeRow, ...]
    gates: tuple[RowGate, ...]
    sets: tuple[frozenset[str], ...]
    public: bool
    stamp: AccessStamp | None


def _built() -> RouteVisibility:
    """Build the visibility `ROUTE_VISIBILITY` names."""
    return resolve_setting_class(
        "ROUTE_VISIBILITY",
        base=RouteVisibility,
        shipped=PageRuleVisibility,
        base_path="next.urls.RouteVisibility",
    )()


_VISIBILITY: Final = Memo[RouteVisibility](depends=(SETTINGS,))


def _read_gates(
    urlconf: Urlconf | None, language: str | None, stamp: AccessStamp | None
) -> _Gates:
    """Read the gate of every listed row of the URLconf in `language`."""
    rows = _listed(urlconf, language)
    gates = tuple(map(_VISIBILITY.get(_built).gate, rows))
    asked = (gate for gate in gates if not isinstance(gate, bool))
    sets = tuple(dict.fromkeys(itertools.chain.from_iterable(asked)))
    public = all(gate is True for gate in gates)
    return _Gates(rows, gates, sets, public=public, stamp=stamp)


type _Table = tuple[Urlconf | None, str | None]
"""The URLconf a table is built from and the language its routes read in."""

_GATES: Final = BoundedCache[_Table, _Gates](
    _VISITORS, depends=(SETTINGS, ROUTES, FRAMEWORK)
)
_VISIBLE: Final = LruCache[tuple[str, _Table, _Profile], tuple[_Gates, RouteScope]](
    _VISITORS, depends=(SETTINGS, ROUTES, FRAMEWORK)
)


def _gates(table: _Table) -> _Gates:
    """Return the gates of the table, held while no rule of a page can have moved."""
    urlconf, language = table
    stamp = access_stamp()
    if stamp is None:
        return _read_gates(urlconf, language, stamp)
    held = _GATES.get(table)
    if held is None or held.stamp != stamp:
        held = _read_gates(urlconf, language, stamp)
        # A first read loads the page modules it judges, which moves the stamp.
        moved = access_stamp()
        if moved != stamp:
            held = _read_gates(urlconf, language, moved)
        _GATES[table] = held
    return held


def _table_of(urlconf: Urlconf | None = None) -> _Table:
    """Return `urlconf`, the active one by default, and the language it reads in."""
    urlconf = urlconf or current_urlconf()
    return urlconf, _language(urlconf)


def _admits(gate: RowGate, profile: _Profile) -> bool:
    """Return whether a visitor of `profile` sees a row behind `gate`."""
    return gate if isinstance(gate, bool) else not gate.isdisjoint(profile)


def _visible(
    request: HttpRequest | None, prefix: str, table: _Table, gates: _Gates
) -> RouteScope:
    """Return the table `gates` leave the visitor of `request`, held per profile."""
    if gates.public:
        return _scope(prefix, *table)
    profile = _VISIBILITY.get(_built).held(request, gates.sets)
    key = (prefix, table, profile)
    held = _VISIBLE.get(key)
    if held is None or held[0] is not gates:
        shown = [
            row
            for row, gate in zip(gates.rows, gates.gates, strict=True)
            if _admits(gate, profile)
        ]
        held = (gates, _table(prefix, shown))
        if gates.stamp is not None:
            _VISIBLE[key] = held
    return held[1]


def route_rows(urlconf: Urlconf | None = None) -> tuple[ScopeRow, ...]:
    """Return every row of `urlconf`, the active one by default, unlisted ones too."""
    return _walked(*_table_of(urlconf))


def route_scope() -> RouteScope:
    """Return the table of the URLconf and the script prefix of this thread, every page.

    A visitor gets it only while every row shows to everyone, see `visitor_scope`.
    """
    return _scope(get_script_prefix(), *_table_of())


def public_routes(urlconf: Urlconf | None) -> bool:
    """Return whether every row of the URLconf `urlconf` names shows to everyone."""
    return _gates((urlconf, _language(urlconf))).public


def visitor_scope(request: HttpRequest | None) -> RouteScope:
    """Return the table the visitor of `request` gets, `None` reading as signed out.

    A row shows when `ROUTE_VISIBILITY` admits the visitor, and the rest are pruned.
    """
    table = _table_of()
    return _visible(request, get_script_prefix(), table, _gates(table))


def stranded_pages(urlconf: Urlconf | None = None) -> list[Stranded]:
    """Return each page of `urlconf` the router loads as a document.

    The table cannot carry the route of the page, or a row before it is wider than the
    route it stands for and may take a path of the page. The active URLconf is default.
    """
    rows = _listed(*_table_of(urlconf))
    slash = _slashed()
    wider = _Starts((index, row) for index, row in enumerate(rows) if not row.exact)
    found = [Stranded(route) for row in rows for route in row.lost]
    for index, page in enumerate(rows):
        if not page.page:
            continue
        first = min(
            (
                at
                for at, other in wider.near(page)
                if at < index
                and _takes(other, page, later=True, bare=_bare(other, slash=slash))
            ),
            default=None,
        )
        if first is not None:
            found.append(Stranded(page.route, rows[first].route))
    return found


def scope_url(table: RouteScope) -> str | None:
    """Return the URL of `table`, `None` while the URLconf does not include the view.

    Under a root `next.urls` there is no namespace, so `scope_view` is addressed itself.
    """
    digest = table.digest
    for name in (f"next:{SCOPE_URL_NAME}", scope_view):
        try:
            return reverse(name, args=(digest,))
        except NoReverseMatch:
            continue
    return None


@open_view
def scope_view(request: HttpRequest, digest: str) -> HttpResponse:
    """Serve the table of the visitor, kept for good under its digest.

    Only a table that shows every row to everyone is public, another digest revalidates.
    It answers 404 while no document of the project names a table.
    """
    router = router_settings()
    if not router.enabled or router.scope is not RouterScope.PAGES:
        raise Http404
    table = _table_of()
    gates = _gates(table)
    found = _visible(request, get_script_prefix(), table, gates)
    response = HttpResponse(found.body, content_type="application/json")
    if digest != found.digest:
        patch_cache_control(response, private=True, no_cache=True)
    elif gates.public:
        patch_cache_control(response, public=True, max_age=_IMMUTABLE, immutable=True)
    else:
        patch_cache_control(response, private=True, max_age=_IMMUTABLE, immutable=True)
    return response


__all__ = [
    "LONGEST",
    "OTHER_ROW",
    "PAGE_ROW",
    "SCOPE_URL_NAME",
    "RouteScope",
    "ScopeRow",
    "Stranded",
    "moves_with_language",
    "public_routes",
    "regex_head",
    "route_rows",
    "route_scope",
    "scope_url",
    "scope_view",
    "stranded_pages",
    "visitor_scope",
]
