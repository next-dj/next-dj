"""System checks on the `sitemap.py` files and the robots module themselves."""

from __future__ import annotations

import ast
import os
import reprlib
from collections.abc import Callable
from dataclasses import fields
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from django.conf import settings
from django.core.checks import CheckMessage, Tags

from next.checks import NEXT, SEO, register
from next.conf.shapes import is_int
from next.pages.responses import cache_problems
from next.seo.codes import (
    E_SEO_SOURCE_FUTURE_ANNOTATIONS,
    E_SEO_SOURCE_IMPORT_FAILED,
    E_SEO_SOURCE_VALUE_SHAPE,
    E_SITEMAP_ITEMS_OUTSIDE_TREE_TOP,
    E_SITEMAP_ITEMS_TRAIL_REPEATED,
    W_SITEMAP_BELOW_TREE_TOP,
    W_SITEMAP_ON_CLOSED_SITE,
)
from next.seo.discovery import SITEMAP_MODULE, SLUG, BrokenSource, SeoRoot
from next.seo.manager import robots_setting
from next.seo.markers import CHANGEFREQS, RobotsRule, is_number
from next.seo.registry import sitemap_items_registry
from next.seo.robots import is_sitemap_url
from next.seo.sitemaps import MAX_LIMIT, SitemapOptions
from next.site.config import site_config
from next.utils import WEB_SCHEMES

from .roots import (
    declared_robots,
    loaded_seo_roots,
    robots_source,
    serves_sitemap,
    sitemap_roots,
)


if TYPE_CHECKING:
    import types
    from collections.abc import Iterator


def imports_future_annotations(file_path: Path) -> bool:
    """Whether the module source opens with `from __future__ import annotations`."""
    try:
        tree = ast.parse(file_path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError, UnicodeDecodeError):
        return False
    return any(
        isinstance(node, ast.ImportFrom)
        and node.module == "__future__"
        and any(alias.name == "annotations" for alias in node.names)
        for node in tree.body
    )


def _failed_imports(roots: tuple[SeoRoot, ...]) -> Iterator[tuple[object, object]]:
    """Yield every `sitemap.py` and robots module that raised, with what it raised.

    A robots module whose parent package raised has no file and goes by its name.
    """
    for root in roots:
        if root.sitemap is not None and root.sitemap.error is not None:
            yield root.sitemap.path, root.sitemap.error.__cause__
    robots = robots_source()
    if isinstance(robots, BrokenSource) and robots.cause is not None:
        yield robots.path or robots_setting(), robots.cause


def _module_files(roots: tuple[SeoRoot, ...]) -> Iterator[Path]:
    """Yield every `sitemap.py` and the file of the robots module, imported or not."""
    for root in roots:
        if root.sitemap is not None:
            yield root.sitemap.path
    robots = robots_source()
    if robots is not None and robots.path is not None:
        yield robots.path


