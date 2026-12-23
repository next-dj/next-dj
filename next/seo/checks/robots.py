"""System checks on the robots module `/robots.txt` serves."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any, Final

from django.core.checks import CheckMessage, Tags
from django.urls import NoReverseMatch
from django.urls.converters import get_converters

from next.checks import NEXT, SEO, register
from next.checks.urlconfs import in_urlconf
from next.seo.codes import (
    W_ROBOTS_DISALLOWS_NOINDEX_PAGES,
    W_ROBOTS_DISALLOWS_SITEMAP_URLS,
)
from next.seo.robots import declared_rules, rule_pattern
from next.seo.sitemaps import SitemapOptions, listed_trails, static_trails
from next.site.config import debug_closed, indexable_without_request
from next.urls.errors import URLParameterError
from next.urls.parser import default_url_parser
from next.urls.reverse import page_reverse_in

from .roots import (
    checked_noindex,
    declared_robots,
    items_trails,
    mounted_trees,
    serves_sitemap,
)


if TYPE_CHECKING:
    import types
    from collections.abc import Iterator
    from pathlib import Path

    from next.seo.discovery import MountedRoot
    from next.urlconfs import Urlconf
    from next.utils import TreeMount


SITEMAP_URL: Final = "/sitemap.xml"
_PARAMETER: Final = re.compile(r"<(?P<converter>[^>:]+):(?P<name>[^>]+)>")
_PLACEHOLDERS: Final = ("0", "x", "00000000-0000-0000-0000-000000000000")


def _reverse(at: TreeMount, trail: str, kwargs: dict[str, Any]) -> str | None:
    try:
        return page_reverse_in(at.namespace, trail, kwargs, at.urlconf)
    except NoReverseMatch:
        return None


def _route(trail: str) -> str | None:
    try:
        return default_url_parser.parse_url_pattern(trail)[0]
    except URLParameterError:
        return None


def _placeholder(converter_name: str) -> tuple[object, str] | None:
    """Return a value the named converter accepts, with its URL text."""
    converter = get_converters().get(converter_name)
    if converter is None:
        return None
    for text in _PLACEHOLDERS:
        if re.fullmatch(converter.regex, text) is None:
            continue
        try:
            return converter.to_python(text), text
        except ValueError:
            continue
    return None


def route_path(trail: str, at: TreeMount) -> str | None:
    """Return the URL path of `trail` up to its first parameter, `None` if unknown.

    Placeholder values fill the parameters, those of the includes above `at` too.
    """
    route = _route(at.route_trail(trail))
    if route is None:
        return None
    kwargs: dict[str, Any] = {}
    filled = route
    for match in _PARAMETER.finditer(route):
        placeholder = _placeholder(match["converter"])
        if placeholder is None:
            return None
        kwargs[match["name"]], text = placeholder
        filled = filled.replace(match[0], text, 1)
    url = _reverse(at, trail, kwargs)
    if url is None or not url.endswith(filled):
        return None
    return url[: len(url) - len(filled)] + route.split("<", 1)[0]


def route_paths(tree: MountedRoot) -> dict[str, str]:
    """Return the URL path of every trail, a dynamic one up to its first parameter."""
    paths: dict[str, str] = {}
    for trail in tree.root.trails:
        path = route_path(trail, tree.at)
        if path is not None:
            paths[trail] = path
    return paths


def _sitemap_paths(tree: MountedRoot) -> set[str]:
    """Return the URL paths the sitemap of `tree` lists, none without a module."""
    root = tree.root
    module = root.sitemap_module
    if module is None:
        return set()
    exclude = SitemapOptions.read(module).exclude
    listed = set(
        static_trails(
            tree.at, listed_trails(root.trails, exclude, noindex=checked_noindex)
        )
    )
    listed |= items_trails(root)
    return {path for trail, path in route_paths(tree).items() if trail in listed}


def _star_rules(module: types.ModuleType) -> tuple[list[str], list[str]]:
    """Return the `Allow` and `Disallow` values of the static groups that apply to `*`.

    A crawler named in a group of its own follows that group alone and skips `*`.
    """
    rules = [rule for rule in declared_rules(module) if "*" in rule.user_agents]
    allows = [prefix for rule in rules for prefix in rule.allow]
    disallows = [prefix for rule in rules for prefix in rule.disallow]
    return allows, disallows


def _covered(prefix: str, paths: set[str], allows: list[str]) -> list[str]:
    """Return the paths `prefix` blocks, minus those an equal or longer `Allow` matches.

    RFC 9309 applies the longest matching rule, and `Allow` takes precedence on a tie.
    """
    regex = rule_pattern(prefix)
    rivals = [rule_pattern(allow) for allow in allows if len(allow) >= len(prefix)]
    return sorted(
        path
        for path in paths
        if regex.match(path) and not any(rival.match(path) for rival in rivals)
    )


def _noindex_paths(trees: tuple[MountedRoot, ...]) -> set[str]:
    """Return the URL path of every routed page that renders noindex.

    Every page counts on a site `INDEXABLE` closes, not on one only `DEBUG` closes.
    """
    closed = not indexable_without_request() and not debug_closed()
    return {
        path
        for tree in trees
        for trail, path in route_paths(tree).items()
        if closed or checked_noindex(tree.root.trails[trail])
    }


def _listed_paths(urlconf: Urlconf, trees: tuple[MountedRoot, ...]) -> set[str]:
    """Return every URL path the sitemap of `urlconf` lists, with its own address."""
    if not serves_sitemap(urlconf) or not indexable_without_request():
        return set()
    return {SITEMAP_URL}.union(*map(_sitemap_paths, trees))


@register(Tags.urls, NEXT, SEO)
def check_robots_disallow(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Compare the `Disallow` rules of static `*` groups with the listed URLs.

    `next.seo.W006` flags a blocked listed URL, `next.seo.W017` a blocked noindex page.
    """
    robots = declared_robots()
    if robots is None:
        return []
    allows, disallows = _star_rules(robots.module)
    if not disallows:
        return []
    return [
        warning
        for urlconf, trees in mounted_trees()
        for prefix, listed, hidden in _blocked(urlconf, trees, allows, disallows)
        for warning in _disallow_warnings(robots.path, prefix, urlconf, listed, hidden)
    ]


