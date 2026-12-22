import re
import threading
from collections.abc import Callable, Generator, Iterator
from contextlib import AbstractContextManager, contextmanager
from functools import partial

import pytest
from django.contrib.auth.models import Group
from django.core.exceptions import ImproperlyConfigured
from django.db import (
    DatabaseError,
    IntegrityError,
    connection,
    connections,
    transaction,
)
from django.db.backends.base.base import BaseDatabaseWrapper
from django.db.transaction import TransactionManagementError
from django.test.utils import CaptureQueriesContext

from next.boundaries.protection import protect
from next.bridge.tasks import StealableTask
from next.defer.connections import States, deadline_guard, guard, job_guard, timeout_ms
from next.defer.connections.carriers import LOCAL_SQL, RESTORE_SQL, SESSION_SQL
from next.defer.executors import LaneExecutor
from next.defer.markers import Captured
from next.ports import current_clock
from next.transactions import AtomicScope, on_commit, request_atomic
from next.transactions.savepoints import WRITES, LazySavepoint, keep_savepoints
from tests.defer.connections.shared import (
    Broken,
    Recorder,
    Refusing,
    Tenant,
    Timeouts,
    Unresettable,
    defer,
    postgres_timeouts,
    query,
)
from tests.support.statements import close_driver, query_missing_table
from tests.support.waits import WAIT


TENANT = "SELECT 'tenant acme'"
EARLY = 'SAVEPOINT "early"'
_SAVEPOINT_NAME = re.compile(r'"s\d+_x\d+"')


def _statement(sql: str) -> str:
    return _SAVEPOINT_NAME.sub("sp", sql)


def _untold(connection: BaseDatabaseWrapper) -> None:
    return None


def _no_begin() -> None:
    return None


def _begin_past_the_wrappers() -> None:
    connection.connection.execute("BEGIN")


@contextmanager
def _log(alias: str = "default") -> Generator[list[str]]:
    statements: list[str] = []
    with CaptureQueriesContext(connections[alias]) as queries:
        try:
            yield statements
        finally:
            statements.extend(
                _statement(entry["sql"]) for entry in queries.captured_queries
            )


def _tenant(alias: str = "default") -> States:
    return States(connections=(Captured(Tenant(), "acme", alias),))


def _guarded(
    body: Callable[[], object], states: States | None = None, deadline: float = 0.0
) -> list[str]:
    with _log() as log, job_guard(states or _tenant(), deadline=deadline):
        body()
    return log


def _failing_block() -> None:
    with transaction.atomic():
        query("SELECT 1")
        msg = "block failed"
        raise ValueError(msg)


def _fail_job() -> None:
    msg = "job failed"
    raise ValueError(msg)


def _create_then_fail(name: str) -> None:
    Group.objects.create(name=name)
    _fail_job()


@contextmanager
def _fresh_default() -> Generator[BaseDatabaseWrapper]:
    original = connections["default"]
    del connections["default"]
    fresh = connections["default"]
    try:
        yield fresh
    finally:
        connections["default"] = original
        close_driver(fresh)


