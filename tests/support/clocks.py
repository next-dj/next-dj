import threading
from collections.abc import Generator
from contextlib import contextmanager

import pytest

from next.testing import ManualClock
from tests.support.waits import until


@contextmanager
def advancing(clock: ManualClock, seconds: float, armed: int = 1) -> Generator[None]:
    """Move `clock` by `seconds` from a thread of its own once it ends `armed` waits.

    A later wait of another thread does not count, as the move would come too early. A
    wait that never comes fails the block, the clock moved so nothing hangs on it.
    """
    reached = clock.now() + seconds
    missed: list[BaseException] = []

    def move() -> None:
        try:
            until(lambda: sum(at <= reached for at in clock.armed) >= armed)
        except pytest.fail.Exception as failure:
            missed.append(failure)
        clock.advance(seconds)

    mover = threading.Thread(target=move, name="advancing", daemon=True)
    mover.start()
    try:
        yield
    finally:
        mover.join()
    if missed:
        raise missed[0]
