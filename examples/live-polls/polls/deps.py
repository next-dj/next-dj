import inspect
from functools import partial
from typing import get_args, get_origin

from django.db.models import Model
from django.shortcuts import get_object_or_404

from next.deps import (
    DDependencyBase,
    ParameterFiller,
    RegisteredParameterProvider,
    ResolutionContext,
)


class DPoll[T](DDependencyBase[T]):
    """Annotate a parameter with ``DPoll[Poll]`` to inject the matching row."""

    __slots__ = ()


def _by_url_id(model_cls: type[Model], context: ResolutionContext) -> Model:
    """Fetch the poll the URL `id` names, or raise `Http404` without one."""
    return get_object_or_404(model_cls, pk=context.url_kwargs.get("id"))


class PollProvider(RegisteredParameterProvider):
    """Resolve ``DPoll[Model]`` parameters by looking up the URL ``id``."""

    def can_handle(self, param: inspect.Parameter, _context: ResolutionContext) -> bool:
        """Defer to the static verdict, which no resolution context changes."""
        return self.static_can_handle(param)

    def static_can_handle(self, param: inspect.Parameter) -> bool:
        """Claim every `DPoll[...]` parameter and rule out the others for good."""
        return get_origin(param.annotation) is DPoll

    def resolve(self, param: inspect.Parameter, context: ResolutionContext) -> object:
        """Fetch the poll matching the URL ``id``, or raise ``Http404``."""
        (model_cls,) = get_args(param.annotation)
        return _by_url_id(model_cls, context)

    def compile_resolve(self, param: inspect.Parameter) -> ParameterFiller:
        """Read the model off the annotation once, leaving the query to the plan."""
        (model_cls,) = get_args(param.annotation)
        return partial(_by_url_id, model_cls)
