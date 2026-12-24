"""System checks for the component widget a form field carries."""

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from django.core.checks import CheckMessage
from django.forms import (
    BooleanField,
    CheckboxInput,
    ChoiceField,
    Field,
    FileField,
    HiddenInput,
    ModelMultipleChoiceField,
    MultipleChoiceField,
    MultipleHiddenInput,
    MultiValueField,
    NullBooleanField,
)
from django.forms.widgets import ChoiceWidget

from next.checks import NEXT, register
from next.components.facade import get_component
from next.components.manager import components_manager
from next.forms.codes import (
    W_FORMS_WIDGET_COMPONENT_UNREGISTERED,
    W_FORMS_WIDGET_FIELD_TYPE,
)
from next.forms.widgets import ComponentWidget, project_anchor

from .sources import iter_form_sources


_FRAMEWORKS: Final = frozenset({"django", "next"})
_BINDING_HOOKS: Final = ("value_from_datadict", "field_context")


@dataclass(frozen=True, slots=True)
class _ComponentField:
    """A form field that a component widget renders."""

    label: str
    field: Field
    widget: ComponentWidget
    anchor: Path | None


def _iter_component_fields() -> Iterator[_ComponentField]:
    """Yield every field a component widget renders, once per form that has it."""
    for source in iter_form_sources():
        form_class = source.form_class
        for name, field in getattr(form_class, "base_fields", {}).items():
            if isinstance(field.widget, ComponentWidget):
                yield _ComponentField(
                    f"{form_class.__name__}.{name}", field, field.widget, source.anchor
                )


@register(NEXT)
def check_component_widget_components(
    *args: object, **kwargs: object
) -> list[CheckMessage]:
    """Warn when a component widget names a component that does not resolve."""
    fields = list(_iter_component_fields())
    registered = {
        info.name
        for backend in components_manager.backends
        for info in backend.iter_components()
    }
    reported: set[int] = set()
    messages: list[CheckMessage] = []
    for item in fields:
        name = item.widget.component_name
        # A subclass shares the field object, so an inherited field is reported once.
        if id(item.field) in reported or (item.anchor is None and name in registered):
            continue
        if get_component(name, item.anchor or project_anchor()) is None:
            reported.add(id(item.field))
            messages.append(
                W_FORMS_WIDGET_COMPONENT_UNREGISTERED.emit(
                    f"{type(item.widget).__name__} of {item.label} references "
                    f"component {name!r} that is not registered."
                )
            )
    return messages


def _binds_uploads(widget: ComponentWidget) -> bool:
    return widget.needs_multipart_form


def _binds_posted_data(widget: ComponentWidget) -> bool:
    return not widget.needs_multipart_form


def _binds_nothing(widget: ComponentWidget) -> bool:
    del widget
    return False


def _binds_one_choice(widget: ComponentWidget) -> bool:
    if isinstance(widget, ChoiceWidget):
        return not widget.allow_multiple_selected
    return isinstance(widget, HiddenInput) and not isinstance(
        widget, MultipleHiddenInput
    )


def _binds_many_choices(widget: ComponentWidget) -> bool:
    if isinstance(widget, ChoiceWidget):
        return widget.allow_multiple_selected
    return isinstance(widget, MultipleHiddenInput)


def _binds_boolean(widget: ComponentWidget) -> bool:
    return isinstance(widget, CheckboxInput) or _binds_one_choice(widget)


@dataclass(frozen=True, slots=True)
class _Pairing:
    """What a widget must bind for one family of fields, and what fits."""

    field_type: type[Field] | tuple[type[Field], ...]
    fits: Callable[[ComponentWidget], bool]
    problem: str
    hint: str


# The first match wins, so a field stands before the class it extends.
_PAIRINGS: Final = (
    _Pairing(
        MultiValueField,
        _binds_nothing,
        "No component widget splits a value over several controls.",
        "Use a MultiWidget of Django.",
    ),
    _Pairing(
        FileField,
        _binds_uploads,
        "The widget reads the posted data, where an upload never arrives.",
        "Use ComponentFileInput.",
    ),
    _Pairing(
        (MultipleChoiceField, ModelMultipleChoiceField),
        _binds_many_choices,
        "The widget does not bind the list of values the field takes.",
        "Use ComponentSelectMultiple or ComponentCheckboxSelectMultiple.",
    ),
    _Pairing(
        NullBooleanField,
        _binds_one_choice,
        "The widget cannot tell an unknown value from a false one.",
        "Use ComponentRadioSelect or ComponentSelect with a choice for each state.",
    ),
    _Pairing(
        ChoiceField,
        _binds_one_choice,
        "The widget does not bind one of the options the field offers.",
        "Use ComponentSelect or ComponentRadioSelect.",
    ),
    _Pairing(
        BooleanField,
        _binds_boolean,
        "The widget does not bind a boolean, so a stored False may render as true.",
        "Use ComponentCheckboxInput.",
    ),
    _Pairing(
        Field,
        _binds_posted_data,
        "The widget reads the uploaded files, where the value never arrives.",
        "Use ComponentWidget.",
    ),
)


def _binds_by_itself(widget: ComponentWidget) -> bool:
    """Return whether the project or a package wrote how `widget` binds its value."""
    return any(
        next(
            owner for owner in type(widget).__mro__ if hook in vars(owner)
        ).__module__.partition(".")[0]
        not in _FRAMEWORKS
        for hook in _BINDING_HOOKS
    )


@register(NEXT)
def check_component_widget_field_types(
    *args: object, **kwargs: object
) -> list[CheckMessage]:
    """Warn when a component widget does not bind the kind of value its field takes."""
    reported: set[int] = set()
    messages: list[CheckMessage] = []
    for item in _iter_component_fields():
        # A subclass shares the field object, so an inherited field is reported once.
        if id(item.field) in reported or _binds_by_itself(item.widget):
            continue
        pairing = next(
            row for row in _PAIRINGS if isinstance(item.field, row.field_type)
        )
        if pairing.fits(item.widget):
            continue
        reported.add(id(item.field))
        messages.append(
            W_FORMS_WIDGET_FIELD_TYPE.emit(
                f"{type(item.widget).__name__} is attached to {item.label} which is a "
                f"{type(item.field).__name__}. {pairing.problem}",
                hint=pairing.hint,
            )
        )
    return messages


__all__ = ["check_component_widget_components", "check_component_widget_field_types"]
