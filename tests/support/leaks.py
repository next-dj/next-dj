import copy
import gc
import logging
import sys
import threading
import warnings
from dataclasses import dataclass
from types import FunctionType
from typing import override

from django.conf import settings
from django.core.signals import setting_changed
from django.dispatch import Signal

from next import ports
from next.caches import sources
from next.conf import USER_SETTING
from next.conf.signals import settings_reloaded
from next.defer.policy import open_streams
from next.defer.signals import page_stream_closed
from next.lifecycle import lifecycle
from next.partial.signals import sse_stream_closed
from next.realtime.pool import handler_pool
from next.realtime.signals import stream_unsubscribed
from next.urls.signals import routes_reloaded
from tests.support.waits import WAIT


_MISSING = object()

# The signals a stream sends as it closes, which a collected stream sends too late.
_CLOSING: dict[Signal, str] = {
    page_stream_closed: "page_stream_closed",
    sse_stream_closed: "sse_stream_closed",
    stream_unsubscribed: "stream_unsubscribed",
}

# The signals whose framework receivers move the sources or act on a reload.
_WIRED: tuple[tuple[str, Signal], ...] = (
    ("setting_changed", setting_changed),
    ("settings_reloaded", settings_reloaded),
    ("routes_reloaded", routes_reloaded),
)


@dataclass(frozen=True, slots=True)
class Snapshot:
    """The process state a test may change only through a context it closes."""

    values: dict[str, object]
    framework: object
    slots: dict[str, object]
    participants: tuple[object, ...]
    sources: tuple[str, ...]
    receivers: frozenset[tuple[str, str]]
    streams: int
    claims: int


def snapshot() -> Snapshot:
    """Record the settings, ports, participants, sources, streams and pool claims.

    The copy catches a test that edits the framework mapping in place.
    """
    with warnings.catch_warnings():
        # Reading some settings warns, and the snapshot reads every one of them.
        warnings.simplefilter("ignore")
        values = {
            name: getattr(settings, name) for name in dir(settings) if name.isupper()
        }
    framework = copy.deepcopy(values.get(USER_SETTING, _MISSING))
    slots = {
        name: _binding(slot.peek())
        for name, slot in vars(ports).items()
        if isinstance(slot, ports.PortSlot)
    }
    slots.update(
        (name, tuple((item.name, type(item)) for item in listed))
        for name, listed in vars(ports).items()
        if isinstance(listed, ports.PortList)
    )
    participants = tuple((item.name, type(item)) for item in lifecycle)
    named = tuple(source.name for source in sources())
    return Snapshot(
        values,
        framework,
        slots,
        participants,
        named,
        _receivers(),
        open_streams.open,
        handler_pool.busy,
    )


def _receivers() -> frozenset[tuple[str, str]]:
    """Return each framework receiver connected to a signal that drops the memos.

    A test that disconnects one leaves every later memo held past a settings change.
    """
    return frozenset(
        (name, key[0])
        for name, signal in _WIRED
        for key, *_ in signal.receivers
        if isinstance(key[0], str) and key[0].startswith("next.")
    )


def _binding(impl: object) -> object:
    """Return a function itself and the class of any other port implementation.

    A second `ready()` binds fresh instances of the same stateless classes.
    """
    return impl if isinstance(impl, FunctionType) else type(impl)


class _Caught(logging.Handler):
    """Hold the warnings and errors any logger writes while the garbage is collected."""

    def __init__(self, caught: list[str]) -> None:
        super().__init__(logging.WARNING)
        self.caught = caught

    @override
    def emit(self, record: logging.LogRecord) -> None:
        self.caught.append(f"the {record.name} logger wrote {record.getMessage()!r}")


def collected() -> list[str]:
    """Collect the garbage of a test, naming each signal, record, warning, error it set off.

    What survives is frozen, so the next collection walks only the next test's objects.
    """
    caught: list[str] = []

    def closed(signal: Signal, **_: object) -> None:
        caught.append(f"a {_CLOSING[signal]} signal")

    for signal in _CLOSING:
        signal.connect(closed, weak=False)
    handler = _Caught(caught)
    root = logging.getLogger()
    root.addHandler(handler)
    hook = sys.unraisablehook
    sys.unraisablehook = lambda raised: caught.append(
        f"an unraisable {raised.exc_type.__name__}: {raised.err_msg} {raised.object!r}"
    )
    try:
        with warnings.catch_warnings(record=True) as warned:
            warnings.simplefilter("always", ResourceWarning)
            gc.collect()
    finally:
        sys.unraisablehook = hook
        root.removeHandler(handler)
        for signal in _CLOSING:
            signal.disconnect(closed)
    caught.extend(f"an unclosed resource: {warning.message}" for warning in warned)
    gc.freeze()
    return caught


def outliving(before: frozenset[threading.Thread]) -> list[str]:
    """Name each thread started since `before` that a join of `WAIT` leaves running."""
    started = [thread for thread in threading.enumerate() if thread not in before]
    for thread in started:
        thread.join(WAIT)
    return [f"the {thread.name} thread" for thread in started if thread.is_alive()]


def leaked(before: Snapshot, after: Snapshot) -> list[str]:
    """Name each setting, port, participant, source and receiver `after` holds apart."""
    names = sorted(before.values.keys() | after.values.keys())
    found = [
        f"settings.{name}"
        for name in names
        if before.values.get(name, _MISSING) != after.values.get(name, _MISSING)
    ]
    if before.framework != after.values.get(USER_SETTING, _MISSING):
        found.append(f"the contents of settings.{USER_SETTING}")
    found.extend(
        f"next.ports.{name}"
        for name in sorted(before.slots)
        if before.slots[name] != after.slots.get(name)
    )
    if before.participants != after.participants:
        found.append("next.lifecycle.lifecycle")
    if before.sources != after.sources:
        found.append("next.caches.sources()")
    found.extend(
        f"the {receiver} receiver of {signal}"
        for signal, receiver in sorted(before.receivers - after.receivers)
    )
    if before.streams != after.streams:
        found.append("next.defer.policy.open_streams")
    if before.claims != after.claims:
        found.append("next.realtime.pool.handler_pool.busy")
    return found
