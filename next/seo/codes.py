"""Check codes of the seo area."""

from typing import Final

from next.checks import CheckCode


E_SEO_SOURCE_IMPORT_FAILED: Final = CheckCode("next.seo.E001")
"""A `sitemap.py` or a `robots.py` raises on import.

The cause is named, a `RobotsRuleError` among them. The route stays and does not fall
back to another source, a broken `sitemap.py` answering 404 and a broken `robots.py`
answering 503, since a crawler reads a 404 on `/robots.txt` as no restriction at all.
"""

E_SITEMAP_ITEMS_TRAIL_UNROUTED: Final = CheckCode("next.seo.E002")
"""An `@sitemap.items` trail is routed by no page of its tree.

The sitemap raises when built.
"""

E_SITEMAP_TEMPLATES_MISSING: Final = CheckCode("next.seo.E003")
"""A `sitemap.py` exists and `sitemap.xml` or `sitemap_index.xml` does not load.

`django.contrib.sitemaps` is not installed or the template backend has no `APP_DIRS`.
"""

E_SEO_SOURCE_VALUE_SHAPE: Final = CheckCode("next.seo.E004")
"""A module attribute of `sitemap.py` or `robots.py` is outside its shape.

The causes are a `changefreq` outside the protocol, a `priority` outside 0 to 1, a
`limit` outside 1 to 50000, a `cache` that is no int, `False`, or `CacheDict`, an
`exclude` or `languages` that is not a list of strings, an `i18n`, `alternates`, or
`x_default` that is not a bool, a `protocol` outside `http` and `https`, or a `section`
that is no slug. In `robots.py` it covers a `rules` that is no list of `RobotsRule` or
callable, and a `sitemaps` entry that is no one-line absolute http or https URL.
"""

E_SEO_TEXT_FILE_MULTIPLE_SOURCES: Final = CheckCode("next.seo.E005")
"""More than one source serves `/robots.txt`, and only the first answers.

The sources are a `robots.py` beside a `robots.txt` or a source in two page roots. The
message names the source that answers and those ignored. At runtime the same choice is
logged at most once every ten minutes under `DEBUG` and never in production, so in
production this check is the only report.
"""

E_SEO_ROUTE_SHADOWS_PAGE: Final = CheckCode("next.seo.E006")
"""A page directory is named after an address the SEO sources serve.

The address is `sitemap.xml`, `sitemap-<section>.xml`, or `robots.txt`, so the page
answers its own path, such as `/sitemap.xml/`, beside the framework route. Crawlers and
visitors then reach two different documents, and the message names both paths. A
urlpattern of the project answering the address first is `next.seo.W005`.
"""

E_SITEMAP_SECTION_COLLISION: Final = CheckCode("next.seo.E007")
"""Two sources serve one sitemap section name, and only the first is listed.

The sources are two page trees, an `@sitemap.items(section=...)`, or a backend.
"""

E_SEO_TEXT_FILE_NOT_UTF8: Final = CheckCode("next.seo.E008")
"""A static `robots.txt` does not decode as UTF-8."""

E_SITEMAP_ITEMS_OUTSIDE_TREE_TOP: Final = CheckCode("next.seo.E009")
"""`@sitemap.items` runs in a file no sitemap build reads.

Only the `sitemap.py` at the top of a routed page tree is read, so a nested
`sitemap.py`, a `page.py`, or a helper is not. A registration binds to the file running
the decorator, so run it in the root `sitemap.py`, which may import the callable.
"""

E_SEO_SOURCE_FUTURE_ANNOTATIONS: Final = CheckCode("next.seo.E010")
"""A `sitemap.py` or a `robots.py` opens with `from __future__ import annotations`.

That turns the annotations the dependency resolver reads into strings.
"""

E_SITEMAP_BACKEND_INVALID: Final = CheckCode("next.seo.E011")
"""`SEO['SITEMAP_BACKENDS']` is no list or holds a bad entry.

An entry is bad when it is no mapping with a `BACKEND` naming a `SitemapBackend`
subclass, or carries an `OPTIONS` that is no mapping.
"""

E_SITEMAP_ITEMS_TRAIL_REPEATED: Final = CheckCode("next.seo.E012")
"""A `sitemap.py` runs `@sitemap.items` twice for one trail.

Only the later one lists its URLs. Merging the two, which the message names, clears it.
"""

W_SITEMAP_LIMIT_EXCEEDS_ALTERNATES: Final = CheckCode("next.seo.W001")
"""A `sitemap.py` with `i18n` and `alternates` sets a `limit` that a page cannot fit.

Every URL links each language, so a page of alternates fits only
`50000 // (languages + 1 + x_default)` URLs in 50 MB. The section lists that smaller
number per page, and the message names it as the highest `limit` to set.
"""

W_SITEMAP_SECTIONS_RAISED: Final = CheckCode("next.seo.W002")
"""A `SITEMAP_BACKENDS` backend raises from `sections(None)`.

The checks call it without a request to compare its section names with the others, so
`next.seo.E007` cannot read its sections. The message names the dotted backend class and
what it raised, and the fix is to make `sections()` answer without a request.
"""

W_SITEMAP_DYNAMIC_ROUTE_UNLISTED: Final = CheckCode("next.seo.W003")
"""A dynamic route of a tree with a `sitemap.py` has no `@sitemap.items` callable.

The route matches no `exclude` glob and is not `noindex` by its static metadata, so the
sitemap lists no URL for it until an `@sitemap.items` callable names it.
"""

