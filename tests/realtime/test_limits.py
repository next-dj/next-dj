import pytest
from django.core.exceptions import ImproperlyConfigured
from django.test import override_settings

from next.realtime.limits import (
    ConnectionLimits,
    SocketLimits,
    TokenBucket,
    TunnelLimits,
    UpstreamLimits,
)
from next.testing import ManualClock
from next.wire import MAX_PAUSE
from tests.support.realtime import ServerClock


def test_bucket_spends_its_burst_then_refills_at_the_rate(clock: ServerClock) -> None:
    bucket = TokenBucket(2.0, 3)
    assert [bucket.take() for _ in range(4)] == [True, True, True, False]
    clock.reach(0.5)
    assert [bucket.take(), bucket.take()] == [True, False]
    clock.reach(100.0)
    assert [bucket.take() for _ in range(4)] == [True, True, True, False]


def test_bucket_keeps_its_tokens_under_a_clock_bound_behind_it(
    clock: ServerClock,
) -> None:
    clock.advance(100)
    bucket = TokenBucket(1.0, 2)
    with ManualClock() as behind:
        assert [bucket.take() for _ in range(3)] == [True, True, False]
        behind.advance(1)
        assert bucket.take() is True


def test_defaults_read_from_the_framework_settings() -> None:
    with override_settings(NEXT_FRAMEWORK={}):
        assert UpstreamLimits.configured() == UpstreamLimits(10.0, 20, 16384, 16, 10.0)
        assert TunnelLimits.configured() == TunnelLimits(4, 30.0, 1048576)


def test_partial_mappings_keep_the_other_defaults() -> None:
    realtime = {
        "UPSTREAM": {"RATE": 2, "CONCURRENCY": 3, "TIMEOUT": 1},
        "TUNNEL": {"TIMEOUT": 5},
    }
    with override_settings(NEXT_FRAMEWORK={"REALTIME": realtime}):
        assert UpstreamLimits.configured() == UpstreamLimits(2.0, 20, 16384, 3, 1.0)
        assert TunnelLimits.configured() == TunnelLimits(4, 5.0, 1048576)


def test_socket_limits_read_both_settings() -> None:
    with override_settings(NEXT_FRAMEWORK={"REALTIME": {"TUNNEL": False}}):
        limits = SocketLimits.configured()
    assert limits.tunnel is None
    assert limits.upstream.burst == 20
    assert limits.connections == ConnectionLimits.configured()


@pytest.mark.parametrize("seconds", [0.0001, 0.002, MAX_PAUSE])
def test_a_delay_is_random_up_to_the_reconnect_setting(seconds: float) -> None:
    connections = {"RECONNECT": seconds}
    with override_settings(NEXT_FRAMEWORK={"REALTIME": {"CONNECTIONS": connections}}):
        limits = ConnectionLimits.configured()
    delays = {limits.delay() for _ in range(200)}
    assert limits.pause == max(1, int(seconds * 1000))
    assert min(delays) >= 1
    assert max(delays) <= limits.pause
    assert (len(delays) > 1) is (seconds > 0.001)


def test_false_tunnel_is_off() -> None:
    with override_settings(NEXT_FRAMEWORK={"REALTIME": {"TUNNEL": False}}):
        assert TunnelLimits.configured() is None


@pytest.mark.parametrize(
    "upstream",
    [
        None,
        {"RATE": 0},
        {"BURST": 1.5},
        {"MAX_BYTES": 70000},
        {"CONCURRENCY": 65},
        {"TIMEOUT": 0},
        {"TIMEOUT": True},
        {"OTHER": 1},
    ],
)
def test_bad_upstream_raises(upstream: object) -> None:
    with (
        override_settings(NEXT_FRAMEWORK={"REALTIME": {"UPSTREAM": upstream}}),
        pytest.raises(ImproperlyConfigured),
    ):
        UpstreamLimits.configured()


@pytest.mark.parametrize(
    "tunnel", [True, None, {"CONCURRENCY": 0}, {"TIMEOUT": float("inf")}, {"OTHER": 1}]
)
def test_bad_tunnel_raises(tunnel: object) -> None:
    with (
        override_settings(NEXT_FRAMEWORK={"REALTIME": {"TUNNEL": tunnel}}),
        pytest.raises(ImproperlyConfigured),
    ):
        TunnelLimits.configured()


@pytest.mark.parametrize(
    "connections",
    [
        {"MAX": 0},
        {"RATE": 0},
        {"BURST": True},
        {"RECONNECT": -1},
        {"RECONNECT": MAX_PAUSE + 0.5},
        {"OTHER": 1},
        "many",
    ],
)
def test_misfit_connection_limits_refuse(connections: object) -> None:
    with (
        override_settings(NEXT_FRAMEWORK={"REALTIME": {"CONNECTIONS": connections}}),
        pytest.raises(ImproperlyConfigured, match="CONNECTIONS"),
    ):
        ConnectionLimits.configured()


def test_connection_limits_read_every_key() -> None:
    connections = {"MAX": 5, "RATE": 2, "BURST": 3, "RECONNECT": 1}
    with override_settings(NEXT_FRAMEWORK={"REALTIME": {"CONNECTIONS": connections}}):
        assert ConnectionLimits.configured() == ConnectionLimits(5, 2.0, 3, 1.0)
