"""System checks on the robots module `/robots.txt` serves."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any, Final

from django.core.checks import CheckMessage, Tags
from django.urls import NoReverseMatch
from django.urls.converters import get_converters

from next.checks import NEXT, SEO, register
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
from next.utils import UNMOUNTED, PageRoot

from .roots import (
    checked_noindex,
    declared_robots,
    items_trails,
    loaded_seo_roots,
    serves_sitemap,
    sitemap_roots,
)


if TYPE_CHECKING:
    import types

    from next.seo.discovery import SeoRoot


SITEMAP_URL: Final = "/sitemap.xml"
_PARAMETER: Final = re.compile(r"<(?P<converter>[^>:]+):(?P<name>[^>]+)>")
_PLACEHOLDERS: Final = ("0", "x", "00000000-0000-0000-0000-000000000000")


def _reverse(root: PageRoot, trail: str, kwargs: dict[str, Any]) -> str | None:
    try:
        return page_reverse_in(root.namespace, trail, kwargs)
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


def route_path(trail: str, root: PageRoot = UNMOUNTED) -> str | None:
    """Return the URL path of `trail` up to its first parameter, `None` if unknown.

    Placeholder values fill the parameters, those of the include over `root` too.
    """
    route = _route(root.route_trail(trail))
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
    url = _reverse(root, trail, kwargs)
    if url is None or not url.endswith(filled):
        return None
    return url[: len(url) - len(filled)] + route.split("<", 1)[0]


def route_paths(root: SeoRoot) -> dict[str, str]:
    """Return the URL path of every trail, a dynamic one up to its first parameter."""
    paths: dict[str, str] = {}
    for trail in root.trails:
        path = route_path(trail, root.root)
        if path is not None:
            paths[trail] = path
    return paths


def _sitemap_paths(root: SeoRoot, module: types.ModuleType) -> set[str]:
    """Return the URL paths the sitemap of `root` lists."""
    exclude = SitemapOptions.read(module).exclude
    listed = set(
        static_trails(
            root.root, listed_trails(root.trails, exclude, noindex=checked_noindex)
        )
    )
    listed |= items_trails(root)
    return {path for trail, path in route_paths(root).items() if trail in listed}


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


def _noindex_paths(roots: tuple[SeoRoot, ...]) -> set[str]:
    """Return the URL path of every routed page that renders noindex.

    Every page counts on a site `INDEXABLE` closes, not on one only `DEBUG` closes.
    """
    closed = not indexable_without_request() and not debug_closed()
    return {
        path
        for root in roots
        for trail, path in route_paths(root).items()
        if closed or checked_noindex(root.trails[trail])
    }


def _listed_paths(roots: tuple[SeoRoot, ...]) -> set[str]:
    """Return every URL path the served sitemaps list, with `/sitemap.xml` itself."""
    if not serves_sitemap() or not indexable_without_request():
        return set()
    found = {SITEMAP_URL}
    for root, module in sitemap_roots(roots):
        found |= _sitemap_paths(root, module)
    return found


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
    roots = loaded_seo_roots()
    warnings: list[CheckMessage] = []
    listed = _listed_paths(roots)
    noindex = _noindex_paths(roots)
    source = robots.path
    for prefix in disallows:
        invited = _covered(prefix, listed, allows)
        if invited:
            warnings.append(
                W_ROBOTS_DISALLOWS_SITEMAP_URLS.emit(
                    f"{source} disallows {prefix!r}, which covers "
                    f"{', '.join(invited)}, URLs the sitemap lists for crawlers. "
                    "Narrow the Disallow, or drop the URLs from the sitemap through "
                    "exclude.",
                    obj=str(source),
                )
            )
        hidden = _covered(prefix, noindex, allows)
        if hidden:
            warnings.append(
                W_ROBOTS_DISALLOWS_NOINDEX_PAGES.emit(
                    f"{source} disallows {prefix!r}, which covers "
                    f"{', '.join(hidden)}, pages that render noindex. A blocked "
                    "crawler never reads the noindex, so links from other sites keep "
                    "the page indexed. Allow the path and keep the noindex.",
                    obj=str(source),
                )
            )
    return warnings


__all__ = ["SITEMAP_URL", "check_robots_disallow", "route_path", "route_paths"]
