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

A top-level one leaves the key at its default, so the startup and the checks still run,
and every request raises `ImproperlyConfigured` until it is fixed, while a value inside
a scope raises it at the first read of that scope. Every other framework check that
meets the value yields, so one mistake reads as this one error rather than a cascade or
a traceback. The check covers `PAGE_BACKENDS`, `COMPONENT_BACKENDS`, `STATIC_BACKENDS`,
and `TEMPLATE_LOADERS` as lists. It also covers `COMPONENT_TEMPLATE_LOADER`,
`CSRF_DELIVERY`, `DEPENDENCY_RESOLVER`, `DEV_SERVER`, `URL_NAME_TEMPLATE`, and
`URL_RESOLVER` as strings, `STATIC_VERSION` as a string or `None`, and
`NEXT_JS_OPTIONS`, `METADATA`, `REALTIME`, `SITE`, `SEO`, `CONSENT`, `TRANSACTIONS`,
`BOUNDARIES`, `LOADER`, `DEFER`, `COMPRESSION`, and `ROUTER` as dicts. Inside
`TRANSACTIONS` it also covers `SAFE` and `UNSAFE` as `True`, `False`, `"writes"`, or
`"auto"`, `ALIASES` as `"all"` or a list of aliases, and `RULE` as a string or `None`.
Inside `DEFER` it covers every value at every level, a negative duration or one above a
day, a cap below one, and a value outside its set, and inside `BOUNDARIES` and `LOADER`
every value the same way. The token `MAX_AGE` carries its own code, `next.defer.E009`.
Inside `COMPRESSION` it covers a `BACKENDS` entry that is no dict with a `BACKEND`
string, or whose `OPTIONS` holds a key other than `LEVEL` and `WINDOW` or a value that
is no integer. Inside `ROUTER` it covers a `SCOPE`, `PREFETCH`, `INTERCEPT` or `FOREIGN`
value outside its set, a delay or a TTL that is no finite number above zero, a
`PREFETCH_ENTRIES` or `SNAPSHOTS` that is no integer from one, an `EXCLUDE` that is no
list or tuple of paths starting with `/`, an `ENABLED`, `TRANSITIONS` or
`ACTIVE_LINKS['ENABLED']` that is no bool, a `CUT`, `DIGEST` or `SHED` that is no
non-empty string, an `ACTIVE_LINKS['PASS']` other than `"template"` or `"document"`, a
`SPECULATION` that is neither `None`, a string, nor a dict, an `ACTIVE_LINKS` that is
neither a bool nor a dict, and an `ACTIVE_LINKS['CONTAINERS']` entry that is not one
simple selector, a tag name, `[attr]` or `[attr=value]`. `PARTIAL_BACKENDS`,
`FORM_ACTION_BACKENDS`, `FORM_ANCHOR_FILES`, `FORM_WIZARD_BACKEND`, and
`JS_CONTEXT_SERIALIZER` carry their own per-key checks, `next.partial.E006`,
`next.forms.E002`, `next.forms.E010`, `next.forms.E009`, and `next.static.W003`, so the
generic shape probe of this check leaves those keys out.
"""

E_CONF_NOT_DICT: Final = CheckCode("next.conf.E003")
"""`NEXT_FRAMEWORK` is not a dict.

The settings layer ignores it entirely and the project runs on the framework defaults,
and the per-key probes are skipped. It carries its own code rather than sharing
`next.conf.E002`, so silencing the noise from one mistyped key never silences this one.
"""

E_CONF_UNUSABLE_PATH: Final = CheckCode("next.conf.E004")
"""A `NEXT_FRAMEWORK` dotted path does not import or names no usable class or callable.

It covers a `BACKEND` of `NEXT_FRAMEWORK['DEFER']` that names no concrete subclass of
its base, `BoundaryExecutor` for `EXECUTOR`, `Admission` for `ADMISSION`,
`DeliveryPolicy` for `DELIVERY`, `ServerProbe` for `SERVER`, and `BoundaryTokenBackend`
for `TOKENS`, and a `THREAD_STATE` or `CONNECTION_STATE` entry that names no concrete
`ThreadState` or `ConnectionState` subclass. Under the shipped token backend it covers
the `STORAGE` and `SEAL` options against `TokenStorage` and `TokenSeal`, a `BINDING`
that names neither a short binding name, a concrete `SubjectBinding` subclass that takes
no arguments, nor a callable, and a `MAX_AGE` path that names no callable. These
backends are built on the first deferred call of a page, so the check reports the path
before that render fails. It covers the `BACKEND` of a
`NEXT_FRAMEWORK['COMPRESSION']['BACKENDS']` entry that names no concrete
`CompressionBackend` subclass and an `EXCLUDE` path that names no callable, named by
position such as `['BACKENDS'][1]['BACKEND']`, which the compression manager skips with
a logged warning or raises as `CompressionBackendError` under `DEBUG` or
`STRICT_LOADING`. It covers a `NEXT_FRAMEWORK['ROUTER']` `CUT`, `DIGEST` or `SHED` that
names no concrete `NavigationCut`, `ChromeDigest` or `PrefetchShed` subclass, which
raises `ImproperlyConfigured` on the first navigation or prefetch, a
`NEXT_FRAMEWORK['TRANSACTIONS']['RULE']` that names no callable, which raises on the
first request the rule is asked about, and a `NEXT_FRAMEWORK['BOUNDARIES']['REPORTER']`
that names no callable, which raises at the first failure a boundary contains. It covers
a `NEXT_FRAMEWORK['COMPONENT_TEMPLATE_LOADER']` that names no concrete
`ComponentTemplateLoader` subclass, which raises `ImproperlyConfigured` on the first
component render, and a `NEXT_FRAMEWORK['PARTIAL_BACKENDS']` entry whose `BACKEND` names
no concrete `PartialProtocolBackend` subclass, which raises on the first partial
request. A value that is no string is reported by `next.conf.E002` instead.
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
