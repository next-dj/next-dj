"""Check codes of the partial area."""

from typing import Final

from next.checks import CheckCode


E_DUPLICATE_ZONE: Final = CheckCode("next.partial.E001")
"""A zone name is declared more than once in a composed page template.

The composed template is the layout chain plus the page body.
"""

E_ZONE_IN_FOR: Final = CheckCode("next.partial.E003")
"""A `{% zone %}` sits inside a `{% for %}` loop at any depth.

A zone nested in another zone under the loop is included. A standalone zone render
cannot reproduce such a zone, and the runtime refuses it as an unknown zone.
"""

E_ZONE_IN_IF: Final = CheckCode("next.partial.E004")
"""A `{% zone %}` sits inside an `{% if %}` block at any depth.

A zone nested in another zone under the block is included. A standalone zone render
cannot evaluate the condition. A zone under a block tag from a module outside `django.`
and `next.` draws the same code, naming the tag, since such a tag may decide in code
what its body shows. The runtime refuses such a zone as an unknown zone.
"""

E_ZONE_IN_COMPONENT: Final = CheckCode("next.partial.E005")
"""A component template declares a zone through `{% zone %}` or `{% more %}`.

A zone is an inline region of a page or layout. The tag belongs in the page or layout
template around the component call, and a component that loads later or shows a loading
UI does so as a boundary of its own, through a `loading.djx` beside it.
"""

E_COMPOSED_TEMPLATE_SYNTAX: Final = CheckCode("next.partial.E007")
"""A composed page template does not compile.

The syntax error would otherwise surface only as a 500 on the first request to the page.
"""

E_BACKEND_WITHOUT_PATH: Final = CheckCode("next.partial.E008")
"""A `PARTIAL_BACKENDS` entry names no `BACKEND` dotted path.

Without the key the default backend takes over and the wire format never loads. A value
that is no non-empty string raises `ImproperlyConfigured`.
"""

E_OP_BAD_NAME: Final = CheckCode("next.partial.E010")
"""A custom patch op name is no valid verb token.

A verb travels in the JSON envelope, so it holds only letters, digits, `.`, `-` and `_`.
"""

E_ZONE_IN_DECIDING_BLOCK: Final = CheckCode("next.partial.E011")
"""A `{% zone %}` sits inside a block or a component that decides whether it shows.

The block is a `{% has_perm %}` of the composed page at any depth, or the body of a
component, any slot or the children, that decides whether that part shows, so a
standalone zone render would skip the decision. A component decides when it has a
`component.py`, whose `render()`, contexts, or access declarations may decide in code,
or when its template, followed through nested components, a literal `{% extends %}`, and
a literal `{% include %}`, reaches a `{% has_perm %}`, a condition around that part, or
a reference the check cannot follow, such as an unresolved component, a template name in
a variable, a missing template, or one that does not compile. The message names the
block or the component, and the runtime refuses the same zones as an unknown zone for
every user, from the same analysis as this check. Put the decision inside the zone, or
move the zone outside the block or the component.
"""

E_INTERCEPT_ZONE_SHARED: Final = CheckCode("next.partial.E012")
"""An intercept page serves a zone that another claims.

A sibling intercept of the same target serves the zone too, or the page re-declares a
standalone zone its target keeps. A zone inside a condition or a component that binds it
is no claim, since no zone request serves it. The served zones of an intercept are its
standalone zones, less the zones of the layouts above it and the standalone zones of the
target. Of two intercepts sharing a served zone the one first in file order wins, so the
other never serves it. Giving each intercept of one target zones of its own clears it.
"""

E_INTERCEPT_WITHOUT_ZONE: Final = CheckCode("next.partial.E013")
"""An intercept page has no template or no zone it can render on its own.

It has neither a `template.djx` nor a template string, or declares no zone it can render
on its own, so no zone request over its target ever selects it. Wrapping the content in
`{% zone "name" %}` outside any component that binds it, and opening it with
`data-next-layer="name"`, clears it. A body-less `page.py` that passes access rules or
context to the intercept pages below, or owns an action, is a carrier and stays silent.
"""

E_MORE_ZONE_UNKNOWN: Final = CheckCode("next.partial.E016")
"""A `{% more %}` tag names in `zone=` a zone the composed page does not declare.

Every page it fetches lands nowhere.
"""