@register(Tags.urls, NEXT, SEO)
def check_seo_module_imports(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Require every `sitemap.py` and the robots module to import (`next.seo.E015`)."""
    return [
        E_SEO_SOURCE_IMPORT_FAILED.emit(
            f"{path} failed to import ({type(cause).__name__}: {cause}), so it "
            "declares nothing. Fix the module so its declarations reach the SEO "
            "routes.",
            obj=str(path),
        )
        for path, cause in _failed_imports(loaded_seo_roots())
    ]


@register(Tags.urls, NEXT, SEO)
def check_seo_module_annotations(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Refuse deferred annotations in the SEO source modules (`next.seo.E016`).

    The dependency resolver reads the callables of `sitemap.py` and the robots module.
    """
    return [
        E_SEO_SOURCE_FUTURE_ANNOTATIONS.emit(
            f"{path} imports annotations from __future__, which turns the "
            "annotations of its callables into strings the dependency resolver "
            "cannot read. Drop the import and keep them real.",
            obj=str(path),
        )
        for path in _module_files(loaded_seo_roots())
        if imports_future_annotations(path)
    ]


def _is_string_list(value: object) -> bool:
    return isinstance(value, list | tuple) and all(
        isinstance(item, str) for item in value
    )


def _is_rules(value: object) -> bool:
    return callable(value) or (
        isinstance(value, list | tuple)
        and all(isinstance(item, RobotsRule) for item in value)
    )


def _is_sitemap_urls(value: object) -> bool:
    return callable(value) or (
        isinstance(value, list | tuple) and all(map(is_sitemap_url, value))
    )


type _Shape = tuple[Callable[[Any], bool], str]
type _Attribute = tuple[str, Callable[[Any], bool], str]

_CACHE_SHAPE: Final[_Shape] = (
    lambda value: not cache_problems(value, callable_allowed=False),
    "seconds as an int, False, or a valid next.pages.CacheDict",
)
_BOOL_SHAPE: Final[_Shape] = (lambda value: isinstance(value, bool), "a bool")
_SITEMAP_SHAPES: Final[dict[str, _Shape]] = {
    "changefreq": (
        lambda value: isinstance(value, str) and value in CHANGEFREQS,
        "one of " + ", ".join(sorted(CHANGEFREQS)),
    ),
    "priority": (
        lambda value: is_number(value) and 0 <= value <= 1,
        "a number from 0 to 1",
    ),
    "limit": (
        lambda value: is_int(value) and 0 < value <= MAX_LIMIT,
        f"an int from 1 to {MAX_LIMIT}",
    ),
    "cache": _CACHE_SHAPE,
    "exclude": (_is_string_list, "a list of trail globs"),
    "languages": (_is_string_list, "a list of language codes"),
    "i18n": _BOOL_SHAPE,
    "alternates": _BOOL_SHAPE,
    "x_default": _BOOL_SHAPE,
    "protocol": (
        lambda value: isinstance(value, str) and value in WEB_SCHEMES,
        "'http' or 'https'",
    ),
}
_SITEMAP_ATTRIBUTES: Final[tuple[_Attribute, ...]] = (
    *((field.name, *_SITEMAP_SHAPES[field.name]) for field in fields(SitemapOptions)),
    (
        "section",
        lambda value: isinstance(value, str) and SLUG.fullmatch(value) is not None,
        "a slug naming the sitemap section of the tree",
    ),
)
_ROBOTS_ATTRIBUTES: Final[tuple[_Attribute, ...]] = (
    (
        "rules",
        _is_rules,
        "a list of next.seo.RobotsRule, or a callable taking the request",
    ),
    (
        "sitemaps",
        _is_sitemap_urls,
        (
            "a list of absolute http or https URLs on one line each, or a callable "
            "taking the request"
        ),
    ),
    ("cache", *_CACHE_SHAPE),
)


def _shape_errors(
    path: Path, module: types.ModuleType, attributes: tuple[_Attribute, ...]
) -> list[CheckMessage]:
    """Return `next.seo.E014` for every declared attribute outside its shape."""
    errors: list[CheckMessage] = []
    for name, accepts, expected in attributes:
        value = getattr(module, name, None)
        if value is None or accepts(value):
            continue
        errors.append(
            E_SEO_SOURCE_VALUE_SHAPE.emit(
                f"{path} declares {name} = {reprlib.repr(value)}, expected "
                f"{expected}. The value is not read as written.",
                obj=str(path),
            )
        )
    return errors


def _items_conflicts(path: Path) -> list[CheckMessage]:
    """Return `next.seo.E012` for every trail a `sitemap.py` binds two callables to."""
    return [
        E_SITEMAP_ITEMS_TRAIL_REPEATED.emit(
            f"{path} runs @sitemap.items twice for the trail {conflict.trail!r}, on "
            f"{conflict.replaced} and then on {conflict.kept}, so only "
            f"{conflict.kept} lists its URLs. Merge them into one callable.",
            obj=str(path),
        )
        for conflict in sitemap_items_registry.conflicts()
        if conflict.file == path
    ]


@register(Tags.urls, NEXT, SEO)
def check_seo_module_attributes(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Validate the attributes of the SEO source modules (`next.seo.E014`).

    Two `@sitemap.items` callables on one trail are `next.seo.E012`.
    """
    roots = loaded_seo_roots()
    errors: list[CheckMessage] = []
    for root, module in sitemap_roots(roots):
        errors.extend(_shape_errors(root.sitemap_path, module, _SITEMAP_ATTRIBUTES))
        errors.extend(_items_conflicts(root.sitemap_path))
    robots = declared_robots()
    if robots is not None:
        errors.extend(_shape_errors(robots.path, robots.module, _ROBOTS_ATTRIBUTES))
    return errors


@register(Tags.urls, NEXT, SEO)
def check_sitemap_items_files(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Flag an `@sitemap.items` run outside the root `sitemap.py` (`next.seo.E009`).

    Only the registrations the `sitemap.py` at the top of a routed tree runs are read.
    """
    roots = loaded_seo_roots()
    if not roots:
        return []
    anchors = {root.sitemap.path for root in roots if root.sitemap is not None}
    registered = sitemap_items_registry.registered_names()
    return [
        E_SITEMAP_ITEMS_OUTSIDE_TREE_TOP.emit(
            f"{file_path} runs @sitemap.items on {', '.join(registered[file_path])}, "
            "but only the sitemap.py at the top of a routed page tree is read, so no "
            "sitemap lists them. Run the decorator in that sitemap.py, which may "
            "import the callable.",
            obj=str(file_path),
        )
        for file_path in sorted(registered, key=str)
        if file_path not in anchors
    ]


def _sitemaps_below(root: SeoRoot) -> Iterator[Path]:
    """Yield every `sitemap.py` below the top of the tree."""
    for dirpath, dirnames, filenames in os.walk(root.path):
        dirnames[:] = sorted(name for name in dirnames if name not in root.skip_names)
        if Path(dirpath) != root.path and SITEMAP_MODULE in filenames:
            yield Path(dirpath) / SITEMAP_MODULE


@register(Tags.urls, NEXT, SEO)
def check_sitemaps_below_root(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Warn about a `sitemap.py` below the top of its page tree (`next.seo.W016`)."""
    return [
        W_SITEMAP_BELOW_TREE_TOP.emit(
            f"{file_path} sits below the top of the page tree {root.path}, where no "
            f"sitemap build reads it. Move it to {root.path / SITEMAP_MODULE}.",
            obj=str(file_path),
        )
        for root in loaded_seo_roots()
        for file_path in _sitemaps_below(root)
    ]


@register(NEXT, SEO, deploy=True)
def check_sitemap_on_closed_site(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Warn when a site closed to search mounts `/sitemap.xml` (`next.seo.W015`).

    A robots module raises no warning, since a closed site still publishes its rules.
    """
    if site_config().indexable is not False or not serves_sitemap():
        return []
    return [
        W_SITEMAP_ON_CLOSED_SITE.emit(
            "NEXT_FRAMEWORK['SITE']['INDEXABLE'] is False, so every page renders "
            "noindex and /sitemap.xml answers 404, yet a sitemap source mounts the "
            "route. Remove the key, answer per request through a callable, or drop "
            "the sitemap sources if the site is private.",
            obj=settings,
        )
    ]


__all__ = [
    "check_seo_module_annotations",
    "check_seo_module_attributes",
    "check_seo_module_imports",
    "check_sitemap_items_files",
    "check_sitemap_on_closed_site",
    "check_sitemaps_below_root",
    "imports_future_annotations",
]
