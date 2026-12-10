"""System checks for realtime broker settings and optional dependencies."""

from collections.abc import Callable, Iterator, Mapping, Sequence

from django.conf import settings
from django.core.checks import CheckMessage, Tags
from django.core.exceptions import ImproperlyConfigured
from django.urls import URLPattern, URLResolver, get_resolver

from next.checks import NEXT, CheckCode, register
from next.conf.checks import errors_for_unknown_keys
from next.conf.scopes import scope_value
from next.conf.settings import user_settings
from next.discovery import get_route_manager
from next.pages.loaders import load_python_module_memo
from next.pages.scan import iter_existing_scanned_pages

from .backends import BrokerBackend, MemoryBroker, valid_broker_options
from .binding import binding_class
from .codes import (
    E_REALTIME_BROKER_BACKEND_INVALID,
    E_REALTIME_BROKER_NOT_A_MAPPING,
    E_REALTIME_BROKER_OPTIONS_NOT_A_MAPPING,
    E_REALTIME_CONNECTIONS_INVALID,
    E_REALTIME_HANDLER_DUPLICATE,
    E_REALTIME_HANDLER_PATTERN_INVALID,
    E_REALTIME_HANDLER_POOL_INVALID,
    E_REALTIME_HANDLERS_INVALID,
    E_REALTIME_HEARTBEAT_INVALID,
    E_REALTIME_INTROSPECTION_TOKEN_MISSING,
    E_REALTIME_PRESENCE_MEMBER_BYTES_INVALID,
    E_REALTIME_PRESENCE_NOT_A_MAPPING,
    E_REALTIME_PRESENCE_SIZE_INVALID,
    E_REALTIME_PRESENCE_WINDOW_INVALID,
    E_REALTIME_REPLAY_NOT_A_MAPPING,
    E_REALTIME_REPLAY_SIZE_INVALID,
    E_REALTIME_REPLAY_TTL_INVALID,
    E_REALTIME_TICKET_BINDING_INVALID,
    E_REALTIME_TICKET_MAX_AGE_INVALID,
    E_REALTIME_TRANSPORTS_INVALID,
    E_REALTIME_TUNNEL_CONCURRENCY_INVALID,
    E_REALTIME_TUNNEL_INVALID,
    E_REALTIME_TUNNEL_MAX_REPLY_BYTES_INVALID,
    E_REALTIME_TUNNEL_TIMEOUT_INVALID,
    E_REALTIME_UPSTREAM_BURST_INVALID,
    E_REALTIME_UPSTREAM_CONCURRENCY_INVALID,
    E_REALTIME_UPSTREAM_MAX_BYTES_INVALID,
    E_REALTIME_UPSTREAM_NOT_A_MAPPING,
    E_REALTIME_UPSTREAM_RATE_INVALID,
    E_REALTIME_UPSTREAM_TIMEOUT_INVALID,
    E_REALTIME_WORKER_POOL_INVALID,
    E_REALTIME_WS_PATH_INVALID,
    W_REALTIME_BROKER_PROCESS_LOCAL,
    W_REALTIME_PRESENCE_BROKER_UNAWARE,
    W_REALTIME_REPLAY_BROKER_UNAWARE,
)
from .deployment import websocket_deployment_messages
from .frames import MAX_INBOUND_BYTES
from .handlers import (
    MAX_NAME_LENGTH,
    MAX_PATTERN_LENGTH,
    EventRoute,
    handler_registry,
    valid_modules,
    valid_name,
)
from .limits import (
    CONNECTIONS_KEYS,
    HANDLER_POOL_KEYS,
    MAX_BURST,
    MAX_CONCURRENCY,
    MAX_RATE,
    MAX_REPLY_BYTES,
    MAX_TIMEOUT,
    TUNNEL_KEYS,
    UPSTREAM_KEYS,
    WORKER_POOL_KEYS,
    valid_burst,
    valid_concurrency,
    valid_connection_cap,
    valid_handshake_burst,
    valid_handshake_rate,
    valid_heartbeat,
    valid_max_bytes,
    valid_pool_size,
    valid_rate,
    valid_reconnect,
    valid_reply_bytes,
    valid_timeout,
)
from .manager import broker_class
from .replay import (
    MAX_SIZE,
    MAX_TTL,
    REPLAY_KEYS,
    ReplayingBroker,
    replay_window,
    valid_size,
    valid_ttl,
)
from .roster import (
    MAX_MEMBER_BYTES,
    MAX_MEMBERS,
    MAX_WINDOW,
    PRESENCE_KEYS,
    PresenceBroker,
    valid_member_bytes,
    valid_snapshot_size,
    valid_window,
)
from .tickets import MAX_TICKET_AGE, valid_ticket_age, valid_ws_path
from .topics import TopicStream
from .transports import valid_transports
from .views import TicketIntrospectionView


