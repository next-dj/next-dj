import math
import sys
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from pathlib import Path
from types import ModuleType
from unittest.mock import MagicMock, patch

import pytest
from django.core.checks import CheckMessage, Error
from django.core.checks.registry import registry as check_registry
from django.core.exceptions import ImproperlyConfigured
from django.http import HttpRequest
from django.test import override_settings
from django.urls import URLPattern, include, path
from django.views import View

from next.conf.shapes import Shape, texts
from next.identity import TicketBinding
from next.realtime import (
    MemoryBroker,
    RedisBroker,
    SessionBinding,
    SignedCookieBinding,
    Upstream,
    checks,
)
from next.realtime.checks import (
    check_broker_deployment,
    check_realtime_settings,
    check_shared_broker,
    check_ticket_introspection,
)
from next.realtime.handlers import EventRoute, HandlerRegistry
from next.realtime.manager import broker_config
from next.realtime.replay import MAX_SIZE, MAX_TTL
from next.realtime.transports import active_transports
from next.realtime.views import TicketIntrospectionView
from next.wire import MAX_PAUSE
from tests.support.cases.realtime import INVALID_CONNECTION_LIMITS, INVALID_REDIS_URLS
from tests.support.checks import written


class CustomBroker(MemoryBroker):
    pass


class DeclaringBroker(MemoryBroker):
    option_section = MemoryBroker.option_section | {
        "SERVERS": Shape(texts, "a list of host names")
    }


@pytest.mark.parametrize(
    ("options", "ids"),
    [
        ({"SERVERS": ["broker.internal"]}, []),
        ({"SERVERS": "broker.internal"}, ["next.conf.E005"]),
        ({"QUEUE_SIZE": 0, "SERVERS": 1}, ["next.realtime.E044", "next.conf.E005"]),
        ({"SERVER": []}, ["next.conf.E001"]),
    ],
)
def test_a_broker_that_declares_its_options_has_them_checked(
    options: dict[str, object], ids: list[str]
) -> None:
    assert [error.id for error in DeclaringBroker.check_options(options)] == ids


def test_a_broker_names_every_option_it_refuses_at_once() -> None:
    options = {"QUEUE_SIZE": 0, "SERVERS": 1}
    with pytest.raises(ImproperlyConfigured) as caught:
        DeclaringBroker({"OPTIONS": options})
    assert "'QUEUE_SIZE'" in str(caught.value)
    assert "'SERVERS'" in str(caught.value)


def test_check_custom_broker_own_options_report_nothing() -> None:
    config = {
        "REALTIME": {
            "BROKER": {
                "BACKEND": "tests.realtime.test_checks.CustomBroker",
                "OPTIONS": {"SERVERS": ["broker.internal:4222"]},
            }
        }
    }
    with override_settings(NEXT_FRAMEWORK=config):
        assert check_realtime_settings() == []


@pytest.mark.parametrize("backend", ["next.realtime.BrokerBackend", [], False])
def test_check_rejects_abstract_or_invalid_backend(backend) -> None:
    config = {"REALTIME": {"BROKER": {"BACKEND": backend}}}
    with override_settings(NEXT_FRAMEWORK=config):
        assert {item.id for item in check_realtime_settings()} == {"next.realtime.E008"}


def test_check_builtin_backend_path_bad_options_report_errors() -> None:
    config = {
        "REALTIME": {
            "BROKER": {
                "BACKEND": "next.realtime.backends.MemoryBroker",
                "OPTIONS": {"QUEUE_SIZE": 0, "URL": "redis://unused"},
            }
        }
    }
    with override_settings(NEXT_FRAMEWORK=config):
        assert {item.id for item in check_realtime_settings()} == {
            "next.conf.E001",
            "next.realtime.E044",
        }


def test_check_ignores_missing_or_non_mapping_realtime_setting() -> None:
    with override_settings(NEXT_FRAMEWORK={}):
        assert check_realtime_settings() == []
    with written({"REALTIME": "invalid"}):
        assert check_realtime_settings() == []
    with written({"REALTIME": None}), override_settings(MIDDLEWARE=[]):
        assert check_realtime_settings() == []


def test_check_reports_unknown_realtime_and_broker_keys() -> None:
    config = {
        "REALTIME": {
            "UNKNOWN": True,
            "BROKER": {"UNKNOWN": True, "OPTIONS": {"UNKNOWN": True}},
        }
    }
    with override_settings(NEXT_FRAMEWORK=config):
        messages = check_realtime_settings()
    assert len(messages) == 3
    assert {message.id for message in messages} == {"next.conf.E001"}


