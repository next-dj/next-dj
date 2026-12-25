"""Check codes of the components area."""

from typing import Final

from next.checks import CheckCode


E_COMPONENT_NAME_DUPLICATE: Final = CheckCode("next.components.E001")
"""A component name is registered more than once under one route scope.

Nothing tells the two apart.
"""

E_COMPONENT_USES_PAGES_CONTEXT: Final = CheckCode("next.components.E002")
"""A `component.py` reaches for the page `context` decorator.

It takes the page decorator instead of the component one, under any spelling, through
`next.pages`, the `next` package root, or `next.page.context`.
"""

E_COMPONENT_BACKEND_KEY_MISSING: Final = CheckCode("next.components.E003")
"""A component backend entry is missing `BACKEND`, `DIRS`, or `COMPONENTS_DIR`."""

E_COMPONENT_BACKEND_IMPORT_FAILED: Final = CheckCode("next.components.E004")
"""A component backend `BACKEND` path cannot be imported.

One that imports into no `ComponentsBackend` subclass is `next.components.E007`.
"""

E_COMPONENT_BACKENDS_EMPTY: Final = CheckCode("next.components.E005")
"""`COMPONENT_BACKENDS` is empty."""

E_COMPONENT_NAME_ROOT_CONFLICT: Final = CheckCode("next.components.E006")
"""A component name sits at the root scope of two roots one template resolves against.

Neither root takes precedence.
"""

E_COMPONENT_BACKEND_NOT_SUBCLASS: Final = CheckCode("next.components.E007")
"""A component backend `BACKEND` path imports into no `ComponentsBackend` subclass."""

E_COMPONENT_BACKEND_NOT_STRING: Final = CheckCode("next.components.E008")
"""A component backend `BACKEND` value is not a string."""

E_COMPONENT_CONTEXT_UNCOLLECTED: Final = CheckCode("next.components.E010")
"""A `@component.context` registration binds to a file no component render collects.

The rule and fix match `next.pages.E015`. The check covers the configured component
roots and the `_components` folders the page trees carry, found by the router walk.
"""

E_COMPONENT_BACKEND_ENTRY_NOT_DICT: Final = CheckCode("next.components.E011")
"""A `COMPONENT_BACKENDS` entry is not a dict.

It carries its own code rather than sharing `next.urls.E001` with `PAGE_BACKENDS`, so
silencing one settings key never silences the other.
"""

E_COMPONENT_DIR_NOT_STRING: Final = CheckCode("next.components.E012")
"""A `COMPONENTS_DIR` value is not a string.

It carries its own code rather than sharing `next.urls.E012` with `PAGES_DIR`, so
silencing one settings key never silences the other.
"""

E_COMPONENT_MODULE_IMPORT_FAILED: Final = CheckCode("next.components.E013")
"""A `component.py` raises while importing.

The component renders as an empty string, since the access it would have declared is
unknown, and under `next.conf.fail_loudly` it raises `ComponentModuleImportError` with
the import failure as `__cause__`. The message names the recorded exception type and
text, which is what tells a missing import path apart from a typo in the module. An
import stopped by an `async def` callable reports as `next.components.E015` instead.
"""

E_COMPONENT_ERROR_SELF_REFERENCE: Final = CheckCode("next.components.E014")
"""The `error.djx` of a component holds a component tag naming that component.

While a component renders its own error UI a failure of that component is never caught
by it again, so the tag hands every failure to the next boundary up. The check reads the
component tags of the compiled `error.djx` and skips a file it cannot read or compile.
"""

E_COMPONENT_ASYNC_CALLABLE: Final = CheckCode("next.components.E015")
"""A `component.py` declares an `async def` callable that next.dj calls synchronously.

The module did not load. It covers the same handlers and hooks as `next.pages.E049`, the
`page.py` counterpart, and an `@component.context` callable may be a coroutine function,
so for it only an async generator is refused. The refusal is an `AsyncCallableError` and
the message names the callable and its file. `next.components.E013` stays silent for
that module, so the failure surfaces once.
"""

