"""Check codes of the router area."""

from typing import Final

from next.checks import CheckCode


E_ROUTER_OUTSIDE_PAGE: Final = CheckCode("next.router.E001")
"""A `page.router()` call sits outside a `page.py`, so it names no page.

A flag that is no bool raises `ImproperlyConfigured` and a call inside a function raises
`DeclarationOutsideModuleError` when the module runs.
"""

E_ROUTER_LAYOUT_SLOT_MISPLACED: Final = CheckCode("next.router.E002")
"""A layout `{% template %}` placeholder sits where the router cannot mark it.

The placeholder sits inside a `{% verbatim %}` block, inside an HTML attribute or inside
a `<title>`, while `ROUTER['ENABLED']` is on. The client router marks each slot with two
HTML comments, which cannot stand there, so every navigation under the layout loads hard
or morphs the whole body. Moving the placeholder into the body of an element clears it.
"""

E_ROUTER_SPECULATION_INVALID: Final = CheckCode("next.router.E003")
"""`ROUTER["SPECULATION"]` is not a valid speculation setting.

The setting is `NEXT_FRAMEWORK["ROUTER"]["SPECULATION"]`. It names an eagerness other
than `conservative`, `moderate` or `eager`, asks for `prerender`, or holds unknown keys.
Documents carry no Speculation Rules until the value is fixed.
"""

W_ROUTER_ROOT_LAYOUT_READS_OUTSIDE_ZONE: Final = CheckCode("next.router.W001")
"""A root layout reads the request path outside every `{% zone %}`.

`ROUTER['ENABLED']` is on and the layout reads `request.path`, `request.path_info`,
`request.get_full_path` or a key whose value a context processor derives from the path
or `resolver_match`. The scan reads the template and the processor source statically, so
the key must come back from a dict literal the processor returns. A key counts when its
value reads a path attribute of the request, a local assigned from one, a method of the
request, or the request itself, and a key holding a constant stays quiet. A name the
scan cannot follow, such as a loop target or an unpacked value, counts as
path-dependent. The chrome of the layout then differs on every page, so every navigation
under it morphs the whole body. Moving the value into a zone or into the page clears it.
"""

W_ROUTER_INLINE_SCRIPT_NO_NONCE: Final = CheckCode("next.router.W002")
"""A page or layout template holds an inline `<script>` with no `src` and no `nonce`.

`ROUTER['ENABLED']` is on and the script is JavaScript. A script a navigation inserts
runs only with the nonce of its response, so it never runs after a client navigation.
"""

W_ROUTER_PAGE_NO_STORE: Final = CheckCode("next.router.W003")
"""A routed `page.py` declares a static `cache` with `no_store` while the router is on.

`ROUTER['ENABLED']` is on and `cache = False` counts too. The browser keeps no
back-forward copy of such a page, so a Back to it always loads again. A `page.py` that
serves no URL draws no warning, be it an intercept, without a body, or in a directory
the router skips.
"""

W_ROUTER_LAYOUT_READS_PAGE_CONTEXT: Final = CheckCode("next.router.W004")
"""A layout reads a key that a context callable of a page below it provides.

`ROUTER['ENABLED']` is on and the read is outside every `{% zone %}` and outside the
`{% template %}` slot of the layout. The callable sits below the layout's own directory
or feeds only its own page. The chrome of the layout then differs between pages that set
the key differently, so the client router cannot keep the layout across a navigation
between them. Wrapping the part that reads the key in a `{% zone %}`, which a kept
layout morphs on its own, or moving it into the page slot clears it.
"""

W_ROUTER_EXCLUDE_PREFIX_UNSERVED: Final = CheckCode("next.router.W005")
"""A `ROUTER['EXCLUDE']` prefix starts no path that a route of a served URLconf serves.

`ROUTER['ENABLED']` is on, and the cause is usually a typo or a renamed route. The check
reads `ROOT_URLCONF` and every URLconf of `URLCONFS`, and one that serves the prefix is
enough. It reads the literal start of each route, so a converter or a regex group past
it counts as serving anything, and it skips a prefix outside the script prefix or
overlapping the paths of `STATIC_URL` and `MEDIA_URL`. A route under `i18n_patterns()`
starts with its language prefix, so a prefix without one draws the warning unless the
default language goes unprefixed. Correcting or dropping the prefix clears it, and a
prefix a server outside Django answers is silenced through `SILENCED_SYSTEM_CHECKS`.
"""

W_ROUTER_SCOPE_ALL_NON_PAGE_ROUTES: Final = CheckCode("next.router.W006")
"""`ROUTER['SCOPE']` is `"all"` and a served URLconf serves routes that are no page.

The routes lie outside `ROUTER['EXCLUDE']` and the derived exclusions, and the message
names the first path segments of up to five and counts the rest. Each URLconf reports
its own routes, by name once `URLCONFS` lists another. The router fetches each such link
before it loads it as a document, so a plain view answers twice and a view with an
effect on `GET` runs from a hover prefetch. Dropping `SCOPE` for the default `"pages"`
clears it, and so does adopting the `EXCLUDE` list the hint writes out.
"""

W_ROUTER_SCOPE_PAGES_STRANDED: Final = CheckCode("next.router.W007")
r"""`ROUTER['SCOPE']` is `"pages"` and the route table cannot own some pages.

The message names up to five pages with their reasons and counts the rest. Each served
URLconf reports its own pages, by name once `URLCONFS` lists another. Either the route
of the page uses a converter or a regex the table cannot carry, or a route before it
reads wider in the table and may take its paths. The router loads each link to such a
page as a document, so the page works but without a soft navigation. A built-in
converter, a regex with ASCII classes such as `[0-9]` in place of `\d`, moving the page
ahead of the route in its way, or `data-next-router` on its links clears it.
"""

W_ROUTER_PAGE_OUTSIDE_PROTOCOL: Final = CheckCode("next.router.W008")
"""A `page.py` calls `page.router()` while its page is outside the protocol.

`page.protocol(enabled=False)` of the page or of the nearest `page.py` above it that
calls `page.protocol()` applies. Such a page answers a navigation and a prefetch as any
other request and writes no router state, so the call changes nothing. Removing the call
clears it, and so does `page.protocol(enabled=True)`. The router checks of a page cache,
an inline script and a layout skip what only pages outside the protocol render.
"""

__all__ = [
    "E_ROUTER_LAYOUT_SLOT_MISPLACED",
    "E_ROUTER_OUTSIDE_PAGE",
    "E_ROUTER_SPECULATION_INVALID",
    "W_ROUTER_EXCLUDE_PREFIX_UNSERVED",
    "W_ROUTER_INLINE_SCRIPT_NO_NONCE",
    "W_ROUTER_LAYOUT_READS_PAGE_CONTEXT",
    "W_ROUTER_PAGE_NO_STORE",
    "W_ROUTER_PAGE_OUTSIDE_PROTOCOL",
    "W_ROUTER_ROOT_LAYOUT_READS_OUTSIDE_ZONE",
    "W_ROUTER_SCOPE_ALL_NON_PAGE_ROUTES",
    "W_ROUTER_SCOPE_PAGES_STRANDED",
]