E_SKELETON_ZONE_UNKNOWN: Final = CheckCode("next.partial.E017")
"""A `loading.<zone>.djx` sits beside a template that declares no zone of that name.

The template is a `template.djx`, a `layout.djx`, or a `component.djx`. The file is the
reload skeleton of the zone the template beside it declares, it is never inherited, so a
zone declared in another directory never uses it. Renaming the file after a zone of that
template, or moving it beside the template that declares the zone, clears it.
"""

E_MORE_WITHOUT_WINDOW: Final = CheckCode("next.partial.E018")
"""A `{% more %}` tag writes `prune=` or `url=` on a page with no pager callable.

No context callable a render runs, its own or one it inherits from a page above, takes
an `Annotated[Paging, <Pager>]`. Both options rely on
`?<param>=<token>&_restore=<param>` restoring the window of rows, which only a pager
reads, so a reload would render a single batch. Taking `page: Annotated[Paging, pager]`
in the callable that pages the rows and passing its `Window` to `next=` clears it.
"""

E_PAGER_PARAM_SHARED: Final = CheckCode("next.partial.E019")
"""Two distinct pagers of one page read the same query parameter.

The pagers are taken by context callables of the page, its own or ones it inherits from
a page above. Each list would then page by the token of the other, and a restore would
mix their windows. Giving each pager its own `param=` clears it.
"""

E_BACKENDS_NOT_A_SEQUENCE: Final = CheckCode("next.partial.E020")
"""`NEXT_FRAMEWORK['PARTIAL_BACKENDS']` is not a list or a tuple.

The default protocol backend stays in place and page and action requests raise
`ImproperlyConfigured` until it is fixed. The generic shape probe behind
`next.conf.E005` leaves this key out, so the value is reported once.
"""

E_SSE_OPTION_INVALID: Final = CheckCode("next.partial.E021")
"""A `PARTIAL_BACKENDS` entry sets a bad `OPTIONS` or `OPTIONS["SSE"]` value.

`OPTIONS` or `OPTIONS["SSE"]` is something other than a dict or `None`, `SSE.RETRY_MS`
is something other than `None` or an integer from `0` that is not a bool, or
`SSE.HEARTBEAT_SECONDS` is something other than `None` or a finite number above `0`.
`None` takes the default. A wrong value raises `ImproperlyConfigured` at its first read.
"""

E_BACKEND_STREAM_DATA_ABSTRACT: Final = CheckCode("next.partial.E022")
"""A `PARTIAL_BACKENDS` backend leaves `stream_data(envelope, meta)` abstract.

Such a class cannot be built, so the first partial response raises at its build.
"""

E_INTERCEPT_FORM_WITHOUT_ZONE: Final = CheckCode("next.partial.E023")
"""An intercept page renders a `{% form %}` of its own action without a `zone=`.

The name is a literal, the action belongs to the `page.py` of the intercept, and its
joined context, or what the pages above its marker pass down, runs a guard step or loads
a `DObject` row. Only a form with `zone=` sends `X-Next-Zone`, so dispatch finds no
intercept serving the POST of the modal and refuses it with a 403, the handler unrun.
"""

E_ZONE_OUTSIDE_PROTOCOL: Final = CheckCode("next.partial.E024")
"""The composed template of a page outside the protocol declares a `{% zone %}`.

`page.protocol(enabled=False)` of the page or of the nearest `page.py` above it that
calls `page.protocol()` applies. The page answers a zone request with its document, so
the client loads the page again, on every interval where the zone sets `poll=`. A zone
counts in the page template and in every layout around it, and a `{% more %}` declares
one as well. A page with a `render()` is skipped, as it may answer without a layout, and
an intercept page is `next.pages.E062`. Cutting the layout away, moving the zone out of
it or `page.protocol(enabled=True)` clears it. The checks of how a zone, a `{% more %}`
or a looped form renders in a partial request skip a page outside the protocol.
"""

E_BACKEND_NOT_BUILT: Final = CheckCode("next.partial.E025")
"""The first entry of `PARTIAL_BACKENDS` names a class whose constructor raises.

The check builds the backend as the first partial request does, which answers 500, so
the message carries the exception. Another check reports `OPTIONS` that is no dict and a
class that does not import, has another base or leaves an abstract method open.
"""

W_WITH_OVER_ZONE: Final = CheckCode("next.partial.W001")
"""A `{% zone %}` is a direct child of a `{% with %}` block.

A standalone zone render cannot see the bindings of the block.
"""

