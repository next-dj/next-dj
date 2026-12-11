"""Check codes of the site area."""

from typing import Final

from next.checks import CheckCode


E_SITE_VALUE_INVALID: Final = CheckCode("next.site.E002")
"""A `SITE` value is unusable.

It is a `URL` that is no bare http or https origin, one carrying a path, a query, or a
fragment included, or a dotted path that does not import, a `NAME` that is no text, or
an `INDEXABLE` outside `"auto"`, a bool, and a callable. A callable `URL` or `INDEXABLE`
that cannot be called with the request as its one positional argument is reported too,
read from its signature alone, since the check never calls it.
"""

W_SITE_URL_UNSET: Final = CheckCode("next.site.W001")
"""`SITE["URL"]` is unset and no `django.contrib.sites` row is pinned through `SITE_ID`.

Canonical, Open Graph, sitemap, and robots URLs then follow the `Host` header.
`ALLOWED_HOSTS` holding `"*"` raises it to `next.site.W002`. The check carries
`deploy=True` and the `seo` tag, so only `manage.py check --deploy` runs it.
"""

W_SITE_URL_UNSET_WILDCARD_HOSTS: Final = CheckCode("next.site.W002")
"""`SITE["URL"]` is unset while `ALLOWED_HOSTS` holds `"*"`.

No `django.contrib.sites` row is pinned through `SITE_ID` either. Any client then picks
the host of the canonical, Open Graph, sitemap, and robots URLs, and a CDN may keep them
for everyone. The check carries `deploy=True` and the `seo` tag.
"""

__all__ = [
    "E_SITE_VALUE_INVALID",
    "W_SITE_URL_UNSET",
    "W_SITE_URL_UNSET_WILDCARD_HOSTS",
]
