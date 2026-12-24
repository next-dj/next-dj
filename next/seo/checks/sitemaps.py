"""System checks on what the `sitemap.py` of every page tree and each backend lists."""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from django.conf import settings
from django.core.checks import CheckMessage, Tags
from django.template import TemplateDoesNotExist
from django.template.loader import get_template

from next.checks import NEXT, SEO, register
from next.checks.urlconfs import in_urlconf, urlconf_name
from next.conf.shapes import is_int
from next.diagnostics import Capture
from next.grammar import is_dynamic_trail
from next.pages.protocol import page_protocol
from next.seo.backends import PageTreeSitemapBackend, backend_path
from next.seo.codes import (
    E_SITEMAP_ITEMS_TRAIL_UNROUTED,
    E_SITEMAP_SECTION_COLLISION,
    E_SITEMAP_TEMPLATES_MISSING,
    W_SITEMAP_DYNAMIC_ROUTE_UNLISTED,
    W_SITEMAP_I18N_OPTIONS_INVALID,
    W_SITEMAP_I18N_WITHOUT_PATTERNS,
    W_SITEMAP_ITEMS_EXCLUDED,
    W_SITEMAP_LIMIT_EXCEEDS_ALTERNATES,
    W_SITEMAP_NOINDEX_ITEMS,
    W_SITEMAP_SECTION_LABEL_SHARED,
    W_SITEMAP_SECTIONS_RAISED,
)
from next.seo.manager import seo_manager
from next.seo.sitemaps import (
    SitemapOptions,
    effective_limit,
    is_excluded,
    sitemap_languages,
)
from next.site.config import indexable_without_request
from next.urlconfs import language_prefixes, served_urlconfs
from next.urls.urlconf import mount_in

from .roots import (
    checked_noindex,
    declares_sitemap,
    items_trails,
    loaded_seo_roots,
    mounted_trees,
    sitemap_roots,
)


if TYPE_CHECKING:
    import types
    from collections.abc import Iterator
    from pathlib import Path

    from next.seo.discovery import MountedRoot, SeoRoot
    from next.urlconfs import Urlconf


_SITEMAP_TEMPLATES: Final = ("sitemap.xml", "sitemap_index.xml")


