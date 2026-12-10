"""Check codes of the bridge area."""

from typing import Final

from next.checks import CheckCode


E_BRIDGE_ASGIREF_UNUSABLE: Final = CheckCode("next.bridge.E001")
"""The installed asgiref lacks a private attribute the async bridge relies on.

The bridge routes thread-sensitive calls through `AsyncToSync.executors`,
`SyncToAsync.threadlocal`, `SyncToAsync.thread_sensitive_context` or a field of
`CurrentThreadExecutor`. The error also covers an asgiref that predates 3.12.
`next.bridge.hops` is the one module that touches that surface, and its contract tests
pin the releases it works on. The first coroutine a request drives raises
`ImproperlyConfigured` with the same text, as a server such as gunicorn or uvicorn runs
no system check. Installing a tested asgiref release clears it.
"""

W_BRIDGE_ASGIREF_UNTESTED: Final = CheckCode("next.bridge.W001")
"""The installed asgiref is a release the bridge contract tests have not run on.

The contract tests of `next.bridge.hops` cover a range the release is newer than, or the
check cannot read its version. The bridge still drives coroutines, but a changed private
surface could send a thread-sensitive call to the wrong thread without an error, so the
first drive logs the same warning. Pinning asgiref inside the tested range clears it.
"""

E_BRIDGE_ROUTE_UNREADABLE: Final = CheckCode("next.bridge.E002")
"""The installed Django no longer keeps the raw route of a `path()` pattern as `_route`.

The trie resolver reads that attribute to tell a lazily translated route from a plain
one, and indexes the routes once per language only when one is translated.
`next.bridge.routes` is the one module that reads it, and its contract tests pin the
Django releases it works on. The first index a resolver builds raises
`ImproperlyConfigured` with the same text, as a server runs no system check. Installing
a supported Django release clears it.
"""

E_BRIDGE_ROUTE_END_UNREADABLE: Final = CheckCode("next.bridge.E003")
"""The installed Django no longer ends the regex of a `path()` endpoint with `\\Z`.

The trie resolver reads that anchor to tell a converter route that matches a whole path
from one that matches a prefix, and indexes only the first kind. `next.bridge.routes`
reads it on a probe route, and the first index a resolver builds raises
`ImproperlyConfigured` with the same text, as a server runs no system check. Installing
a supported Django release clears it.
"""

E_BRIDGE_REGEX_UNREADABLE: Final = CheckCode("next.bridge.E004")
"""The installed Django no longer keeps the raw regex of a `re_path()` as `_regex`.

The trie resolver and the client route table read that attribute to tell a lazily
translated regex from a plain one, and key on the language only when one is translated.
`next.bridge.routes` is the one module that reads it. The first index a resolver builds
raises `ImproperlyConfigured` with the same text, as a server runs no system check.
Installing a supported Django release clears it.
"""

E_BRIDGE_QUERYSET_UNREADABLE: Final = CheckCode("next.bridge.E005")
"""The installed Django no longer keeps the rows of a queryset as `_result_cache`.

A new `django.db.models.QuerySet` reads no `_result_cache` of `None`, so next.dj cannot
tell an evaluated queryset in a deferred job's context from a lazy one, and each job
would query every one again. `next.bridge.querysets` is the one module that reads it,
and the first deferred job raises `ImproperlyConfigured` with the same text. Installing
a supported Django release clears it.
"""

E_BRIDGE_ATOMIC_UNREADABLE: Final = CheckCode("next.bridge.E006")
"""The installed Django no longer marks a test case's atomic block as `_from_testcase`.

A new `django.db.transaction.Atomic` reads no `_from_testcase` of `False`. A protected
subtree inside a test case then hides the test case's block from a durable block nested
in it, which raises. `next.bridge.atomic` is the one module that reads it, and the first
lazy savepoint raises `ImproperlyConfigured` with the same text. Installing a supported
Django release clears it.
"""

__all__ = [
    "E_BRIDGE_ASGIREF_UNUSABLE",
    "E_BRIDGE_ATOMIC_UNREADABLE",
    "E_BRIDGE_QUERYSET_UNREADABLE",
    "E_BRIDGE_REGEX_UNREADABLE",
    "E_BRIDGE_ROUTE_END_UNREADABLE",
    "E_BRIDGE_ROUTE_UNREADABLE",
    "W_BRIDGE_ASGIREF_UNTESTED",
]
