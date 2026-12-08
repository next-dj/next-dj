"""Check codes of the apps area."""

from typing import Final

from next.checks import CheckCode


E_APPS_SHARED_CACHE_GUARD_MISSING: Final = CheckCode("next.apps.E001")
"""A page declares a shared cache while `MIDDLEWARE` lists no shared cache guard.

A routed page declares a `cache` a CDN may hold, a callable one included, while
`settings.MIDDLEWARE` lists neither `next.middleware.SharedCacheGuardMiddleware` nor a
subclass of it. Only the guard grants a shared cache, on the final response, so every
such page is sent with `Cache-Control: private` until the middleware is listed first.
"""

E_APPS_SHARED_CACHE_GUARD_MISPLACED: Final = CheckCode("next.apps.E002")
"""The shared cache guard is not the last to see the response of a shared page.

A routed page declares a `cache` a CDN may hold and `settings.MIDDLEWARE` lists a
middleware other than `UpdateCacheMiddleware` above the guard, where a cookie it sets
reaches a response the guard already let a shared cache store, or it lists
`UpdateCacheMiddleware` below the guard, where no page is shared yet, so Django's cache
stores none. A middleware is matched by its class, so a subclass counts as its base.
Listing the guard first, or directly below `UpdateCacheMiddleware`, clears it.
"""

E_APPS_CSRF_TOKEN_STATE_UNREADABLE: Final = CheckCode("next.apps.E003")
"""Django's `get_token` does not set the request state next.dj reads a token by.

A probe call of `django.middleware.csrf.get_token` leaves no secret under
`META['CSRF_COOKIE']` or no true `META['CSRF_COOKIE_NEEDS_UPDATE']`. Django documents
neither key, and next.dj tells from them that a response shows a CSRF token, which
keeps the page out of a shared cache. The guard middleware refuses to load on such a
Django with the same message, where no system check runs.
"""

E_APPS_CSRF_HEADER_UNSENDABLE: Final = CheckCode("next.apps.E004")
"""`CSRF_HEADER_NAME` is a `META` key that no request header sets.

Django reads the token under `request.META[settings.CSRF_HEADER_NAME]`, where a header
lands only under the `HTTP_` prefix, so a value without it, or the bare prefix, names no
header. The `$csrf` payload then names none, the runtime posts without the token header,
the request tunnel of a WebSocket drops it, and `'HTTP_X_CSRFTOKEN'` clears it.
"""

E_APPS_TEMPLATES_BACKEND_MISSING: Final = CheckCode("next.apps.E005")
"""No `TEMPLATES` entry names the next.dj template backend.

No configured engine is `next.templates.NextTemplates` or another subclass of
`next.djx.Backend`, so no engine carries the framework tag libraries and no page, layout
or component template compiles. The message names the backend that replaces the
`BACKEND` of the `DjangoTemplates` entry, or the entry to add when none is listed.
"""

E_APPS_TEMPLATES_LOADER_FOREIGN: Final = CheckCode("next.apps.E006")
"""A `NextTemplates` entry lists a loader that compiles outside the dialect.

The `loaders` option of an entry whose backend subclasses `next.djx.Backend` lists a
loader that is no `next.djx.DialectLoader`, so the templates it reads compile as Django
compiles them, a framework tag in them stays on one line and a `{% cache %}` around a
deferred call goes unseen. Listing only the loaders of `next.djx` clears it.
"""

W_APPS_SILENCED_CHECK_UNKNOWN: Final = CheckCode("next.apps.W003")
"""`SILENCED_SYSTEM_CHECKS` lists a `next.` id no check declares.

Django matches an entry to a message id as a string, so the entry silences nothing.
"""

__all__ = [
    "E_APPS_CSRF_HEADER_UNSENDABLE",
    "E_APPS_CSRF_TOKEN_STATE_UNREADABLE",
    "E_APPS_SHARED_CACHE_GUARD_MISPLACED",
    "E_APPS_SHARED_CACHE_GUARD_MISSING",
    "E_APPS_TEMPLATES_BACKEND_MISSING",
    "E_APPS_TEMPLATES_LOADER_FOREIGN",
    "W_APPS_SILENCED_CHECK_UNKNOWN",
]
