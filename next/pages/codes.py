"""Check codes of the pages area."""

from typing import Final

from next.checks import CheckCode


E_PAGE_PARAMETER_SYNTAX_INVALID: Final = CheckCode("next.pages.E001")
"""A `[param]` directory is malformed.

It uses invalid parameter syntax, names a converter Django has no registration for, or
names a parameter that is no Python identifier.
"""

E_PAGE_ARGS_SYNTAX_INVALID: Final = CheckCode("next.pages.E002")
"""A `[[args]]` directory names no route.

The brackets are empty or hold no Python identifier once `-` is read as `_`.
"""

E_PAGE_PARAMETER_DIRECTORY_SERVES_NOTHING: Final = CheckCode("next.pages.E003")
"""A routed parameter directory serves no page at any depth the router walks.

A page is a `page.py` with a body, a broken one that routes to show its error, or a lone
`template.djx`, so a `layout.djx` or a `page.py` without a body does not count. A
directory with no visible file outside `__pycache__` at any depth counts as absent.
"""

E_PAGE_FUNCTIONS_WALK_FAILED: Final = CheckCode("next.pages.E004")
"""An error was raised while checking page functions.

What failed is the page-tree walk of one router, so the body-source checks
`next.pages.E005`, `next.pages.E006`, and `next.pages.W003` report nothing for the pages
beneath it and a `page.py` with neither a body source nor a conflict passes unexamined.
"""

E_PAGE_BODY_SOURCE_MISSING: Final = CheckCode("next.pages.E005")
"""A `page.py` has no body source.

It has no `render` function, no `template` attribute, and no loader match, it declares
no access, it passes no context with `inherit_context=True` to the pages below, and no
action of its directory answers to it. A `layout.djx` beside or above the file is no
body source, since it only wraps the body of a page, so such a file routes no URL
either. A `page.py` with no body is legitimate and routes no URL of its own when it
passes access with `inherit=True` or a `@context(..., inherit_context=True)` to the
pages below, or when it or a file beside it declares an `@action`, which answers to its
rule. One that declares access without `inherit=True` draws `next.forms.E022`.
"""

E_PAGE_RENDER_NOT_CALLABLE: Final = CheckCode("next.pages.E006")
"""A page `render` attribute is not callable.

The file routes no URL, and `next.forms.W012` leaves its branch to this error even when
the file passes access or context to the pages below.
"""

E_PAGE_MODULE_IMPORT_FAILED: Final = CheckCode("next.pages.E007")
"""A `page.py` raises while importing.

A broken `page.py` closes its own page and every page below it, since what it declares
with `inherit=True` is unknown, so they raise `PageModuleImportError` and answer 500.
The message names the recorded exception type and text, so an `ImportError` raised by
the module body reads as such instead of masking as a missing body source. The
body-source checks `next.pages.E005`, `next.pages.E006`, and `next.pages.W003` stay
silent for that file, so the import failure surfaces once. An import stopped by an
`async def` callable reports as `next.pages.E049` instead.
"""

E_PAGE_REQUEST_PROCESSOR_MISSING: Final = CheckCode("next.pages.E009")
"""A `TEMPLATES` entry lacks the `request` context processor.

`OPTIONS.context_processors` omits `django.template.context_processors.request`, so the
template context has no `request`, which `{% form %}` and CSRF both need.
"""

E_PAGE_KEYLESS_CONTEXT_NOT_DICT: Final = CheckCode("next.pages.E010")
"""A keyless `@context` callable is not annotated as returning a dict.

The check reads the context registry, so it catches `@context`, `@page.context`, and an
aliased import. An `async def` callable is read the same way, by the return annotation
it declares, and an async generator is refused at registration with `next.pages.E049`.
"""

E_PAGE_ROOTS_INVALID: Final = CheckCode("next.pages.E011")
"""A router cannot report its page trees.

Its `page_roots` raised or answered something other than `PageRoot` entries. Such a
router is named here once, with the exception text, and reports no tree to any other
check. The run continues, so a third-party backend that cannot reach its source costs
its own trees instead of ending `manage.py check` with a traceback. This is also the one
place in the run that logs that traceback, so the message is not buried under a copy per
check that asked. A tree that is reported and then fails the walk is `next.pages.E017`.
"""

E_PAGE_PROCESSOR_REQUEST_PARAMETER: Final = CheckCode("next.pages.E012")
"""A context processor cannot be called with the request alone.

The processor is named by a `PAGE_BACKENDS` entry, and the way Django and the page
render call it is with the request as its one positional argument. The parameter name is
free, so `_request` serves a processor that does not read it.
"""

E_PAGE_LOADER_ENTRY_NOT_STRING: Final = CheckCode("next.pages.E013")
"""A `TEMPLATE_LOADERS` entry is not a dotted-path string."""

E_PAGE_LOADER_IMPORT_FAILED: Final = CheckCode("next.pages.E014")
"""A `TEMPLATE_LOADERS` entry cannot be imported.

An entry that imports into no `TemplateLoader` subclass is `next.pages.E018`.
"""

