import pytest

from next.realtime import Message
from next.realtime.redis.codec import encode_unnumbered
from next.realtime.redis.machine import (
    CONFIRM_TIMEOUT,
    Confirmed,
    Cue,
    Deliver,
    Event,
    Lose,
    Subscription,
)
from tests.support.realtime import refresh_envelope


PROBE = 10.0
MESSAGE = Message("a", 0, refresh_envelope(), 1.0)
PONG: Event = {"type": "pong", "data": "x"}
MALFORMED: Event = {"type": "message", "channel": "a", "data": "not json"}


def _ack(channel: str = "a") -> Event:
    return {"type": "subscribe", "channel": channel}


def _published() -> Event:
    return {"type": "message", "channel": "a", "data": encode_unnumbered(MESSAGE)}


def _confirmed() -> Subscription:
    """Return a subscription to one channel, confirmed at the instant zero."""
    rules = Subscription(PROBE)
    ask = rules.expect(["a"])
    rules.sent(ask, 0)
    assert rules.feed(_ack(), 0) == Confirmed(ask)
    return rules


def test_the_last_acknowledgement_confirms_a_subscribe() -> None:
    rules = Subscription(PROBE)
    ask = rules.expect(["a", "b"])
    assert rules.sent(ask, 1) == 1 + CONFIRM_TIMEOUT
    assert rules.feed(_ack("b"), 2) is Cue.READ
    assert rules.feed(_ack("a"), 3) == Confirmed(ask)


def test_an_acknowledgement_counts_before_its_subscribe_was_told_as_sent() -> None:
    rules = Subscription(PROBE)
    ask = rules.expect(["a"])
    assert rules.feed(_ack(), 1) == Confirmed(ask)


def test_subscribes_of_one_channel_are_acknowledged_in_order() -> None:
    rules = Subscription(PROBE)
    first, second = rules.expect(["a"]), rules.expect(["a"])
    assert rules.feed(_ack(), 0) == Confirmed(first)
    assert rules.feed(_ack(), 0) == Confirmed(second)


@pytest.mark.parametrize("channel", ["a", "b"], ids=["repeated", "unknown"])
def test_an_acknowledgement_nobody_awaits_loses_the_subscription(channel: str) -> None:
    lost = _confirmed().feed(_ack(channel), 1)
    assert isinstance(lost, Lose)
    assert "reconnected" in lost.reason


def test_a_lost_subscription_stays_lost_for_its_first_reason() -> None:
    rules = _confirmed()
    lost = rules.feed(_ack(), 1)
    late = rules.expect(["b"])
    rules.sent(late, 1)
    assert rules.feed(_published(), 2) is lost
    assert rules.feed(_ack("b"), 2) is lost
    assert rules.check(1 + CONFIRM_TIMEOUT) is lost


@pytest.mark.parametrize("event", [None, PONG, _published(), _ack("a")])
def test_a_subscribe_short_of_one_acknowledgement_is_lost_at_its_deadline(
    event: Event | None,
) -> None:
    rules = Subscription(PROBE)
    rules.sent(rules.expect(["a", "b"]), 0)
    assert rules.check(CONFIRM_TIMEOUT - 0.1) is None
    lost = rules.feed(event, CONFIRM_TIMEOUT)
    assert isinstance(lost, Lose)
    assert "did not confirm" in lost.reason


def test_the_last_acknowledgement_at_the_deadline_still_confirms() -> None:
    rules = Subscription(PROBE)
    ask = rules.expect(["a"])
    rules.sent(ask, 0)
    assert rules.feed(_ack(), CONFIRM_TIMEOUT) == Confirmed(ask)
    assert rules.check(CONFIRM_TIMEOUT) is None


def test_a_late_subscribe_is_overdue_on_a_confirmed_subscription() -> None:
    rules = _confirmed()
    rules.sent(rules.expect(["b"]), 3)
    assert rules.wait(4) == CONFIRM_TIMEOUT - 1
    assert isinstance(rules.feed(None, 3 + CONFIRM_TIMEOUT), Lose)


def test_a_message_before_the_confirmation_is_delivered_and_starts_no_probe() -> None:
    rules = Subscription(PROBE)
    rules.sent(rules.expect(["a"]), 0)
    assert rules.feed(_published(), 3) == Deliver(MESSAGE)
    assert rules.wait(3) == CONFIRM_TIMEOUT - 3


def test_a_read_lasts_to_the_nearest_deadline() -> None:
    rules = Subscription(PROBE)
    ask = rules.expect(["a"])
    assert rules.wait(0) == PROBE
    rules.sent(ask, 0)
    assert rules.wait(1) == CONFIRM_TIMEOUT - 1
    rules.feed(_ack(), 2)
    assert rules.wait(3) == PROBE - 1
    assert rules.wait(100) == 0


def test_silence_is_probed_once_it_lasts_and_lost_once_the_probe_is_ignored() -> None:
    rules = _confirmed()
    assert rules.feed(None, PROBE - 0.1) is Cue.READ
    assert rules.feed(None, PROBE) is Cue.PROBE
    assert rules.wait(PROBE) == PROBE
    assert rules.feed(None, 2 * PROBE - 0.1) is Cue.READ
    lost = rules.feed(None, 2 * PROBE)
    assert isinstance(lost, Lose)
    assert "stopped answering" in lost.reason


@pytest.mark.parametrize(
    "event",
    [PONG, MALFORMED, {"type": "unsubscribe", "channel": "b"}],
    ids=["pong", "malformed", "unsubscribe"],
)
def test_any_event_answers_a_probe_without_putting_the_next_off(event: Event) -> None:
    rules = _confirmed()
    assert rules.feed(None, PROBE) is Cue.PROBE
    assert rules.feed(event, PROBE + 1) is Cue.READ
    assert rules.feed(None, 2 * PROBE) is Cue.PROBE
    assert rules.feed(event, 3 * PROBE) is Cue.PROBE


def test_a_message_puts_the_next_probe_off() -> None:
    rules = _confirmed()
    assert rules.feed(_published(), PROBE) == Deliver(MESSAGE)
    assert rules.wait(PROBE) == PROBE
    assert rules.feed(None, 2 * PROBE - 0.1) is Cue.READ
    assert rules.feed(None, 2 * PROBE) is Cue.PROBE
