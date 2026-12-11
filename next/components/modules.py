"""The one loader of `component.py` modules, shared by discovery, checks and the render.

A file runs once per edit, so its module state and registrations are never doubled.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Final, NamedTuple, TypeGuard

from next.caches import FRAMEWORK, BoundedCache, KeyedLocks
from next.introspect import loading
from next.permissions.access import declarations
from next.stamps import fresh, snapshot
from next.utils import exec_module_file, template_edits_watched

from .context import awaits, component
from .defer import defer_declarations


if TYPE_CHECKING:
    from pathlib import Path
    from types import ModuleType


logger = logging.getLogger(__name__)


class Loaded(NamedTuple):
    """One execution of a `component.py`, with what each render reads of it.

    `awaiting` marks an async `render`, `resolves` a `render` or a context function.
    """

    module: ModuleType | None
    awaiting: bool = False
    resolves: bool = False
    stamp: int | None = None
    error: Exception | None = None


_LOADS: BoundedCache[Path, Loaded] = BoundedCache(depends=(FRAMEWORK,))
# One lock per file, so a slow `component.py` holds up only the readers of its own load.
_FILLS: Final[KeyedLocks[Path]] = KeyedLocks()


def _detached(exc: Exception) -> Exception:
    """Return `exc` without its traceback and chain.

    A live traceback would pin the failing module's frames while the entry stands.
    """
    exc.__cause__ = None
    exc.__context__ = None
    return exc.with_traceback(None)


def _current(entry: Loaded | None, path: Path) -> TypeGuard[Loaded]:
    """Whether `entry` stands for `path`, its stamp checked only under watched edits."""
    return entry is not None and (
        not template_edits_watched() or fresh(entry.stamp, path)
    )


def component_load(path: Path) -> Loaded:
    """Return the load of the `component.py` at `path`, executing it on a miss.

    Under `DEBUG` an edit stales the load, so the next read executes the file again.
    """
    entry = _LOADS.get(path)
    if _current(entry, path):
        return entry
    with _FILLS.hold(path):
        entry = _LOADS.get(path)
        if _current(entry, path):
            return entry
        entry = _execute(path)
        _LOADS[path] = entry
        return entry


def load_component_module(path: Path) -> ModuleType | None:
    """Return the module the `component.py` at `path` runs as, `None` on a failure."""
    return component_load(path).module


def last_load_error(path: Path) -> Exception | None:
    """Return what the last import of `path` raised, while its load stands.

    A failed import renders the component as nothing, so a check names it.
    """
    entry = _LOADS.get(path)
    return None if entry is None else entry.error


def forget_component_modules() -> None:
    """Drop every load, so the next read of each `component.py` executes it again."""
    _LOADS.clear()


def _execute(path: Path) -> Loaded:
    """Execute `path` as a module, stamped before it runs so a racing edit stales it.

    A failure is recorded for the render to refuse, and declarations swap in after.
    """
    stamp = snapshot(path)
    name = f"component_module_{path.stem}"
    try:
        with declarations.collecting(path), defer_declarations.collecting(path):
            with loading(path, name):
                module = exec_module_file(path, name)
            render = getattr(module, "render", None)
            awaiting = callable(render) and awaits(render)
    except Exception as exc:
        logger.exception("Could not import component module %s", path)
        return Loaded(None, stamp=stamp, error=_detached(exc))
    if callable(render):
        return Loaded(module, awaiting=awaiting, resolves=True, stamp=stamp)
    return Loaded(module, resolves=bool(component.lookup(path)[0]), stamp=stamp)


__all__ = [
    "Loaded",
    "component_load",
    "forget_component_modules",
    "last_load_error",
    "load_component_module",
]
