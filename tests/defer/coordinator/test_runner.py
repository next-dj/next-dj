import contextvars

import pytest
from django.db import connection, transaction

from next.bridge.context import ContextSnapshot
from next.defer.coordinator import Coordinator, Task, runner
from next.defer.errors import BoundaryDeadlineError
from next.defer.markers import Lane, LaneChoice, PoolVerdict, Rendered
from next.testing import ManualClock
from tests.defer.connections.shared import Timeouts, postgres_timeouts, query
from tests.defer.coordinator.drivers.doubles import (
    WSGI,
    HeldPool,
    new_session,
    queue_job,
)


def _querying() -> Rendered:
    query("SELECT 1")
    return Rendered("done", "")


def test_a_task_past_its_deadline_is_skipped_unrun(clock: ManualClock) -> None:
    ran: list[bool] = []
    session = new_session()

    def body() -> Rendered:
        ran.append(True)
        return Rendered("late", "")

    task = Task(queue_job(session, body), clock.now())
    placement = LaneChoice(PoolVerdict.POOL)
    snapshot = ContextSnapshot(contextvars.copy_context())
    runtime = runner.Runtime(snapshot, session, WSGI, HeldPool(), clock)

    report = runner.run(
        runtime, "unit", task, placement, lane=Lane.POOL, queued=0.0, count=None
    )

    assert ran == []
    assert isinstance(report.result, BoundaryDeadlineError)
    assert (report.job, report.ended) == (task.job.id, None)


@pytest.mark.django_db(transaction=True)
class TestRequestLaneDeadline:
    """A request-lane job hands its deadline to PostgreSQL like a pool job does."""

    @pytest.fixture()
    def timeouts(self, monkeypatch: pytest.MonkeyPatch) -> Timeouts:
        return postgres_timeouts(monkeypatch)

    def _run(self) -> None:
        session = new_session(deadline=60.0)
        queue_job(session, _querying, parallel=False)
        list(Coordinator().run(session))

    def test_a_request_lane_query_runs_under_the_deadline(
        self, timeouts: Timeouts
    ) -> None:
        self._run()
        assert [(name, local) for name, _, local in timeouts.calls] == [
            ("statement_timeout", 0),
            ("idle_in_transaction_session_timeout", 0),
            ("statement_timeout", 0),
            ("idle_in_transaction_session_timeout", 0),
        ]
        assert timeouts.values["statement_timeout"] == "0"
        assert not connection.in_atomic_block

    def test_the_open_transaction_of_the_request_stays_untouched(
        self, timeouts: Timeouts
    ) -> None:
        with transaction.atomic():
            self._run()
            assert connection.in_atomic_block
        assert timeouts.calls == []
