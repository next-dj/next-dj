"""Registry of the upstream handlers a client event on a granted topic reaches."""

import inspect
import re
from collections.abc import Awaitable, Callable, Iterator, Mapping, Sequence
from contextlib import ExitStack
from dataclasses import dataclass, replace
from importlib import import_module
from types import CodeType, MappingProxyType
from typing import Final, TypeGuard, cast

from next.conf.scopes import scope_setting
from next.introspect import is_async_callable
from next.utils import import_app_modules

from .lifecycle import areceived
from .pool import PoolThread, handler_pool


type Handler = Callable[[Upstream], Awaitable[None] | None]

MAX_PATTERN_LENGTH: Final = 200
MAX_NAME_LENGTH: Final = 100

_SPLIT = re.compile(r"\{([^{}]*)\}")
_LITERAL = re.compile(r"[A-Za-z0-9_.:-]*")
_SEPARATOR = re.compile(r"[.:]")
_PLACEHOLDER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_SEGMENT = "[A-Za-z0-9_-]+"
_NAME = re.compile(rf"[A-Za-z0-9_.:-]{{1,{MAX_NAME_LENGTH}}}")
_RESERVED_PREFIX = "next:"
_NO_PARAMS: Final[Mapping[str, str]] = MappingProxyType({})


@dataclass(frozen=True, slots=True)
class Upstream:
    """One client event on a granted topic, with the connection that sent it.

    `subject` is the opaque `Handshake.subject`, never the credential behind it.
    """

    topic: str
    name: str
    data: object
    user: object
    subject: str
    connection: str
    params: Mapping[str, str] = _NO_PARAMS


def compile_pattern(pattern: object) -> re.Pattern[str] | None:
    """Return the regex a topic pattern matches with, None for an invalid pattern.

    A placeholder matches one segment, so a colon or a dot has to follow it.
    """
    if (
        not isinstance(pattern, str)
        or not 0 < len(pattern) <= MAX_PATTERN_LENGTH
        or pattern.startswith(_RESERVED_PREFIX)
    ):
        return None
    parts = _SPLIT.split(pattern)
    literals, names = parts[::2], parts[1::2]
    if not all(_LITERAL.fullmatch(literal) for literal in literals):
        return None
    if not all(_PLACEHOLDER.fullmatch(name) for name in names):
        return None
    if len(set(names)) != len(names):
        return None
    if not all(_SEPARATOR.search(literal) for literal in literals[1:-1]):
        return None
    regex = "".join(
        re.escape(literal) if index % 2 == 0 else f"(?P<{literal}>{_SEGMENT})"
        for index, literal in enumerate(parts)
    )
    return re.compile(regex)


def valid_name(name: object) -> bool:
    """Whether an event name is 1 to `MAX_NAME_LENGTH` topic characters."""
    return isinstance(name, str) and _NAME.fullmatch(name) is not None


@dataclass(frozen=True, slots=True)
class EventRoute:
    """One handler bound to a topic pattern and an event name."""

    pattern: str
    name: str
    handler: Handler
    matcher: re.Pattern[str] | None
    pooled: bool

    @classmethod
    def bind(cls, pattern: str, name: str, handler: Handler) -> "EventRoute":
        """Bind a handler, with no matcher when the pattern or the name is invalid."""
        matcher = compile_pattern(pattern) if valid_name(name) else None
        return cls(pattern, name, handler, matcher, not is_async_callable(handler))

    @property
    def valid(self) -> bool:
        """Whether the pattern and the name both parse, so the route can match."""
        return self.matcher is not None

    @property
    def placeholders(self) -> int:
        """How many placeholders the pattern holds, fewer is more specific."""
        return 0 if self.matcher is None else self.matcher.groups

    def match(self, topic: str, name: str) -> Mapping[str, str] | None:
        """Return the placeholder values for a topic and name it serves, else None."""
        if self.matcher is None or name != self.name:
            return None
        found = self.matcher.fullmatch(topic)
        if found is None:
            return None
        if not self.matcher.groups:
            return _NO_PARAMS
        return MappingProxyType(found.groupdict())

    async def claim(self) -> PoolThread | None:
        """Claim a pool thread for a sync handler in turn, None for an async one."""
        return await handler_pool.claim() if self.pooled else None

    async def __call__(
        self, upstream: Upstream, thread: PoolThread | None = None
    ) -> None:
        """Run the handler, a sync one on `thread` or on a thread it claims."""
        if not self.pooled:
            await cast("Callable[[Upstream], Awaitable[None]]", self.handler)(upstream)
            return
        await (thread or await handler_pool.claim()).run(self.handler, upstream)


def _origin(handler: Handler) -> tuple[str, int, str] | None:
    """Return where the function a handler wraps is defined, None for no stable site.

    A closure answers None, since one shared wrapper code serves many handlers.
    """
    try:
        defined = inspect.unwrap(handler)
    except ValueError:
        return None
    code = getattr(defined, "__code__", None)
    if not isinstance(code, CodeType) or code.co_freevars:
        return None
    return code.co_filename, code.co_firstlineno, code.co_qualname