E_PAGE_CONTEXT_UNCOLLECTED: Final = CheckCode("next.pages.E015")
"""A `@context` registration binds to a file no page render collects.

A registration keys on the file declaring the callable, so decorating an imported helper
binds it to the helper's module, and decorating a callable imported from a sibling
`page.py` binds it to that other page. Declare the callable in the `page.py` that needs
it and let it call the shared helper from there.
"""

E_PAGE_ARGS_SYNTAX_INCOMPLETE: Final = CheckCode("next.pages.E016")
"""A directory name opens with `[` but closes neither as `[param]` nor `[[args]]`.

The router reads it as an incomplete wildcard segment.
"""

E_PAGE_STRUCTURE_WALK_FAILED: Final = CheckCode("next.pages.E017")
"""A router reported its page trees and the walk of one of them then raised.

A router that cannot report its trees at all is `next.pages.E011`.
"""

E_PAGE_LOADER_NOT_TEMPLATE_LOADER: Final = CheckCode("next.pages.E018")
"""A `TEMPLATE_LOADERS` entry imports into no `TemplateLoader` subclass."""

E_METADATA_TITLE_TEMPLATE_INVALID: Final = CheckCode("next.pages.E020")
"""A title template is malformed or names a placeholder it may not.

A template, in the settings or in a `page.py`, names a placeholder outside `{title}` and
`{site_name}`, reaches an attribute or an index, carries a conversion or a format spec,
or is malformed. Every template is evaluated under every `LANGUAGES` code, and the
message names the languages the failure held under when it is not all of them.
"""

E_METADATA_TITLE_TEMPLATE_WITHOUT_DEFAULT: Final = CheckCode("next.pages.E021")
"""A title template is declared without a `default`.

A page under it with no title of its own renders none.
"""

E_METADATA_JSONLD_ID_CONFLICT: Final = CheckCode("next.pages.E022")
"""A page folds one JSON-LD `@id` under two types.

The graph then holds one node under two kinds. A bare fragment such as `#org` and the
rooted `/#org` name one node, since both render on the site root.
"""

E_METADATA_DECLARATION_CONFLICT: Final = CheckCode("next.pages.E023")
"""A `page.py` declares both a `metadata` dict and a `@page.metadata` callable.

Naming the callable `metadata`, the name the dict takes, is the same error.
"""

E_METADATA_NOT_MAPPING: Final = CheckCode("next.pages.E024")
"""A module-level `metadata` is not a mapping."""

E_METADATA_VALUE_INVALID: Final = CheckCode("next.pages.E025")
"""A `metadata` dict names a key or a value the schema refuses.

The refusal holds at any depth, and the message names the key path. This covers a URL
with a scheme outside http and https, `x-default` given both in `languages` and as
`x_default`, a NaN or a non-string key in raw JSON-LD, `canonical: False`, an
`og.determiner`, `viewport_fit`, `interactive_widget`, or `color_scheme` outside its
values, a `twitter.card` outside `summary`, `summary_large_image`, `app`, and `player`,
and a `player` card without `twitter.player`. A lazy URL passes unforced, and a render
that forces it to such a scheme leaves the tag out.
"""

E_METADATA_TITLE_EMPTY: Final = CheckCode("next.pages.E026")
"""A title, a title default, or an absolute title is the empty string.

That renders an empty `<title>`.
"""

E_METADATA_UNCOLLECTED: Final = CheckCode("next.pages.E027")
"""A `@page.metadata` callable is declared in a file no page render collects.

Such a file is an imported helper module or a sibling page.
"""

E_METADATA_CALLABLE_RETURN_INVALID: Final = CheckCode("next.pages.E029")
"""A `@page.metadata` callable is not annotated as returning a mapping.

The check is static, because running the callable could reach an unmigrated database.
"""

E_METADATA_PARENT_PARAMETER: Final = CheckCode("next.pages.E030")
"""A `@page.metadata` callable annotates a parameter `Metadata`.

Nothing fills it, since the chain merges the ancestors.
"""

E_METADATA_LINK_REL_DEDICATED: Final = CheckCode("next.pages.E031")
"""A `links` entry names a rel that another key renders.

The rels are `canonical`, `alternate`, `icon`, `shortcut`, `apple-touch-icon`,
`mask-icon`, `manifest`, and `stylesheet`.
"""

E_METADATA_LINK_INVALID: Final = CheckCode("next.pages.E032")
"""A `preconnect` or `dns-prefetch` `href` is no origin, or a `preload` has no `as`.

A lazy `href` is not forced to be read.
"""

E_METADATA_ICON_INVALID: Final = CheckCode("next.pages.E033")
"""An icon declares a bad `sizes`, a bad type, or a `mask-icon` without a color.

`sizes` must be `any` or `WxH` and the type must fall inside `image/*`.
"""

E_METADATA_NAME_DEDICATED: Final = CheckCode("next.pages.E034")
"""`other` or `properties` names a meta that a typed key renders.

For `properties` that is an `og:*`, `article:*`, `profile:*`, or `book:*` property.
"""