def test_check_reports_unknown_realtime_keys_without_broker() -> None:
    with override_settings(NEXT_FRAMEWORK={"REALTIME": {"UNKNOWN": True}}):
        messages = check_realtime_settings()
    assert len(messages) == 1
    assert messages[0].id == "next.conf.E001"


def test_check_reports_broker_options_and_queue_size_errors() -> None:
    config = {
        "REALTIME": {
            "BROKER": {
                "BACKEND": "next.realtime.MemoryBroker",
                "OPTIONS": {"QUEUE_SIZE": False},
            }
        }
    }
    with override_settings(NEXT_FRAMEWORK=config):
        messages = check_realtime_settings()
    assert len(messages) == 1
    assert isinstance(messages[0], Error)
    assert messages[0].id == "next.realtime.E044"


def test_check_reports_invalid_broker_and_options_shapes() -> None:
    with override_settings(NEXT_FRAMEWORK={"REALTIME": {"BROKER": "invalid"}}):
        assert {message.id for message in check_realtime_settings()} == {
            "next.realtime.E001"
        }
    config = {"REALTIME": {"BROKER": {"OPTIONS": "invalid"}}}
    with override_settings(NEXT_FRAMEWORK=config):
        assert {message.id for message in check_realtime_settings()} == {
            "next.realtime.E037"
        }


def test_check_reports_missing_redis_extra(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "redis", None)
    config = {"REALTIME": {"BROKER": {"BACKEND": "next.realtime.RedisBroker"}}}
    with override_settings(NEXT_FRAMEWORK=config):
        assert {message.id for message in check_realtime_settings()} == {
            "next.realtime.E003"
        }


def test_check_reports_non_backend_path() -> None:
    config = {"REALTIME": {"BROKER": {"BACKEND": "django.http.HttpRequest"}}}
    with override_settings(NEXT_FRAMEWORK=config):
        assert {message.id for message in check_realtime_settings()} == {
            "next.realtime.E008"
        }


def test_check_reports_unimportable_backend() -> None:
    config = {"REALTIME": {"BROKER": {"BACKEND": "not.installed.Backend"}}}
    with override_settings(NEXT_FRAMEWORK=config):
        messages = check_realtime_settings()
    assert {message.id for message in messages} == {"next.realtime.E008"}


def test_check_valid_realtime_settings_report_nothing() -> None:
    config = {
        "REALTIME": {
            "BROKER": {"BACKEND": "next.realtime.MemoryBroker"},
            "TRANSPORTS": None,
            "TICKET_MAX_AGE": 60,
        }
    }
    with override_settings(NEXT_FRAMEWORK=config):
        assert check_realtime_settings() == []


def _ids(**overrides: object) -> set[str]:
    with override_settings(**overrides):
        return {message.id for message in check_realtime_settings()}


_WS = {"REALTIME": {"TRANSPORTS": ["ws"]}}
_SIGNED = "django.contrib.sessions.backends.signed_cookies"
_SIGNED_BINDING = "next.realtime.SignedCookieBinding"


def _redis(**options: object) -> dict[str, object]:
    return {
        "REALTIME": {
            "BROKER": {"BACKEND": "next.realtime.RedisBroker", "OPTIONS": options}
        }
    }


@pytest.mark.parametrize("transports", [[], ["sse", "sse"], ["sse", "smoke"], "ws"])
def test_check_rejects_invalid_transport_lists(transports: object) -> None:
    assert _ids(NEXT_FRAMEWORK={"REALTIME": {"TRANSPORTS": transports}}) == {
        "next.realtime.E038"
    }


@pytest.mark.parametrize("age", [0, 601, True, "60"])
def test_check_rejects_ticket_age_outside_bounds(age: object) -> None:
    assert _ids(NEXT_FRAMEWORK={"REALTIME": {"TICKET_MAX_AGE": age}}) == {
        "next.realtime.E039"
    }


@pytest.mark.parametrize("path", ["ws/", "/ws/?x=1", "/ws/#x", 5])
def test_check_rejects_unusable_ws_path(path: object) -> None:
    assert _ids(NEXT_FRAMEWORK={"REALTIME": {"WS_PATH": path}}) == {
        "next.realtime.E040"
    }


@pytest.mark.parametrize("heartbeat", [0, -1, math.inf, math.nan, True, "25", 10**400])
def test_check_rejects_invalid_heartbeat(heartbeat: object) -> None:
    assert _ids(NEXT_FRAMEWORK={"REALTIME": {"HEARTBEAT": heartbeat}}) == {
        "next.realtime.E041"
    }


@pytest.mark.parametrize("heartbeat", [1, 0.5, 25.0])
def test_check_accepts_a_positive_heartbeat(heartbeat: object) -> None:
    assert _ids(NEXT_FRAMEWORK={"REALTIME": {"HEARTBEAT": heartbeat}}) == set()


