import inspect
from functools import partial
from typing import get_args, get_origin

from django.db.models import Model

from next.deps import (
    DDependencyBase,
    ParameterFiller,
    RegisteredParameterProvider,
    ResolutionContext,
    current_resolver,
)

from .cache import get_cached_flag


WRITE_GATE_FLAG = "admin_writes"


class FlagService:
    """Read-only view over the flag cache used by permission hooks."""

    def is_enabled(self, name: str) -> bool:
        """Return True when the named flag exists and is enabled."""
        flag = get_cached_flag(name)
        return bool(flag and flag.enabled)


@current_resolver().dependency("flag_service")
def flag_service() -> FlagService:
    """Resolve the shared `FlagService` for `Depends("flag_service")` parameters."""
    return FlagService()


class DFlag[T](DDependencyBase[T]):
    """Annotate a parameter with `DFlag[Flag]` to inject the matching `Flag`."""

    __slots__ = ()


def _fetch_flag(model_cls: type[Model], context: ResolutionContext) -> object:
    """Return the cached flag named by the URL kwargs or the template context.

    Shared by `resolve` and the compiled filler so the two paths cannot drift apart.
    """
    name = context.url_kwargs.get("name") or context.context_data.get("flag_name")
    if not name:
        msg = "DFlag requires `name` URL kwarg or `flag_name` template context key"
        raise LookupError(msg)
    return get_cached_flag(str(name)) or model_cls(name=str(name), enabled=False)


class FlagProvider(RegisteredParameterProvider):
    """Resolve `DFlag[...]` by name, with a disabled placeholder for a missing flag."""

    def can_handle(self, param: inspect.Parameter, _context: ResolutionContext) -> bool:
        """Defer to the static verdict, which the context never changes."""
        return self.static_can_handle(param)

    def static_can_handle(self, param: inspect.Parameter) -> bool:
        """Settle on the annotation alone, so the plan claims the parameter for good."""
        return get_origin(param.annotation) is DFlag

    def resolve(self, param: inspect.Parameter, context: ResolutionContext) -> object:
        """Return the cached `Flag` for `flag_name`, or a disabled placeholder."""
        (model_cls,) = get_args(param.annotation)
        return _fetch_flag(model_cls, context)

    def compile_resolve(self, param: inspect.Parameter) -> ParameterFiller:
        """Read the model off the annotation once per plan, not once per resolve."""
        (model_cls,) = get_args(param.annotation)
        return partial(_fetch_flag, model_cls)
