"""Check codes of the conf area."""

from typing import Final

from next.checks import CheckCode


E_CONF_UNKNOWN_KEYS: Final = CheckCode("next.conf.E001")
"""A configuration dict has unknown keys.

For the `DEFER` and `ROUTER` scopes it covers every nested mapping, while the `OPTIONS`
of a `DEFER` backend other than the shipped one may hold keys of that backend, and only
the keys the framework reads there are checked, by `next.conf.E002`. The `BOUNDARIES`
and `LOADER` scopes are checked the same way.
"""

E_CONF_WRONG_SHAPE: Final = CheckCode("next.conf.E002")
"""A `NEXT_FRAMEWORK` value has a type its key does not take.

A top-level value leaves the key at its default, so startup and the checks still run
while every request raises `ImproperlyConfigured`, and a value inside a scope raises it
at the first read of that scope. Every other check that meets the value yields, so one
mistake reads as one error, and a key that owns a code is reported under it.
"""

E_CONF_NOT_DICT: Final = CheckCode("next.conf.E003")
"""`NEXT_FRAMEWORK` is not a dict.

The settings layer ignores it entirely and the project runs on the framework defaults,
and the per-key probes are skipped. It carries its own code rather than sharing
`next.conf.E002`, so silencing the noise from one mistyped key never silences this one.
"""

E_CONF_UNUSABLE_PATH: Final = CheckCode("next.conf.E004")
"""A `NEXT_FRAMEWORK` dotted path does not import or names no usable class or callable.

It covers the backend, hook, and rule paths of the `DEFER`, `COMPRESSION`, `ROUTER`,
`TRANSACTIONS`, and `BOUNDARIES` scopes, `COMPONENT_TEMPLATE_LOADER`, and the
`PARTIAL_BACKENDS` entries, each of which would otherwise fail only at its first use. A
value that is no string is left to `next.conf.E002` or `next.partial.E008`.
"""

W_CONF_NON_BOOL_FLAG: Final = CheckCode("next.conf.W001")
"""A `NEXT_FRAMEWORK` bool key holds a non-bool value.

The keys are `LOGIN_REQUIRED`, `STRICT_CONTEXT`, `STRICT_LOADING`,
`LAZY_COMPONENT_MODULES`, `FORM_AUTODISCOVER`, `STATIC_DISCOVERY_CACHE`, and
`CSP_NONCE`. The `bool()` coercion turns a falsy-looking string such as `'False'` into
`True`, so the written value can mean the opposite of the intent.
"""

__all__ = [
    "E_CONF_NOT_DICT",
    "E_CONF_UNKNOWN_KEYS",
    "E_CONF_UNUSABLE_PATH",
    "E_CONF_WRONG_SHAPE",
    "W_CONF_NON_BOOL_FLAG",
]
