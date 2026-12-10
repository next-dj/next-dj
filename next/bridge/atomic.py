"""The one module that reads the mark Django leaves on the atomic block of a test case.

A durable block nests only in a test case's, so a block opened inside one passes it on.
"""

from typing import Protocol, cast

from django.core.exceptions import ImproperlyConfigured
from django.db import DEFAULT_DB_ALIAS, transaction
from django.db.backends.base.base import BaseDatabaseWrapper

from next.caches import pure_cache


class _Marked(Protocol):
    """The attribute of `Atomic` the Django stubs leave out."""

    _from_testcase: bool


def raw_mark(block: transaction.Atomic) -> object:
    """Return the mark Django sets on `block`, `True` on the block of a test case."""
    return cast("_Marked", block)._from_testcase  # noqa: SLF001


def from_testcase(block: transaction.Atomic) -> bool:
    """Return whether `block` is the atomic block a Django test case wraps a test in."""
    return raw_mark(block) is True


@pure_cache()
def atomic_contract() -> str | None:
    """Return how `Atomic` departs from the mark read here, `None` when it keeps it."""
    probe = transaction.Atomic(DEFAULT_DB_ALIAS, savepoint=True, durable=False)
    try:
        mark = raw_mark(probe)
    except AttributeError:
        pass
    else:
        if mark is False:
            return None
    return (
        "django.db.transaction.Atomic no longer marks the block of a test case as "
        "`_from_testcase`, by which a protected subtree inside a test case lets a "
        "durable block nest, so such a block raises in tests. Run a Django release "
        "next.dj supports."
    )


def require_atomic_contract() -> None:
    """Refuse to open a block on a Django whose atomic blocks read wrong."""
    problem = atomic_contract()
    if problem is not None:
        raise ImproperlyConfigured(problem)


class InheritingAtomic(transaction.Atomic):
    """A savepoint block that takes the test case mark of the block it opens inside.

    Django lets a durable block nest only in a test case's, so production still refuses.
    """

    _from_testcase: bool

    def __init__(self, connection: BaseDatabaseWrapper) -> None:
        """Build the block on `connection`, a test case block when the one below is."""
        require_atomic_contract()
        super().__init__(connection.alias, savepoint=True, durable=False)
        below = connection.atomic_blocks
        if below and from_testcase(below[-1]):
            self._from_testcase = True


__all__ = [
    "InheritingAtomic",
    "atomic_contract",
    "from_testcase",
    "raw_mark",
    "require_atomic_contract",
]