@pytest.mark.parametrize(
    ("replay", "expected"),
    [
        ({"SIZE": 0, "TTL": 1}, set()),
        ({"SIZE": 500}, set()),
        ({"TTL": 0.5}, set()),
        (None, {"next.realtime.E015"}),
        ({"SIZE": -1}, {"next.realtime.E013"}),
        ({"SIZE": 1.5}, {"next.realtime.E013"}),
        ({"SIZE": True}, {"next.realtime.E013"}),
        ({"SIZE": MAX_SIZE + 1}, {"next.realtime.E013"}),
        ({"SIZE": MAX_SIZE}, set()),
        ({"TTL": 0}, {"next.realtime.E014"}),
        ({"TTL": math.inf}, {"next.realtime.E014"}),
        ({"TTL": "300"}, {"next.realtime.E014"}),
        ({"TTL": 1e300}, {"next.realtime.E014"}),
        ({"TTL": MAX_TTL + 0.5}, {"next.realtime.E014"}),
        ({"TTL": MAX_TTL}, set()),
        ({"SIZE": -1, "TTL": 0}, {"next.realtime.E013", "next.realtime.E014"}),
        ({"LIMIT": 1}, {"next.conf.E001"}),
        ([100, 300], {"next.realtime.E015"}),
    ],
)
def test_check_validates_the_replay_log(replay: object, expected: set[str]) -> None:
    assert _ids(NEXT_FRAMEWORK={"REALTIME": {"REPLAY": replay}}) == expected


def test_check_explicit_ws_accepts_a_configured_deployment() -> None:
    assert _ids(NEXT_FRAMEWORK=_WS) == set()


def test_check_warns_ws_without_session_middleware() -> None:
    assert _ids(NEXT_FRAMEWORK=_WS, MIDDLEWARE=[]) == {"next.realtime.W001"}


def test_check_warns_a_ws_tuple_without_session_middleware() -> None:
    config = {"REALTIME": {"TRANSPORTS": ("ws",)}}
    assert _ids(NEXT_FRAMEWORK=config, MIDDLEWARE=[]) == {"next.realtime.W001"}


@pytest.mark.parametrize(
    ("binding", "expected"),
    [
        ("next.realtime.SessionBinding", {"next.realtime.W001"}),
        ("tests.realtime.test_checks.SessionKeyBinding", {"next.realtime.W001"}),
        ("next.realtime.SignedCookieBinding", {"next.realtime.W006"}),
        ("tests.realtime.test_binding.DeviceBinding", set()),
    ],
)
def test_ticket_binding_check_follows_the_ticket_binding(
    binding: str, expected: set
) -> None:
    config = {"REALTIME": {**_WS["REALTIME"], "TICKET_BINDING": binding}}
    assert _ids(NEXT_FRAMEWORK=config, MIDDLEWARE=[]) == expected


def test_check_warns_ws_with_signed_cookie_sessions() -> None:
    with override_settings(NEXT_FRAMEWORK=_WS, SESSION_ENGINE=_SIGNED):
        (warning,) = check_realtime_settings()
    assert warning.id == "next.realtime.W002"
    assert "re-signs on every session save" in warning.msg
    assert "4401" in warning.msg
    assert "outlives logout" in warning.hint


class SessionKeyBinding(SessionBinding):
    pass


class AbstractBinding(TicketBinding):
    pass


def test_cookie_binding_check_points_at_the_signed_cookie_binding() -> None:
    with override_settings(NEXT_FRAMEWORK=_WS, SESSION_ENGINE=_SIGNED):
        (warning,) = check_realtime_settings()
    assert "next.realtime.SignedCookieBinding" in warning.hint


@pytest.mark.parametrize(
    ("binding", "expected"),
    [
        ("next.realtime.SignedCookieBinding", set()),
        ("tests.realtime.test_binding.DeviceBinding", set()),
        ("tests.realtime.test_checks.SessionKeyBinding", {"next.realtime.W002"}),
        ("next.realtime.SessionBinding", {"next.realtime.W002"}),
    ],
)
def test_cookie_binding_check_follows_the_ticket_binding(
    binding: str, expected: set
) -> None:
    config = {"REALTIME": {**_WS["REALTIME"], "TICKET_BINDING": binding}}
    assert _ids(NEXT_FRAMEWORK=config, SESSION_ENGINE=_SIGNED) == expected


class VisitorBinding(SignedCookieBinding):
    pass


