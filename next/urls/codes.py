"""Check codes of the urls area."""

from typing import Final

from next.checks import CheckCode


E_URLS_BACKEND_ENTRY_NOT_DICT: Final = CheckCode("next.urls.E001")
"""A `PAGE_BACKENDS` entry is not a dict.

The `COMPONENT_BACKENDS` counterpart is `next.components.E011`.
"""

E_URLS_BACKEND_MISSING: Final = CheckCode("next.urls.E002")
"""A page backend entry does not specify `BACKEND`."""

E_URLS_BACKEND_UNKNOWN: Final = CheckCode("next.urls.E003")
"""A page backend entry names an unknown backend."""

E_URLS_APP_DIRS_NOT_BOOL: Final = CheckCode("next.urls.E004")
"""The file router `APP_DIRS` value is not a boolean."""

E_URLS_ROUTER_FAILED_TO_START: Final = CheckCode("next.urls.E006")
"""The routers `PAGE_BACKENDS` lists fail to initialize.

It is reported once per check run, by `check_route_manager` in `next.urls.checks` under
every tag the router checks carry, and each check that walks the routers skips silently.
"""

E_URLS_PATTERN_CONFLICT: Final = CheckCode("next.urls.E007")
"""The same URL pattern is defined in more than one location of one URLconf.

Equal routes of two served URLconfs are no conflict, since each answers alone. When a
conflicting source passes through a route group, the hint explains that a group leaves
the URL, so two groups, or a group page and the page of its parent, serve one URL.
Keeping one page there or moving the other under a segment of its own clears it.
"""

E_URLS_ROUTER_LISTING_FAILED: Final = CheckCode("next.urls.E008")
"""An error was raised while collecting patterns from a router.

That router adds no route from the tree it failed on or from any tree after it, so
`next.urls.E007` and `next.urls.E014` miss every duplicate path or reverse name in them.
"""

E_URLS_NO_ROUTER_BACKEND: Final = CheckCode("next.urls.E009")
"""`PAGE_BACKENDS` is empty."""

E_URLS_PAGES_DIR_MISSING: Final = CheckCode("next.urls.E010")
"""A file router entry is missing `PAGES_DIR`."""

E_URLS_APP_DIRS_MISSING: Final = CheckCode("next.urls.E011")
"""A file router entry is missing `APP_DIRS`."""

E_URLS_PAGES_DIR_NOT_STRING: Final = CheckCode("next.urls.E012")
"""A `PAGES_DIR` value is not a string.

The `COMPONENTS_DIR` counterpart is `next.components.E012`.
"""

E_URLS_DUPLICATE_PARAMETER: Final = CheckCode("next.urls.E013")
"""A route repeats one or more bracket parameter names, all listed in the error."""

E_URLS_REVERSE_NAME_COLLISION: Final = CheckCode("next.urls.E014")
"""Two routes of a URLconf share a reverse URL name after separator normalisation."""

E_URLS_PATTERN_PARSE_REFUSED: Final = CheckCode("next.urls.E015")
"""A route names a bracket parameter that Django refuses as a route name.

The route reaches neither the URLconf nor the conflict map. The directory-level
counterpart is `next.pages.E001`, which reads the same normalisation rule.
"""

E_URLS_OPTIONS_NOT_DICT: Final = CheckCode("next.urls.E016")
"""The file router `OPTIONS` value is not a dictionary."""

E_URLS_CONTEXT_PROCESSORS_NOT_STRINGS: Final = CheckCode("next.urls.E018")
"""`OPTIONS['context_processors']` holds an entry that is not a string."""

E_URLS_OPTIONS_UNKNOWN_KEY: Final = CheckCode("next.urls.E019")
"""`OPTIONS` names a key other than `context_processors`, the one option it takes."""

E_URLS_FRAMEWORK_ROUTES_UNREACHABLE: Final = CheckCode("next.urls.E020")
"""The CSRF token endpoint or the form action endpoint resolves to another view.

Either endpoint reverses, but `resolve()` of its address returns a view other than the
framework view. The cause is a project pattern listed above `include("next.urls")`, a
project view that reuses the URL name `csrf` or `form_action`, or a page, which the
message names by its file. The framework routes lead the patterns of `next.urls`, so a
page tree cannot shadow them from inside the include. Each served URLconf is judged, and
the message names it when the project serves several.
"""

