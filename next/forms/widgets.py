"""Form widgets that render through next-component runtime."""

from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, replace
from functools import cached_property, partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, cast, overload, override

from django import forms as django_forms, template
from django.forms import widgets as _django_widgets
from django.forms.models import ModelChoiceIterator
from django.forms.renderers import BaseRenderer
from django.forms.utils import flatatt
from django.http import HttpRequest
from django.utils.safestring import SafeString

from next.components.facade import get_component, render_component
from next.components.manager import components_manager
from next.components.renderers import COMPONENT_PROPS_CONTEXT_KEY
from next.interpolation import interpolation_of, scoped
from next.ports import assets_slot
from next.requests import next_of
from next.seeding import EMPTY_FRAME, RenderFrame, current_ambient_frame
from next.utils import resolve_base_dir

from .errors import UnregisteredComponentError


if TYPE_CHECKING:
    from django.forms.utils import ErrorList

    from next.assets import AssetCollector
    from next.components.info import ComponentInfo


_UNBOUND_ANCHOR_NAME: Final[str] = "<unbound-widget>"


def project_anchor() -> Path:
    """Return the anchor a widget searches from when no render bound one.

    The name is synthetic, because a lookup walks outward from the directory of a file.
    """
    return (resolve_base_dir() or Path.cwd()) / _UNBOUND_ANCHOR_NAME


def _interpolate(
    values: dict[str, Any], own: Callable[[], dict[str, Any]]
) -> dict[str, Any]:
    """Resolve each `{{ expr }}` string of `values` in place against what `own` returns.

    Most fields carry none, so `own` is called for the first one found.
    """
    scope: template.Context | None = None
    for key, item in values.items():
        interpolation = interpolation_of(item) if isinstance(item, str) else None
        if interpolation is None:
            continue
        if scope is None:
            scope = scoped(own())
        values[key] = interpolation.resolve(scope)
    return values


class ComponentWidget(django_forms.Widget):
    """A form widget that renders a registered next-component."""

    _frame: RenderFrame = EMPTY_FRAME
    _errors: "ErrorList | tuple[()]" = ()

    def __init__(
        self,
        component_name: str,
        *,
        attrs: dict[str, Any] | None = None,
        **component_kwargs: object,
    ) -> None:
        """Store the target component name and its extra render kwargs."""
        self.component_name = component_name
        self.extra_kwargs = component_kwargs
        super().__init__(attrs)

    def bind(self, frame: RenderFrame, errors: "ErrorList | None" = None) -> None:
        """Bind `frame`, and `errors` when given, for the next render."""
        self._frame = frame
        if errors is not None:
            self._errors = errors

    def _render_frame(self) -> "tuple[RenderFrame, str | Path]":
        """Return the frame of this render and the anchor it searches from.

        A widget of `empty_form` is built after the bind, so only the ambient one fits.
        """
        if self._frame.template_path is not None:
            return self._frame, self._frame.template_path
        ambient = current_ambient_frame()
        if ambient.template_path is not None:
            return ambient, ambient.template_path
        anchor = project_anchor()
        return replace(ambient, template_path=anchor), anchor

    def _resolve_component(
        self, anchor: "str | Path", request: HttpRequest | None
    ) -> "ComponentInfo | None":
        """Resolve the named component, cached per request when one is bound."""
        cache: dict[tuple[str, str], ComponentInfo] | None = None
        key = (self.component_name, str(anchor))
        if request is not None:
            namespace = next_of(request)
            cache = namespace.component_lookups
            if cache is None:
                cache = namespace.component_lookups = {}
            cached = cache.get(key)
            if cached is not None:
                return cached
        info = get_component(self.component_name, Path(anchor))
        if cache is not None and info is not None:
            cache[key] = info
        return info

    def field_context(
        self, name: str, value: object, attrs: dict[str, Any]
    ) -> dict[str, Any]:
        """Return the names that describe the state of the field to the component.

        `attrs` is resolved, save for the extra call its own `{{ expr }}` strings read.
        """
        del name, attrs
        return {"value": self.format_value(value)}

    def _own_context(
        self, name: str, value: object, attrs: dict[str, Any]
    ) -> dict[str, Any]:
        """Return the names this widget sets, which win over a prop or an attribute."""
        return {
            **self.field_context(name, value, attrs),
            "name": name,
            "errors": self._errors,
        }

    @override
    def render(
        self,
        name: str,
        value: object,
        attrs: dict[str, Any] | None = None,
        renderer: BaseRenderer | None = None,
    ) -> SafeString:
        """Resolve the component within scope and render it to HTML."""
        frame, anchor = self._render_frame()
        info = self._resolve_component(anchor, frame.request)
        if info is None:
            raise UnregisteredComponentError(
                self.component_name,
                anchor,
                components_manager.collect_visible_components(Path(anchor)),
            )
        assets_slot.get().collect_component_assets(info, frame.collector)
        merged = self.build_attrs(self.attrs, attrs or {})
        # Options keep the attributes they are built from, so an expression gets a copy.
        _interpolate(merged, lambda: self._own_context(name, value, merged.copy()))
        own = self._own_context(name, value, merged)
        # Hyphenated keys like aria-invalid alias to underscores unless already taken.
        aliased = {
            k.replace("-", "_"): v
            for k, v in merged.items()
            if "-" in k and k.replace("-", "_") not in merged
        }
        # Shared components read identifier vars, so merged attrs spread to the top.
        context = {
            **merged,
            **aliased,
            **_interpolate(self.extra_kwargs.copy(), lambda: own),
            "attrs": merged,
            **own,
        }
        # A keyless component context must not take over any name set by this widget.
        context[COMPONENT_PROPS_CONTEXT_KEY] = frozenset(context)
        frame.seed(context)
        # render_component returns escaped HTML, so SafeString avoids re-escaping it.
        html = render_component(info, context, request=frame.request)
        return SafeString(html)


