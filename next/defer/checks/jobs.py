"""The check of what code a deferred job runs, `durable=True` under connection state."""

import ast
from collections.abc import Iterator
from pathlib import Path
from typing import Final

from django.core.checks import CheckMessage

from next.checks import NEXT, register
from next.conf.defer import backend_paths
from next.defer.codes import W_DEFER_DURABLE_WITH_CONNECTION_STATE
from next.pages.checks.contexts import load_routed_pages
from next.pages.checks.protocol import bare_pages
from next.pages.loaders import load_page_module, page_boundaries, serves
from next.pages.manager import page

from .calls import deferred_components


_DURABLE: Final = "durable"


def _source_file(func: object) -> Path | None:
    """Return the file a function was defined in, `None` for one without code."""
    code = getattr(func, "__code__", None)
    filename = getattr(code, "co_filename", None)
    return Path(filename) if isinstance(filename, str) else None


def _deferred_page_sources() -> Iterator[Path | None]:
    """Yield each page a job renders and the files of the callables it defers.

    A page outside the protocol renders its page boundary in place, so no job does.
    """
    bare = set(bare_pages())
    for _url, page_path in load_routed_pages() or []:
        chain = page_boundaries(page_path)
        if page_path in bare or not (
            chain.deferred and serves(page_path, *load_page_module(page_path))
        ):
            continue
        yield page_path
        plan = page.gating_plan(page_path, chain)
        steps = plan.graph.steps
        for _source, gated in plan.split.jobs:
            for index in sorted(gated):
                yield _source_file(steps[index].func)


def _deferred_sources() -> list[Path]:
    """Return the modules deferred jobs run code from, each once, in a stable order."""
    found = [info.module_path for info in deferred_components()]
    found.extend(_deferred_page_sources())
    return list(dict.fromkeys(path.resolve() for path in found if path is not None))


def _durable(path: Path) -> bool:
    """Whether the source of `path` passes `durable=True`, an unreadable one not."""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except (OSError, SyntaxError, UnicodeDecodeError, ValueError):
        return False
    return any(
        isinstance(node, ast.keyword)
        and node.arg == _DURABLE
        and isinstance(node.value, ast.Constant)
        and node.value.value is True
        for node in ast.walk(tree)
    )


@register(NEXT)
def check_durable_jobs(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Warn about `durable=True` on a job with connection state (`next.defer.W010`).

    The scan reads the literal keyword only, so a value it cannot see is not found.
    """
    if not backend_paths("CONNECTION_STATE"):
        return []
    return [
        W_DEFER_DURABLE_WITH_CONNECTION_STATE.emit(
            f"{path} passes durable=True while NEXT_FRAMEWORK['DEFER']"
            "['CONNECTION_STATE'] is set. A ConnectionState replays its state with "
            "transaction-local statements, so a deferred job runs inside a "
            "transaction and a durable atomic block there raises.",
            hint=(
                "Drop durable=True from code a deferred boundary runs, or render "
                "that boundary inline."
            ),
            obj=str(path),
        )
        for path in _deferred_sources()
        if _durable(path)
    ]


__all__ = ["check_durable_jobs"]
