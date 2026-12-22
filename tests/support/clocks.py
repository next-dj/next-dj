import threading
from collections.abc import Generator
from contextlib import contextmanager

from next.testing import ManualClock
from tests.support.waits import WAIT, until


def _advance(clock: ManualClock, seconds: float, armed: int) -> None:
    reached = clock.now() + seconds
    until(lambda: sum(at <= reached for at in clock.armed) >= armed)
    clock.advance(seconds)


@contextmanager
def advancing(clock: ManualClock, seconds: float, armed: int = 1) -> Generator[None]:
    """Move `clock` by `seconds` from a thread of its own once it ends `armed` waits.

    A later wait of another thread does not count, as the move would come too early.
    """
    mover = threading.Thread(
        target=_advance, args=(clock, seconds, armed), name="advancing", daemon=True
    )
    mover.start()
    try:
        yield
    finally:
        mover.join(WAIT)
