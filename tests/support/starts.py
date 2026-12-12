import contextvars
import threading

import pytest


held: contextvars.ContextVar[object] = contextvars.ContextVar("held")


class Request:
    """A stand-in for the request object a caller's context holds."""


def spied_starts(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    """Record what `held` reads in the context each thread is started from."""
    seen: list[object] = []
    start = threading.Thread.start

    def spy(thread: threading.Thread) -> None:
        seen.append(held.get(None))
        start(thread)

    monkeypatch.setattr(threading.Thread, "start", spy)
    return seen


def started_here(monkeypatch: pytest.MonkeyPatch) -> list[threading.Thread]:
    """Record each thread the calling thread starts, blind to the starts of any other."""
    caller = threading.current_thread()
    started: list[threading.Thread] = []
    start = threading.Thread.start

    def spy(thread: threading.Thread) -> None:
        if threading.current_thread() is caller:
            started.append(thread)
        start(thread)

    monkeypatch.setattr(threading.Thread, "start", spy)
    return started