E_COMPONENT_NAME_UNKNOWN: Final = CheckCode("next.components.E016")
"""A `{% component %}` in a page, layout or component template names no component.

The tag fails at render time, or renders nothing where errors stay quiet. The name is
looked up from the page or the component template that holds the tag, as a render does.
"""

E_COMPONENT_DIRS_NOT_A_SEQUENCE: Final = CheckCode("next.components.E017")
"""A component backend `DIRS` value is not a list or a tuple."""

E_COMPONENT_CONTEXT_CYCLE: Final = CheckCode("next.components.E018")
"""The `@component.context` functions of one `component.py` read each other in a circle.

A function reads a key of its file by a parameter name or `Context("key")`, directly or
through a dependency or a factory, and runs after the function giving it. A circle
leaves no such order, with a default on a parameter too, so every render of the
component raises `ComponentContextCycleError`. The message names the chain of keys.
Dropping one of the reads clears it, and so does renaming a parameter meant for a prop
or a page value, since a key of the component takes the name first.
"""

W_COMPONENT_DEFERRED_NO_LOADING: Final = CheckCode("next.components.W001")
"""A deferred component has no `loading.djx` and no default loading template.

The component calls `component.defer()` in its `component.py`, no `loading.djx` sits
beside it, and `NEXT_FRAMEWORK['BOUNDARIES']['LOADING_TEMPLATE']` names no default, so
its placeholder stays empty until the content arrives. A component declared with
`component.defer("inline")` renders in place on first paint and is not reported. A
`loading.djx` beside the component or a template path in
`BOUNDARIES['LOADING_TEMPLATE']` clears it.
"""

W_COMPONENT_CONTEXT_RESERVED_PARAM: Final = CheckCode("next.components.W002")
"""A `@component.context` parameter is named `defer`, `timeout`, `reload`, or `delay`.

The component tag reserves these keywords for the options of a boundary, so a call site
cannot pass a prop of that name. Renaming the parameter clears it.
"""

W_COMPONENT_TOKEN_AGE_OVER_DAY: Final = CheckCode("next.components.W003")
"""A deferred component sets a token `max_age` above one day.

It declares `component.defer(..., tokens={"max_age": ...})` above `86400` seconds. A
leaked reload token of that component stays usable that long, so keeping
`tokens["max_age"]` at a day or below clears it.
"""

W_COMPONENT_KEYLESS_CONTEXT_CONFLICT: Final = CheckCode("next.components.W004")
"""A keyless `@component.context` returns a dict with a key that is a declared prop.

The literal keys of the dict include a prop the component declares. A prop the calling
tag passes always wins over a keyless merge, so every call that passes it raises
`ComponentContextConflictError`. Registering the value under `@component.context("key")`
or dropping it from the returned dict clears it.
"""

__all__ = [
    "E_COMPONENT_ASYNC_CALLABLE",
    "E_COMPONENT_BACKENDS_EMPTY",
    "E_COMPONENT_BACKEND_ENTRY_NOT_DICT",
    "E_COMPONENT_BACKEND_IMPORT_FAILED",
    "E_COMPONENT_BACKEND_KEY_MISSING",
    "E_COMPONENT_BACKEND_NOT_STRING",
    "E_COMPONENT_BACKEND_NOT_SUBCLASS",
    "E_COMPONENT_CONTEXT_CYCLE",
    "E_COMPONENT_CONTEXT_UNCOLLECTED",
    "E_COMPONENT_DIRS_NOT_A_SEQUENCE",
    "E_COMPONENT_DIR_NOT_STRING",
    "E_COMPONENT_ERROR_SELF_REFERENCE",
    "E_COMPONENT_MODULE_IMPORT_FAILED",
    "E_COMPONENT_NAME_DUPLICATE",
    "E_COMPONENT_NAME_ROOT_CONFLICT",
    "E_COMPONENT_NAME_UNKNOWN",
    "E_COMPONENT_USES_PAGES_CONTEXT",
    "W_COMPONENT_CONTEXT_RESERVED_PARAM",
    "W_COMPONENT_DEFERRED_NO_LOADING",
    "W_COMPONENT_KEYLESS_CONTEXT_CONFLICT",
    "W_COMPONENT_TOKEN_AGE_OVER_DAY",
]