E_METADATA_VIEWPORT_INVALID: Final = CheckCode("next.pages.E035")
"""A viewport scale is outside 0.1 to 10."""

E_METADATA_JSONLD_NOT_JSON: Final = CheckCode("next.pages.E036")
"""A declared JSON-LD node does not serialise to JSON.

A `nan`, an infinity, a set, or a time with a time zone is among the causes. The check
serialises the node through `dump_jsonld`, the call the renderer makes, so a node that
passes renders. A naive datetime passes, since the renderer gives it the current time
zone. One `@id` under two types is `next.pages.E022`.
"""

E_PAGE_CSRF_ENDPOINT_UNROUTED: Final = CheckCode("next.pages.E039")
"""`CSRF_DELIVERY` needs `_next/csrf/` but a URLconf with such pages does not route it.

`CSRF_DELIVERY` is `"lazy"`, or `"auto"` with a page whose `cache` a CDN may hold, and
`csrf_url()` does not reverse, so pages embed the token instead. Each served URLconf
that routes such a page is judged, and the hint asks it for an `include("next.urls")`.
"""

E_PAGE_PUBLIC_BESIDE_REQUIREMENT: Final = CheckCode("next.pages.E040")
"""A `page.py` pairs `public()` with its own login or permission requirement.

With or without `inherit=True` on either, the requirements still bind, so the `public()`
opens nothing. The hint suggests `page.public()` alone, with no requirement beside it,
in the page meant to open under a guarded directory.
"""

E_PAGE_ACCESS_DECLARATION_UNBOUND: Final = CheckCode("next.pages.E041")
"""An access declaration binds to a file that is no page or component.

The file is neither a `page.py` of a page tree nor a `component.py`, like a `page.py` a
loader ran outside every tree, so it guards nothing. A declaration in a helper function
never gets here, since it raises `DeclarationOutsideModuleError` when the page loads.
"""

E_LAYOUT_ROOT_MARKER_MISPLACED: Final = CheckCode("next.pages.E042")
"""A `{% layout root %}` marker is misplaced or repeated in a layout.

The marker stands after something other than `{% load %}` tags, `{% comment %}` blocks,
`{# #}` comments, ASCII whitespace, and a leading byte order mark, or a layout carries
it more than once. The framework ignores such a marker, so the layout is no root, and
the check fails the project so the marker does not go missing unnoticed. Moving the
marker to the top of the file and keeping one clears it, see :ref:`topics-layouts-root`.
"""

E_PARENTHESISED_NAME_UNREADABLE: Final = CheckCode("next.pages.E043")
"""A directory name carries a parenthesis the router cannot read.

The router skips the directory and every page in it, or routes it literally, parentheses
and all. A route group is `(name)` with an identifier inside, a letter or `_` first and
then letters, digits, `_` or `-`. A name that starts with `(.)`, `(..)` or `(...)` is
reserved for an intercepting route and must be one marker followed by the segment it
targets, with the marker kinds never mixed. A valid group or intercept name clears it.
"""

E_INTERCEPT_TARGET_UNROUTED: Final = CheckCode("next.pages.E044")
"""An intercepting route targets a trail that no page of its own tree serves.

The router drops it and it never serves a zone. The hint says whether the tree routes
the same trail with differently spelled bracket parameters, whether another page tree
routes it, or how the marker counts levels. Pointing the marker at a directory that
serves a page clears it, with `(.)` beside the intercept, one `(..)` per level up, or
`(...)` from the tree root. A `page.py` with no body inside an intercept only passes its
inherited declarations down and is never flagged.
"""

E_INTERCEPT_CLIMBS_ABOVE_ROOT: Final = CheckCode("next.pages.E045")
"""A `(..)` intercept counts more levels up than the trail of its parent holds.

It climbs above its tree root and the router drops it. Using one `(..)` per level up to
the target, or `(...)` to target from the tree root, clears it.
"""

E_INTERCEPT_NESTED: Final = CheckCode("next.pages.E046")
"""An intercept directory sits inside another intercept directory.

The router reads no intercept nested in another, so it never serves a zone. Moving it
out beside the outer intercept, over the page it targets, clears it.
"""

E_INTERCEPT_DEFINES_RENDER: Final = CheckCode("next.pages.E047")
"""An intercept page defines `render()`, which never runs.

An intercept answers zone requests only and renders the zone from its template. The
router never publishes such an intercept, so the page serves no zone even while the
check is silenced. Moving the work into `@page.context` callables, or into the
`render()` of the target page, clears it.
"""

E_INTERCEPT_KWARG_MISSING: Final = CheckCode("next.pages.E048")
"""An intercept page reads a URL kwarg that its target trail does not capture.

The intercept sits under bracket directories that the target trail lacks. The kwargs
come from the URL parser of the router, so a mixed segment such as `photo-[group]` and
the kwargs of a `pages()` mount count. A tree included several times is judged at every
address, and the message names the one that lacks a kwarg where another has it. An
`obj=DObject[Model]` of the intercept is judged by `next.deps.E007` against the route of
the target. A zone request carries the kwargs of the target URL alone, so the context or
the access of the intercept never receives the value, and a check passed down from above
the marker answers 500 once it reads it. A guard step or a `DObject` row passed down
from above the marker is reported too when it reads a kwarg the target captures under
the same name in another place of its URL, since the two values are not the same one.
Targeting a page whose URL captures the kwarg, moving the intercept out from under the
brackets, or giving the two segments different names clears it.
"""

