import inspect
from functools import partial
from typing import get_args, get_origin

from django.db.models import Model
from django.http import Http404

from next.deps import (
    DDependencyBase,
    ParameterFiller,
    RegisteredParameterProvider,
    ResolutionContext,
)


class DBySlug[T](DDependencyBase[T]):
    """Annotate a parameter with `DBySlug[Model]` to inject the row the URL names."""

    __slots__ = ()


def _by_url_slug(model_cls: type[Model], context: ResolutionContext) -> Model:
    """Fetch the row named by the URL `slug`, or raise `Http404`.

    A URL that captures no slug is a 404 too, since a form origin is client input.
    """
    slug = context.url_kwargs.get("slug")
    if slug is None:
        raise Http404
    try:
        return model_cls.objects.get(slug=str(slug))
    except model_cls.DoesNotExist as exc:
        raise Http404 from exc


class SlugRowProvider(RegisteredParameterProvider):
    """Resolve `DBySlug[Model]` parameters by looking up the URL `slug`."""

    def can_handle(self, param: inspect.Parameter, _context: ResolutionContext) -> bool:
        """Defer to the static verdict, which no resolution context changes."""
        return self.static_can_handle(param)

    def static_can_handle(self, param: inspect.Parameter) -> bool:
        """Claim every `DBySlug[...]` parameter and rule out the others for good."""
        return get_origin(param.annotation) is DBySlug

    def resolve(self, param: inspect.Parameter, context: ResolutionContext) -> object:
        """Fetch the model row matching the URL `slug`, or raise `Http404`."""
        (model_cls,) = get_args(param.annotation)
        return _by_url_slug(model_cls, context)

    def compile_resolve(self, param: inspect.Parameter) -> ParameterFiller:
        """Read the model off the annotation once, leaving the query to the plan."""
        (model_cls,) = get_args(param.annotation)
        return partial(_by_url_slug, model_cls)
