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

__all__ = ["E_BRIDGE_ASGIREF_UNUSABLE", "W_BRIDGE_ASGIREF_UNTESTED"]
