from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from django import forms
from django.http import HttpRequest

from next.forms.widgets import (
    ComponentCheckboxInput,
    ComponentRadioSelect,
    ComponentSelect,
    ComponentWidget,
    bind_component_widgets,
)
from next.seeding import RenderFrame
from next.testing import override_component_backends


if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path


_FIELD_TEMPLATE = (
    '<input name="{{ name }}" value="{{ value }}" placeholder="{{ placeholder }}">'
)

_WRAPPED_TEMPLATE = (
    '{% load components %}<label>{% component "field" name=name value=value %}</label>'
)


_CHOICE_TEMPLATES = {
    "radios": (
        "{% for option in options %}"
        '<input type="radio" name="{{ name }}" value="{{ option.value }}"'
        "{{ option.attrs_html }}>{{ option.label }}"
        "{% endfor %}"
    ),
    "select": (
        '<select name="{{ name }}">'
        '{% for group in options.groups %}<optgroup label="{{ group.label }}">'
        "{% for option in group.options %}"
        '<option value="{{ option.value }}"{{ option.attrs_html }}>'
        "{{ option.label }}</option>"
        "{% endfor %}</optgroup>{% endfor %}</select>"
    ),
    "silent": '<input name="{{ name }}" value="{{ value }}">',
    "box": '<input type="checkbox" name="{{ name }}"{% if value %} checked{% endif %}>',
}
_FLAT = [(str(number), f"Option {number}") for number in range(10)]
_GROUPED = [
    (f"Group {group}", [(f"{group}-{row}", f"Row {row}") for row in range(20)])
    for group in range(5)
]


class _MultiFieldForm(forms.Form):
    one = forms.CharField(widget=ComponentWidget("field", placeholder="one"))
    two = forms.CharField(widget=ComponentWidget("field", placeholder="two"))
    three = forms.CharField(widget=ComponentWidget("field", placeholder="three"))
    four = forms.CharField(widget=ComponentWidget("field", placeholder="four"))
    five = forms.CharField(widget=ComponentWidget("field", placeholder="five"))


@pytest.fixture()
def widget_anchor(tmp_path: Path) -> Iterator[Path]:
    """Register a simple `field` component and yield the page anchor path."""
    root = tmp_path / "_components"
    root.mkdir()
    (root / "field.djx").write_text(_FIELD_TEMPLATE)
    with override_component_backends(
        {"DIRS": [str(root)], "COMPONENTS_DIR": "_components"}
    ):
        yield tmp_path / "page.djx"


@pytest.fixture()
def nesting_anchor(tmp_path: Path) -> Iterator[Path]:
    """Register a `wrapped` component calling `field`, and yield the page anchor.

    The registry of `widget_anchor` stays single-entry, so its runs compare to a base.
    """
    root = tmp_path / "_components"
    root.mkdir()
    (root / "field.djx").write_text(_FIELD_TEMPLATE)
    (root / "wrapped.djx").write_text(_WRAPPED_TEMPLATE)
    with override_component_backends(
        {"DIRS": [str(root)], "COMPONENTS_DIR": "_components"}
    ):
        yield tmp_path / "page.djx"


@pytest.fixture()
def choice_anchor(tmp_path: Path) -> Iterator[Path]:
    """Register the choice components in a registry of their own, yield the anchor."""
    root = tmp_path / "_components"
    root.mkdir()
    for name, source in _CHOICE_TEMPLATES.items():
        (root / f"{name}.djx").write_text(source)
    with override_component_backends(
        {"DIRS": [str(root)], "COMPONENTS_DIR": "_components"}
    ):
        yield tmp_path / "page.djx"


class TestBenchComponentWidgetRender:
    @pytest.mark.benchmark(group="forms.widgets")
    def test_render_cold_lookup(self, widget_anchor: Path, benchmark) -> None:
        """Standalone render without a request hits the registry on every call."""
        widget = ComponentWidget("field", placeholder="slug")
        widget._frame = RenderFrame(template_path=widget_anchor)
        benchmark(widget.render, "slug", "value", {"id": "id_slug"})

    @pytest.mark.benchmark(group="forms.widgets")
    def test_render_warm_request_cache(self, widget_anchor: Path, benchmark) -> None:
        """Bound render with a request serves lookups from the per-request cache."""
        widget = ComponentWidget("field", placeholder="slug")
        widget._frame = RenderFrame(template_path=widget_anchor, request=HttpRequest())
        widget.render("slug", "value", {"id": "id_slug"})
        benchmark(widget.render, "slug", "value", {"id": "id_slug"})

    @pytest.mark.benchmark(group="forms.widgets")
    def test_render_nested_component_warm(
        self, nesting_anchor: Path, benchmark
    ) -> None:
        """A widget component composing a nested one pays for the seeded frame."""
        widget = ComponentWidget("wrapped", placeholder="slug")
        widget._frame = RenderFrame(template_path=nesting_anchor, request=HttpRequest())
        widget.render("slug", "value", {"id": "id_slug"})
        benchmark(widget.render, "slug", "value", {"id": "id_slug"})


class TestBenchChoiceComponentRender:
    @pytest.mark.benchmark(group="forms.widgets")
    @pytest.mark.parametrize(
        ("component", "widget_class", "choices", "options"),
        [
            pytest.param("radios", ComponentRadioSelect, _FLAT, 10, id="radio"),
            pytest.param("select", ComponentSelect, _GROUPED, 100, id="grouped-select"),
            pytest.param("silent", ComponentSelect, _GROUPED, 0, id="unread"),
        ],
    )
    def test_render_choice_component(
        self, choice_anchor: Path, benchmark, component, widget_class, choices, options
    ) -> None:
        """A choice component pays for its options only when its template reads them."""
        widget = widget_class(component, choices=choices)
        widget._frame = RenderFrame(template_path=choice_anchor, request=HttpRequest())
        widget.render("plan", "3", {"id": "id_plan"})

        html = benchmark(widget.render, "plan", "3", {"id": "id_plan"})

        assert html.count("Option ") + html.count("Row ") == options

    @pytest.mark.benchmark(group="forms.widgets")
    def test_render_checkbox_component(self, choice_anchor: Path, benchmark) -> None:
        """A checkbox component reads one boolean and no options."""
        widget = ComponentCheckboxInput("box")
        widget._frame = RenderFrame(template_path=choice_anchor, request=HttpRequest())
        widget.render("agree", True, {"id": "id_agree"})

        html = benchmark(widget.render, "agree", True, {"id": "id_agree"})

        assert html.endswith(" checked>")


class TestBenchBindComponentWidgets:
    @pytest.mark.benchmark(group="forms.widgets")
    def test_bind_multi_field_form(self, widget_anchor: Path, benchmark) -> None:
        """Inject scope path, request, and errors across five component widgets."""
        form = _MultiFieldForm(data={})

        def run() -> None:
            bind_component_widgets(
                form,
                template_path=widget_anchor,
                request=HttpRequest(),
                with_errors=True,
            )

        benchmark(run)
