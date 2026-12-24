"""Check codes of the conf area."""

from typing import Final

from next.checks import CheckCode


E_CONF_UNKNOWN_KEYS: Final = CheckCode("next.conf.E001")
"""A configuration dict has unknown keys.

For the `DEFER` and `ROUTER` scopes it covers every nested mapping, while the `OPTIONS`
of a `DEFER` backend other than the shipped one may hold keys of that backend, and only
the keys the framework reads there are checked, by `next.conf.E005`. The `BOUNDARIES`
and `LOADER` scopes are checked the same way.
"""

E_CONF_UNUSABLE_PATH: Final = CheckCode("next.conf.E004")
"""A `NEXT_FRAMEWORK` dotted path does not import or names no usable class or callable.

It covers the backend, hook, and rule paths of the `DEFER`, `COMPRESSION`, `ROUTER`,
`TRANSACTIONS`, and `BOUNDARIES` scopes, `COMPONENT_TEMPLATE_LOADER`, `JSON_SERIALIZER`,
the `PARTIAL_BACKENDS` entries, and `SEO["ROBOTS"]`, each of which would otherwise fail
only at its first use. The `ROUTER` backends and the two top-level classes are also
built with no arguments, so a constructor that raises is reported, and `JSON_SERIALIZER`
needs a `dumps(value) -> str` method. A robots module that raises on import is
`next.seo.E015`, a value that is no string `next.conf.E005` or `next.partial.E008`.
"""

E_CONF_WRONG_SHAPE: Final = CheckCode("next.conf.E005")
"""A `NEXT_FRAMEWORK` value has a type its key does not take.

A top-level value leaves the key at its default, so startup and the checks still run
while page and action requests raise `ImproperlyConfigured`, and a value inside a scope
raises it at the first read of that scope. Every other check that meets the value
yields, so one mistake reads as one error, and a key owning a code is reported under it.
"""

E_CONF_NOT_DICT: Final = CheckCode("next.conf.E006")
"""`NEXT_FRAMEWORK` is not a dict.

Startup and the checks run on the framework defaults while page and action requests
raise `ImproperlyConfigured`, and its own code keeps it audible when E005 is silenced.
"""

__all__ = [
    "E_CONF_NOT_DICT",
    "E_CONF_UNKNOWN_KEYS",
    "E_CONF_UNUSABLE_PATH",
    "E_CONF_WRONG_SHAPE",
]