E_PAGE_ASYNC_CALLABLE: Final = CheckCode("next.pages.E049")
"""A `page.py` declares an `async def` callable that next.dj calls synchronously.

The module did not load. It covers an `@action` handler and the form and wizard hooks
the dispatcher calls, like `on_valid`, `get_initial`, `get_form_kwargs`,
`check_permissions`, `has_object_permission`, and `done`. A page `render`, an `@context`
callable, and an `@page.metadata` callable may be coroutine functions, which make the
render async, so for them only an async generator is refused. The refusal is an
`AsyncCallableError`, a subclass of `ImproperlyConfigured` raised at registration or
module load, and the message names the callable and its file. The dependency resolver
refuses an async callable the same way when it first compiles the injection plan of one.
`next.pages.E007` stays silent for that module, so the failure surfaces once. The
`component.py` counterpart is `next.components.E015`. Realtime handlers are not
affected, since they run async by design.
"""

E_METADATA_CANONICAL_QUERY_INVALID: Final = CheckCode("next.pages.E051")
"""`NEXT_FRAMEWORK["METADATA"]["CANONICAL_QUERY"]` is no list of parameter names.

The value raises `ImproperlyConfigured` at its first read, so a page that builds its
canonical URL fails until it is a list or a tuple of non-empty strings.
"""

E_PAGE_RESPONSE_DECLARATION_INVALID: Final = CheckCode("next.pages.E053")
"""A `page.py` declares a `cache`, `headers` or `frame_ancestors` it cannot send.

The causes are an unknown key, a negative age, a non-bool flag, `public` with
`no_store`, a forbidden or invalid header name, a control or non-ASCII value, or a
`frame_ancestors` that is not a list of CSP source expressions.
"""

E_PAGE_CSRF_DELIVERY_UNKNOWN: Final = CheckCode("next.pages.E054")
"""`CSRF_DELIVERY` names no delivery mode, so its first read raises."""

E_METADATA_DEFAULTS_INVALID: Final = CheckCode("next.pages.E055")
"""`NEXT_FRAMEWORK["METADATA"]["DEFAULTS"]` is no mapping or holds a bad entry.

A value that is no mapping raises `ImproperlyConfigured` at its first read. The mapping
names a key or a value the metadata schema refuses. The keys are the
lower-case ones a `page.py` declares, and the settings title takes only the `template`
and `default` form. `DEFAULTS` takes no `breadcrumb`, and an option of `METADATA`
outside `DEFAULTS`, `CANONICAL_QUERY`, and `RENDERER` is `next.conf.E001`.
"""

E_METADATA_RENDERER_INVALID: Final = CheckCode("next.pages.E056")
"""`NEXT_FRAMEWORK["METADATA"]["RENDERER"]` is no importable `MetadataRenderer`.

The value does not import or names no concrete `MetadataRenderer` subclass. The check
only imports the dotted path, and every render raises `ImproperlyConfigured` for it.
"""

E_PAGE_SHARED_CACHE_GUARD_MISSING: Final = CheckCode("next.pages.E057")
"""A page declares a shared cache while `MIDDLEWARE` lists no shared cache guard.

A routed page declares a `cache` a CDN may hold, a callable one included, while
`settings.MIDDLEWARE` lists neither `next.middleware.SharedCacheGuardMiddleware` nor a
subclass of it. Only the guard grants a shared cache, on the final response, so every
such page is sent with `Cache-Control: private` until the middleware is listed first.
"""

E_PAGE_SHARED_CACHE_GUARD_MISPLACED: Final = CheckCode("next.pages.E058")
"""The shared cache guard is not the last to see the response of a shared page.

A routed page declares a `cache` a CDN may hold and `settings.MIDDLEWARE` lists a
middleware other than `UpdateCacheMiddleware` above the guard, where a cookie it sets
reaches a response the guard already let a shared cache store, or it lists
`UpdateCacheMiddleware` below the guard, where no page is shared yet, so Django's cache
stores none. A middleware is matched by its class, so a subclass counts as its base.
Listing the guard first, or directly below `UpdateCacheMiddleware`, clears it.
"""

E_PAGE_PERSONAL_SHARED_CACHE: Final = CheckCode("next.pages.E059")
"""A page its access gates declares a `cache` a shared cache may store.

A routed page declares a `cache` with `public` or `s_maxage`, a callable one included,
while its rule requires a login or a permission, the default login applies to it, or its
context runs a guard step or loads a `DObject` row. Such a page answers each visitor by
who they are, so its `cache` is sent with `Cache-Control: private`. Dropping `public`
and `s_maxage` clears it, as an age alone is sent private.
"""

