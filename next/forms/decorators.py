"""The @action decorator for named form actions."""

import types
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Final, TypedDict, Unpack, overload

from next.introspect import defining_file
from next.transactions import AtomicMode, AtomicOverride

from .backends import ActionRegistration
from .base import Form, action_options, compute_scope, is_self_registered
from .guards import ActionGuard, build_action_guard, form_guard, joined_guard
from .manager import form_action_manager
from .registration import registration_diagnostics
from .transport import Transport
from .uid import resolved_path


_VALID_SCOPES = ("page", "shared")


class _ActionOptions(TypedDict, total=False):
    """The keyword options `@action` takes besides the action name."""

    form_class: "type[Form] | Callable[..., Any] | None"
    scope: str | None
    login_required: bool
    permission_required: str | Iterable[str] | None
    public: bool
    requires_runtime: bool
    repeatable: bool
    transport: Transport
    atomic: AtomicMode | AtomicOverride | None


_OPTION_NAMES: Final = (
    _ActionOptions.__required_keys__ | _ActionOptions.__optional_keys__
)


def _reject_unknown(options: Mapping[str, object]) -> None:
    """Raise the `TypeError` Python raises for a keyword `@action` does not take."""
    unknown = next((key for key in options if key not in _OPTION_NAMES), None)
    if unknown is not None:
        msg = f"action() got an unexpected keyword argument {unknown!r}"
        raise TypeError(msg)


def _record_class_misuse(cls: type) -> None:
    """Buffer an @action-on-class mistake for the `next.forms.E011` system check."""
    # Recording surfaces the mistake in manage.py check, not by aborting django.setup().
    registration_diagnostics.action_applied_to_class.append(cls.__qualname__)


@dataclass(frozen=True, slots=True)
class _HandlerSpec:
    """Bundle of @action options threaded into one registration."""

    name: str
    options: _ActionOptions
    guard: ActionGuard | None = None


def _register_handler(
    func: Callable[..., Any], file_path: str, spec: _HandlerSpec
) -> None:
    """Validate the scope override and forward one registration to the manager."""
    options = spec.options
    scope, form_class = options.get("scope"), options.get("form_class")
    if scope is not None and scope not in _VALID_SCOPES:
        registration_diagnostics.invalid_action_scope.append(
            (func.__qualname__, str(scope))
        )
        return
    runs = action_options(form_class, options, f"@action {func.__qualname__!r}")
    form_action_manager.register_action(
        ActionRegistration(
            name=spec.name,
            file_path=resolved_path(file_path),
            scope=compute_scope(file_path) if scope is None else scope,
            handler=func,
            form_class=form_class,
            guard=spec.guard,
            public=options.get("public", False),
            requires_runtime=runs.requires_runtime,
            repeatable=runs.repeatable,
            transport=runs.transport,
            atomic=runs.atomic,
        )
    )


@overload
def action[C: Callable[..., Any]](name: C, /) -> C: ...
@overload
def action[C: Callable[..., Any]](
    name: str | None = None,
    *,
    form_class: "type[Form] | Callable[..., Any] | None" = None,
    scope: str | None = None,
    login_required: bool = False,
    permission_required: str | Iterable[str] | None = None,
    public: bool = False,
    requires_runtime: bool = False,
    repeatable: bool = False,
    transport: Transport = "http",
    atomic: AtomicMode | AtomicOverride | None = None,
) -> Callable[[C], C]: ...
def action(
    name: Callable[..., Any] | str | None = None, **options: Unpack[_ActionOptions]
) -> Callable[..., Any]:
    """Register a callable as a named form action, `transport="any"` admits the socket.

    The guards run after origin resolution and before `get_initial` and form binding.
    """
    _reject_unknown(options)
    if isinstance(name, type):
        _record_class_misuse(name)
        return name
    if isinstance(name, types.FunctionType):
        spec = _HandlerSpec(name.__name__, options)
        _register_handler(name, str(defining_file(name)), spec)
        return name
    form_class = options.get("form_class")
    if isinstance(form_class, type) and is_self_registered(form_class):
        msg = (
            f"@action's form_class={form_class.__name__} already registers "
            f"its own endpoint. Set Meta.abstract = True on "
            f"{form_class.__name__}, or move the handler into its on_valid."
        )
        raise TypeError(msg)
    action_name = name if isinstance(name, str) else None
    guard = joined_guard(
        build_action_guard(
            login_required=options.get("login_required", False),
            permission_required=options.get("permission_required"),
        ),
        form_guard(form_class) if isinstance(form_class, type) else None,
    )

    def decorator(func: Callable[..., Any]) -> Callable[..., Any]:
        if isinstance(func, type):
            _record_class_misuse(func)
            return func
        named = action_name if action_name is not None else func.__name__
        spec = _HandlerSpec(named, options, guard)
        _register_handler(func, str(defining_file(func)), spec)
        return func

    return decorator


__all__ = ["action"]
