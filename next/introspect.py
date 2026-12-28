"""Name a callable and the file it was declared in, for decorator registration.

Every area that registers a decorated object reads both, so the walk sits below.
"""

from __future__ import annotations

import functools
import importlib
import inspect
import sys
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from pathlib import Path
from types import (
    BuiltinFunctionType,
    CodeType,
    FunctionType,
    MethodType,
    MethodWrapperType,
)
from typing import TYPE_CHECKING, Any, Final, NamedTuple, TypeGuard

from django.core.exceptions import ImproperlyConfigured

from next.errors import AsyncCallableError


if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Generator


_CLASS_BODY_MEMBERS: tuple[str, ...] = ("__call__", "__init__")


def code_filename(func: object) -> str | None:
    """Return the source file behind ``func.__code__``, or ``None`` when it has none."""
    target = func
    if callable(func):
        try:
            target = inspect.unwrap(func)
        except ValueError:
            # A ``__wrapped__`` cycle has no innermost function, so use the outermost.
            target = func
    code = getattr(target, "__code__", None)
    return code.co_filename if isinstance(code, CodeType) else None


def _class_filename(cls: type) -> str | None:
    """Return the file declaring ``cls``, reading its own body when the module is gone.

    A `page.py` execs from a spec, so `sys.modules` names no file for its classes.
    """
    try:
        return inspect.getfile(cls)
    except (OSError, TypeError):
        for name in _CLASS_BODY_MEMBERS:
            filename = code_filename(cls.__dict__.get(name))
            if filename is not None:
                return filename
    return None


def defining_file(obj: object) -> Path:
    """Return the file where ``obj`` was declared, for decorator registration.

    A class built by ``type()`` names no file, so a code object from its body answers.
    """
    if isinstance(obj, functools.partial):
        return defining_file(obj.func)
    if inspect.isclass(obj):
        filename = _class_filename(obj)
    elif callable(obj):
        filename = code_filename(obj) or code_filename(type(obj).__call__)
    else:
        filename = None
    if filename is not None:
        return Path(filename)
    msg = (
        f"next.dj could not determine the file where {obj!r} was declared, "
        "so the registration has no page or component to belong to. Declare a "
        "function with 'def' in the file that uses it and decorate that."
    )
    raise TypeError(msg)


def registering_file() -> Path:
    """Return the file that called the decorator factory which calls this helper.

    It is read before the decorator runs, so `@deco` and `@deco()` report one file.
    """
    return Path(sys._getframe(2).f_code.co_filename)


class DeclaringSite(NamedTuple):
    """The file of a declaring call, whether its top level made it, and its globals."""

    path: Path
    top_level: bool
    namespace: dict[str, object]


def refused_declaration(
    call: str, site: DeclaringSite, problem: str
) -> ImproperlyConfigured:
    """Return the error a declaring call written outside its shape raises at once."""
    return ImproperlyConfigured(
        f"{call} in {site.path} declares nothing, since {problem}."
    )


def registering_site() -> DeclaringSite:
    """Return the site that called the caller of this helper, which declarations read.

    Module code runs once per load, so only a call from there declares for good.
    """
    frame = sys._getframe(2)
    code = frame.f_code
    return DeclaringSite(
        Path(code.co_filename), code.co_name == "<module>", frame.f_globals
    )


class ModuleLoad:
    """One execution of a file by a framework loader, under the module name it runs as.

    Work deferred to it runs when the execution ends, whether or not its body raised.
    """

    __slots__ = ("_deferred", "_slots", "file", "module_name")

    def __init__(self, file: Path, module_name: str) -> None:
        """Start the execution of `file` with no deferred work."""
        self.file = file
        self.module_name = module_name
        self._deferred: dict[object, Callable[[], None]] = {}
        self._slots: dict[object, Callable[..., Any]] = {}

    def declares(self, obj: object) -> bool:
        """Return whether the class or callable `obj` belongs to the executing file."""
        while isinstance(obj, functools.partial):
            obj = obj.func
        return getattr(obj, "__module__", None) == self.module_name

    def holder(self, slot: object, func: Callable[..., Any]) -> Callable[..., Any]:
        """Return the first callable of this execution under `slot`, `func` if none is.

        A callable of another module takes none, as a helper may import the file back.
        """
        return self._slots.setdefault(slot, func) if self.declares(func) else func

    def defer(self, key: object, settle: Callable[[], None]) -> None:
        """Hold `settle` under `key` until the execution ends or the key is settled."""
        self._deferred[key] = settle

    def settle(self, key: object) -> None:
        """Run the work held under `key` now, once, and nothing when none is held."""
        settle = self._deferred.pop(key, None)
        if settle is not None:
            settle()

    def end(self) -> None:
        """Run the held work in the order it was deferred, past one that raises."""
        with ExitStack() as stack:
            for key in reversed(tuple(self._deferred)):
                stack.callback(self.settle, key)