W_FORM_BACKEND_NOT_AWARE: Final = CheckCode("next.partial.W002")
"""A form action backend overrides `shape_response` without consulting `self.shaper`.

`PARTIAL_BACKENDS` is configured, so a partial request receives a full page instead of a
patch envelope. The check reads the override's source and accepts the shaper read as an
attribute or through `getattr` on the first parameter, whatever its name, or a call to
`super().shape_response` or to a base class's `shape_response` named outright, which it
follows to that class. A static or class method has no instance to read the shaper from
and draws the warning, and an override whose source cannot be read is left alone.
"""

W_MANIFEST_VERSION_NO_STORAGE: Final = CheckCode("next.partial.W003")
"""A partial backend sets `VERSION: "manifest"` on a storage that hashes no files.

The staticfiles storage does not hash files, so the version guard stays silent.
"""

W_FORM_IN_FOR_NO_KEY: Final = CheckCode("next.partial.W004")
"""A `{% form %}` renders directly inside a `{% for %}` without a `key=`.

The loop is in a composed page, and nothing tells its forms apart. A refused one then
shows its values and errors in every other one, and a partial morph lands on the first.
A `zone=` around the loop does not help, as the zone renders every row. The check does
not descend into a component template, so a looped `{% component %}` holding the form is
not flagged. A `key=` with a stable per-row value clears it.
"""

W_TOO_MANY_BACKENDS: Final = CheckCode("next.partial.W005")
"""`PARTIAL_BACKENDS` has more than one entry.

Rendering uses one protocol backend, so the first entry runs and the rest are ignored.
"""

W_ASSET_VERSION_FROZEN: Final = CheckCode("next.partial.W006")
"""The asset version of a partial response resolves to a constant.

No `PARTIAL_BACKENDS` entry names a `VERSION`, `ASSET_VERSION` is unset, and the
staticfiles storage hashes nothing into a manifest. Every deploy then stamps the same
version and the guard cannot ask an open client to reload stale assets. The check
carries `deploy=True` and the code fires under `manage.py check --deploy` alone, because
a development checkout is exactly the configuration it describes.
"""

W_SKELETON_UNSHOWN: Final = CheckCode("next.partial.W007")
"""A `loading.<zone>.djx` sits beside a template whose zone no layer can open.

The zone does not reload with `reload="loading"` either, so the file never renders. A
layer opens a zone a partial request renders alone, so a zone under a `{% if %}` or
inside a component that decides what it shows is out of its reach. Moving the zone out
of that tag, adding `reload="loading"` to it, or deleting the file clears it.
"""

W_ZONE_READS_UNDECLARED: Final = CheckCode("next.partial.W008")
"""A standalone zone holds a node whose class declares no context reads.

The node may read any name, so a request for the zone runs every context callable of
the page. It fires once per node class, at the first zone whose request would otherwise
skip a callable, and stays silent where zone requests run every callable anyway.
Declaring the reads of the class with `register_node_reads` clears it.
"""

__all__ = [
    "E_BACKENDS_NOT_A_SEQUENCE",
    "E_BACKEND_NOT_BUILT",
    "E_BACKEND_STREAM_DATA_ABSTRACT",
    "E_BACKEND_WITHOUT_PATH",
    "E_COMPOSED_TEMPLATE_SYNTAX",
    "E_DUPLICATE_ZONE",
    "E_INTERCEPT_FORM_WITHOUT_ZONE",
    "E_INTERCEPT_WITHOUT_ZONE",
    "E_INTERCEPT_ZONE_SHARED",
    "E_MORE_WITHOUT_WINDOW",
    "E_MORE_ZONE_UNKNOWN",
    "E_OP_BAD_NAME",
    "E_PAGER_PARAM_SHARED",
    "E_SKELETON_ZONE_UNKNOWN",
    "E_SSE_OPTION_INVALID",
    "E_ZONE_IN_COMPONENT",
    "E_ZONE_IN_DECIDING_BLOCK",
    "E_ZONE_IN_FOR",
    "E_ZONE_IN_IF",
    "E_ZONE_OUTSIDE_PROTOCOL",
    "W_ASSET_VERSION_FROZEN",
    "W_FORM_BACKEND_NOT_AWARE",
    "W_FORM_IN_FOR_NO_KEY",
    "W_MANIFEST_VERSION_NO_STORAGE",
    "W_SKELETON_UNSHOWN",
    "W_TOO_MANY_BACKENDS",
    "W_WITH_OVER_ZONE",
    "W_ZONE_READS_UNDECLARED",
]