@pytest.mark.parametrize(
    ("binding", "engine", "expected"),
    [
        ("next.realtime.SignedCookieBinding", "db", {"next.realtime.W006"}),
        ("tests.realtime.test_checks.VisitorBinding", "cache", {"next.realtime.W006"}),
        ("next.realtime.SignedCookieBinding", "signed_cookies", set()),
        ("next.realtime.SessionBinding", "db", set()),
    ],
)
def test_server_session_check_flags_a_signed_cookie_binding_on_server_sessions(
    binding: str, engine: str, expected: set[str]
) -> None:
    config = {"REALTIME": {**_WS["REALTIME"], "TICKET_BINDING": binding}}
    session_engine = f"django.contrib.sessions.backends.{engine}"
    assert _ids(NEXT_FRAMEWORK=config, SESSION_ENGINE=session_engine) == expected


def test_server_session_check_names_logout_and_the_session_binding() -> None:
    config = {"REALTIME": {**_WS["REALTIME"], "TICKET_BINDING": _SIGNED_BINDING}}
    with override_settings(NEXT_FRAMEWORK=config):
        (warning,) = check_realtime_settings()
    assert warning.id == "next.realtime.W006"
    assert "outlives logout" in warning.msg
    assert "next.realtime.SessionBinding" in warning.hint


def test_server_session_check_ignores_an_unimportable_session_engine() -> None:
    config = {"REALTIME": {**_WS["REALTIME"], "TICKET_BINDING": _SIGNED_BINDING}}
    assert _ids(NEXT_FRAMEWORK=config, SESSION_ENGINE="missing") == set()


@pytest.mark.parametrize(
    "binding",
    [
        None,
        42,
        "tests.realtime.missing.Binding",
        "tests.realtime.test_checks.CustomBroker",
        "tests.realtime.test_checks.AbstractBinding",
    ],
)
def test_check_rejects_an_unusable_ticket_binding(binding: object) -> None:
    config = {"REALTIME": {**_WS["REALTIME"], "TICKET_BINDING": binding}}
    assert _ids(NEXT_FRAMEWORK=config, SESSION_ENGINE=_SIGNED) == {"next.realtime.E034"}


def test_check_accepts_a_custom_ticket_binding() -> None:
    config = {
        "REALTIME": {"TICKET_BINDING": "tests.realtime.test_checks.SessionKeyBinding"}
    }
    assert _ids(NEXT_FRAMEWORK=config) == set()


_PLAIN = "tests.support.realtime.PlainBroker"


@pytest.mark.parametrize("replay", [{}, {"REPLAY": {"SIZE": 5}}])
def test_check_warns_a_replay_log_on_a_broker_without_replay(replay: dict) -> None:
    config = {"REALTIME": {"BROKER": {"BACKEND": _PLAIN}, **replay}}
    with override_settings(NEXT_FRAMEWORK=config):
        (warning,) = check_realtime_settings()
    assert warning.id == "next.realtime.W003"
    assert "PlainBroker keeps no replay log" in warning.msg
    assert "replay() and areplay()" in warning.hint


@pytest.mark.parametrize(
    ("backend", "replay"),
    [
        (_PLAIN, {"SIZE": 0}),
        (_PLAIN, {"SIZE": -1}),
        ("next.realtime.MemoryBroker", {"SIZE": 5}),
        ("next.realtime.RedisBroker", {"SIZE": 5}),
        ("tests.realtime.test_checks.CustomBroker", None),
    ],
)
def test_check_replay_warning_stays_quiet_when_replay_is_served_or_off(
    backend: str, replay: object
) -> None:
    config = {"REALTIME": {"BROKER": {"BACKEND": backend}, "REPLAY": replay}}
    assert "next.realtime.W003" not in _ids(NEXT_FRAMEWORK=config)


@pytest.mark.parametrize("engine", ["django.contrib.sessions.backends.db", "missing"])
def test_check_ignores_server_side_or_unimportable_session_engines(engine: str) -> None:
    assert _ids(NEXT_FRAMEWORK=_WS, SESSION_ENGINE=engine) == set()


@pytest.mark.parametrize("config", [{}, None, {"REALTIME": {}}])
def test_check_automatic_transports_leave_warnings_to_the_mounted_app(
    config: object,
) -> None:
    ids = _ids(NEXT_FRAMEWORK=config, MIDDLEWARE=[], SESSION_ENGINE=_SIGNED)
    assert ids == set()


def test_check_skips_ws_warnings_when_ws_is_disabled() -> None:
    config = {"REALTIME": {"TRANSPORTS": ["sse"]}}
    assert _ids(NEXT_FRAMEWORK=config, MIDDLEWARE=[], SESSION_ENGINE=_SIGNED) == set()


@pytest.mark.parametrize("interval", [-1, math.inf, True, "10"])
def test_check_rejects_an_invalid_redis_health_check_interval(interval: object) -> None:
    assert _ids(NEXT_FRAMEWORK=_redis(HEALTH_CHECK_INTERVAL=interval)) == {
        "next.realtime.E010"
    }


