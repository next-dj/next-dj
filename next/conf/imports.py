"""Dotted-path imports for the settings keys that name a class or a callable.

`import_class_cached` imports a backend once per process until a settings reload.
"""

from __future__ import annotations

import inspect
from typing import TYPE_CHECKING, Any, Protocol, cast

from django.utils.module_loading import import_string

from next.caches import FRAMEWORK, memo


if TYPE_CHECKING:
    from collections.abc import Callable


@memo(FRAMEWORK)
def import_class_cached(dotted_path: str) -> type[Any]:
    """Import a class by dotted path and memoise it until the memo is cleared."""
    return cast("type[Any]", import_string(dotted_path))


def import_callable(dotted: str) -> Callable[..., object] | None:
    """Return the callable a dotted path names, `None` when it does not import one."""
    try:
        target = import_string(dotted)
    except ImportError:
        return None
    return target if callable(target) else None


def import_problem(error: ImportError) -> str:
    """Return how a report names a dotted path that does not import."""
    return f"does not import ({error})"


def import_target(dotted: str) -> object:
    """Import what a dotted path names, any import-time failure folded into ImportError.

    A raising module would otherwise abort a whole check run or the request it serves.
    """
    try:
        return import_string(dotted)
    except Exception as exc:
        msg = f"{dotted} raised {type(exc).__name__}: {exc}"
        raise ImportError(msg) from exc


def import_backend_class(dotted_path: str) -> type[Any]:
    """Import a dotted backend class once, any import-time failure an ImportError."""
    try:
        return import_class_cached(dotted_path)
    except Exception as exc:
        msg = f"{dotted_path} raised {type(exc).__name__}: {exc}"
        raise ImportError(msg) from exc


def protocol_methods(base: type) -> tuple[str, ...]:
    """Return the methods a protocol asks of a class, none for a base to subclass."""
    if Protocol not in base.__bases__:
        return ()
    return tuple(sorted(getattr(base, "__abstractmethods__", ())))


def class_fault(klass: object, base: type) -> str | None:
    """Return why `klass` is no concrete subclass of `base`, `None` when it is one."""
    if not isinstance(klass, type):
        return "names no class"
    if not issubclass(klass, base):
        methods = protocol_methods(base)
        if methods:
            return f"defines no {', '.join(methods)}, which {base.__name__} asks for"
        return f"is no subclass of {base.__name__}"
    if inspect.isabstract(klass):
        return "is an abstract class"
    return None


def class_problem(dotted: str, base: type) -> str | None:
    """Return why `dotted` names no concrete subclass of `base`, `None` when it does."""
    try:
        klass: object = import_backend_class(dotted)
    except ImportError as exc:
        return import_problem(exc)
    return class_fault(klass, base)


def _build(klass: Callable[[], object]) -> None:
    """Build `klass` and drop it, any failure of the constructor a TypeError."""
    try:
        klass()
    except Exception as exc:
        msg = f"{type(exc).__name__}: {exc}"
        raise TypeError(msg) from exc


def instance_problem(dotted: str, base: type) -> str | None:
    """Return why `dotted` builds no `base` without arguments, `None` when it does."""
    problem = class_problem(dotted, base)
    if problem is not None:
        return problem
    try:
        _build(import_backend_class(dotted))
    except TypeError as exc:
        return f"cannot be instantiated ({exc})"
    return None


def callable_problem(dotted: str) -> str | None:
    """Return why `dotted` names no callable, `None` when it does."""
    try:
        target = import_target(dotted)
    except ImportError as exc:
        return import_problem(exc)
    return None if callable(target) else "names no callable"


# Named for what a caller drops rather than for the memo behind it.
clear_import_cache = import_class_cached.cache_clear
