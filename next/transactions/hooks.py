"""The one reader of the commit hooks Django keeps on a connection.

An execute wrapper never sees a transaction end, so a waiting hook proves it open.
"""

from typing import Final

from django.db.backends.base.base import BaseDatabaseWrapper


_FIELDS: Final = 3


def hook_waits(connection: BaseDatabaseWrapper, hook: object) -> bool | None:
    """Whether `hook` waits for the commit of `connection`, `None` for an unknown shape.

    Each entry is the `(savepoint ids, function, robust)` triple `on_commit` appends.
    """
    hooks = getattr(connection, "run_on_commit", None)
    if not isinstance(hooks, list):
        return None
    for entry in hooks:
        if not (isinstance(entry, tuple) and len(entry) == _FIELDS):
            return None
        if entry[1] is hook:
            return True
    return False


__all__ = ["hook_waits"]
