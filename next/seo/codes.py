"""Check codes of the seo area."""

from typing import Final

from next.checks import CheckCode


E_SITEMAP_ITEMS_TRAIL_UNROUTED: Final = CheckCode("next.seo.E002")
"""An `@sitemap.items` trail is routed by no page of its tree.

The sitemap raises when built.
"""

E_SITEMAP_TEMPLATES_MISSING: Final = CheckCode("next.seo.E003")
"""A `sitemap.py` exists and `sitemap.xml` or `sitemap_index.xml` does not load.

`django.contrib.sitemaps` is not installed or the template backend has no `APP_DIRS`.
"""

E_SEO_ROUTE_SHADOWS_PAGE: Final = CheckCode("next.seo.E006")
"""A page directory is named after an address the SEO routes serve.

The address is `sitemap.xml`, `sitemap-<section>.xml`, or `robots.txt`, so the page
answers its own path, such as `/sitemap.xml/`, beside the framework route. Crawlers and
visitors then reach two different documents, and the message names both paths. A
urlpattern of the project answering the address first is `next.seo.W005`.
"""

E_SITEMAP_SECTION_COLLISION: Final = CheckCode("next.seo.E007")
"""Two sources of one URLconf serve one sitemap section name, the first one listed.

The sources are two page trees, an `@sitemap.items(section=...)`, or a backend.
"""

E_SITEMAP_ITEMS_OUTSIDE_TREE_TOP: Final = CheckCode("next.seo.E009")
"""`@sitemap.items` runs in a file no sitemap build reads.

Only the `sitemap.py` at the top of a routed page tree is read, so a nested
`sitemap.py`, a `page.py`, or a helper is not. A registration binds to the file running
the decorator, so run it in the root `sitemap.py`, which may import the callable.
"""

E_SITEMAP_ITEMS_TRAIL_REPEATED: Final = CheckCode("next.seo.E012")
"""A `sitemap.py` runs `@sitemap.items` twice for one trail.

Only the later one lists its URLs. Merging the two, which the message names, clears it.
"""

E_SITEMAP_BACKEND_INVALID: Final = CheckCode("next.seo.E013")
"""`SEO['SITEMAP_BACKENDS']` is no list or tuple, or holds a bad entry.

An entry is bad when it is no mapping with a `BACKEND` naming a `SitemapBackend`
subclass, or carries an `OPTIONS` that is no mapping.
"""

E_SEO_SOURCE_VALUE_SHAPE: Final = CheckCode("next.seo.E014")
"""A module attribute of a `sitemap.py` or of the robots module is outside its shape.

The `sitemap.py` causes are a `changefreq` outside the protocol, a `priority` outside 0
to 1, a `limit` outside 1 to 50000, a `cache` that is no int, `False`, or `CacheDict`,
an `exclude` or `languages` that is not a list of strings, an `i18n`, `alternates`, or
`x_default` that is not a bool, a `protocol` outside `http` and `https`, or a `section`
that is no slug. In the robots module it covers a `rules` that is no list of
`RobotsRule` or callable, a `sitemaps` that is no list of one-line absolute http or
https URLs or callable, and a `cache` outside the forms a `sitemap.py` takes.
"""

E_SEO_SOURCE_IMPORT_FAILED: Final = CheckCode("next.seo.E015")
"""A `sitemap.py` or the robots module, or a parent package of it, raises on import.

The cause is named, a `RobotsRuleError` among them. The route stays and does not fall
back to another source, a broken `sitemap.py` answering 404 and a broken robots module
answering 503, since a crawler reads a 404 on `/robots.txt` as no restriction at all. A
robots module the import system does not find is `next.conf.E004`.
"""

E_SEO_SOURCE_FUTURE_ANNOTATIONS: Final = CheckCode("next.seo.E016")
"""A `sitemap.py` or the robots module opens with the `__future__` annotations import.

That turns the annotations the dependency resolver reads into strings.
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
sitemap lists no URL for it until an `@sitemap.items` callable names it. The check skips
a page `page.protocol(enabled=False)` takes out, as it hides its address.
"""

W_SITEMAP_NOINDEX_ITEMS: Final = CheckCode("next.seo.W004")
"""An `@sitemap.items` trail names a page whose static metadata is `noindex`.

The sitemap lists a page whose tag keeps it out of the index. Silent while the site is
closed to search, since such a site serves no sitemap.
"""

W_SEO_ROUTE_BEHIND_URLCONF: Final = CheckCode("next.seo.W005")
"""A served SEO route does not resolve to the framework view at the host root.

The route is `/sitemap.xml` or `/robots.txt` under `ROOT_URLCONF`, or under a URLconf of
`URLCONFS` that includes a page tree or an SEO route. `/sitemap.xml` counts only where
the URLconf has a sitemap. The cause is that `include("next.urls")` sits under a prefix
or inside `i18n_patterns`, or that a pattern of the project answers the address first.
"""