E_PAGE_RENDER_REFUSES_UNGUARDED: Final = CheckCode("next.pages.E060")
"""A page `render()` refuses a visitor while the page declares no guard step.

The `render()` returns a redirect or a status of 300 or above, raises
`PermissionDenied`, `Http404`, `BadRequest` or `SuspiciousOperation`, or calls
`get_object_or_404`, on a page that hosts a form action or a zone while no callable its
context runs is declared `@context(..., guard=True)`. A `DObject` row the admission
loads counts as none, since it refuses no visitor the `render()` refuses for another
reason. A `render()` runs only inside the view of its own page, so an action POST, a
zone morph and a boundary reload never meet that refusal. The rule of the page,
declared, inherited or the default login, refuses no visitor the `render()` refuses and
clears nothing. The scan follows the calls of the `render()` three deep. Moving the
check into such a guard step, which every entry runs, clears it. A page outside the
protocol answers no zone morph, so its zones do not count.
"""

E_PAGE_PROTOCOL_OUTSIDE_PAGE: Final = CheckCode("next.pages.E061")
"""A `page.protocol()` call sits outside a `page.py`, so it names no page.

An `enabled` that is no bool raises `ImproperlyConfigured` and a call inside a function
raises `DeclarationOutsideModuleError` when the module runs, so neither reaches the
check. Moving the call to the top of the `page.py` it is for clears it.
"""

E_INTERCEPT_OUTSIDE_PROTOCOL: Final = CheckCode("next.pages.E062")
"""An intercept page or the page it targets is outside the protocol.

The nearest `page.py` that calls `page.protocol()` decides for each of the two, and the
page itself comes first. The view of the target answers a zone request, so a target
outside the protocol answers with its own document and the intercept never opens. Where
only the intercept is outside, its zones are still served, so its declaration hides
nothing. Bringing the page back with `page.protocol(enabled=True)` clears it, and so
does removing the intercept. Any other intercept check skips such a target.
"""

E_CONTEXT_CYCLE: Final = CheckCode("next.pages.E063")
"""The `@context` callables of one `page.py` read each other in a circle.

A callable reads a key of its file by a parameter name or `Context("key")`, directly or
through a dependency or a factory, and runs after the callable giving it. A circle
leaves no such order, with a default on a parameter too, so every render, zone and
admission of the page raises `PageContextCycleError`, and of the pages below when every
callable of the circle is `inherit_context=True`. The message names the chain of keys.
Dropping one of the reads clears it. A key of the file takes the name before a URL
segment does, so a parameter meant for the segment is annotated `DUrl[...]`.
"""

W_LAYOUT_PLACEHOLDER_MISSING: Final = CheckCode("next.pages.W001")
"""A `layout.djx` carries no `{% template %}` placeholder.

Composition drops the layout and the pages under it render without its markup. The
paired `{% #template %}` form, whose body is a fallback, counts as the placeholder too.
The check judges every layout that composition wraps a scanned page in, so it reaches a
folder without a page, a `DIRS` root, and a layout above the page tree. A layout that a
`{% layout root %}` cuts away from every chain renders for no page and is not checked.
"""

W_PAGE_TREE_UNROUTED: Final = CheckCode("next.pages.W002")
"""A `PAGES_DIR` directory holds pages and no configured router routes it.

The directory sits beside the working directory and nothing under it is served. Name the
directory in `PAGE_BACKENDS` `DIRS`, or turn that entry's `APP_DIRS` off, which routes
`BASE_DIR` over `PAGES_DIR` when `DIRS` names no root. The tree is not walked by the
page checks, so its contents raise no `next.pages.E003`, `next.pages.E005`, or
`next.pages.E007`, and this one warning stands for all of them.
"""

W_PAGE_BODY_SOURCES_CONFLICT: Final = CheckCode("next.pages.W003")
"""A `page.py` declares several body sources, so lower-priority ones are ignored."""

W_LAYOUT_PLACEHOLDER_REPEATED: Final = CheckCode("next.pages.W005")
"""A `layout.djx` carries more than one `{% template %}` placeholder.

Composition fills the first one and every other renders its own fallback instead of the
page. It carries its own code rather than sharing `next.pages.W001`, so silencing one
layout mistake never silences the other. It reaches the layouts of `next.pages.W001`.
"""

W_METADATA_TITLE_TEMPLATE_WITHOUT_TITLE: Final = CheckCode("next.pages.W006")
"""A title template never names `{title}`.

Every page under it renders the same title. The hint names `{title}` as the spelling,
because the `%s` placeholder of Next.js is not substituted.
"""

W_METADATA_TAG_NOT_RENDERED: Final = CheckCode("next.pages.W007")
"""A page declares metadata but nothing it renders carries a `{% metadata %}` tag.

The composed template, the components it reaches, and the templates it includes render
no `{% metadata %}`, so the head tags never reach the page. An `{% include %}` is
followed only when it names its template by a literal string, and one the check cannot
follow, a variable or filtered name, a missing or broken template, or an include loop,
keeps the page silent. A `render()` page is skipped, and so is a composed template that
does not compile, which `next.partial.E007` reports.
"""

