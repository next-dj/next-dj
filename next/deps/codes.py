"""Check codes of the deps area."""

from typing import Final

from next.checks import CheckCode


E_DEPS_OBJECT_MODEL_UNSCOPED: Final = CheckCode("next.deps.E001")
"""A model under `DObject` has a default manager with no callable `visible_to`.

The model sits in a parameter or in an `obj=DObject[Model]` of an access declaration, so
every lookup of that model fails. The fix is a `visible_to` method on the manager.
"""

E_DEPS_OBJECT_PARENT_UNPROVIDED: Final = CheckCode("next.deps.E002")
"""A `DObject` with a parent runs before any callable provides the parent.

The `DObject` sits on a page context or `@page.metadata` callable that runs before any
context callable provides a value under the parent name, which an ancestor `page.py`
declares with `@context("post", inherit_context=True)`. A parent read after a keyless
callable is not judged, since its keys are known only at render time. The message quotes
the full route of the page, every prefix included, as `next.deps.W001` does.
"""

E_DEPS_OBJECT_FORM_PARENT: Final = CheckCode("next.deps.E003")
"""A `DObject` with a parent sits on a form callable that resolves with no page context.

The callable is a form handler, a form factory, a form hook, or a `FormWizard` hook.
These resolve with no page context, so the parent is never there when the lookup runs.
"""

E_DEPS_OBJECT_COMPONENT_URL_KWARG: Final = CheckCode("next.deps.E004")
"""A `DObject` parameter sits on a `@component.context` callable.

Such a callable resolves with no URL kwargs, so the lookup never finds its pk.
"""

E_DEPS_OBJECT_SCOPE_UNREGISTERED: Final = CheckCode("next.deps.E005")
"""A `DObject` is declared and no `scope` dependency is registered.

A `DObject` parameter or an `obj=DObject[Model]` passes it to `visible_to` on every
lookup, so an app `deps.py` registers it with `@current_resolver().dependency("scope")`.
"""

E_DEPS_OBJECT_HINTS_UNRESOLVED: Final = CheckCode("next.deps.E006")
"""A `DObject` parameter sits on a callable whose type hints do not resolve.

One is a module under `from __future__ import annotations` that imports a signature name
under `TYPE_CHECKING`. The annotation stays a string, so resolving raises `TypeError`.
"""

E_DEPS_DECLARATION_KWARG_UNBOUND: Final = CheckCode("next.deps.E007")
"""`permission_required(obj=DObject[Model])` names a URL kwarg the page route lacks.

The declaration is in a `page.py` and loads its row by the URL kwarg named after the
`model_name` of the model. The route of a page the declaration binds, its own or one
below under `inherit=True`, does not capture it, so every request to that page raises
`UnboundObjectError`. The message names the declaring file, the page, and the kwargs its
route captures, and a page whose `public()` lifts the declaration is not judged. A tree
included several times is judged under each include of every served URLconf. An
`obj=DObject[Model]` of an intercept page is judged against the route of its target,
including the kwargs of a `pages()` mount.
"""

E_DEPS_PARAMETER_UNANSWERED: Final = CheckCode("next.deps.E008")
"""A parameter with no default is one no provider fills where its callable runs.

The callable is a page `render`, a `@context` callable or guard step, a metadata
callable, a `@component.context` callable, a form handler or hook, or a named
dependency. No marker or provider claims the parameter, and its name is not `request`,
no key of a context callable that runs before it, and no URL kwarg the full route of the
page captures. The key of the callable itself, a key of a page below, and a key the same
file keeps from an `inherit_context=True` callable are therefore no answer. A page of a
tree included several times is judged at each address. A `render` receives no page
context. A site whose keys or kwargs are open, a component, a form handler or a callable
after a keyless one, has only the names it can never receive judged. At runtime the call
raises `UnansweredParameterError` instead of passing `None`.
"""

E_DEPS_MARKER_TYPE_UNREADABLE: Final = CheckCode("next.deps.E009")
"""A `DUrl`, `DQuery` or by-name URL kwarg parameter reads as a type no text reads as.

The type is none of str, int, bool, float, UUID, Decimal, date, datetime, an `Enum`
subclass, or a `Literal` of str, int or bool values, and for `DQuery` a list of one of
them. A marker parameter sits on a callable the resolver fills, a page `render`, a
context, metadata or component callable, a form handler or hook, or a named dependency.
A `DQuery` one raises `TypeError` on its first call, and a `DUrl` one on the first text
its segment carries. A plain parameter is one a page callable names after a URL kwarg
its full route captures and no earlier provider fills, and it raises `TypeError` on the
first request to the route. A `DUrl` or plain parameter annotated `object` or `Any` is
not judged, and neither is one whose segment some route builds with a converter other
than Django's `str`, `int`, `slug`, `uuid` and `path`, as the value such a converter
builds passes untouched whenever it already fits its annotation.
"""

W_DEPS_OBJECT_ROUTE_KWARG_MISSING: Final = CheckCode("next.deps.W001")
"""A `DObject` parameter is named after no kwarg the full route of its page hands it.

The parameter is on a context or `@page.metadata` callable that a routed `page.py` runs,
an inherited one included, so the lookup finds no URL kwarg. The full route counts the
bracket segments of the page and each kwarg the includes around the tree capture or pass
as extra kwargs, the `path()` that includes a `pages()` tree and the one that includes
`next.urls` alike. A `DObject` named `wallet` under `path("w/<int:wallet>/",
pages("wallets"))` therefore draws no warning, and the message quotes the full route,
like `/w/<int:wallet>/ops/`. A tree included several times, in one URLconf or in several
served ones, is judged under each include, and the message quotes the route that lacks
the kwarg. It is a warning rather than an error, since the walk cannot read an include
hidden behind a lazy pattern sequence, and at runtime a missing kwarg raises
`UnboundObjectError` on the first request that reaches the page.
"""

__all__ = [
    "E_DEPS_DECLARATION_KWARG_UNBOUND",
    "E_DEPS_MARKER_TYPE_UNREADABLE",
    "E_DEPS_OBJECT_COMPONENT_URL_KWARG",
    "E_DEPS_OBJECT_FORM_PARENT",
    "E_DEPS_OBJECT_HINTS_UNRESOLVED",
    "E_DEPS_OBJECT_MODEL_UNSCOPED",
    "E_DEPS_OBJECT_PARENT_UNPROVIDED",
    "E_DEPS_OBJECT_SCOPE_UNREGISTERED",
    "E_DEPS_PARAMETER_UNANSWERED",
    "W_DEPS_OBJECT_ROUTE_KWARG_MISSING",
]
