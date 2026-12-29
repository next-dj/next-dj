"""The bound form a context holds, and the injection markers of form parameters."""

import inspect
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, get_args, get_origin, override

from django.forms import BaseForm, BaseFormSet

from next.deps import (
    READS_NOTHING,
    ContextReads,
    DDependencyBase,
    RegisteredParameterProvider,
    ResolutionContext,
)
from next.deps.markers import unwrap_annotated


if TYPE_CHECKING:
    from .wizard import FormWizard


# A bound form is a form or a formset, so the context can carry an annotation of either.
_FORM_BASES: tuple[type, ...] = (BaseForm, BaseFormSet)


@dataclass(frozen=True, slots=True)
class BoundForm:
    """The form a submission left bound, as the context holds it under its action.

    `key` names the one of the repeated forms that was sent, and `covered` is what the
    page itself holds under the action, which the others of them still show.
    """

    form: "BaseForm | BaseFormSet[BaseForm]"
    wizard: "FormWizard | None" = None
    key: str | None = None
    covered: object = None

    def over(self, covered: object) -> "BoundForm":
        """Return the form over what the page holds under its action."""
        return replace(self, covered=covered)

    def shown_under(self, key: str | None) -> object:
        """Return what a form rendered under `key` shows, this one if it was sent."""
        return self if self.key in {None, key} else self.covered


class DForm[FormT](DDependencyBase[FormT]):
    """Annotation for injecting a form instance by class.

    A string argument resolves only against names the page module defines or imports.
    """

    __slots__ = ()


def _annotated_form_class(annotation: object) -> type | None:
    """Return the form or formset class an annotation names, past any `Annotated`."""
    annotation = unwrap_annotated(annotation)
    if get_origin(annotation) is DForm:
        args = get_args(annotation)
        marked = args[0] if args else None
        return marked if isinstance(marked, type) else None
    if isinstance(annotation, type) and issubclass(annotation, _FORM_BASES):
        return annotation
    return None


class FormProvider(RegisteredParameterProvider):
    """Inject a `form` instance matching the annotation or the parameter name `form`."""

    priority = 21
    blocking = False

    @override
    def can_handle(self, param: inspect.Parameter, context: ResolutionContext) -> bool:
        """Return True when context carries a form compatible with `param`."""
        form = context.form
        if form is None:
            return False
        if param.name == "form":
            return True
        form_class = _annotated_form_class(param.annotation)
        return form_class is not None and isinstance(form, form_class)

    @override
    def static_can_handle(self, param: inspect.Parameter) -> bool | None:
        """Rule out every annotation no form can inhabit. The rest waits for context.

        Keeps the costliest provider off signatures unrelated to forms, even `form`.
        """
        if param.name == "form":
            return None
        return None if _annotated_form_class(param.annotation) is not None else False

    @override
    def static_reads(self, _param: inspect.Parameter) -> ContextReads:
        """Report that filling the parameter reads nothing of the page context."""
        return READS_NOTHING

    @override
    def resolve(self, _param: inspect.Parameter, context: ResolutionContext) -> object:
        """Return the form instance from context."""
        return context.form


class CleanedDataProvider(RegisteredParameterProvider):
    """Inject merged wizard cleaned data for the parameter named `cleaned_data`."""

    priority = 40
    blocking = False

    @override
    def can_handle(self, param: inspect.Parameter, context: ResolutionContext) -> bool:
        """Return True when context carries cleaned data and the name matches."""
        if param.name != "cleaned_data":
            return False
        return context.cleaned_data is not None

    @override
    def static_can_handle(self, param: inspect.Parameter) -> bool | None:
        """Rule out every other name. A match still needs cleaned data present."""
        return None if param.name == "cleaned_data" else False

    @override
    def static_reads(self, _param: inspect.Parameter) -> ContextReads:
        """Report that filling the parameter reads nothing of the page context."""
        return READS_NOTHING

    @override
    def resolve(self, _param: inspect.Parameter, context: ResolutionContext) -> object:
        """Return the cleaned data mapping from context."""
        return context.cleaned_data


__all__ = ["BoundForm", "CleanedDataProvider", "DForm", "FormProvider"]
