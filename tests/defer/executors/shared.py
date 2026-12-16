import threading

from django.db.utils import ConnectionHandler

from next.bridge.tasks import StealableTask
from next.defer.executors import LaneExecutor
from tests.support.waits import WAIT, until


def pool_threads(executor: LaneExecutor) -> set[threading.Thread]:
    """Return the threads of the workers `executor` staffs now."""
    return {worker.thread for worker in executor._workers}


def blocked(gate: threading.Event) -> StealableTask[bool]:
    return StealableTask(lambda: gate.wait(WAIT))


def holding(executor: LaneExecutor, busy: int, queued: int = 0) -> None:
    """Wait until `busy` workers run a claimed task and `queued` tasks still wait.

    A worker counts as busy before it claims its task, which still sits in the queue.
    """

    def held() -> bool:
        capacity = executor.capacity()
        return (capacity.busy, capacity.queued) == (busy, queued)

    until(held)


def select(handler: ConnectionHandler) -> object:
    """Run one query on the default alias and return the raw connection it used."""
    conn = handler["default"]
    with conn.cursor() as cursor:
        cursor.execute("SELECT 1")
    return conn.connection


def raw(handler: ConnectionHandler) -> object:
    return handler["default"].connection