class ComponentFileInput(ComponentWidget, django_forms.FileInput):
    """A component drawn as the file control of a `FileField`.

    A file control cannot show an in-flight upload, so only a stored file is `value`.
    """

    @override
    def format_value(self, value: Any) -> Any:
        """Return the stored file when there is one and drop everything else."""
        return value if value and hasattr(type(value), "url") else None


class ComponentCheckboxInput(ComponentWidget, django_forms.CheckboxInput):
    """A component drawn as the single checkbox or switch of a `BooleanField`."""

    @override
    def field_context(
        self, name: str, value: object, attrs: dict[str, Any]
    ) -> dict[str, Any]:
        """Return `value` as a real boolean, whether the box is ticked."""
        return {"value": self.check_test(value)}


@dataclass(frozen=True, slots=True)
class WidgetOption:
    """One option of a choice field as its component draws it."""

    value: str
    label: Any
    selected: bool
    disabled: bool
    id: str
    type: str
    attrs: dict[str, Any]

    @property
    def attrs_html(self) -> SafeString:
        """Return every attribute of the option as escaped HTML."""
        return flatatt(self.attrs)


@dataclass(frozen=True, slots=True)
class WidgetOptionGroup:
    """The options under one group label, `None` for an option outside any group."""

    label: Any
    options: tuple[WidgetOption, ...]


def _widget_option(row: dict[str, Any]) -> WidgetOption:
    """Return the option Django describes by `row`.

    The value is a string, because a template would localize a number it prints.
    """
    attrs = row["attrs"]
    return WidgetOption(
        value=str(row["value"]),
        label=row["label"],
        selected=row["selected"],
        disabled=bool(attrs.get("disabled")),
        id=attrs.get("id", ""),
        type=row["type"],
        attrs=attrs,
    )


class WidgetOptions(Sequence[WidgetOption]):
    """The options of a choice field, built once and only when a template reads them."""

    def __init__(self, optgroups: Callable[[], Iterable[Any]]) -> None:
        """Store the Django `optgroups` call this object puts off."""
        self._optgroups = optgroups

    @cached_property
    def groups(self) -> tuple[WidgetOptionGroup, ...]:
        """Return the options in the groups the field declares."""
        return tuple(
            WidgetOptionGroup(label, tuple(_widget_option(row) for row in rows))
            for label, rows, _index in self._optgroups()
        )

    @cached_property
    def _flat(self) -> tuple[WidgetOption, ...]:
        """Return every option in order, whatever group holds it."""
        return tuple(option for group in self.groups for option in group.options)

    @override
    def __iter__(self) -> Iterator[WidgetOption]:
        """Yield every option in order, whatever group holds it."""
        return iter(self._flat)

    @override
    def __len__(self) -> int:
        """Return how many options the field offers."""
        return len(self._flat)

    @overload
    def __getitem__(self, key: int, /) -> WidgetOption: ...

    @overload
    def __getitem__(self, key: slice, /) -> tuple[WidgetOption, ...]: ...

    @override
    def __getitem__(
        self, key: int | slice, /
    ) -> WidgetOption | tuple[WidgetOption, ...]:
        """Return the option at an index or a slice, so a template filter reads them."""
        return self._flat[key]