_PREFIX = "NEXT_FRAMEWORK['REALTIME']"
_BROKER_KEYS = frozenset({"BACKEND", "OPTIONS"})
_REALTIME_KEYS = frozenset(
    {
        "BROKER",
        "TRANSPORTS",
        "TICKET_MAX_AGE",
        "TICKET_BINDING",
        "WS_PATH",
        "HEARTBEAT",
        "GATEWAY_TOKEN",
        "REPLAY",
        "PRESENCE",
        "HANDLERS",
        "UPSTREAM",
        "TUNNEL",
        "HANDLER_POOL",
        "WORKER_POOL",
        "CONNECTIONS",
    }
)
_SECTIONS: tuple[
    tuple[str, frozenset[str], Mapping[str, Callable[[object], bool]], CheckCode], ...
] = (
    (
        "HANDLER_POOL",
        HANDLER_POOL_KEYS,
        {"SIZE": valid_pool_size, "SHARE": valid_pool_size},
        E_REALTIME_HANDLER_POOL_INVALID,
    ),
    (
        "WORKER_POOL",
        WORKER_POOL_KEYS,
        {"SIZE": valid_pool_size},
        E_REALTIME_WORKER_POOL_INVALID,
    ),
    (
        "CONNECTIONS",
        CONNECTIONS_KEYS,
        {
            "MAX": valid_connection_cap,
            "RATE": valid_handshake_rate,
            "BURST": valid_handshake_burst,
            "RECONNECT": valid_reconnect,
        },
        E_REALTIME_CONNECTIONS_INVALID,
    ),
)


