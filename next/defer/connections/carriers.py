"""How the deadline of a job reaches each database connection the job uses."""

from abc import ABC, abstractmethod
from collections.abc import Mapping
from functools import partial
from typing import ClassVar, Final, cast, override

from django.db import DatabaseError, InterfaceError
from django.db.backends.base.base import BaseDatabaseWrapper

from next.backends import SingleBackendManager
from next.conf.defer import SCOPE, defer_option, entry_options
from next.defer.signals import defer_backend_loaded
from next.transactions.connections import close


_POSTGRESQL: Final = "postgresql"

SESSION_SQL: Final = (
    "SELECT current_setting('statement_timeout'), "
    "current_setting('idle_in_transaction_session_timeout'), "
    "set_config('statement_timeout', %s, false), "
    "set_config('idle_in_transaction_session_timeout', %s, false)"
)
"""Both timeouts set on the session, the values they replace read first."""

RESTORE_SQL: Final = (
    "SELECT set_config('statement_timeout', %s, false), "
    "set_config('idle_in_transaction_session_timeout', %s, false)"
)
"""Both timeouts set back to the values the session held before the job."""

LOCAL_SQL: Final = (
    "SELECT set_config('statement_timeout', %s, true), "
    "set_config('idle_in_transaction_session_timeout', %s, true)"
)
"""Both timeouts local to the transaction, so they end with it and never leak."""


class DeadlineCarrier(ABC):
    """Hand the deadline of a job to each PostgreSQL connection it uses, as timeouts.

    The guard arms a connection before the job's first statement, joins the transaction
    a connection state replay holds, and disarms what it armed as the job ends.
    """

    standalone: ClassVar[bool] = False
    """Whether the carrier arms a connection no connection state replays on."""

    def __init__(self, config: Mapping[str, object] | None = None) -> None:
        """Keep the `OPTIONS` of the settings entry."""
        self.options: Mapping[str, object] = entry_options(config)

    def reaches(self, connection: BaseDatabaseWrapper) -> bool:
        """Whether the deadline reaches `connection`, a PostgreSQL one alone."""
        return connection.vendor == _POSTGRESQL

    @abstractmethod
    def arm(self, connection: BaseDatabaseWrapper, milliseconds: int) -> object | None:
        """Carry the deadline before the first statement, returning what disarms it."""

    @abstractmethod
    def join(self, connection: BaseDatabaseWrapper, milliseconds: int) -> None:
        """Carry the deadline in the transaction a connection state replay holds."""

    @abstractmethod
    def disarm(self, connection: BaseDatabaseWrapper, token: object) -> None:
        """Undo what `arm` set as the job ends, `token` being what it returned."""


class SessionDeadline(DeadlineCarrier):
    """Set the timeouts on the session before the first statement, back as the job ends.

    The job runs in autocommit, so each statement commits on its own as in plain Django.
    A connection the restore fails on is closed, so no other job inherits the timeouts.
    """

    standalone = True

    @override
    def arm(self, connection: BaseDatabaseWrapper, milliseconds: int) -> object | None:
        """Set both timeouts on the session and return the values they replaced."""
        value = str(milliseconds)
        with connection.cursor() as cursor:
            cursor.execute(SESSION_SQL, (value, value))
            row = cursor.fetchone()
        return (row[0], row[1])

    @override
    def join(self, connection: BaseDatabaseWrapper, milliseconds: int) -> None:
        """Carry nothing more, as the session already holds the timeouts."""

    @override
    def disarm(self, connection: BaseDatabaseWrapper, token: object) -> None:
        """Set both timeouts back, closing a connection that refuses the statement."""
        try:
            with connection.cursor() as cursor:
                cursor.execute(RESTORE_SQL, cast("tuple[str, str]", token))
        except (DatabaseError, InterfaceError):
            close(connection)


class TransactionDeadline(DeadlineCarrier):
    """Set the timeouts local to the transaction a connection state replay opens.

    Nothing outlives a transaction, so it suits PgBouncer transaction pooling, and a
    connection no state replays on runs without a deadline.
    """

    @override
    def arm(self, connection: BaseDatabaseWrapper, milliseconds: int) -> object | None:
        """Set nothing outside a transaction."""
        return None

    @override
    def join(self, connection: BaseDatabaseWrapper, milliseconds: int) -> None:
        """Set both timeouts local to the replay's transaction."""
        value = str(milliseconds)
        with connection.cursor() as cursor:
            cursor.execute(LOCAL_SQL, (value, value))

    @override
    def disarm(self, connection: BaseDatabaseWrapper, token: object) -> None:
        """Undo nothing, as the transaction took the timeouts with it."""


class NoDeadline(DeadlineCarrier):
    """Hand the database no deadline, a job's queries running as long as they take."""

    @override
    def reaches(self, connection: BaseDatabaseWrapper) -> bool:
        """Reach no connection."""
        return False

    @override
    def arm(self, connection: BaseDatabaseWrapper, milliseconds: int) -> object | None:
        """Set nothing."""
        return None

    @override
    def join(self, connection: BaseDatabaseWrapper, milliseconds: int) -> None:
        """Set nothing."""

    @override
    def disarm(self, connection: BaseDatabaseWrapper, token: object) -> None:
        """Undo nothing."""


deadline_carriers: Final = SingleBackendManager(
    SCOPE,
    base=DeadlineCarrier,
    signal=defer_backend_loaded,
    config=partial(defer_option, "DEADLINE_CARRIER"),
)
"""The deadline carrier of this process, below the manager the guard cannot import."""


__all__ = [
    "LOCAL_SQL",
    "RESTORE_SQL",
    "SESSION_SQL",
    "DeadlineCarrier",
    "NoDeadline",
    "SessionDeadline",
    "TransactionDeadline",
    "deadline_carriers",
]