def _blocked(
    urlconf: Urlconf,
    trees: tuple[MountedRoot, ...],
    allows: list[str],
    disallows: list[str],
) -> Iterator[tuple[str, list[str], list[str]]]:
    """Yield each `Disallow` with the listed and the noindex paths it blocks."""
    listed = _listed_paths(urlconf, trees)
    noindex = _noindex_paths(trees)
    for prefix in disallows:
        yield (
            prefix,
            _covered(prefix, listed, allows),
            _covered(prefix, noindex, allows),
        )


def _disallow_warnings(
    source: Path, prefix: str, urlconf: Urlconf, listed: list[str], hidden: list[str]
) -> Iterator[CheckMessage]:
    """Yield the warnings of one `Disallow` for the paths it blocks in `urlconf`."""
    head = f"{source} disallows {prefix!r}, which{in_urlconf(urlconf)} covers"
    if listed:
        yield W_ROBOTS_DISALLOWS_SITEMAP_URLS.emit(
            f"{head} {', '.join(listed)}, URLs the sitemap lists for crawlers. "
            "Narrow the Disallow, or drop the URLs from the sitemap through exclude.",
            obj=str(source),
        )
    if hidden:
        yield W_ROBOTS_DISALLOWS_NOINDEX_PAGES.emit(
            f"{head} {', '.join(hidden)}, pages that render noindex. A blocked "
            "crawler never reads the noindex, so links from other sites keep "
            "the page indexed. Allow the path and keep the noindex.",
            obj=str(source),
        )


__all__ = ["SITEMAP_URL", "check_robots_disallow", "route_path", "route_paths"]