W_METADATA_HREFLANG_WITHOUT_I18N: Final = CheckCode("next.pages.W008")
"""A page asks for hreflang alternates but its URLconf uses no `i18n_patterns()`.

The page sets `alternates.languages=True`, so every language points at the same URL. The
page is judged in each served URLconf that routes it, and the message names the one.
"""

W_METADATA_NOINDEX_CANONICAL: Final = CheckCode("next.pages.W009")
"""A `noindex` page points its canonical at another origin, which passes no signal.

On a site closed to search every page reads as `noindex`, so any cross-origin canonical
triggers it. A callable `INDEXABLE` reads as open and a callable `URL` leaves the origin
unknown, so neither is called and a callable `URL` keeps the check silent.
"""

W_METADATA_JSONLD_ID_DUPLICATE: Final = CheckCode("next.pages.W010")
"""One segment declares several JSON-LD nodes with the same `@id`.

Only the last renders.
"""

W_METADATA_SETTINGS_REPLACE: Final = CheckCode("next.pages.W011")
"""`DEFAULTS` wraps a value in `Replace` or `RESET`.

There is no inherited value to replace there.
"""

W_METADATA_LINK_REL_UNKNOWN: Final = CheckCode("next.pages.W012")
"""A `links` entry names a rel no browser knows."""

W_METADATA_ICON_REPEATED: Final = CheckCode("next.pages.W013")
"""Two icons share their rel, sizes, and media, and the browser picks either."""

W_METADATA_VIEWPORT_NO_ZOOM: Final = CheckCode("next.pages.W014")
"""A viewport keeps the page from zooming.

It does so through `user_scalable=False` or a `maximum_scale` below 2.
"""

W_METADATA_OG_LOCALE_UNDERIVED: Final = CheckCode("next.pages.W015")
"""A page folds an `og:locale` Open Graph cannot read.

A page with an `og` block and no `og.locale` warns too when `LANGUAGE_CODE` derives no
`ll_CC` locale, and so does `locale_alternates=True` with a language that derives none.
"""

W_METADATA_HEAD_LITERAL: Final = CheckCode("next.pages.W016")
"""A page folds a viewport or a theme color that its template also writes as a meta.

The template writes a literal meta of that name, so the head holds two that disagree.
"""

W_PAGE_SHARED_CSRF_TOKEN_TAG: Final = CheckCode("next.pages.W017")
"""A page a shared cache may hold renders `{% csrf_token %}`.

The tag sets the CSRF cookie on every response. A page with a callable `cache` counts as
one a shared cache may hold, here and in `next.pages.W018`, `next.assets.W013`, and
`next.pages.W019`, and the message marks it `(callable cache)`.
"""

W_PAGE_SHARED_LOCALE_MIXED: Final = CheckCode("next.pages.W018")
"""A page a shared cache may hold answers several languages at one URL.

`LocaleMiddleware` is active with more than one language and the pages are outside
`i18n_patterns()`, so the URL carries no language. The page is judged in each served
URLconf that routes it, and the message names the one when the project serves several.
"""

W_PAGE_CSRF_SESSIONS_PRIVATE: Final = CheckCode("next.pages.W019")
"""`CSRF_USE_SESSIONS` is on while pages declare a `cache` a CDN may hold.

The CSRF middleware then reads the session on every request, so each of those pages is
sent with `Cache-Control: private`, and the message lists them.
"""

W_LAYOUT_DOCUMENT_NESTED: Final = CheckCode("next.pages.W021")
"""A layout writes an `<html` element but is no root and has a layout further out.

The `layout.djx` writes `<html` in text outside a `{% comment %}`, a `{% verbatim %}`
block, and an HTML comment, and carries no working `{% layout root %}` marker, while a
layout further out in its chain exists, so the page renders two documents. When the
layout carries a marker that `next.pages.E042` rejects, the message points at that
error. Opening the layout with the marker clears it, see :ref:`topics-layouts-root`.
"""

W_LAYOUT_MARKER_STRAY: Final = CheckCode("next.pages.W022")
"""A `{% layout root %}` marker stands in a `template.djx` or a component template.

The tag does nothing there. Only a `layout.djx` can be a root, so the marker belongs in
the layout of the section, where it cuts the outer layouts away.
"""

W_METADATA_BREADCRUMB_GROUP: Final = CheckCode("next.pages.W023")
"""A `page.py` inside a route group declares a breadcrumb.

A group serves the URL of its parent and gives no crumb, so the breadcrumb is dropped.
Declaring it in the parent `page.py` or a routed directory inside the group clears it.
"""

W_ROUTE_GROUP_POINTLESS: Final = CheckCode("next.pages.W024")
"""A route group holds a single routed directory and nothing else.

The group has no layout, page, components or other visible file. It leaves the URL, so
it changes nothing for the pages below it. A directory with no visible file outside
`__pycache__` at any depth counts as absent, and a lone intercept draws no warning.
Moving the directory up a level, or giving the group the `layout.djx` or `page.py` its
pages share, clears it.
"""