W_SITEMAP_NOINDEX_ITEMS: Final = CheckCode("next.seo.W004")
"""An `@sitemap.items` trail names a page whose static metadata is `noindex`.

The sitemap lists a page whose tag keeps it out of the index. Silent while the site is
closed to search, since such a site serves no sitemap.
"""

W_SEO_ROUTE_BEHIND_URLCONF: Final = CheckCode("next.seo.W005")
"""A served SEO route does not resolve to the framework view at the host root.

The route is `/sitemap.xml` or `/robots.txt` under the `ROOT_URLCONF` of the project.
The cause is that `include("next.urls")` sits under a prefix or inside `i18n_patterns`,
or that a pattern of the project answers the address first.
"""

W_ROBOTS_DISALLOWS_SITEMAP_URLS: Final = CheckCode("next.seo.W006")
"""A `Disallow` of `robots.py` covers a URL the sitemap lists, or `/sitemap.xml` itself.

A dynamic route counts by its URL cut at the first parameter, reversed with placeholder
values, so a tree of dynamic routes alone is checked too, and a trail whose converter
takes no placeholder, a custom converter for one, is skipped. Only the groups of static
`rules` that name `*` are read, since a crawler named in a group of its own follows that
group alone, and the check is silent while the site is closed to search.
"""

W_ROBOTS_DISALLOWS_NOINDEX_PAGES: Final = CheckCode("next.seo.W007")
"""A `Disallow` of `robots.py` covers a `noindex` page.

A crawler kept out never reads the `noindex` tag of the page. Dynamic routes and the
groups read count as `next.seo.W006` describes.
"""

W_SEO_SOURCE_BELOW_TREE_TOP: Final = CheckCode("next.seo.W008")
"""A `sitemap.py`, `robots.py`, or `robots.txt` sits below the top of its page tree.

Nothing reads it there.
"""

W_ROBOTS_NO_SITEMAP_LINE: Final = CheckCode("next.seo.W009")
"""A static `robots.txt` names no `Sitemap:` line while the project serves a sitemap.

A static file is served as written. Silent while the site is closed to search.
"""

W_SITEMAP_SECTION_LABEL_SHARED: Final = CheckCode("next.seo.W010")
"""Two page roots take the same sitemap section label.

The trees then serve as numbered sections in router order, and the message lists the
sections actually served. Routing them from differently named directories or from
different apps keeps the section addresses stable.
"""

W_SITEMAP_I18N_OPTIONS_INVALID: Final = CheckCode("next.seo.W011")
"""The i18n options of a `sitemap.py` take no effect as written.

The cases are `alternates` or `x_default` without `i18n`, `x_default` without
`alternates`, or a `languages` code outside `settings.LANGUAGES`. Each problem names its
own fix, setting the option it needs or dropping the one not read.
"""

W_SITEMAP_I18N_WITHOUT_PATTERNS: Final = CheckCode("next.seo.W012")
"""A `sitemap.py` sets `i18n = True` while `ROOT_URLCONF` holds no `i18n_patterns()`.

Every language then lists the same URL.
"""

W_SITEMAP_ITEMS_EXCLUDED: Final = CheckCode("next.seo.W013")
"""An `@sitemap.items` trail matches an `exclude` glob of the same file.

Its URLs are dropped.
"""

W_SEO_SOURCES_ON_CLOSED_SITE: Final = CheckCode("next.seo.W014")
"""`SITE["INDEXABLE"]` is `False` while the site publishes crawler sources.

The site still publishes a `sitemap.py` or a robots source for crawlers. A site private
by design serves none of them and triggers no warning. The check carries `deploy=True`
and the `seo` tag, so only `manage.py check --deploy` runs it.
"""

__all__ = [
    "E_SEO_ROUTE_SHADOWS_PAGE",
    "E_SEO_SOURCE_FUTURE_ANNOTATIONS",
    "E_SEO_SOURCE_IMPORT_FAILED",
    "E_SEO_SOURCE_VALUE_SHAPE",
    "E_SEO_TEXT_FILE_MULTIPLE_SOURCES",
    "E_SEO_TEXT_FILE_NOT_UTF8",
    "E_SITEMAP_BACKEND_INVALID",
    "E_SITEMAP_ITEMS_OUTSIDE_TREE_TOP",
    "E_SITEMAP_ITEMS_TRAIL_REPEATED",
    "E_SITEMAP_ITEMS_TRAIL_UNROUTED",
    "E_SITEMAP_SECTION_COLLISION",
    "E_SITEMAP_TEMPLATES_MISSING",
    "W_ROBOTS_DISALLOWS_NOINDEX_PAGES",
    "W_ROBOTS_DISALLOWS_SITEMAP_URLS",
    "W_ROBOTS_NO_SITEMAP_LINE",
    "W_SEO_ROUTE_BEHIND_URLCONF",
    "W_SEO_SOURCES_ON_CLOSED_SITE",
    "W_SEO_SOURCE_BELOW_TREE_TOP",
    "W_SITEMAP_DYNAMIC_ROUTE_UNLISTED",
    "W_SITEMAP_I18N_OPTIONS_INVALID",
    "W_SITEMAP_I18N_WITHOUT_PATTERNS",
    "W_SITEMAP_ITEMS_EXCLUDED",
    "W_SITEMAP_LIMIT_EXCEEDS_ALTERNATES",
    "W_SITEMAP_NOINDEX_ITEMS",
    "W_SITEMAP_SECTIONS_RAISED",
    "W_SITEMAP_SECTION_LABEL_SHARED",
]