@register(NEXT)
def check_realtime_settings(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Report invalid realtime settings, missing dependencies and risky deployments.

    A missing `REALTIME` key still runs the checks against the defaults.
    """
    raw = user_settings()
    realtime = {} if raw is None else raw.get("REALTIME", {})
    if realtime is None:
        realtime = {}
    if not isinstance(realtime, Mapping):
        return []
    errors = errors_for_unknown_keys(
        dict(realtime), allowed=_REALTIME_KEYS, prefix=_PREFIX
    )
    broker = realtime.get("BROKER", {})
    if not isinstance(broker, Mapping):
        return [
            *errors,
            E_REALTIME_BROKER_NOT_A_MAPPING.emit(
                f"{_PREFIX}['BROKER'] must be a mapping.", obj=settings
            ),
        ]
    errors.extend(_transport_errors(realtime))
    if "TICKET_MAX_AGE" in realtime and not valid_ticket_age(
        realtime["TICKET_MAX_AGE"]
    ):
        errors.append(
            E_REALTIME_TICKET_MAX_AGE_INVALID.emit(
                f"{_PREFIX}['TICKET_MAX_AGE'] must be an integer from 1 to "
                f"{MAX_TICKET_AGE}.",
                obj=settings,
            )
        )
    if "WS_PATH" in realtime and not valid_ws_path(realtime["WS_PATH"]):
        errors.append(
            E_REALTIME_WS_PATH_INVALID.emit(
                f"{_PREFIX}['WS_PATH'] must be absolute and have no query or fragment.",
                obj=settings,
            )
        )
    errors.extend(_binding_errors(realtime))
    errors.extend(_heartbeat_errors(realtime))
    errors.extend(_replay_errors(realtime))
    errors.extend(_presence_errors(realtime))
    errors.extend(_handler_module_errors(realtime))
    errors.extend(_upstream_errors(realtime))
    errors.extend(_tunnel_errors(realtime))
    errors.extend(_section_errors(realtime))
    errors.extend(_broker_errors(broker))
    errors.extend(_presence_warnings(realtime, broker))
    errors.extend(_deployment_warnings(realtime))
    return errors


def _binding_errors(realtime: Mapping[str, object]) -> list[CheckMessage]:
    """Require the ticket binding to name an importable concrete TicketBinding."""
    if "TICKET_BINDING" not in realtime:
        return []
    if binding_class(realtime["TICKET_BINDING"]) is not None:
        return []
    return [
        E_REALTIME_TICKET_BINDING_INVALID.emit(
            f"{_PREFIX}['TICKET_BINDING'] must be the dotted path of an importable "
            "concrete TicketBinding subclass.",
            hint="Use 'next.realtime.SessionBinding' or "
            "'next.realtime.SignedCookieBinding'.",
            obj=settings,
        )
    ]


def _heartbeat_errors(realtime: Mapping[str, object]) -> list[CheckMessage]:
    """Require a positive finite WebSocket ping interval in seconds."""
    if "HEARTBEAT" not in realtime or valid_heartbeat(realtime["HEARTBEAT"]):
        return []
    return [
        E_REALTIME_HEARTBEAT_INVALID.emit(
            f"{_PREFIX}['HEARTBEAT'] must be a positive finite number of seconds.",
            hint=(
                "It times the WebSocket ping, an SSE stream takes its heartbeat from "
                "the HEARTBEAT_SECONDS option of the partial backend."
            ),
            obj=settings,
        )
    ]


def _replay_errors(realtime: Mapping[str, object]) -> list[CheckMessage]:
    """Require a replay mapping with a SIZE up to MAX_SIZE and a TTL up to a year.

    Only a missing key falls back to the default, an explicit None is not a mapping.
    """
    if "REPLAY" not in realtime:
        return []
    replay = realtime["REPLAY"]
    if not isinstance(replay, Mapping):
        return [
            E_REALTIME_REPLAY_NOT_A_MAPPING.emit(
                f"{_PREFIX}['REPLAY'] must be a mapping.", obj=settings
            )
        ]
    errors = errors_for_unknown_keys(
        dict(replay), allowed=REPLAY_KEYS, prefix=f"{_PREFIX}['REPLAY']"
    )
    if "SIZE" in replay and not valid_size(replay["SIZE"]):
        errors.append(
            E_REALTIME_REPLAY_SIZE_INVALID.emit(
                f"{_PREFIX}['REPLAY']['SIZE'] must be an integer from 0 to {MAX_SIZE}.",
                hint="Use 0 to turn the replay log off.",
                obj=settings,
            )
        )
    if "TTL" in replay and not valid_ttl(replay["TTL"]):
        errors.append(
            E_REALTIME_REPLAY_TTL_INVALID.emit(
                f"{_PREFIX}['REPLAY']['TTL'] must be a positive number of seconds "
                f"up to {MAX_TTL}, one year.",
                obj=settings,
            )
        )
    return errors


def _presence_errors(realtime: Mapping[str, object]) -> list[CheckMessage]:
    """Require a presence mapping with a bounded window, member count and member size.

    Only a missing key falls back to the default, an explicit None is not a mapping.
    """
    if "PRESENCE" not in realtime:
        return []
    presence = realtime["PRESENCE"]
    prefix = f"{_PREFIX}['PRESENCE']"
    if not isinstance(presence, Mapping):
        return [
            E_REALTIME_PRESENCE_NOT_A_MAPPING.emit(
                f"{prefix} must be a mapping.", obj=settings
            )
        ]
    errors = errors_for_unknown_keys(
        dict(presence), allowed=PRESENCE_KEYS, prefix=prefix
    )
    if "WINDOW" in presence and not valid_window(presence["WINDOW"]):
        errors.append(
            E_REALTIME_PRESENCE_WINDOW_INVALID.emit(
                f"{prefix}['WINDOW'] must be a positive number of seconds up to "
                f"{MAX_WINDOW}.",
                obj=settings,
            )
        )
    if "SIZE" in presence and not valid_snapshot_size(presence["SIZE"]):
        errors.append(
            E_REALTIME_PRESENCE_SIZE_INVALID.emit(
                f"{prefix}['SIZE'] must be an integer from 0 to {MAX_MEMBERS}.",
                hint="Use 0 to send the count without members.",
                obj=settings,
            )
        )
    if "MEMBER_BYTES" in presence and not valid_member_bytes(presence["MEMBER_BYTES"]):
        errors.append(
            E_REALTIME_PRESENCE_MEMBER_BYTES_INVALID.emit(
                f"{prefix}['MEMBER_BYTES'] must be an integer from 1 to "
                f"{MAX_MEMBER_BYTES}.",
                obj=settings,
            )
        )
    return errors


def _handler_module_errors(realtime: Mapping[str, object]) -> list[CheckMessage]:
    """Require `HANDLERS` to be None or a list of dotted module names."""
    if valid_modules(realtime.get("HANDLERS")):
        return []
    return [
        E_REALTIME_HANDLERS_INVALID.emit(
            f"{_PREFIX}['HANDLERS'] must be None or a list of dotted module names.",
            hint=(
                "Leave it None to import the realtime module of every installed "
                "app, or use [] to import none."
            ),
            obj=settings,
        )
    ]


def _limit_errors(
    section: str,
    values: Mapping[str, object],
    rules: Sequence[tuple[str, Callable[[object], bool], str, CheckCode]],
) -> list[CheckMessage]:
    """Report every present key of a limits mapping that its rule refuses."""
    return [
        code.emit(f"{_PREFIX}['{section}']['{key}'] must be {text}.", obj=settings)
        for key, valid, text, code in rules
        if key in values and not valid(values[key])
    ]


def _upstream_errors(realtime: Mapping[str, object]) -> list[CheckMessage]:
    """Require an upstream mapping whose five limits all stay in range."""
    if "UPSTREAM" not in realtime:
        return []
    upstream = realtime["UPSTREAM"]
    prefix = f"{_PREFIX}['UPSTREAM']"
    if not isinstance(upstream, Mapping):
        return [
            E_REALTIME_UPSTREAM_NOT_A_MAPPING.emit(
                f"{prefix} must be a mapping.", obj=settings
            )
        ]
    errors = errors_for_unknown_keys(
        dict(upstream), allowed=UPSTREAM_KEYS, prefix=prefix
    )
    errors.extend(
        _limit_errors(
            "UPSTREAM",
            upstream,
            (
                (
                    "RATE",
                    valid_rate,
                    f"a positive number of frames a second up to {MAX_RATE}",
                    E_REALTIME_UPSTREAM_RATE_INVALID,
                ),
                (
                    "BURST",
                    valid_burst,
                    f"an integer from 1 to {MAX_BURST}",
                    E_REALTIME_UPSTREAM_BURST_INVALID,
                ),
                (
                    "MAX_BYTES",
                    valid_max_bytes,
                    f"an integer from 1 to {MAX_INBOUND_BYTES}",
                    E_REALTIME_UPSTREAM_MAX_BYTES_INVALID,
                ),
                (
                    "CONCURRENCY",
                    valid_concurrency,
                    f"an integer from 1 to {MAX_CONCURRENCY}",
                    E_REALTIME_UPSTREAM_CONCURRENCY_INVALID,
                ),
                (
                    "TIMEOUT",
                    valid_timeout,
                    f"a positive number of seconds up to {MAX_TIMEOUT}",
                    E_REALTIME_UPSTREAM_TIMEOUT_INVALID,
                ),
            ),
        )
    )
    return errors


def _tunnel_errors(realtime: Mapping[str, object]) -> list[CheckMessage]:
    """Require the tunnel to be False or a mapping of bounded limits."""
    tunnel = realtime.get("TUNNEL")
    if "TUNNEL" not in realtime or tunnel is False:
        return []
    prefix = f"{_PREFIX}['TUNNEL']"
    if not isinstance(tunnel, Mapping):
        return [
            E_REALTIME_TUNNEL_INVALID.emit(
                f"{prefix} must be False or a mapping.", obj=settings
            )
        ]
    errors = errors_for_unknown_keys(dict(tunnel), allowed=TUNNEL_KEYS, prefix=prefix)
    errors.extend(
        _limit_errors(
            "TUNNEL",
            tunnel,
            (
                (
                    "CONCURRENCY",
                    valid_concurrency,
                    f"an integer from 1 to {MAX_CONCURRENCY}",
                    E_REALTIME_TUNNEL_CONCURRENCY_INVALID,
                ),
                (
                    "TIMEOUT",
                    valid_timeout,
                    f"a positive number of seconds up to {MAX_TIMEOUT}",
                    E_REALTIME_TUNNEL_TIMEOUT_INVALID,
                ),
                (
                    "MAX_REPLY_BYTES",
                    valid_reply_bytes,
                    f"an integer from 1 to {MAX_REPLY_BYTES}",
                    E_REALTIME_TUNNEL_MAX_REPLY_BYTES_INVALID,
                ),
            ),
        )
    )
    return errors


def _section_errors(realtime: Mapping[str, object]) -> list[CheckMessage]:
    """Report each pool or connection section with an unknown key or a bad value."""
    errors: list[CheckMessage] = []
    for section, keys, rules, code in _SECTIONS:
        if section not in realtime:
            continue
        value = realtime[section]
        where = f"{_PREFIX}['{section}']"
        if not isinstance(value, Mapping) or not set(value) <= keys:
            errors.append(
                code.emit(
                    f"{where} must be a mapping of {', '.join(sorted(keys))}.",
                    obj=settings,
                )
            )
            continue
        errors.extend(
            code.emit(f"{where}['{key}'] is out of range.", obj=settings)
            for key, valid in rules.items()
            if key in value and not valid(value[key])
        )
    return errors


def _presence_warnings(
    realtime: Mapping[str, object], broker: Mapping[str, object]
) -> list[CheckMessage]:
    """Flag presence settings the configured broker cannot serve.

    Presence is opt-in per stream, so only an explicit `PRESENCE` key signals intent.
    """
    if "PRESENCE" not in realtime:
        return []
    backend_class = _broker_class(broker)
    if backend_class is None or issubclass(backend_class, PresenceBroker):
        return []
    return [
        W_REALTIME_PRESENCE_BROKER_UNAWARE.emit(
            f"{_PREFIX}['PRESENCE'] is set, but {backend_class.__qualname__} keeps "
            "no presence, so every stream that asks for it fails to start.",
            hint=(
                "Implement next.realtime.PresenceBroker on the broker, or drop "
                "PRESENCE and presence= from the streams."
            ),
            obj=settings,
        )
    ]


def _transport_errors(realtime: Mapping[str, object]) -> list[CheckMessage]:
    """Validate the explicit transport list or tuple the runtime reads."""
    if valid_transports(realtime.get("TRANSPORTS")):
        return []
    return [
        E_REALTIME_TRANSPORTS_INVALID.emit(
            f"{_PREFIX}['TRANSPORTS'] must be a unique non-empty list or tuple of "
            "only 'sse' and 'ws'.",
            obj=settings,
        )
    ]


def _deployment_warnings(realtime: Mapping[str, object]) -> list[CheckMessage]:
    """Flag an explicit WebSocket transport on a deployment without server sessions."""
    transports = realtime.get("TRANSPORTS")
    if not isinstance(transports, list | tuple) or "ws" not in transports:
        return []
    return websocket_deployment_messages()


def _broker_errors(broker: Mapping[str, object]) -> list[CheckMessage]:
    """Validate the selected backend and its options."""
    errors: list[CheckMessage] = []
    errors.extend(
        errors_for_unknown_keys(
            dict(broker), allowed=_BROKER_KEYS, prefix=f"{_PREFIX}['BROKER']"
        )
    )
    backend_class = _broker_class(broker)
    options = broker.get("OPTIONS")
    if not valid_broker_options(options):
        errors.append(
            E_REALTIME_BROKER_OPTIONS_NOT_A_MAPPING.emit(
                f"{_PREFIX}['BROKER']['OPTIONS'] must be a mapping.", obj=settings
            )
        )
    if backend_class is not None:
        checked = options if isinstance(options, Mapping) else {}
        errors.extend(backend_class.check_options(checked))
    errors.extend(_replay_warnings(backend_class))
    if backend_class is None:
        errors.append(
            E_REALTIME_BROKER_BACKEND_INVALID.emit(
                f"{_PREFIX}['BROKER']['BACKEND'] must name an importable "
                "concrete BrokerBackend subclass.",
                obj=settings,
            )
        )
    return errors


def _replay_warnings(backend_class: type[BrokerBackend] | None) -> list[CheckMessage]:
    """Flag a replay log the configured broker cannot serve, so resumes resync."""
    if backend_class is None or issubclass(backend_class, ReplayingBroker):
        return []
    try:
        size, _ = replay_window()
    except ImproperlyConfigured:
        return []
    if size == 0:
        return []
    return [
        W_REALTIME_REPLAY_BROKER_UNAWARE.emit(
            f"{_PREFIX}['REPLAY']['SIZE'] is {size}, but "
            f"{backend_class.__qualname__} keeps no replay log, so every reconnect "
            "resyncs from hello.",
            hint=(
                "Implement replay() and areplay() from "
                "next.realtime.replay.ReplayingBroker on the broker, or set SIZE "
                "to 0."
            ),
            obj=settings,
        )
    ]


def _broker_class(broker: Mapping[str, object]) -> type[BrokerBackend] | None:
    """Resolve the class the broker manager would build, None when it cannot."""
    try:
        return broker_class(broker)
    except (ImproperlyConfigured, ImportError):
        return None


@register(Tags.urls, NEXT, deploy=True)
def check_shared_broker(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Warn when realtime is in use and the broker keeps topics in one process.

    The code is `next.realtime.W007`, and a project without realtime gets none.
    """
    broker = scope_value("REALTIME", "BROKER")
    if not isinstance(broker, Mapping):
        return []
    backend_class = _broker_class(broker)
    if backend_class is None or not issubclass(backend_class, MemoryBroker):
        return []
    if not _realtime_in_use():
        return []
    return [
        W_REALTIME_BROKER_PROCESS_LOCAL.emit(
            f"{backend_class.__qualname__} keeps topics inside one process, so with "
            "several workers or hosts a publish reaches only the subscribers of the "
            "publishing process.",
            hint=(
                "Select next.realtime.RedisBroker or another shared BrokerBackend, "
                f"or list {W_REALTIME_BROKER_PROCESS_LOCAL.id} in "
                "SILENCED_SYSTEM_CHECKS for a single-process deployment."
            ),
            obj=settings,
        )
    ]


def _realtime_in_use() -> bool:
    """Whether the project configures, routes, handles or streams realtime topics."""
    raw = user_settings()
    if raw is not None and raw.get("REALTIME"):
        return True
    return len(handler_registry) > 0 or _routes_tickets() or _streams_topics()


def _routes_tickets() -> bool:
    """Whether the URLconf routes the ticket introspection view or a subclass of it."""
    if not getattr(settings, "ROOT_URLCONF", None):
        return False
    try:
        views = list(_routed_views(get_resolver().url_patterns))
    except (ImportError, ImproperlyConfigured):
        return False
    return any(map(_introspection, views))


def _streams_topics() -> bool:
    """Whether a routed `page.py` holds `TopicStream` or a subclass of it."""
    route_manager, _errors = get_route_manager()
    if route_manager is None:
        return False
    for page_path in iter_existing_scanned_pages(route_manager, set()):
        module = load_python_module_memo(page_path)
        if module is not None and any(map(_topic_stream, vars(module).values())):
            return True
    return False


def _topic_stream(value: object) -> bool:
    return isinstance(value, type) and issubclass(value, TopicStream)


def _introspection(view: Callable[..., object]) -> bool:
    """Whether `view` serves the ticket introspection view or a subclass of it."""
    view_class = getattr(view, "view_class", None)
    return isinstance(view_class, type) and issubclass(
        view_class, TicketIntrospectionView
    )


@register(NEXT, deploy=True)
def check_broker_deployment(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Report the deploy warnings the selected broker class names for its options."""
    broker = scope_value("REALTIME", "BROKER")
    if not isinstance(broker, Mapping):
        return []
    backend_class = _broker_class(broker)
    if backend_class is None:
        return []
    options = broker.get("OPTIONS")
    return backend_class.check_deployment(
        options if isinstance(options, Mapping) else {}
    )


@register(NEXT)
def check_upstream_handlers(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Report handlers that can never match and pairs two handlers claim."""
    messages: list[CheckMessage] = [
        E_REALTIME_HANDLER_PATTERN_INVALID.emit(
            _invalid_route(entry), obj=_handler_label(entry)
        )
        for entry in handler_registry
        if not entry.valid
    ]
    messages.extend(
        E_REALTIME_HANDLER_DUPLICATE.emit(
            f"The upstream event {other.name!r} on {other.pattern!r} is registered "
            f"by {_handler_label(held)} and {_handler_label(other)}, and only the "
            "first one runs.",
            hint="Rename the event or narrow the topic pattern of one of them.",
            obj=_handler_label(other),
        )
        for held, other in handler_registry.duplicates()
    )
    return messages


def _invalid_route(entry: EventRoute) -> str:
    """Describe why a route can never match."""
    if not valid_name(entry.name):
        return (
            f"The upstream event name {entry.name!r} of {_handler_label(entry)} is "
            f"not 1 to {MAX_NAME_LENGTH} ASCII letters, digits, underscores, dots, "
            "colons or hyphens."
        )
    return (
        f"The topic pattern {entry.pattern!r} of {_handler_label(entry)} is not 1 to "
        f"{MAX_PATTERN_LENGTH} topic characters with distinct {{name}} placeholders "
        "outside the next: prefix, with a colon or a dot between two placeholders."
    )


def _handler_label(entry: EventRoute) -> str:
    """Return the dotted name of a route's handler."""
    handler = entry.handler
    module = getattr(handler, "__module__", None) or "?"
    name = getattr(handler, "__qualname__", None) or repr(handler)
    return f"{module}.{name}"


@register(Tags.urls, NEXT)
def check_ticket_introspection(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Refuse a routed ticket introspection endpoint that no bearer token guards."""
    token = scope_value("REALTIME", "GATEWAY_TOKEN")
    if isinstance(token, str) and token:
        return []
    if not getattr(settings, "ROOT_URLCONF", None):
        return []
    try:
        views = list(_routed_views(get_resolver().url_patterns))
    except (ImportError, ImproperlyConfigured):
        return []
    if not any(_default_access(view) for view in views):
        return []
    return [
        E_REALTIME_INTROSPECTION_TOKEN_MISSING.emit(
            "The ticket introspection endpoint is routed, but "
            f"{_PREFIX}['GATEWAY_TOKEN'] is not a non-empty string, so it refuses "
            "every gateway.",
            hint=(
                "Set GATEWAY_TOKEN to a long random secret, or override "
                "TicketIntrospectionView.authorize in a subclass."
            ),
            obj=settings,
        )
    ]


def _routed_views(
    patterns: Sequence[URLResolver | URLPattern],
) -> Iterator[Callable[..., object]]:
    """Yield the view of every pattern the URLconf routes, through each include."""
    for pattern in patterns:
        if isinstance(pattern, URLResolver):
            yield from _routed_views(pattern.url_patterns)
        else:
            yield pattern.callback


def _default_access(view: Callable[..., object]) -> bool:
    """Whether a view is the introspection endpoint behind the stock bearer check."""
    view_class = getattr(view, "view_class", None)
    return (
        isinstance(view_class, type)
        and issubclass(view_class, TicketIntrospectionView)
        and view_class.authorize is TicketIntrospectionView.authorize
        and "authorize" not in getattr(view, "view_initkwargs", {})
    )


__all__ = [
    "check_broker_deployment",
    "check_realtime_settings",
    "check_shared_broker",
    "check_ticket_introspection",
    "check_upstream_handlers",
]