@register(Tags.urls, NEXT, SEO)
def check_sitemap_items_trails(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Require every `@sitemap.items` trail to be routed (`next.seo.E002`)."""
    roots = loaded_seo_roots()
    errors: list[CheckMessage] = []
    for root, _module in sitemap_roots(roots):
        source = root.sitemap_path
        errors.extend(
            E_SITEMAP_ITEMS_TRAIL_UNROUTED.emit(
                f"@sitemap.items({entry.trail!r}) in {source} names a trail no page "
                f"under {root.path} routes, so the sitemap raises when built. "
                "Name the trail of a page.py in the tree, like 'posts/[slug]'.",
                obj=str(source),
            )
            for entry in root.items_entries()
            if entry.trail not in root.trails
        )
    return errors


def _missing_templates() -> list[str]:
    missing: list[str] = []
    for name in _SITEMAP_TEMPLATES:
        try:
            get_template(name)
        except TemplateDoesNotExist:
            missing.append(name)
    return missing


@register(Tags.templates, NEXT, SEO)
def check_sitemap_templates(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Require the sitemap templates to load beside a `sitemap.py` (`next.seo.E003`).

    The XML comes from `django.contrib.sitemaps`, found only through `APP_DIRS`.
    """
    roots = loaded_seo_roots()
    errors: list[CheckMessage] = []
    if not declares_sitemap(roots):
        return errors
    missing = _missing_templates()
    if missing:
        errors.append(
            E_SITEMAP_TEMPLATES_MISSING.emit(
                f"The sitemap templates {', '.join(missing)} do not load, so "
                "/sitemap.xml fails to render. Add 'django.contrib.sitemaps' to "
                "INSTALLED_APPS and keep APP_DIRS=True on the Django template "
                "backend.",
                obj=settings,
            )
        )
    return errors


@register(Tags.urls, NEXT, SEO)
def check_sitemap_section_labels(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Warn when page trees share one sitemap section label (`next.seo.W010`)."""
    return [
        warning
        for urlconf, trees in mounted_trees()
        if declares_sitemap(tuple(tree.root for tree in trees))
        for warning in _shared_labels(urlconf, trees)
    ]


def _shared_labels(
    urlconf: Urlconf, trees: tuple[MountedRoot, ...]
) -> Iterator[CheckMessage]:
    """Yield `next.seo.W010` for every label several trees of `urlconf` share."""
    groups: dict[str, list[MountedRoot]] = {}
    for tree in trees:
        groups.setdefault(tree.root.label, []).append(tree)
    for label, group in groups.items():
        if len(group) == 1:
            continue
        listed = ", ".join(str(tree.root.path) for tree in group)
        served = ", ".join(tree.section for tree in group)
        yield W_SITEMAP_SECTION_LABEL_SHARED.emit(
            f"Page trees {listed} share the sitemap section label "
            f"{label!r}{in_urlconf(urlconf)}, so the trees serve as the numbered "
            f"sections {served}, in router order. Name each tree with section = "
            "'<slug>' in its sitemap.py for stable section addresses.",
            obj=str(group[1].root.path),
        )


@register(Tags.urls, NEXT, SEO)
def check_sitemap_dynamic_routes(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Warn of a dynamic route the sitemap neither lists nor excludes (`next.seo.W003`).

    A route whose static metadata sets noindex is never listed, so it is skipped, and
    so is a page outside the protocol, which hides its address.
    """
    roots = loaded_seo_roots()
    warnings: list[CheckMessage] = []
    for root, module in sitemap_roots(roots):
        globs = SitemapOptions.read(module).exclude
        listed = items_trails(root)
        source = root.sitemap_path
        for trail, page_path in root.trails.items():
            if not is_dynamic_trail(trail) or trail in listed:
                continue
            if not page_protocol(page_path):
                continue
            if is_excluded(trail, globs) or checked_noindex(page_path):
                continue
            warnings.append(
                W_SITEMAP_DYNAMIC_ROUTE_UNLISTED.emit(
                    f"{page_path} routes the dynamic trail {trail!r}, for which the "
                    f"sitemap of {root.path} lists no URLs. Declare them with "
                    f"@sitemap.items({trail!r}) in {source}, or add a glob covering "
                    "the trail to exclude.",
                    obj=str(page_path),
                )
            )
    return warnings


@register(Tags.urls, NEXT, SEO)
def check_sitemap_noindex_items(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Warn when `@sitemap.items` lists a trail whose page is noindex (`next.seo.W004`).

    A closed site is skipped, since it serves no sitemap and every page is noindex.
    """
    roots = loaded_seo_roots()
    warnings: list[CheckMessage] = []
    if not indexable_without_request():
        return warnings
    for root, _module in sitemap_roots(roots):
        source = root.sitemap_path
        for trail in sorted(items_trails(root)):
            page_path = root.trails.get(trail)
            if page_path is None or not checked_noindex(page_path):
                continue
            warnings.append(
                W_SITEMAP_NOINDEX_ITEMS.emit(
                    f"{page_path} is noindex by its static metadata, but "
                    f"@sitemap.items({trail!r}) in {source} puts its URLs in the "
                    "sitemap. Drop the entries, or let the page be indexed.",
                    obj=str(page_path),
                )
            )
    return warnings


def _i18n_problems(options: SitemapOptions) -> list[str]:
    """Return every inconsistent i18n option of a `sitemap.py`, each with its fix."""
    problems: list[str] = []
    if not options.i18n and (options.alternates or options.x_default):
        problems.append(
            "alternates and x_default take effect only with i18n = True. Set "
            "i18n = True, or drop alternates and x_default"
        )
    if options.x_default and not options.alternates:
        problems.append(
            "x_default takes effect only with alternates = True. Set "
            "alternates = True, or drop x_default"
        )
    known = {code for code, _name in settings.LANGUAGES}
    unknown = sorted(set(options.languages or ()) - known)
    if unknown:
        joined = ", ".join(repr(code) for code in unknown)
        problems.append(
            f"languages names {joined}, which settings.LANGUAGES lacks. Add the "
            "codes to settings.LANGUAGES, or drop them from languages"
        )
    return problems


def _limit_warning(source: Path, module: types.ModuleType) -> CheckMessage | None:
    """Return `next.seo.W001` when a declared `limit` exceeds the alternates one."""
    declared = getattr(module, "limit", None)
    if not is_int(declared) or declared <= 0:
        return None
    options = SitemapOptions.read(module)
    languages = sitemap_languages(options)
    effective = effective_limit(options, languages)
    if options.limit <= effective:
        return None
    links = len(languages)
    default = " and x-default" if options.x_default else ""
    return W_SITEMAP_LIMIT_EXCEEDS_ALTERNATES.emit(
        f"{source} sets limit = {declared}, but every URL also links its "
        f"{links} languages{default} under alternates, so a page that long could "
        f"exceed the 50 MB limit of a sitemap, and pages hold {effective} URLs "
        f"instead. Lower limit to {effective} or less, or drop it.",
        obj=str(source),
    )


@register(Tags.urls, NEXT, SEO)
def check_sitemap_i18n_options(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Warn about i18n options without effect and oversized pages.

    Without `i18n_patterns` every language reverses to one URL, listed once per code.
    """
    roots = loaded_seo_roots()
    warnings: list[CheckMessage] = []
    for root, module in sitemap_roots(roots):
        options = SitemapOptions.read(module)
        source = root.sitemap_path
        warnings.extend(
            W_SITEMAP_I18N_OPTIONS_INVALID.emit(
                f"{source}: {problem}.", obj=str(source)
            )
            for problem in _i18n_problems(options)
        )
        limit = _limit_warning(source, module)
        warnings.extend(() if limit is None else (limit,))
        if options.i18n:
            warnings.extend(_unprefixed_languages(root))
    return warnings


def _unprefixed_languages(root: SeoRoot) -> Iterator[CheckMessage]:
    """Yield `next.seo.W012` for every URLconf that includes `root` in one language."""
    source = root.sitemap_path
    for urlconf in served_urlconfs():
        if mount_in(root.root, urlconf) is None or language_prefixes(urlconf)[0]:
            continue
        yield W_SITEMAP_I18N_WITHOUT_PATTERNS.emit(
            f"{source} sets i18n = True, but {urlconf_name(urlconf)} mounts no "
            "i18n_patterns(), so every language lists the same URLs again. "
            "Mount the pages under i18n_patterns() or drop i18n.",
            obj=str(source),
        )


@register(Tags.urls, NEXT, SEO)
def check_sitemap_excluded_items(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Warn when `@sitemap.items` names a trail `exclude` drops (`next.seo.W013`)."""
    roots = loaded_seo_roots()
    warnings: list[CheckMessage] = []
    for root, module in sitemap_roots(roots):
        globs = SitemapOptions.read(module).exclude
        source = root.sitemap_path
        warnings.extend(
            W_SITEMAP_ITEMS_EXCLUDED.emit(
                f"@sitemap.items({trail!r}) in {source} lists URLs of a trail "
                "exclude covers, so the sitemap drops all of them. Narrow the "
                "glob, or drop the declaration.",
                obj=str(source),
            )
            for trail in sorted(items_trails(root))
            if is_excluded(trail, globs)
        )
    return warnings


def _tree_sections(trees: tuple[MountedRoot, ...]) -> Iterator[tuple[str, str]]:
    """Yield every section the page trees serve, with the source declaring it."""
    for tree in trees:
        root, own = tree.root, tree.section
        if root.sitemap_module is None:
            continue
        yield own, str(root.sitemap_path)
        named = {
            entry.section
            for entry in root.items_entries()
            if entry.section is not None and entry.section != own
        }
        for name in sorted(named):
            yield name, f"@sitemap.items(section={name!r}) in {root.sitemap_path}"


def _backend_sections() -> tuple[list[tuple[str, str]], list[CheckMessage]]:
    """Return the sections every other backend serves, each with its backend.

    A backend whose `sections(None)` raises is `next.seo.W002` and serves none here.
    """
    pairs: list[tuple[str, str]] = []
    warnings: list[CheckMessage] = []
    for backend in seo_manager.backends:
        if isinstance(backend, PageTreeSitemapBackend):
            continue
        name = backend_path(backend)
        capture = Capture()
        with capture:
            sections = list(backend.sections(None))
        exc = capture.error
        if exc is not None:
            warnings.append(
                W_SITEMAP_SECTIONS_RAISED.emit(
                    f"{name}.sections(None) raised {type(exc).__name__}: {exc}, so "
                    "the checks cannot compare its sitemap sections with the "
                    "others. Make sections() work without a request, which is None "
                    "in a system check.",
                    obj=name,
                )
            )
            continue
        pairs.extend((section, name) for section in sections)
    return pairs, warnings


@register(Tags.urls, NEXT, SEO)
def check_sitemap_section_collisions(
    *args: object, **kwargs: object
) -> list[CheckMessage]:
    """Flag two sources serving one sitemap section (`next.seo.E007`, `next.seo.W002`).

    The first source keeps the name, so the second one is never listed.
    """
    backend_sections, messages = _backend_sections()
    for urlconf, trees in mounted_trees():
        sections = (*_tree_sections(trees), *backend_sections)
        messages.extend(_section_collisions(urlconf, sections))
    return messages


def _section_collisions(
    urlconf: Urlconf, sections: tuple[tuple[str, str], ...]
) -> Iterator[CheckMessage]:
    """Yield `next.seo.E007` for every section a second source of `urlconf` serves."""
    owners: dict[str, str] = {}
    for section, source in sections:
        first = owners.setdefault(section, source)
        if first == source:
            continue
        yield E_SITEMAP_SECTION_COLLISION.emit(
            f"{source} serves the sitemap section {section!r}{in_urlconf(urlconf)}, "
            f"which {first} already serves, so only the first one is listed. Give one "
            "of them another section name.",
            obj=source,
        )


__all__ = [
    "check_sitemap_dynamic_routes",
    "check_sitemap_excluded_items",
    "check_sitemap_i18n_options",
    "check_sitemap_items_trails",
    "check_sitemap_noindex_items",
    "check_sitemap_section_collisions",
    "check_sitemap_section_labels",
    "check_sitemap_templates",
]