_loads: ContextVar[tuple[ModuleLoad, ...]] = ContextVar("next_loads", default=())
"""The file executions under way in this context, the innermost last."""


@contextmanager
def loading(file: Path, module_name: str) -> Generator[ModuleLoad]:
    """Mark `file` as executing under `module_name` until the block ends.

    The loader names the file, so what the module creates needs no call stack to own it.
    """
    load = ModuleLoad(file, module_name)
    token = _loads.set((*_loads.get(), load))
    try:
        yield load
    finally:
        _loads.reset(token)
        load.end()


def current_load() -> ModuleLoad | None:
    """Return the innermost file execution under way, `None` outside any."""
    stack = _loads.get()
    return stack[-1] if stack else None


def slot_holder(slot: object, func: Callable[..., Any]) -> Callable[..., Any] | None:
    """Return the callable the running file gave `slot` before `func`, `None` for none.

    A later execution of the file starts over, so its callable replaces the old one.
    """
    load = current_load()
    held = func if load is None else load.holder(slot, func)
    return None if held is func else held


def refuse_repeated(
    role: str, file_path: Path, key: str | None, func: Callable[..., Any]
) -> None:
    """Raise when one execution of `file_path` gives `key` to a second `role` callable.

    The second callable would drop the first, the check of a guard step or row included.
    """
    held = slot_holder((role, file_path, key), func)
    if held is None:
        return
    slot = "with no key" if key is None else f"under the key {key!r}"
    msg = (
        f"{file_path} registers two {role} callables {slot}, "
        f"{callable_name(held)!r} and {callable_name(func)!r}, and a key holds one. "
        "Give each its own key, or merge them into one callable."
    )
    raise ImproperlyConfigured(msg)


def class_file(cls: type) -> str | None:
    """Return the file that declares `cls`, `None` when no module file does.

    Every `page.py`, like every `component.py`, runs under one module name, so while
    such a file executes the load names it.
    """
    load = current_load()
    if load is not None and load.declares(cls):
        return str(load.file)
    found: object = getattr(sys.modules.get(cls.__module__), "__file__", None)
    return found if isinstance(found, str) and found else None


type ClassAddress = tuple[str | None, str, str]
"""The declaring file, the module and the qualified name of a class."""


def class_address(cls: type) -> ClassAddress:
    """Return the identity a re-executed declaration of `cls` registers under."""
    return (class_file(cls), cls.__module__, cls.__qualname__)


def declared_file(
    func: Callable[..., Any],
    registered_from: Path,
    note: Callable[[Path, Path, Callable[..., Any]], None],
) -> Path:
    """Return the file declaring `func`, noting a mismatch with `registered_from`."""
    declared_in = defining_file(func)
    if declared_in != registered_from:
        note(registered_from, declared_in, func)
    return declared_in


def callable_name(obj: object) -> str:
    """Return the name a registration reports for ``obj`` in diagnostics.

    A partial or callable instance has no ``__name__``, so its target stands in.
    """
    if isinstance(obj, functools.partial):
        return callable_name(obj.func)
    name = getattr(obj, "__name__", None)
    return name if isinstance(name, str) else type(obj).__name__


def describe_callable(func: Callable[..., Any]) -> str:
    """Return a human-readable name and source path for `func` in diagnostics."""
    name = callable_name(func)
    filename = code_filename(func)
    return f'"{name}"' if filename is None else f'"{name}" ({filename})'


# Everything an annotation expression may fail with, string hints included.
HINT_ERRORS: tuple[type[Exception], ...] = (
    NameError,
    TypeError,
    AttributeError,
    ValueError,
    SyntaxError,
    KeyError,
    ImportError,
    RecursionError,
)

# From 3.14 `inspect.signature` evaluates annotations unless it is asked for text.
_SOURCE_TEXT: Final[dict[str, Any]] = (
    {"annotation_format": importlib.import_module("annotationlib").Format.STRING}
    if sys.version_info >= (3, 14)
    else {}
)