class TestThreadReplay:
    """Thread states apply in order and reset in reverse, whatever the job does."""

    def _states(self, events: list[str], *names: str) -> States:
        return States(
            threads=tuple(Captured(Recorder(name, events), name) for name in names)
        )

    def test_apply_in_order_and_reset_in_reverse(self) -> None:
        events: list[str] = []
        with job_guard(self._states(events, "a", "b"), deadline=0.0):
            events.append("job")
        assert events == ["apply a", "apply b", "job", "reset token b", "reset token a"]

    def test_a_failing_job_still_resets(self) -> None:
        events: list[str] = []
        with (
            pytest.raises(ValueError, match="job failed"),
            job_guard(self._states(events, "a", "b"), deadline=0.0),
        ):
            _fail_job()
        assert events == ["apply a", "apply b", "reset token b", "reset token a"]

    def test_a_failing_apply_resets_the_ones_before_it(self) -> None:
        events: list[str] = []
        states = States(
            threads=(
                Captured(Recorder("a", events), "a"),
                Captured(Broken("b", events), "b"),
            )
        )
        with (
            pytest.raises(RuntimeError, match="thread state failed"),
            job_guard(states, deadline=0.0),
        ):
            events.append("job")
        assert events == ["apply a", "reset token a"]

    @pytest.mark.parametrize(
        ("backend", "error"),
        [(Broken, "thread state failed"), (Unresettable, "thread state stuck")],
    )
    def test_a_state_that_fails_to_apply_or_reset_retires_the_pool_thread(
        self, backend: type[Recorder], error: str
    ) -> None:
        states = States(threads=(Captured(backend("a", []), "a"),))
        executor = LaneExecutor({"OPTIONS": {"MAX_WORKERS": 1, "CONN_IDLE": 60.0}})
        seen: list[threading.Thread] = []

        def guarded() -> None:
            seen.append(threading.current_thread())
            with job_guard(states, deadline=0.0):
                pass

        try:
            failed = executor.submit(StealableTask(guarded))
            with pytest.raises(RuntimeError, match=error):
                failed.result(WAIT)
            seen[0].join(WAIT)
            assert not seen[0].is_alive()
            later = executor.submit(StealableTask(threading.current_thread))
            assert later.result(WAIT) is not seen[0]
        finally:
            executor.shutdown(5)

    def test_nothing_captured_wraps_nothing(self) -> None:
        with job_guard(States(), deadline=0.0):
            assert connection.execute_wrappers == []

    def test_a_connection_state_without_an_alias_is_ignored(self) -> None:
        states = States(connections=(Captured(Tenant(), "acme"),))
        with job_guard(states, deadline=0.0):
            assert connection.execute_wrappers == []


