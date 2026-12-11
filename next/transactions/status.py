"""Whether the driver under a Django connection holds an open transaction.

An execute wrapper never sees a driver begin or end a transaction, so it asks.
"""

from typing import Final

from django.db.backends.base.base import BaseDatabaseWrapper


_IDLE: Final = 0
_UNKNOWN: Final = 4


def transaction_open(connection: BaseDatabaseWrapper) -> bool | None:
    """Return whether the driver of `connection` is inside a transaction, else `None`.

    sqlite3 tells it by `in_transaction`, psycopg by `info.transaction_status`.
    """
    driver: object = connection.connection
    if driver is None:
        return False
    held = getattr(driver, "in_transaction", None)
    if isinstance(held, bool):
        return held
    status = getattr(getattr(driver, "info", None), "transaction_status", None)
    if isinstance(status, int) and status != _UNKNOWN:
        return status != _IDLE
    return None


__all__ = ["transaction_open"]