W_INTERCEPT_LAYOUT_INERT: Final = CheckCode("next.pages.W026")
"""A `layout.djx` sits inside an intercept directory.

No layout wraps a zone response, so its markup never renders. Moving the markup into the
intercept template, or into a layout above the intercept, clears it.
"""

W_DEFERRED_READ_OUTSIDE_BOUNDARY: Final = CheckCode("next.pages.W028")
"""A layout, a loading UI or the metadata reads a key only a deferred callable provides.

A page a URL serves has a `loading.djx` in its chain, which defers the `@context`
callables of the page and of the directories below the boundary. A layout outside that
boundary, a `loading.djx` of that boundary or of one around it, or the page metadata
reads a key only such a callable provides. The layout and the loading UI render before
the deferred job runs, so they read the key empty, and a metadata read moves the
callable before the shell, where it delays the first byte. The scan reads the variables
and tag arguments of the template text, so a read through an include, a custom tag or a
keyless callable is not found by it. Providing the value from a callable of the
boundary's directory or above, declaring the callable `@context(..., guard=True)`, or
reading the value in the page body only clears it.
"""

W_CONTEXT_SYNC_READS_ASYNC: Final = CheckCode("next.pages.W029")
"""A sync `@context` callable of an async page reads the key of an async one.

It names the key through its parameter name or a `Context("key")` default, and the graph
of the page overlaps async callables. A read through a dependency, a `Context` source
callable or a keyless callable is not flagged, and neither is a serial graph, where
nothing overlaps. The sync callable waits for the async one on the request thread, so
the callables after it in the graph cannot overlap the async work. Declaring the reading
callable `async def`, or passing the value another way, clears it.
"""

W_CONTEXT_ASYNC_CYCLE: Final = CheckCode("next.pages.W030")
"""An async `@context` callable reaches a cycle of named `Depends` dependencies.

The async plan compiler finds it without running anything. The render raises
`DependencyCycleError` when it reaches the callable, so the check reports it before the
first request. Breaking the cycle clears it.
"""

W_INTERCEPT_INERT_DECLARATION: Final = CheckCode("next.pages.W032")
"""An intercept page declares a breadcrumb, `headers`, `cache` or `frame_ancestors`.

None of them ever takes effect. Its zone response carries the headers of its target, is
never cached and builds no breadcrumbs. The title and the other metadata stay live on
the intercept and are not reported. Dropping the declarations from the intercept, or
declaring them on the target page, clears it.
"""

W_CONTEXT_UNGUARDED_STATUS: Final = CheckCode("next.pages.W033")
"""A `@context` callable a boundary defers or reloads can raise a status in its body.

The callable is not declared `guard=True` and runs in the job of a deferred page
boundary after the shell. Its body, or a factory a parameter names, calls
`get_object_or_404` or `get_list_or_404`, raises `Http404`, `PermissionDenied`,
`BadRequest` or `SuspiciousOperation`, or reaches past three calls a function whose
source names one of them. A `DObject` parameter does not count, since the admission of
the page loads its row and answers 404 before any body runs. A streamed page shows such
an answer as the error UI of the boundary under a `200` status. It also covers every
context callable without `guard=True` of a page that renders a `load`, `visible`, or
`manual` component, by the call site or by `component.defer()`, directly or inside
another component, since a reload of that boundary by its token never runs the callable
and an access check in it does not hold there. The scan resolves names through the
globals and closure of each function it reads and follows plain functions and the
methods of modules and classes, so it misses dynamic dispatch, and the runtime never
relies on it, since only `guard=True` runs a callable at every admission. Declaring the
callable `@context(..., guard=True)` clears it, and so does moving the status check into
a callable of its own declared so, which every admission then runs first.
"""

W_CONTEXT_INHERITED_READ_KEPT: Final = CheckCode("next.pages.W034")
"""An inheritable `@context` callable reads a key its own `page.py` keeps to itself.

The callable is declared `inherit_context=True` and the one giving the key is not. The
inheritable callables of a file run first and alone on the pages below, so the key is
never there. A parameter with a default takes it without a word, and one without raises
`UnansweredParameterError` unless a page above or a URL segment holds the name. A read
through a dependency or a factory counts as well. Declaring the callable that gives the
key `inherit_context=True` clears it, and so does the annotation `DUrl[...]` on a
parameter meant for the segment.
"""