@pytest.mark.django_db(transaction=True)
class TestLazyConnectionState:
    """The state replays in a transaction opened by the job's first data statement."""

    def test_a_query_free_job_issues_nothing(self) -> None:
        assert _guarded(lambda: None) == []
        assert connection.execute_wrappers == []

    def test_the_first_statement_opens_the_transaction_and_applies_in_it(self) -> None:
        def body() -> None:
            assert connection.execute_wrappers != []
            query("SELECT 1")
            assert connection.in_atomic_block
            query("SELECT 2")

        assert _guarded(body) == ["BEGIN", TENANT, "SELECT 1", "SELECT 2", "COMMIT"]
        assert connection.execute_wrappers == []
        assert not connection.in_atomic_block

    def test_transaction_control_alone_never_applies(self) -> None:
        def body() -> None:
            with transaction.atomic():
                pass

        assert _guarded(body) == ["BEGIN", "COMMIT"]

    def test_a_session_statement_alone_never_applies(self) -> None:
        assert _guarded(lambda: query("PRAGMA foreign_keys")) == ["PRAGMA foreign_keys"]

    def test_a_user_block_first_takes_the_state_and_it_returns_after(self) -> None:
        def body() -> None:
            with transaction.atomic():
                query("SELECT 1")
            query("SELECT 2")

        assert _guarded(body) == [
            "BEGIN",
            TENANT,
            "SELECT 1",
            "COMMIT",
            "BEGIN",
            TENANT,
            "SELECT 2",
            "COMMIT",
        ]

    def test_a_durable_block_first_takes_the_state(self) -> None:
        def body() -> None:
            with transaction.atomic(durable=True):
                Group.objects.create(name="durable")
            query("SELECT 2")

        log = _guarded(body)
        assert log[:2] == ["BEGIN", TENANT]
        assert log[2].startswith('INSERT INTO "auth_group"')
        assert log[3:] == ["COMMIT", "BEGIN", TENANT, "SELECT 2", "COMMIT"]
        assert Group.objects.filter(name="durable").exists()

    def test_back_to_back_user_blocks_each_take_the_state(self) -> None:
        def body() -> None:
            with transaction.atomic():
                query("SELECT 1")
            with transaction.atomic():
                query("SELECT 2")

        assert _guarded(body) == [
            "BEGIN",
            TENANT,
            "SELECT 1",
            "COMMIT",
            "BEGIN",
            TENANT,
            "SELECT 2",
            "COMMIT",
        ]

    def test_a_nested_block_keeps_the_state_after_its_release(self) -> None:
        hooks: list[int] = []

        def body() -> None:
            with transaction.atomic():
                query("SELECT 1")
                with transaction.atomic():
                    query("SELECT 2")
                query("SELECT 3")
                hooks.append(len(connection.run_on_commit))

        assert _guarded(body) == [
            "BEGIN",
            TENANT,
            "SELECT 1",
            "SAVEPOINT sp",
            "SELECT 2",
            "RELEASE SAVEPOINT sp",
            "SELECT 3",
            "COMMIT",
        ]
        assert hooks == [0]

    def test_a_rolled_back_savepoint_that_took_the_state_drops_it(self) -> None:
        def body() -> None:
            with transaction.atomic():
                with pytest.raises(ValueError, match="block failed"):
                    _failing_block()
                query("SELECT 2")

        assert _guarded(body) == [
            "BEGIN",
            "SAVEPOINT sp",
            TENANT,
            "SELECT 1",
            "ROLLBACK TO SAVEPOINT sp",
            "RELEASE SAVEPOINT sp",
            TENANT,
            "SELECT 2",
            "COMMIT",
        ]

    def test_the_commit_hooks_of_the_user_keep_their_order(self) -> None:
        ran: list[str] = []

        def body() -> None:
            with transaction.atomic():
                transaction.on_commit(lambda: ran.append("before"))
                query("SELECT 1")
                transaction.on_commit(lambda: ran.append("after"))

        _guarded(body)
        assert ran == ["before", "after"]

    def test_a_driver_that_cannot_tell_replays_before_every_data_statement(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(guard, "transaction_open", _untold)
        hooks: list[int] = []

        def body() -> None:
            with transaction.atomic():
                query("SELECT 1")
                query("SELECT 2")
                hooks.append(len(connection.run_on_commit))

        assert _guarded(body) == [
            "BEGIN",
            TENANT,
            "SELECT 1",
            TENANT,
            "SELECT 2",
            "COMMIT",
        ]
        assert hooks == [0]

    def test_a_session_statement_between_blocks_marks_the_state_stale(self) -> None:
        def body() -> None:
            with transaction.atomic():
                query("SELECT 1")
            query("PRAGMA foreign_keys")
            with transaction.atomic():
                query("SELECT 2")

        assert _guarded(body) == [
            "BEGIN",
            TENANT,
            "SELECT 1",
            "COMMIT",
            "PRAGMA foreign_keys",
            "BEGIN",
            TENANT,
            "SELECT 2",
            "COMMIT",
        ]

    def test_a_commit_is_seen_when_no_begin_passes_the_wrappers(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(
            connection, "_start_transaction_under_autocommit", _no_begin
        )

        def body() -> None:
            with transaction.atomic():
                query("SELECT 1")
            with transaction.atomic():
                query("SELECT 2")

        assert _guarded(body) == [
            TENANT,
            "SELECT 1",
            "COMMIT",
            TENANT,
            "SELECT 2",
            "COMMIT",
        ]

    def test_a_rollback_then_a_new_block_reapplies_without_a_begin(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(
            connection, "_start_transaction_under_autocommit", _no_begin
        )

        def body() -> None:
            with pytest.raises(ValueError, match="block failed"):
                _failing_block()
            with transaction.atomic():
                query("SELECT 2")

        assert _guarded(body) == [
            TENANT,
            "SELECT 1",
            "ROLLBACK",
            TENANT,
            "SELECT 2",
            "COMMIT",
        ]

    def test_a_rollback_to_a_savepoint_opened_after_the_state_keeps_it(self) -> None:
        def body() -> None:
            with transaction.atomic():
                query("SELECT 1")
                with pytest.raises(ValueError, match="block failed"):
                    _failing_block()
                query("SELECT 2")

        assert _guarded(body) == [
            "BEGIN",
            TENANT,
            "SELECT 1",
            "SAVEPOINT sp",
            "SELECT 1",
            "ROLLBACK TO SAVEPOINT sp",
            "RELEASE SAVEPOINT sp",
            "SELECT 2",
            "COMMIT",
        ]

    def test_a_rollback_to_a_savepoint_opened_before_the_state_drops_it(self) -> None:
        def body() -> None:
            with transaction.atomic():
                query(EARLY)
                query("SELECT 1")
                query(f"ROLLBACK TO {EARLY}")
                query("SELECT 2")

        assert _guarded(body) == [
            "BEGIN",
            EARLY,
            TENANT,
            "SELECT 1",
            f"ROLLBACK TO {EARLY}",
            TENANT,
            "SELECT 2",
            "COMMIT",
        ]

    def test_a_release_of_a_savepoint_opened_before_the_state_keeps_it(self) -> None:
        def body() -> None:
            with transaction.atomic():
                query(EARLY)
                query("SELECT 1")
                query(f"RELEASE {EARLY}")
                query("SELECT 2")

        assert _guarded(body) == [
            "BEGIN",
            EARLY,
            TENANT,
            "SELECT 1",
            f"RELEASE {EARLY}",
            "SELECT 2",
            "COMMIT",
        ]

    def test_a_doomed_block_gets_nothing(self) -> None:
        def body() -> None:
            with transaction.atomic():
                transaction.set_rollback(True)
                with pytest.raises(TransactionManagementError):
                    query("SELECT 1")

        assert _guarded(body) == ["BEGIN", "SELECT 1", "ROLLBACK"]

    def test_a_failed_first_statement_rolls_back_and_the_next_reapplies(self) -> None:
        def body() -> None:
            with pytest.raises(DatabaseError):
                query("SELECT * FROM missing_table")
            query("SELECT 1")

        assert _guarded(body) == [
            "BEGIN",
            TENANT,
            "ROLLBACK",
            "SELECT * FROM missing_table",
            "BEGIN",
            TENANT,
            "SELECT 1",
            "COMMIT",
        ]

    def test_a_failed_apply_rolls_back_and_raises(self) -> None:
        states = States(connections=(Captured(Refusing(), "refused", "default"),))
        with (
            pytest.raises(DatabaseError, match="apply failed"),
            _log() as log,
            job_guard(states, deadline=0.0),
        ):
            query("SELECT 1")
        assert log == ["BEGIN", "ROLLBACK", "SELECT 1"]
        assert connection.execute_wrappers == []
        assert not connection.in_atomic_block

    def test_an_exception_rolls_the_state_transaction_back(self) -> None:
        with (
            pytest.raises(ValueError, match="job failed"),
            _log() as log,
            job_guard(_tenant(), deadline=0.0),
        ):
            _create_then_fail("lost")
        assert log[:2] == ["BEGIN", TENANT]
        assert log[-1] == "ROLLBACK"
        assert not Group.objects.filter(name="lost").exists()
        assert connection.execute_wrappers == []

    def test_a_connection_opened_inside_the_job_is_covered(self) -> None:
        seen: list[str] = []

        def record(execute, sql, params, many, context):
            result = execute(sql, params, many, context)
            seen.append(sql)
            return result

        with _fresh_default() as fresh:
            with fresh.execute_wrapper(record), job_guard(_tenant(), deadline=0.0):
                assert fresh.connection is None
                with fresh.cursor() as cursor:
                    cursor.execute("SELECT 1")
                assert fresh.in_atomic_block
            assert seen == ["BEGIN", "SELECT %s", "SELECT 1"]
            assert fresh.execute_wrappers == []
            assert not fresh.in_atomic_block

    @pytest.mark.parametrize(
        ("first", "expected"),
        [
            pytest.param(
                (), ["BEGIN", TENANT, "SAVEPOINT sp", "INSERT INTO"], id="first-write"
            ),
            pytest.param(
                ("read",),
                ["BEGIN", TENANT, "SAVEPOINT sp", "SELECT", "INSERT INTO"],
                id="first-read",
            ),
        ],
    )
    def test_a_boundary_before_the_first_statement_nests_in_the_state_transaction(
        self, first: tuple[str, ...], expected: list[str]
    ) -> None:
        def job() -> None:
            protection = protect()
            if first:
                list(Group.objects.all())
            Group.objects.create(name="undone")
            assert protection.undo()
            Group.objects.create(name="kept")

        log = _guarded(job)
        assert [entry.split(' "')[0] for entry in log] == [
            *expected,
            "ROLLBACK TO SAVEPOINT sp",
            "RELEASE SAVEPOINT sp",
            "INSERT INTO",
            "COMMIT",
        ]
        assert list(Group.objects.values_list("name", flat=True)) == ["kept"]

    @pytest.mark.parametrize("nested", [False, True], ids=["outermost", "inner"])
    @pytest.mark.parametrize("opened", [False, True], ids=["before-read", "after-read"])
    def test_the_outermost_boundary_of_a_job_holds_a_failed_read(
        self, *, opened: bool, nested: bool
    ) -> None:
        def job() -> None:
            if opened:
                list(Group.objects.all())
            outermost = protect()
            inner = protect() if nested else None
            list(Group.objects.all())
            with pytest.raises(DatabaseError):
                query_missing_table()
            assert inner is None or not inner.undo()
            assert outermost.undo()
            Group.objects.create(name="after")

        _guarded(job)
        assert list(Group.objects.values_list("name", flat=True)) == ["after"]

    def test_states_of_another_alias_leave_this_one_bare(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        declared = {
            **connections.settings,
            "replica": {**connections.settings["default"]},
        }
        monkeypatch.setattr(connections, "settings", declared)
        states = States(connections=(Captured(Tenant(), "acme", "replica"),))
        try:
            with job_guard(states, deadline=0.0):
                assert connection.execute_wrappers == []
                assert len(connections["replica"].execute_wrappers) == 2
            assert connections["replica"].execute_wrappers == []
        finally:
            del connections["replica"]


class TestTimeoutMilliseconds:
    """The remaining budget becomes whole milliseconds, never below the floor."""

    @pytest.mark.parametrize(
        ("remaining", "floor", "ms"),
        [
            (1.2341, 0.05, 1235),
            (2.0, 0.05, 2000),
            (0.0101, 0.05, 50),
            (-3.0, 0.05, 50),
            (0.0, 0.0, 0),
            (0.0001, 0.0, 1),
        ],
    )
    def test_milliseconds_round_up_and_floor(
        self, remaining: float, floor: float, ms: int
    ) -> None:
        assert timeout_ms(remaining, floor) == ms


def _session(ms: str) -> str:
    return SESSION_SQL % (f"'{ms}'", f"'{ms}'")


def _restore(ms: str = "0", idle: str = "0") -> str:
    return RESTORE_SQL % (f"'{ms}'", f"'{idle}'")


def _local(ms: str) -> str:
    return LOCAL_SQL % (f"'{ms}'", f"'{ms}'")


def _carrier(name: str) -> AbstractContextManager[None]:
    return defer(DEADLINE_CARRIER={"BACKEND": f"next.defer.{name}"})


@pytest.mark.django_db(transaction=True)
class TestSessionDeadline:
    """The default sets the timeouts on the session and the job runs in autocommit."""

    @pytest.fixture()
    def timeouts(self, monkeypatch: pytest.MonkeyPatch) -> Timeouts:
        return postgres_timeouts(monkeypatch)

    def _late(
        self, body: Callable[[], object], states: States | None = None
    ) -> list[str]:
        return _guarded(body, states or States(), deadline=current_clock().now() - 1)

    def test_the_timeouts_wrap_the_job_and_no_transaction_opens(
        self, timeouts: Timeouts
    ) -> None:
        timeouts.values["statement_timeout"] = "30000"
        assert self._late(query) == [_session("50"), "SELECT 1", _restore("30000")]
        assert timeouts.values["statement_timeout"] == "30000"
        assert not connection.in_atomic_block

    def test_a_query_free_job_sets_nothing(self, timeouts: Timeouts) -> None:
        assert self._late(lambda: None) == []
        assert timeouts.calls == []

    def test_an_earlier_write_survives_a_later_raise(self, timeouts: Timeouts) -> None:
        with pytest.raises(ValueError, match="job failed"):
            self._late(partial(_create_then_fail, "kept"))
        assert Group.objects.filter(name="kept").exists()

    def test_a_caught_integrity_error_leaves_the_job_usable(
        self, timeouts: Timeouts
    ) -> None:
        def body() -> None:
            Group.objects.create(name="twice")
            with pytest.raises(IntegrityError):
                Group.objects.create(name="twice")
            query("SELECT 2")

        log = self._late(body)
        assert log[-2:] == ["SELECT 2", _restore()]
        assert "BEGIN" not in log

    def test_a_commit_hook_runs_at_once(self, timeouts: Timeouts) -> None:
        ran: list[bool] = []

        def body() -> None:
            query("SELECT 1")
            transaction.on_commit(lambda: ran.append(connection.in_atomic_block))
            assert ran == [False]

        self._late(body)

    def test_select_for_update_refuses_autocommit_as_in_django(
        self, timeouts: Timeouts, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(connection.features, "has_select_for_update", True)

        def body() -> None:
            query("SELECT 1")
            with pytest.raises(TransactionManagementError, match="outside"):
                list(Group.objects.select_for_update())

        self._late(body)

    def test_a_state_still_replays_in_its_transaction(self, timeouts: Timeouts) -> None:
        assert self._late(query, _tenant()) == [
            _session("50"),
            "BEGIN",
            TENANT,
            "SELECT 1",
            "COMMIT",
            _restore(),
        ]

    def test_a_commit_hook_that_opens_the_state_carries_the_deadline(
        self, timeouts: Timeouts
    ) -> None:
        def body() -> None:
            on_commit(lambda: None)
            query("SELECT 1")

        assert self._late(body, _tenant()) == [
            "BEGIN",
            _session("50"),
            TENANT,
            "SELECT 1",
            "COMMIT",
            _restore(),
        ]

    def test_a_commit_hook_after_a_rolled_back_block_carries_the_deadline_again(
        self, timeouts: Timeouts, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(
            connection, "_start_transaction_under_autocommit", _begin_past_the_wrappers
        )

        def body() -> None:
            with pytest.raises(ValueError, match="block failed"):
                _failing_block()
            on_commit(lambda: None)
            query("SELECT 2")

        assert self._late(body, _tenant()) == [
            _session("50"),
            TENANT,
            "SELECT 1",
            "ROLLBACK",
            _session("50"),
            TENANT,
            "SELECT 2",
            "COMMIT",
            _restore(),
        ]

    def test_a_job_block_that_lapsed_is_armed_again(self, timeouts: Timeouts) -> None:
        def body() -> None:
            with transaction.atomic():
                query("SELECT 1")
            query("SELECT 2")

        assert self._late(body) == [
            "BEGIN",
            _session("50"),
            "SELECT 1",
            "COMMIT",
            _session("50"),
            "SELECT 2",
            _restore(),
        ]

    def test_a_doomed_block_is_armed_later(self, timeouts: Timeouts) -> None:
        def body() -> None:
            with transaction.atomic():
                transaction.set_rollback(True)
                with pytest.raises(TransactionManagementError):
                    query("SELECT 1")
            query("SELECT 2")

        assert self._late(body) == [
            "BEGIN",
            "SELECT 1",
            "ROLLBACK",
            _session("50"),
            "SELECT 2",
            _restore(),
        ]

    def test_a_connection_the_job_closed_is_not_restored(
        self, timeouts: Timeouts
    ) -> None:
        held = connection.connection

        def body() -> None:
            query("SELECT 1")
            connection.connection = None

        try:
            assert self._late(body) == [_session("50"), "SELECT 1"]
        finally:
            connection.connection = held

    def test_a_connection_refusing_the_restore_is_closed(
        self, timeouts: Timeouts, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def refuse(name: str, value: str, local: int) -> str:
            msg = "restore refused"
            raise ValueError(msg)

        closed: list[bool] = []
        monkeypatch.setattr(connection, "close", lambda: closed.append(True))

        def body() -> None:
            query("SELECT 1")
            connection.connection.create_function("set_config", 3, refuse)

        self._late(body)
        assert closed == [True]

    def test_a_job_that_never_connects_restores_nothing(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        with _fresh_default() as fresh:
            monkeypatch.setattr(fresh, "vendor", "postgresql")
            with job_guard(States(), deadline=0.0):
                assert len(fresh.execute_wrappers) == 1
            assert fresh.connection is None

    def test_another_vendor_gets_no_deadline(self) -> None:
        assert self._late(query) == ["SELECT 1"]
        assert self._late(query, _tenant()) == ["BEGIN", TENANT, "SELECT 1", "COMMIT"]


@pytest.mark.django_db(transaction=True)
class TestTransactionDeadline:
    """The transaction-local carrier rides the state transaction alone."""

    @pytest.fixture()
    def timeouts(self, monkeypatch: pytest.MonkeyPatch) -> Iterator[Timeouts]:
        held = postgres_timeouts(monkeypatch)
        with _carrier("TransactionDeadline"):
            yield held

    def test_the_deadline_folds_into_the_state_transaction(
        self, timeouts: Timeouts
    ) -> None:
        log = _guarded(query, deadline=current_clock().now() - 1)
        assert log == ["BEGIN", _local("50"), TENANT, "SELECT 1", "COMMIT"]
        assert [local for _, _, local in timeouts.calls] == [1, 1]

    def test_the_deadline_folds_into_the_job_block_it_replays_in(
        self, timeouts: Timeouts
    ) -> None:
        def body() -> None:
            with transaction.atomic():
                query("SELECT 1")

        log = _guarded(body, deadline=current_clock().now() - 1)
        assert log == ["BEGIN", _local("50"), TENANT, "SELECT 1", "COMMIT"]

    def test_without_a_state_nothing_opens(self, timeouts: Timeouts) -> None:
        assert _guarded(query, States()) == ["SELECT 1"]
        assert timeouts.calls == []

    def test_the_request_lane_sends_nothing(self, timeouts: Timeouts) -> None:
        with _log() as log, deadline_guard(deadline=current_clock().now()):
            query("SELECT 1")
        assert log == ["SELECT 1"]


@pytest.mark.django_db(transaction=True)
class TestNoDeadline:
    """The none carrier hands the database no deadline at all."""

    def test_a_state_replays_without_a_deadline(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        timeouts = postgres_timeouts(monkeypatch)
        with _carrier("NoDeadline"):
            assert _guarded(query) == ["BEGIN", TENANT, "SELECT 1", "COMMIT"]
            assert _guarded(query, States()) == ["SELECT 1"]
            with _log() as log, deadline_guard(deadline=current_clock().now()):
                query("SELECT 1")
        assert log == ["SELECT 1"]
        assert timeouts.calls == []

    def test_an_unknown_carrier_raises(self) -> None:
        with _carrier("Missing"), pytest.raises(ImproperlyConfigured, match="DEFER"):
            _guarded(query)


@pytest.mark.django_db(transaction=True)
class TestDeadlineOnTheRequestLane:
    """A request-lane job sets the session timeouts outside any view transaction."""

    @pytest.fixture()
    def timeouts(self, monkeypatch: pytest.MonkeyPatch) -> Timeouts:
        return postgres_timeouts(monkeypatch)

    def test_the_default_wraps_the_job_in_autocommit(self, timeouts: Timeouts) -> None:
        with _log() as log, deadline_guard(deadline=current_clock().now() - 1):
            query("SELECT 1")
        assert log == [_session("50"), "SELECT 1", _restore()]

    def test_a_transaction_the_request_holds_stays_bare(
        self, timeouts: Timeouts
    ) -> None:
        with transaction.atomic(), deadline_guard(deadline=current_clock().now() - 1):
            query("SELECT 1")
        assert timeouts.calls == []

    def test_a_view_waiting_for_its_first_write_stays_bare(
        self, timeouts: Timeouts
    ) -> None:
        with (
            request_atomic(AtomicScope(("default",), atomic=WRITES)),
            deadline_guard(deadline=current_clock().now() - 1),
        ):
            query("SELECT 1")
        assert timeouts.calls == []

    def test_a_boundary_inside_the_job_leaves_its_guard_to_the_ones_after(
        self, timeouts: Timeouts
    ) -> None:
        with keep_savepoints():
            with (
                deadline_guard(deadline=current_clock().now() - 1),
                transaction.atomic(),
                LazySavepoint(("default",)),
            ):
                Group.objects.create(name="job")
            with transaction.atomic():
                outer = LazySavepoint(("default",))
                with outer, LazySavepoint(("default",)) as inner:
                    Group.objects.create(name="undone")
                    assert inner.rollback()
        assert connection.execute_wrappers == []
        assert list(Group.objects.values_list("name", flat=True)) == ["job"]

    def test_another_vendor_sends_nothing(self) -> None:
        with _log() as log, deadline_guard(deadline=current_clock().now()):
            query("SELECT 1")
        assert log == ["SELECT 1"]