E_URLS_INCLUDE_KWARG_CLASH: Final = CheckCode("next.urls.E021")
"""A page captures a URL parameter that an include over its tree passes already.

The include passes it as a captured kwarg or an extra kwarg, so one value would
overwrite the other. The check reads every include around the tree in every served
URLconf, a `path()` or a `re_path()`, a nested include, and the include of `next.urls`.
"""

E_URLS_RESERVED_SEGMENT: Final = CheckCode("next.urls.E022")
"""A bracket segment takes a name that dependency injection reserves.

A segment such as `[form]`, `[request]` or `[self]` hands its URL value to no callable
parameter of that name. The reserved names are the `RESERVED_KEYS` of `next.deps` and
the receiver names `self` and `cls` the resolver never injects. The router refuses the
route with `ReservedURLParameterError` and leaves the page unrouted, and the hint lists
every reserved name to rename the directory away from.
"""

E_URLS_ROUTE_VISIBILITY_UNUSABLE: Final = CheckCode("next.urls.E023")
"""`ROUTE_VISIBILITY` names no concrete `next.urls.RouteVisibility` subclass.

The path does not import, or names no class, a class outside the family or an abstract
one, so the route table fetch and every document the router routes under its `pages`
scope raise `ImproperlyConfigured`. A value that is no string is `next.conf.E005`.
"""

E_URLS_DIRS_INVALID: Final = CheckCode("next.urls.E024")
"""The file router `DIRS` value is not a list or a tuple, or holds a bad entry.

An entry is bad when it is neither a path nor a segment name, or when it is spelled as a
path and names no directory, since only a bare name skips a segment. A bad `OPTIONS` key
draws `next.urls.E016`, `next.urls.E018`, `next.urls.E019`, or `next.urls.E025`.
"""

E_URLS_CONTEXT_PROCESSORS_NOT_A_SEQUENCE: Final = CheckCode("next.urls.E025")
"""`OPTIONS['context_processors']` is not a list or a tuple."""

W_URLS_MOUNT_WITHOUT_NEXT_URLS: Final = CheckCode("next.urls.W001")
"""A served URLconf mounts a `pages()` tree but does not include `next.urls`.

The form actions, the CSRF token endpoint and the route table live in `next.urls`, so
under that URLconf none of them has an address and a page that renders a form raises
`NoReverseMatch`. The message names the `pages()` calls, and the URLconf when the
project serves several. Adding `path('', include('next.urls'))` to it clears it.
"""

W_URLS_NEXT_URLS_UNREAD: Final = CheckCode("next.urls.W002")
"""A served URLconf includes `next.urls` through a lazy pattern sequence.

The walk that finds the page trees reads plain lists and tuples alone. The pages of
`next.urls` answer there and their forms submit, but the sitemap, `manage.py routes` and
the checks that judge an address leave them out. The message names the URLconf when the
project serves several. Moving `include('next.urls')` to a plain list clears it.
"""

__all__ = [
    "E_URLS_APP_DIRS_MISSING",
    "E_URLS_APP_DIRS_NOT_BOOL",
    "E_URLS_BACKEND_ENTRY_NOT_DICT",
    "E_URLS_BACKEND_MISSING",
    "E_URLS_BACKEND_UNKNOWN",
    "E_URLS_CONTEXT_PROCESSORS_NOT_A_SEQUENCE",
    "E_URLS_CONTEXT_PROCESSORS_NOT_STRINGS",
    "E_URLS_DIRS_INVALID",
    "E_URLS_DUPLICATE_PARAMETER",
    "E_URLS_FRAMEWORK_ROUTES_UNREACHABLE",
    "E_URLS_INCLUDE_KWARG_CLASH",
    "E_URLS_NO_ROUTER_BACKEND",
    "E_URLS_OPTIONS_NOT_DICT",
    "E_URLS_OPTIONS_UNKNOWN_KEY",
    "E_URLS_PAGES_DIR_MISSING",
    "E_URLS_PAGES_DIR_NOT_STRING",
    "E_URLS_PATTERN_CONFLICT",
    "E_URLS_PATTERN_PARSE_REFUSED",
    "E_URLS_RESERVED_SEGMENT",
    "E_URLS_REVERSE_NAME_COLLISION",
    "E_URLS_ROUTER_FAILED_TO_START",
    "E_URLS_ROUTER_LISTING_FAILED",
    "E_URLS_ROUTE_VISIBILITY_UNUSABLE",
    "W_URLS_MOUNT_WITHOUT_NEXT_URLS",
    "W_URLS_NEXT_URLS_UNREAD",
]
