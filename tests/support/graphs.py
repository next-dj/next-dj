import asyncio
from collections.abc import Callable
from pathlib import Path

from next.intercept import Intercept, intercepts
from next.pages.graph import ContextGraph, acollect
from next.pages.registry import PageContextRegistry


ROOT = Path("/graph/page.py")
MID = Path("/graph/mid/page.py")
LEAF = Path("/graph/mid/leaf/page.py")

LINE = Path("/line")
TOP = LINE / "page.py"
SECTION = LINE / "feed" / "page.py"
TARGET = LINE / "feed" / "[id]" / "page.py"
HOST = LINE / "shop" / "page.py"
CARRIER = LINE / "shop" / "(...)feed" / "page.py"
MODAL = LINE / "shop" / "(...)feed" / "[id]" / "page.py"

type Declared = tuple[Path, str | None, object, bool]
"""One `@context` of a line, its file, key, returned value and `inherit_context`."""


def serve_modal() -> None:
    """Publish `MODAL` as the intercept that serves over `TARGET`."""
    intercepts.publish(LINE, [Intercept(TARGET, MODAL, "(...)")])


def returning(value: object) -> Callable[[], object]:
    """Return a context callable that returns `value`."""

    def produce() -> object:
        return value

    return produce


def declare(registry: PageContextRegistry, declared: tuple[Declared, ...]) -> None:
    """Register every declaration of `declared` on `registry`."""
    for file_path, key, value, inherit in declared:
        registry.register_context(
            file_path, key, returning(value), inherit_context=inherit
        )


async def arun_graph(graph: ContextGraph, file_path: Path = LEAF, **kwargs):
    """Run `graph` through `acollect` with empty inputs."""
    options = {
        "request": None,
        "url_kwargs": {},
        "dep_cache": {},
        "selected": None,
        **kwargs,
    }
    return await acollect(graph, file_path, **options)


def run_graph(graph: ContextGraph, file_path: Path = LEAF, **kwargs):
    """Run `graph` through `acollect` on a fresh loop with empty inputs."""
    return asyncio.run(arun_graph(graph, file_path, **kwargs))


def collect(registry: PageContextRegistry, file_path: Path = LEAF, **kwargs):
    """Run `acollect_context` of `file_path` on a fresh loop."""
    return asyncio.run(registry.acollect_context(file_path, **kwargs))


def failing(message: str) -> Callable[[], str]:
    """Return a callable that raises `ValueError` with `message`."""

    def fail() -> str:
        raise ValueError(message)

    return fail


def register_two(registry: PageContextRegistry, one, two) -> None:
    """Register `one` and `two` on the leaf page under their own names."""
    registry.register_context(LEAF, "one", one)
    registry.register_context(LEAF, "two", two)


__all__ = [
    "CARRIER",
    "HOST",
    "LEAF",
    "LINE",
    "MID",
    "MODAL",
    "ROOT",
    "SECTION",
    "TARGET",
    "TOP",
    "Declared",
    "arun_graph",
    "collect",
    "declare",
    "failing",
    "register_two",
    "returning",
    "run_graph",
    "serve_modal",
]