W_ROBOTS_DISALLOWS_SITEMAP_URLS: Final = CheckCode("next.seo.W006")
"""A `Disallow` of the robots module covers a URL the sitemap lists, or `/sitemap.xml`.

A dynamic route counts by its URL cut at the first parameter, reversed with placeholder
values, so a tree of dynamic routes alone is checked too, and a trail whose converter
takes no placeholder, a custom converter for one, is skipped. Only the groups of static
`rules` that name `*` are read, since a crawler named in a group of its own follows that
group alone, and the check is silent while the site is closed to search.
"""

W_SITEMAP_SECTION_LABEL_SHARED: Final = CheckCode("next.seo.W010")
"""Two page roots of one URLconf take the same sitemap section label.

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
"""A `sitemap.py` sets `i18n = True` under a URLconf without `i18n_patterns()`.

Every language then lists the same URL. Each URLconf that includes the tree is judged.
"""

W_SITEMAP_ITEMS_EXCLUDED: Final = CheckCode("next.seo.W013")
"""An `@sitemap.items` trail matches an `exclude` glob of the same file.

Its URLs are dropped.
"""

W_SITEMAP_ON_CLOSED_SITE: Final = CheckCode("next.seo.W015")
"""`SITE["INDEXABLE"]` is `False` while `/sitemap.xml` is mounted.

A closed site answers 404 there, so a served sitemap is the sign of a staging setting in
production. A robots module raises no warning, since a closed site still publishes the
rules of its host. The check carries `deploy=True` and the `seo` tag.
"""

W_SITEMAP_BELOW_TREE_TOP: Final = CheckCode("next.seo.W016")
"""A `sitemap.py` sits below the top of its page tree, where no sitemap reads it.

Only a directory the router enters counts, so one in a private `_name/` is silent.
"""

W_ROBOTS_DISALLOWS_NOINDEX_PAGES: Final = CheckCode("next.seo.W017")
"""A `Disallow` of the robots module covers a page that renders noindex.

A page counts when its static metadata is noindex, or on a site `INDEXABLE` closes at
check time, which the `"auto"` rule under `DEBUG` does not. A blocked crawler never
reads the noindex. Routes and groups read as in `next.seo.W006`.
"""

W_SEO_ROUTE_BEHIND_STATIC_ROOT: Final = CheckCode("next.seo.W018")
"""A file under `WHITENOISE_ROOT` answers an address a mounted SEO route serves.

The file is `robots.txt`, `sitemap.xml`, or `sitemap-<slug>.xml` at the top of that
directory, which the WhiteNoise middleware answers before URL resolution. The check
reads the setting alone, so a CDN or a proxy answering first stays out of its reach.
"""

__all__ = [
    "E_SEO_ROUTE_SHADOWS_PAGE",
    "E_SEO_SOURCE_FUTURE_ANNOTATIONS",
    "E_SEO_SOURCE_IMPORT_FAILED",
    "E_SEO_SOURCE_VALUE_SHAPE",
    "E_SITEMAP_BACKEND_INVALID",
    "E_SITEMAP_ITEMS_OUTSIDE_TREE_TOP",
    "E_SITEMAP_ITEMS_TRAIL_REPEATED",
    "E_SITEMAP_ITEMS_TRAIL_UNROUTED",
    "E_SITEMAP_SECTION_COLLISION",
    "E_SITEMAP_TEMPLATES_MISSING",
    "W_ROBOTS_DISALLOWS_NOINDEX_PAGES",
    "W_ROBOTS_DISALLOWS_SITEMAP_URLS",
    "W_SEO_ROUTE_BEHIND_STATIC_ROOT",
    "W_SEO_ROUTE_BEHIND_URLCONF",
    "W_SITEMAP_BELOW_TREE_TOP",
    "W_SITEMAP_DYNAMIC_ROUTE_UNLISTED",
    "W_SITEMAP_I18N_OPTIONS_INVALID",
    "W_SITEMAP_I18N_WITHOUT_PATTERNS",
    "W_SITEMAP_ITEMS_EXCLUDED",
    "W_SITEMAP_LIMIT_EXCEEDS_ALTERNATES",
    "W_SITEMAP_NOINDEX_ITEMS",
    "W_SITEMAP_ON_CLOSED_SITE",
    "W_SITEMAP_SECTIONS_RAISED",
    "W_SITEMAP_SECTION_LABEL_SHARED",
]