def _redefined(held: Handler, handler: Handler) -> bool:
    """Whether `handler` is `held` defined again, by the same file and name."""
    origin = _origin(held)
    return origin is not None and origin == _origin(handler)


class HandlerRegistry:
    """Hold one route per topic pattern and event name, in registration order.

    A second handler under a taken pair is kept aside for the duplicate check.
    """

    def __init__(self) -> None:
        """Start empty."""
        self._routes: list[EventRoute] = []
        self._index: dict[tuple[str, str], EventRoute] = {}
        self._by_name: dict[str, list[EventRoute]] = {}
        self._duplicates: dict[tuple[str, str], EventRoute] = {}
        self._version = 0

    @property
    def version(self) -> int:
        """Monotonic counter bumped on every change, a token for derived memos."""
        return self._version

    def add(self, entry: EventRoute) -> EventRoute:
        """Register a route, the same function defined again replacing its pair."""
        key = (entry.pattern, entry.name)
        held = self._index.get(key)
        named = self._by_name.setdefault(entry.name, [])
        if held is None:
            self._routes.append(entry)
            named.append(entry)
        elif held.handler is entry.handler or _redefined(held.handler, entry.handler):
            self._routes[self._routes.index(held)] = entry
            named[named.index(held)] = entry
        else:
            self._duplicates[key] = entry
            return held
        self._index[key] = entry
        self._version += 1
        return entry

    def resolve(
        self, topic: str, name: str
    ) -> tuple[EventRoute, Mapping[str, str]] | None:
        """Return the route serving an event and its placeholder values, or None.

        The pattern with the fewest placeholders wins, then the one registered first.
        """
        best: tuple[EventRoute, Mapping[str, str]] | None = None
        for route in self._by_name.get(name, ()):
            params = route.match(topic, name)
            if params is None:
                continue
            if best is None or route.placeholders < best[0].placeholders:
                best = (route, params)
        return best

    def duplicates(self) -> tuple[tuple[EventRoute, EventRoute], ...]:
        """Return each held route with the other handler claiming its pair."""
        duplicates = self._duplicates.items()
        return tuple((self._index[key], other) for key, other in duplicates)

    def __iter__(self) -> Iterator[EventRoute]:
        """Yield every route in registration order."""
        return iter(tuple(self._routes))

    def __len__(self) -> int:
        """Return how many routes are registered."""
        return len(self._routes)

    def reset(self) -> None:
        """Drop every route and every recorded duplicate."""
        self._routes.clear()
        self._index.clear()
        self._by_name.clear()
        self._duplicates.clear()
        self._version += 1


handler_registry = HandlerRegistry()


def on[H: Handler](pattern: str, name: str) -> Callable[[H], H]:
    """Register a sync or async function for the `name` events on matching topics.

    `{placeholder}` segments in `pattern` reach the handler as `Upstream.params`.
    """

    def decorator(handler: H) -> H:
        handler_registry.add(EventRoute.bind(pattern, name, handler))
        return handler

    return decorator


async def dispatch(upstream: Upstream) -> bool:
    """Run the handler of one upstream event, False when no handler serves it.

    A sync handler waits its turn for a pool thread before `upstream_received`.
    """
    found = handler_registry.resolve(upstream.topic, upstream.name)
    if found is None:
        return False
    bound, params = found
    if params:
        upstream = replace(upstream, params=params)
    with ExitStack() as stack:
        thread = await bound.claim()
        if thread is not None:
            stack.callback(thread.give)
        await areceived(bound.handler, upstream)
        stack.pop_all()
    await bound(upstream, thread)
    return True


def handler_modules() -> Sequence[str] | None:
    """Return the modules `REALTIME['HANDLERS']` lists, None to discover every app's."""
    modules = scope_setting(
        "REALTIME", "HANDLERS", valid_modules, "None or a list of dotted module names"
    )
    return None if modules is None else tuple(modules)


def valid_modules(modules: object) -> TypeGuard[Sequence[str] | None]:
    """Whether a `HANDLERS` value is None or a list of dotted module names."""
    return modules is None or (
        isinstance(modules, list | tuple)
        and all(
            isinstance(module, str) and all(map(str.isidentifier, module.split(".")))
            for module in modules
        )
    )


def autodiscover_handlers() -> None:
    """Import the handler modules, by default each project app's `realtime` module."""
    modules = handler_modules()
    if modules is None:
        import_app_modules("realtime")
        return
    for module in modules:
        import_module(module)


__all__ = [
    "MAX_NAME_LENGTH",
    "MAX_PATTERN_LENGTH",
    "EventRoute",
    "Handler",
    "HandlerRegistry",
    "Upstream",
    "autodiscover_handlers",
    "compile_pattern",
    "dispatch",
    "handler_modules",
    "handler_registry",
    "on",
    "valid_modules",
    "valid_name",
]