__all__ = [
    "E_CONTEXT_CYCLE",
    "E_INTERCEPT_CLIMBS_ABOVE_ROOT",
    "E_INTERCEPT_DEFINES_RENDER",
    "E_INTERCEPT_KWARG_MISSING",
    "E_INTERCEPT_NESTED",
    "E_INTERCEPT_OUTSIDE_PROTOCOL",
    "E_INTERCEPT_TARGET_UNROUTED",
    "E_LAYOUT_ROOT_MARKER_MISPLACED",
    "E_METADATA_CALLABLE_RETURN_INVALID",
    "E_METADATA_CANONICAL_QUERY_INVALID",
    "E_METADATA_DECLARATION_CONFLICT",
    "E_METADATA_DEFAULTS_INVALID",
    "E_METADATA_ICON_INVALID",
    "E_METADATA_JSONLD_ID_CONFLICT",
    "E_METADATA_JSONLD_NOT_JSON",
    "E_METADATA_LINK_INVALID",
    "E_METADATA_LINK_REL_DEDICATED",
    "E_METADATA_NAME_DEDICATED",
    "E_METADATA_NOT_MAPPING",
    "E_METADATA_PARENT_PARAMETER",
    "E_METADATA_RENDERER_INVALID",
    "E_METADATA_TITLE_EMPTY",
    "E_METADATA_TITLE_TEMPLATE_INVALID",
    "E_METADATA_TITLE_TEMPLATE_WITHOUT_DEFAULT",
    "E_METADATA_UNCOLLECTED",
    "E_METADATA_VALUE_INVALID",
    "E_METADATA_VIEWPORT_INVALID",
    "E_PAGE_ACCESS_DECLARATION_UNBOUND",
    "E_PAGE_ARGS_SYNTAX_INCOMPLETE",
    "E_PAGE_ARGS_SYNTAX_INVALID",
    "E_PAGE_ASYNC_CALLABLE",
    "E_PAGE_BODY_SOURCE_MISSING",
    "E_PAGE_CONTEXT_UNCOLLECTED",
    "E_PAGE_CSRF_DELIVERY_UNKNOWN",
    "E_PAGE_CSRF_ENDPOINT_UNROUTED",
    "E_PAGE_FUNCTIONS_WALK_FAILED",
    "E_PAGE_KEYLESS_CONTEXT_NOT_DICT",
    "E_PAGE_LOADER_ENTRY_NOT_STRING",
    "E_PAGE_LOADER_IMPORT_FAILED",
    "E_PAGE_LOADER_NOT_TEMPLATE_LOADER",
    "E_PAGE_MODULE_IMPORT_FAILED",
    "E_PAGE_PARAMETER_DIRECTORY_SERVES_NOTHING",
    "E_PAGE_PARAMETER_SYNTAX_INVALID",
    "E_PAGE_PERSONAL_SHARED_CACHE",
    "E_PAGE_PROCESSOR_REQUEST_PARAMETER",
    "E_PAGE_PROTOCOL_OUTSIDE_PAGE",
    "E_PAGE_PUBLIC_BESIDE_REQUIREMENT",
    "E_PAGE_RENDER_NOT_CALLABLE",
    "E_PAGE_RENDER_REFUSES_UNGUARDED",
    "E_PAGE_REQUEST_PROCESSOR_MISSING",
    "E_PAGE_RESPONSE_DECLARATION_INVALID",
    "E_PAGE_ROOTS_INVALID",
    "E_PAGE_SHARED_CACHE_GUARD_MISPLACED",
    "E_PAGE_SHARED_CACHE_GUARD_MISSING",
    "E_PAGE_STRUCTURE_WALK_FAILED",
    "E_PARENTHESISED_NAME_UNREADABLE",
    "W_CONTEXT_ASYNC_CYCLE",
    "W_CONTEXT_INHERITED_READ_KEPT",
    "W_CONTEXT_SYNC_READS_ASYNC",
    "W_CONTEXT_UNGUARDED_STATUS",
    "W_DEFERRED_READ_OUTSIDE_BOUNDARY",
    "W_INTERCEPT_INERT_DECLARATION",
    "W_INTERCEPT_LAYOUT_INERT",
    "W_LAYOUT_DOCUMENT_NESTED",
    "W_LAYOUT_MARKER_STRAY",
    "W_LAYOUT_PLACEHOLDER_MISSING",
    "W_LAYOUT_PLACEHOLDER_REPEATED",
    "W_METADATA_BREADCRUMB_GROUP",
    "W_METADATA_HEAD_LITERAL",
    "W_METADATA_HREFLANG_WITHOUT_I18N",
    "W_METADATA_ICON_REPEATED",
    "W_METADATA_JSONLD_ID_DUPLICATE",
    "W_METADATA_LINK_REL_UNKNOWN",
    "W_METADATA_NOINDEX_CANONICAL",
    "W_METADATA_OG_LOCALE_UNDERIVED",
    "W_METADATA_SETTINGS_REPLACE",
    "W_METADATA_TAG_NOT_RENDERED",
    "W_METADATA_TITLE_TEMPLATE_WITHOUT_TITLE",
    "W_METADATA_VIEWPORT_NO_ZOOM",
    "W_PAGE_BODY_SOURCES_CONFLICT",
    "W_PAGE_CSRF_SESSIONS_PRIVATE",
    "W_PAGE_SHARED_CSRF_TOKEN_TAG",
    "W_PAGE_SHARED_LOCALE_MIXED",
    "W_PAGE_TREE_UNROUTED",
    "W_ROUTE_GROUP_POINTLESS",
]