@pytest.mark.parametrize("interval", [0, 2.5])
def test_check_accepts_a_redis_health_check_interval(interval: object) -> None:
    assert _ids(NEXT_FRAMEWORK=_redis(HEALTH_CHECK_INTERVAL=interval)) == set()


@pytest.mark.parametrize("prefix", ["", ":::", "{tenant}", "app{x", "a}b", 7])
def test_check_rejects_a_redis_prefix_that_breaks_the_hash_tag(prefix: object) -> None:
    assert _ids(NEXT_FRAMEWORK=_redis(PREFIX=prefix)) == {"next.realtime.E016"}


@pytest.mark.parametrize("prefix", ["next", "app:realtime:"])
def test_check_accepts_a_redis_prefix(prefix: object) -> None:
    assert _ids(NEXT_FRAMEWORK=_redis(PREFIX=prefix)) == set()


@pytest.mark.parametrize("url", INVALID_REDIS_URLS)
def test_check_rejects_a_redis_url_the_broker_refuses(url: object) -> None:
    assert _ids(NEXT_FRAMEWORK=_redis(URL=url)) == {"next.realtime.E035"}


@pytest.mark.parametrize(
    "url",
    [
        "redis://cache:6379/1",
        "REDISS://user:p%2Fw@cache:6380?db=2",
        "redis://[::1]:6379/0",
        "unix://:pw@/run/redis.sock?db=1",
    ],
)
def test_check_accepts_a_redis_url(url: str) -> None:
    assert _ids(NEXT_FRAMEWORK=_redis(URL=url)) == set()


@pytest.mark.parametrize("transports", [("sse",), ("ws", "sse")])
def test_check_accepts_a_transport_tuple_as_the_runtime_does(
    transports: tuple[str, ...],
) -> None:
    config = {"REALTIME": {"TRANSPORTS": transports}}
    assert "next.realtime.E038" not in _ids(NEXT_FRAMEWORK=config)
    with override_settings(NEXT_FRAMEWORK=config):
        assert active_transports()[0] == transports[0]


@pytest.mark.parametrize(
    "client",
    [
        "max_connections=8",
        {1: "x"},
        {"decode_responses": False},
        {"decode_responses": 1},
    ],
)
def test_check_rejects_an_unusable_redis_client_option(client: object) -> None:
    assert _ids(NEXT_FRAMEWORK=_redis(CLIENT=client)) == {"next.realtime.E011"}


@pytest.mark.parametrize(
    "client", [{}, {"max_connections": 8}, {"decode_responses": True}]
)
def test_check_accepts_redis_client_keywords(client: object) -> None:
    assert _ids(NEXT_FRAMEWORK=_redis(CLIENT=client)) == set()


def test_check_defaults_stay_quiet() -> None:
    assert _ids(NEXT_FRAMEWORK={}) == set()


def test_check_reports_a_null_broker_the_manager_refuses() -> None:
    assert _ids(NEXT_FRAMEWORK={"REALTIME": {"BROKER": None}}) == {"next.realtime.E001"}
    with (
        override_settings(NEXT_FRAMEWORK={"REALTIME": {"BROKER": None}}),
        pytest.raises(ImproperlyConfigured, match="must be a mapping"),
    ):
        broker_config()


def test_check_skips_options_of_an_unresolvable_backend() -> None:
    config = {"REALTIME": {"BROKER": {"BACKEND": "x.Y", "OPTIONS": {"ANY": 1}}}}
    assert _ids(NEXT_FRAMEWORK=config) == {"next.realtime.E008"}


def _shared_broker_ids(backend: object) -> set[str]:
    config = {"REALTIME": {"BROKER": {"BACKEND": backend}}}
    with override_settings(NEXT_FRAMEWORK=config):
        return {message.id for message in check_shared_broker()}


def test_memory_broker_check_is_a_deployment_check() -> None:
    assert check_shared_broker in check_registry.get_checks(
        include_deployment_checks=True
    )
    assert check_shared_broker not in check_registry.get_checks()


def test_memory_broker_check_warns_a_memory_broker_subclass() -> None:
    backend = "tests.realtime.test_checks.CustomBroker"
    with override_settings(
        NEXT_FRAMEWORK={"REALTIME": {"BROKER": {"BACKEND": backend}}}
    ):
        [warning] = check_shared_broker()
    assert warning.msg.startswith("CustomBroker keeps topics")


@pytest.mark.parametrize(
    "backend", ["next.realtime.RedisBroker", "next.realtime.BrokerBackend", "x.Y"]
)
def test_memory_broker_check_stays_quiet_without_a_memory_broker(backend: str) -> None:
    assert _shared_broker_ids(backend) == set()


