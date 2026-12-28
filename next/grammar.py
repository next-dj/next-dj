"""The grammar of page-tree directory names and of the URL trails they route under.

Route groups, bracket parameters and intercept markers read the same in every area.
"""

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from django.utils.regex_helper import normalize

from next.caches import DEFAULT_CACHE_SIZE, pure_cache


ROUTE_BRACKET_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"\[\[(?P<wild>[^\[\]]+)\]\]|\[(?P<param>[^\[\]]+)\]"
)
"""The bracket segments of a trail, a double-bracket wildcard or a typed parameter."""

ROUTE_GROUP_PATTERN: Final[re.Pattern[str]] = re.compile(r"\(([^\W\d][\w-]*)\)")
"""A route group directory name, an identifier in parentheses the URL leaves out."""

INTERCEPT_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"(?P<marker>\(\.\)|(?:\(\.\.\))+|\(\.\.\.\))(?P<rest>[^()\s/]+)"
)
"""An intercept directory name, one marker kind then the segment it targets."""


_DJANGO_PARAMETER: Final[re.Pattern[str]] = re.compile(r"<([^<>]+)>")

_REGEX_PARAMETER: Final[re.Pattern[str]] = re.compile(r"%\((\w+)\)s")

_UNREVERSIBLE_TRAIL: Final = "[[route]]"
"""The trail of a `re_path()` route Django cannot reverse, a wildcard listing none."""


@pure_cache(DEFAULT_CACHE_SIZE)
def prefix_trail(prefix: str) -> str:
    """Return a Django `path()` prefix as a trail, `<int:pk>` read as `[int:pk]`."""
    return _DJANGO_PARAMETER.sub(r"[\1]", prefix.strip("/"))


@pure_cache(DEFAULT_CACHE_SIZE)
def regex_trail(regex: str) -> str:
    """Return a `re_path()` route as a trail, read the way Django reverses it.

    A route Django cannot reverse is a wildcard, so no page under it reads as static.
    """
    try:
        route = normalize(regex)[0][0]
    except ValueError:
        return _UNREVERSIBLE_TRAIL
    if not route and regex.strip("^$/"):
        return _UNREVERSIBLE_TRAIL
    return _REGEX_PARAMETER.sub(r"[\1]", route.strip("/"))


def join_trail(head: str, tail: str) -> str:
    """Join two trails with one slash, either of them possibly empty."""
    if not head:
        return tail
    return f"{head}/{tail}" if tail else head


def is_dynamic_trail(url_path: str) -> bool:
    """Whether `url_path` carries a bracket segment, so it routes with parameters."""
    return ROUTE_BRACKET_PATTERN.search(url_path) is not None


def is_route_group(name: str) -> bool:
    """Whether the directory `name` is a route group, which adds nothing to the URL."""
    return name[:1] == "(" and ROUTE_GROUP_PATTERN.fullmatch(name) is not None


def strip_route_groups(raw_trail: str) -> str:
    """Return a file-system trail with its route group segments left out."""
    if "(" not in raw_trail:
        return raw_trail
    return "/".join(
        segment for segment in raw_trail.split("/") if not is_route_group(segment)
    )


def is_intercept_name(name: str) -> bool:
    """Whether the router reads the directory `name` as an intercept, valid or not."""
    return name[:2] == "(."


def parse_intercept(name: str) -> tuple[str, str] | None:
    """Return the marker and the targeted segment of an intercept directory `name`."""
    if not is_intercept_name(name):
        return None
    match = INTERCEPT_PATTERN.fullmatch(name)
    return None if match is None else (match["marker"], match["rest"])


def resolve_intercept(scope_trail: str, marker: str, rest: str) -> str | None:
    """Return the URL trail an intercept targets, `None` when `(..)` passes the root.

    `scope_trail` is the group-free URL trail of the directory holding the intercept.
    """
    if marker == "(.)":
        return join_trail(scope_trail, rest)
    if marker == "(...)":
        return rest
    segments = scope_trail.split("/") if scope_trail else []
    up = len(marker) // len("(..)")
    if up > len(segments):
        return None
    return "/".join([*segments[: len(segments) - up], rest])


@dataclass(frozen=True, slots=True)
class InterceptPage:
    """A page found under an intercept directory and the routed trail it serves over.

    `file` is a `page.py`, virtual beside a lone `template.djx`, as the walk yields one.
    """

    target_trail: str
    file: Path
    source: Path
    marker: str


def normalise_route_name(raw_name: str) -> str:
    """Return the route name a bracket segment maps to, reading `-` as `_`."""
    return raw_name.replace("-", "_")


def captured_names(trail: str) -> tuple[str, ...]:
    """Return the URL kwarg names the brackets of `trail` capture, repeats included."""
    found = (
        match["wild"] or match["param"]
        for match in ROUTE_BRACKET_PATTERN.finditer(trail)
    )
    return tuple(
        normalise_route_name(name.rpartition(":")[2].strip()) for name in found
    )


__all__ = [
    "INTERCEPT_PATTERN",
    "ROUTE_BRACKET_PATTERN",
    "ROUTE_GROUP_PATTERN",
    "InterceptPage",
    "captured_names",
    "is_dynamic_trail",
    "is_intercept_name",
    "is_route_group",
    "join_trail",
    "normalise_route_name",
    "parse_intercept",
    "prefix_trail",
    "regex_trail",
    "resolve_intercept",
    "strip_route_groups",
]