def signature_of(func: Callable[..., Any]) -> inspect.Signature:
    """Return the signature of `func`, every annotation as source text if one fails.

    It matches what `from __future__ import annotations` leaves on any Python version.
    """
    try:
        return inspect.signature(func)
    except HINT_ERRORS:
        return inspect.signature(func, **_SOURCE_TEXT)


# Plain routines. Anything else, a `__get__`-only descriptor too, has `__call__` read.
_ROUTINE_TYPES = (FunctionType, MethodType, BuiltinFunctionType, MethodWrapperType)

_ASYNC_CODE_FLAGS = inspect.CO_COROUTINE | inspect.CO_ASYNC_GENERATOR


def _routine_flag(routine: object) -> int:
    """Return the async code flag of a routine, or 0 for a sync one."""
    if inspect.iscoroutinefunction(routine):
        return inspect.CO_COROUTINE
    if inspect.isasyncgenfunction(routine):
        return inspect.CO_ASYNC_GENERATOR
    return 0


def _declared_flag(target: object) -> int:
    """Return the async code flag `target` itself or its `__call__` declares.

    A staticmethod or classmethod `__call__` is read raw, so its function decides.
    """
    flag = _routine_flag(target)
    if flag or isinstance(target, _ROUTINE_TYPES) or inspect.isclass(target):
        return flag
    call = inspect.getattr_static(type(target), "__call__", None)
    return _routine_flag(getattr(call, "__func__", call))


def _async_flag(func: object) -> int:
    """Return the async code flag a call to `func` answers with, 0 for a sync call."""
    plain = func.__func__ if type(func) is MethodType else func
    if type(plain) is FunctionType and not plain.__dict__:
        # With no marker and no wrapped layer, the code flags of a bare function decide.
        return plain.__code__.co_flags & _ASYNC_CODE_FLAGS
    seen: set[int] = set()
    target: object = func
    while target is not None and id(target) not in seen:
        seen.add(id(target))
        flag = _declared_flag(target)
        if flag:
            return flag
        if isinstance(target, functools.partial):
            target = target.func
        else:
            target = getattr(target, "__wrapped__", None)
    return 0


def is_async_callable(func: object) -> bool:
    """Return whether calling `func` hands back a coroutine or an async generator.

    It walks partials and `__wrapped__` layers, a sync wrapper passes a coroutine on.
    """
    return bool(_async_flag(func))


def is_coroutine_callable(func: object) -> TypeGuard[Callable[..., Awaitable[object]]]:
    """Return whether calling `func` hands back a coroutine, an async generator not."""
    return _async_flag(func) == inspect.CO_COROUTINE


def refuse_async(func: Callable[..., Any], role: str) -> None:
    """Raise `AsyncCallableError` for an async `func`, naming `role` and its kind."""
    flag = _async_flag(func)
    if flag:
        raise AsyncCallableError(
            role, describe_callable(func), generator=flag == inspect.CO_ASYNC_GENERATOR
        )


class MisattributedContext(NamedTuple):
    """One registration whose callable was declared outside the file running it."""

    registered_from: Path
    declared_in: Path
    name: str


class MisattributionLog:
    """Collect registrations bound to a file other than the one running them."""

    def __init__(self) -> None:
        """Start with no recorded registration."""
        # Keyed by the record, so a module run twice reports once.
        self._records: dict[MisattributedContext, None] = {}

    def record(
        self, registered_from: Path, declared_in: Path, func: Callable[..., Any]
    ) -> None:
        """Record that `func` was bound to `declared_in` while `registered_from` ran."""
        entry = MisattributedContext(
            registered_from=registered_from,
            declared_in=declared_in,
            name=callable_name(func),
        )
        self._records[entry] = None

    def entries(self) -> tuple[MisattributedContext, ...]:
        """Return every recorded registration, in the order first seen."""
        return tuple(self._records)

    def clear(self) -> None:
        """Drop every recorded registration."""
        self._records.clear()


__all__ = [
    "HINT_ERRORS",
    "ClassAddress",
    "DeclaringSite",
    "MisattributedContext",
    "MisattributionLog",
    "ModuleLoad",
    "callable_name",
    "class_address",
    "class_file",
    "code_filename",
    "current_load",
    "declared_file",
    "defining_file",
    "describe_callable",
    "is_async_callable",
    "is_coroutine_callable",
    "loading",
    "refuse_async",
    "refuse_repeated",
    "refused_declaration",
    "registering_file",
    "registering_site",
    "signature_of",
    "slot_holder",
]