def test_memory_broker_check_leaves_a_non_mapping_broker_to_the_shape_check() -> None:
    with override_settings(NEXT_FRAMEWORK={"REALTIME": {"BROKER": None}}):
        assert check_shared_broker() == []


class SentinelBroker(RedisBroker):
    pass


class GatedBroker(MemoryBroker):
    @classmethod
    def check_deployment(cls, options: Mapping[str, object]) -> list[CheckMessage]:
        return [Error(f"gated {dict(options)}", id="tests.E001")]


@pytest.mark.parametrize("limit", INVALID_CONNECTION_LIMITS)
def test_check_rejects_an_unusable_stream_connection_limit(limit: object) -> None:
    assert _ids(NEXT_FRAMEWORK=_redis(SUBSCRIBE_MAX_CONNECTIONS=limit)) == {
        "next.realtime.E036"
    }


def test_check_accepts_a_stream_connection_limit() -> None:
    assert _ids(NEXT_FRAMEWORK=_redis(SUBSCRIBE_MAX_CONNECTIONS=1000)) == set()


def _connection_limit_ids(broker: object) -> set[str]:
    with override_settings(NEXT_FRAMEWORK={"REALTIME": {"BROKER": broker}}):
        return {message.id for message in check_broker_deployment()}


def test_redis_limit_check_is_a_deployment_check() -> None:
    assert check_broker_deployment in check_registry.get_checks(
        include_deployment_checks=True
    )
    assert check_broker_deployment not in check_registry.get_checks()


@pytest.mark.parametrize(
    "broker",
    [
        {"BACKEND": "next.realtime.RedisBroker"},
        {"BACKEND": "next.realtime.RedisBroker", "OPTIONS": None},
        {
            "BACKEND": "next.realtime.RedisBroker",
            "OPTIONS": {"SUBSCRIBE_MAX_CONNECTIONS": 1000},
        },
        {"BACKEND": "tests.realtime.test_checks.SentinelBroker"},
        {"BACKEND": "next.realtime.MemoryBroker"},
        {"BACKEND": "x.Y"},
        None,
    ],
)
def test_the_built_in_brokers_raise_no_deploy_warning(broker: object) -> None:
    assert _connection_limit_ids(broker) == set()


@pytest.mark.parametrize(
    ("section", "value", "count"),
    [
        ("HANDLER_POOL", {"SIZE": 0, "SHARE": 2000}, 2),
        ("HANDLER_POOL", {"SIZE": None, "SHARE": 4}, 0),
        ("HANDLER_POOL", {"OTHER": 1}, 1),
        ("WORKER_POOL", {"SIZE": True}, 1),
        ("WORKER_POOL", "big", 1),
        ("CONNECTIONS", {"MAX": 0, "RATE": 0, "BURST": 0, "RECONNECT": 0}, 4),
        ("CONNECTIONS", {"MAX": None, "RATE": 5, "BURST": 10, "RECONNECT": 1}, 0),
        ("CONNECTIONS", {"RECONNECT": MAX_PAUSE}, 0),
        ("CONNECTIONS", {"RECONNECT": MAX_PAUSE + 0.5}, 1),
    ],
)
def test_check_reports_each_misfit_pool_and_connection_key(
    section: str, value: object, count: int
) -> None:
    code = {
        "HANDLER_POOL": "next.realtime.E045",
        "WORKER_POOL": "next.realtime.E046",
        "CONNECTIONS": "next.realtime.E047",
    }[section]
    with override_settings(NEXT_FRAMEWORK={"REALTIME": {section: value}}):
        found = [m.id for m in check_realtime_settings() if m.id == code]
    assert len(found) == count


def test_the_deploy_check_reports_what_the_broker_hook_returns() -> None:
    broker = {"BACKEND": "tests.realtime.test_checks.GatedBroker", "OPTIONS": {"A": 1}}
    with override_settings(NEXT_FRAMEWORK={"REALTIME": {"BROKER": broker}}):
        [error] = check_broker_deployment()
    assert (error.id, error.msg) == ("tests.E001", "gated {'A': 1}")


class HeaderTokenView(TicketIntrospectionView):
    def authorize(self, request: HttpRequest) -> bool:
        return request.headers.get("X-Gateway") == "trusted"


def _allow_all(request: HttpRequest) -> bool:
    return True


def _urlconf(*patterns: URLPattern) -> ModuleType:
    module = ModuleType("gateway_urls")
    module.urlpatterns = list(patterns)
    return module


_INCLUDED = _urlconf(path("gateway/", include("next.realtime.urls")))