class ComponentChoiceWidget(ComponentWidget, _django_widgets.ChoiceWidget):
    """The base that hands a component the options of a choice field.

    It mixes with a Django choice widget, which names the markup the component draws.
    """

    def __init__(
        self,
        component_name: str,
        *,
        attrs: dict[str, Any] | None = None,
        choices: Iterable[Any] | Callable[[], Iterable[Any]] | None = None,
        **component_kwargs: object,
    ) -> None:
        """Store the component and the `choices` of a field that declares none itself.

        Without them a widget such as `NullBooleanSelect` keeps the ones it builds.
        """
        super().__init__(component_name, attrs=attrs, **component_kwargs)
        if choices is not None:
            self.choices = cast("Iterable[Any]", choices)

    @override
    def field_context(
        self, name: str, value: object, attrs: dict[str, Any]
    ) -> dict[str, Any]:
        """Return the chosen value, a list for a multiple choice, and the options."""
        chosen: Any = self.format_value(value)
        options = WidgetOptions(partial(self.optgroups, name, chosen, attrs))
        if isinstance(chosen, list) and not self.allow_multiple_selected:
            chosen = next(iter(chosen), None) or None
        return {"value": chosen, "options": options}


class ComponentSelect(ComponentChoiceWidget, django_forms.Select):
    """A component drawn as the one `<select>` of a choice field."""

    @override
    def use_required_attribute(self, initial: Any) -> bool:
        """Return whether the control is `required`, without a query to learn it.

        Django reads the first option, which holds a value when no empty label exists.
        """
        choices = self.choices
        # An iterator that yields rows its own way may leave the empty label out.
        if (
            isinstance(choices, ModelChoiceIterator)
            and type(choices).__iter__ is ModelChoiceIterator.__iter__
        ):
            return choices.field.empty_label is not None
        return super().use_required_attribute(initial)


class ComponentRadioSelect(ComponentChoiceWidget, django_forms.RadioSelect):
    """A component drawn as the radio group of a choice field."""


class ComponentSelectMultiple(ComponentChoiceWidget, django_forms.SelectMultiple):
    """A component drawn as the one `<select multiple>` of a multiple choice field."""

    @override
    def build_attrs(
        self, base_attrs: dict[str, Any], extra_attrs: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Return the attributes with `multiple`, which Django adds past this render."""
        return {**super().build_attrs(base_attrs, extra_attrs), "multiple": True}


class ComponentCheckboxSelectMultiple(
    ComponentChoiceWidget, django_forms.CheckboxSelectMultiple
):
    """A component drawn as the checkbox group of a multiple choice field."""


def bind_component_widgets(
    form: "django_forms.BaseForm | django_forms.BaseFormSet[django_forms.BaseForm]",
    *,
    template_path: str | Path | None,
    request: HttpRequest | None = None,
    collector: "AssetCollector | None" = None,
    page_module_path: str | Path | None = None,
    action_anchor: str | Path | None = None,
    with_errors: bool = False,
) -> RenderFrame:
    """Inject the render frame and field errors onto ComponentWidgets, and return it.

    The anchor is settled here, so a render reuses the frame instead of copying it.
    """
    frame = RenderFrame(
        template_path=template_path or project_anchor(),
        page_module_path=page_module_path,
        action_anchor=action_anchor,
        request=request,
        collector=collector,
    )
    _bind_frame(form, frame, with_errors=with_errors)
    return frame


def _bind_frame(
    form: "django_forms.BaseForm | django_forms.BaseFormSet[django_forms.BaseForm]",
    frame: RenderFrame,
    *,
    with_errors: bool,
) -> None:
    """Hand `frame` to every ComponentWidget of a form or of a formset member.

    A formset has no `fields` of its own, so each member form is bound instead.
    """
    if isinstance(form, django_forms.BaseFormSet):
        for member in form.forms:
            _bind_frame(member, frame, with_errors=with_errors)
        return
    for field_name, field in form.fields.items():
        widget = getattr(field, "widget", None)
        if not isinstance(widget, ComponentWidget):
            continue
        # Django deep-copies widgets per form instance, so the frame stays per form.
        widget.bind(frame, form[field_name].errors if with_errors else None)


_MISSING = object()


def __getattr__(name: str) -> object:
    """Resolve public `django.forms.widgets` names that next.dj does not override."""
    if not name.startswith("_"):
        value = getattr(_django_widgets, name, _MISSING)
        if value is not _MISSING:
            return value
    msg = f"module {__name__!r} has no attribute {name!r}"
    raise AttributeError(msg)


def __dir__() -> list[str]:
    """List the curated surface plus the public `django.forms.widgets` namespace."""
    django_public = {n for n in dir(_django_widgets) if not n.startswith("_")}
    return sorted(set(__all__) | django_public)


__all__ = [
    "ComponentCheckboxInput",
    "ComponentCheckboxSelectMultiple",
    "ComponentChoiceWidget",
    "ComponentFileInput",
    "ComponentRadioSelect",
    "ComponentSelect",
    "ComponentSelectMultiple",
    "ComponentWidget",
    "WidgetOption",
    "WidgetOptionGroup",
    "WidgetOptions",
    "bind_component_widgets",
    "project_anchor",
]
