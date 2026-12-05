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

The `DObject` sits on a page context callable that runs before any context callable
provides a value under the parent name, which an ancestor `page.py` declares with
`@context("post", inherit_context=True)`. A parent read after a keyless callable is not
judged, since its keys are known only at render time. The message quotes the full route
of the page, every prefix included, as `next.deps.W001` does.
"""

E_DEPS_OBJECT_FORM_PARENT: Final = CheckCode("next.deps.E003")
"""A `DObject` with a parent sits on a form callable that resolves with no page context.

The callable is a form handler, a form factory, or one of the form hooks `get_initial`,
`get_form_kwargs`, `check_permissions`, `has_object_permission`, and `on_valid`, or a
`FormWizard` hook `check_permissions` or `done`. These resolve with no page context, so
the parent is never there when the lookup runs.
"""

E_DEPS_OBJECT_COMPONENT_URL_KWARG: Final = CheckCode("next.deps.E004")
"""A `DObject` parameter sits on a `@component.context` callable.

Such a callable resolves with no URL kwargs, so the lookup never finds its pk.
"""

E_DEPS_OBJECT_SCOPE_UNREGISTERED: Final = CheckCode("next.deps.E005")
"""A `DObject` is declared and no `scope` dependency is registered.

The project declares a `DObject` parameter or an `obj=DObject[Model]`, so no lookup can
call `visible_to`. Register it with `@resolver.dependency("scope")` in an app `deps.py`.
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
route captures, and a page whose `public()` lifts the declaration is not judged. An
`obj=DObject[Model]` of an intercept page is judged against the route of its target,
including the kwargs of a `pages()` mount.
"""

W_DEPS_OBJECT_ROUTE_KWARG_MISSING: Final = CheckCode("next.deps.W001")
"""A `DObject` parameter is named after no kwarg the full route of its page hands it.

The parameter is on a context callable that a routed `page.py` runs, an inherited one
included, so the lookup finds no URL kwarg. The full route counts the bracket segments
of the page and each kwarg the includes around the tree capture or pass as extra kwargs,
the `path()` that includes a `pages()` tree and the one that includes `next.urls` alike.
A `DObject` named `wallet` under `path("w/<int:wallet>/", pages("wallets"))` therefore
draws no warning, and the message quotes the full route, like `/w/<int:wallet>/ops/`. A
tree that `pages()` includes twice is judged by the include the URLconf lists first. It
is a warning rather than an error, because the walk cannot read an include hidden behind
a lazy pattern sequence, while a kwarg missing at runtime raises `UnboundObjectError`.
"""

__all__ = [
    "E_DEPS_DECLARATION_KWARG_UNBOUND",
    "E_DEPS_OBJECT_COMPONENT_URL_KWARG",
    "E_DEPS_OBJECT_FORM_PARENT",
    "E_DEPS_OBJECT_HINTS_UNRESOLVED",
    "E_DEPS_OBJECT_MODEL_UNSCOPED",
    "E_DEPS_OBJECT_PARENT_UNPROVIDED",
    "E_DEPS_OBJECT_SCOPE_UNREGISTERED",
    "W_DEPS_OBJECT_ROUTE_KWARG_MISSING",
]