def _introspection_ids(urlconf: object, token: object = None) -> set[str]:
    config = {"REALTIME": {"GATEWAY_TOKEN": token}}
    with override_settings(ROOT_URLCONF=urlconf, NEXT_FRAMEWORK=config):
        return {message.id for message in check_ticket_introspection()}


@pytest.mark.parametrize("token", [None, "", 42])
def test_check_refuses_a_routed_endpoint_without_a_token(token: object) -> None:
    assert _introspection_ids(_INCLUDED, token) == {"next.realtime.E042"}


_WITHOUT_TICKETS = _urlconf(path("ping/", View.as_view()))


@pytest.mark.parametrize(
    "routing",
    [
        pytest.param((), id="neither"),
        pytest.param(("main",), id="root"),
        pytest.param(("sub",), id="second"),
        pytest.param(("main", "sub"), id="both"),
    ],
)
def test_check_names_each_served_urlconf_that_routes_the_endpoint(
    monkeypatch: pytest.MonkeyPatch, routing: tuple[str, ...]
) -> None:
    main, sub = "gateway_main_urls", "gateway_sub_urls"
    for place, name in (("main", main), ("sub", sub)):
        module = _INCLUDED if place in routing else _WITHOUT_TICKETS
        monkeypatch.setitem(sys.modules, name, module)

    with override_settings(ROOT_URLCONF=main, NEXT_FRAMEWORK={"URLCONFS": [sub]}):
        messages = check_ticket_introspection()

    assert [message.id for message in messages] == ["next.realtime.E042"] * len(routing)
    for place, message in zip(routing, messages, strict=True):
        assert f"is routed in the URLconf 'gateway_{place}_urls', but" in message.msg


def test_check_finds_a_directly_routed_endpoint() -> None:
    urlconf = _urlconf(path("ticket/", TicketIntrospectionView.as_view()))
    assert _introspection_ids(urlconf) == {"next.realtime.E042"}


def test_check_accepts_a_routed_endpoint_with_a_token() -> None:
    assert _introspection_ids(_INCLUDED, "secret") == set()


@pytest.mark.parametrize(
    "view",
    [HeaderTokenView.as_view(), TicketIntrospectionView.as_view(authorize=_allow_all)],
)
def test_check_trusts_a_swapped_caller_check(view: object) -> None:
    assert _introspection_ids(_urlconf(path("ticket/", view))) == set()


def test_check_ignores_an_unrouted_endpoint() -> None:
    assert _introspection_ids("next.urls") == set()


@pytest.mark.parametrize(
    "urlconf", ["", "tests.realtime.absent_urls", "tests.realtime"]
)
def test_check_leaves_a_broken_urlconf_to_django(urlconf: str) -> None:
    assert _introspection_ids(urlconf) == set()


def test_check_leaves_a_broken_nested_include_to_django() -> None:
    nested = _urlconf(path("inner/", include(ModuleType("hollow_urls"))))
    assert _introspection_ids(_urlconf(path("outer/", include(nested)))) == set()


def test_check_accepts_the_gateway_token_key() -> None:
    config = {"REALTIME": {"GATEWAY_TOKEN": "secret"}}
    with override_settings(NEXT_FRAMEWORK=config):
        assert check_realtime_settings() == []


@pytest.mark.parametrize(
    ("realtime", "ids"),
    [
        (
            {"UPSTREAM": {"RATE": 5, "BURST": 10, "MAX_BYTES": 100, "CONCURRENCY": 64}},
            [],
        ),
        ({"TUNNEL": False}, []),
        ({"TUNNEL": {"CONCURRENCY": 8, "TIMEOUT": 1, "MAX_REPLY_BYTES": 10}}, []),
        ({"UPSTREAM": None}, ["next.realtime.E024"]),
        ({"UPSTREAM": {"RATE": True}}, ["next.realtime.E025"]),
        ({"UPSTREAM": {"RATE": 1001}}, ["next.realtime.E025"]),
        ({"UPSTREAM": {"BURST": 0}}, ["next.realtime.E026"]),
        ({"UPSTREAM": {"MAX_BYTES": 65537}}, ["next.realtime.E027"]),
        ({"UPSTREAM": {"CONCURRENCY": 0}}, ["next.realtime.E032"]),
        ({"UPSTREAM": {"CONCURRENCY": True}}, ["next.realtime.E032"]),
        ({"UPSTREAM": {"SIZE": 1}}, ["next.conf.E001"]),
        ({"UPSTREAM": {"TIMEOUT": 0}}, ["next.realtime.E033"]),
        ({"UPSTREAM": {"TIMEOUT": 601}}, ["next.realtime.E033"]),
        ({"TUNNEL": True}, ["next.realtime.E028"]),
        ({"TUNNEL": {"CONCURRENCY": 65}}, ["next.realtime.E029"]),
        ({"TUNNEL": {"TIMEOUT": math.nan}}, ["next.realtime.E030"]),
        ({"TUNNEL": {"MAX_REPLY_BYTES": "1"}}, ["next.realtime.E031"]),
        ({"TUNNEL": {"RATE": 1}}, ["next.conf.E001"]),
    ],
)
def test_check_reports_upstream_and_tunnel_limits(
    realtime: dict[str, object], ids: list[str]
) -> None:
    with override_settings(NEXT_FRAMEWORK={"REALTIME": realtime}):
        messages = check_realtime_settings()
    assert [message.id for message in messages] == ids


def _typing(upstream: Upstream) -> None:
    pass


@contextmanager
def _unused_realtime(
    urlconf: object = "", pages: tuple[Path, ...] = ()
) -> Generator[None]:
    """Run the deploy check on a project that touches realtime only as asked."""
    with (
        override_settings(NEXT_FRAMEWORK={}, ROOT_URLCONF=urlconf),
        patch.object(checks, "handler_registry", HandlerRegistry()),
        patch.object(checks, "get_route_manager", return_value=(MagicMock(), [])),
        patch.object(checks, "iter_existing_scanned_pages", return_value=pages),
    ):
        yield


def _page(tmp_path: Path, source: str) -> Path:
    page_file = tmp_path / "page.py"
    page_file.write_text(source)
    return page_file


def test_memory_broker_check_stays_quiet_for_a_project_without_realtime() -> None:
    with _unused_realtime():
        assert check_shared_broker() == []


def test_memory_broker_check_stays_quiet_without_a_route_manager() -> None:
    with (
        _unused_realtime(),
        patch.object(checks, "get_route_manager", return_value=(None, [])),
    ):
        assert check_shared_broker() == []


def test_memory_broker_check_warns_the_default_memory_broker_of_an_upstream_handler() -> (
    None
):
    with _unused_realtime():
        checks.handler_registry.add(EventRoute.bind("room:{id}", "typing", _typing))
        [warning] = check_shared_broker()
    assert warning.id == "next.realtime.W007"
    assert "MemoryBroker keeps topics inside one process" in warning.msg
    assert "next.realtime.RedisBroker" in str(warning.hint)
    assert "SILENCED_SYSTEM_CHECKS" in str(warning.hint)


def test_memory_broker_check_warns_a_project_that_configures_realtime() -> None:
    with (
        _unused_realtime(),
        override_settings(NEXT_FRAMEWORK={"REALTIME": {"HEARTBEAT": 10}}),
    ):
        assert {message.id for message in check_shared_broker()} == {
            "next.realtime.W007"
        }


def test_memory_broker_check_warns_a_project_that_routes_tickets() -> None:
    with _unused_realtime(_INCLUDED):
        assert {message.id for message in check_shared_broker()} == {
            "next.realtime.W007"
        }


@pytest.mark.parametrize(
    "urlconf", ["tests.realtime.absent_urls", _urlconf(path("ping/", View.as_view()))]
)
def test_memory_broker_check_stays_quiet_for_urls_without_tickets(
    urlconf: object,
) -> None:
    with _unused_realtime(urlconf):
        assert check_shared_broker() == []


@pytest.mark.parametrize(
    ("second", "ids"),
    [
        pytest.param(_INCLUDED, ["next.realtime.W007"], id="tickets"),
        pytest.param(_WITHOUT_TICKETS, [], id="no-tickets"),
    ],
)
def test_memory_broker_check_reads_the_tickets_of_a_second_urlconf(
    monkeypatch: pytest.MonkeyPatch, second: ModuleType, ids: list[str]
) -> None:
    monkeypatch.setitem(sys.modules, "second_gateway_urls", second)

    with (
        _unused_realtime(_WITHOUT_TICKETS),
        override_settings(NEXT_FRAMEWORK={"URLCONFS": ["second_gateway_urls"]}),
    ):
        assert [message.id for message in check_shared_broker()] == ids


def test_memory_broker_check_warns_a_page_that_streams_topics(tmp_path: Path) -> None:
    page_file = _page(tmp_path, "from next.realtime import TopicStream\n")
    with _unused_realtime(pages=(tmp_path / "missing.py", page_file)):
        assert {message.id for message in check_shared_broker()} == {
            "next.realtime.W007"
        }


def test_memory_broker_check_stays_quiet_for_pages_without_topics(
    tmp_path: Path,
) -> None:
    page_file = _page(tmp_path, "from next.realtime import MemoryBroker\nVALUE = 1\n")
    with _unused_realtime(pages=(page_file,)):
        assert check_shared_broker() == []
