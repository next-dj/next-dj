from collections.abc import Callable, Generator
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar
from unittest import mock

import pytest
from django import forms as django_forms
from django.contrib.auth.models import Group
from django.core.checks import CheckMessage, Warning as DjangoWarning
from django.core.files.uploadedfile import SimpleUploadedFile
from django.forms import formset_factory
from django.http import HttpRequest, HttpResponse
from django.utils.datastructures import MultiValueDict
from django.utils.safestring import SafeString

from next.assets import AssetCollector
from next.components.backends import ComponentsBackend
from next.components.facade import get_component
from next.components.sources import get_components_manager
from next.forms import Form
from next.forms.backends import ActionRegistration, FormActionBackend
from next.forms.checks import (
    check_component_widget_components,
    check_component_widget_field_types,
)
from next.forms.errors import UnregisteredComponentError
from next.forms.manager import form_action_manager
from next.forms.serializers import field_spec
from next.forms.widgets import (
    ComponentCheckboxInput,
    ComponentCheckboxSelectMultiple,
    ComponentFileInput,
    ComponentRadioSelect,
    ComponentSelect,
    ComponentSelectMultiple,
    ComponentWidget,
    bind_component_widgets,
    project_anchor,
)
from next.forms.wizard import FormWizard
from next.pages.loaders import load_page_module
from next.requests import next_of
from next.seeding import RenderFrame
from next.testing import override_component_backends, override_next_settings
from tests.support import default_page_router_config, write_page
from tests.support.components import component_info, components_config, serve_components
from tests.support.forms import echo_form, register_page_action, serve_form_backends


_ECHO_TEMPLATE = (
    "<div>"
    "name={{ name }} "
    "value={{ value }} "
    "placeholder={{ placeholder }} "
    "rows={{ rows }} "
    "id={{ id }} "
    "required={{ required }} "
    "data-x={{ data_x }} "
    "aria-invalid={{ aria_invalid }} "
    "aria-describedby={{ aria_describedby }} "
    "raw-attrs={{ attrs }} "
    "errors={{ errors|join:',' }}"
    "</div>"
)


@pytest.fixture()
def echo_component(tmp_path: Path) -> Generator[Path, None, None]:
    """Register an `echo` component that prints context vars, yield the anchor path."""
    with serve_components(tmp_path, {"echo": _ECHO_TEMPLATE}) as page:
        yield page


@pytest.fixture()
def echo_box_component(tmp_path: Path) -> Generator[Path, None, None]:
    """Register a composite `echo_box` component with a co-located component.css."""
    root = tmp_path / "_components"
    comp_dir = root / "echo_box"
    comp_dir.mkdir(parents=True)
    (comp_dir / "component.djx").write_text("<div>name={{ name }}</div>")
    (comp_dir / "component.css").write_text(".echo-box {}")

    with override_component_backends(components_config(root)):
        yield tmp_path / "page.djx"


class _StoredFile:
    url = "/media/doc.txt"

    def __str__(self) -> str:
        return "doc.txt"


class _ComponentUploadForm(django_forms.Form):
    doc = django_forms.FileField(widget=ComponentFileInput("echo"))


def _upload(name: str = "doc.txt") -> SimpleUploadedFile:
    return SimpleUploadedFile(name, b"hello")


class _ClearableComponentFileInput(ComponentWidget, django_forms.ClearableFileInput):
    pass


class _MultipleComponentFileInput(ComponentFileInput):
    allow_multiple_selected = True


class _HiddenComponentWidget(ComponentWidget, django_forms.HiddenInput):
    pass


class _MultipleHiddenComponentWidget(ComponentWidget, django_forms.MultipleHiddenInput):
    pass


_ONE_CHOICE = {ComponentSelect, ComponentRadioSelect, _HiddenComponentWidget}
_MANY_CHOICES = {
    ComponentSelectMultiple,
    ComponentCheckboxSelectMultiple,
    _MultipleHiddenComponentWidget,
}
_ONE_VALUE = _ONE_CHOICE | {ComponentWidget}
_POSTED = _ONE_VALUE | _MANY_CHOICES | {ComponentCheckboxInput}
_PAIRED_WIDGETS = sorted(
    _POSTED | {ComponentFileInput}, key=lambda widget_class: widget_class.__name__
)
_HINT_ONE = "Use ComponentSelect or ComponentRadioSelect."
_HINT_MANY = "Use ComponentSelectMultiple or ComponentCheckboxSelectMultiple."


class TestComponentWidgetInit:
    """`ComponentWidget.__init__` stores name and extra render kwargs."""

    def test_stores_component_name_and_kwargs(self) -> None:
        widget = ComponentWidget("input", placeholder="URL slug", rows=12)
        assert widget.component_name == "input"
        assert widget.extra_kwargs == {"placeholder": "URL slug", "rows": 12}

    def test_no_kwargs_yields_empty_extra(self) -> None:
        widget = ComponentWidget("input")
        assert widget.extra_kwargs == {}

    def test_constructor_attrs_stored_on_widget(self) -> None:
        widget = ComponentWidget("input", attrs={"data-x": "1"})
        assert widget.attrs == {"data-x": "1"}

    def test_constructor_attrs_excluded_from_extra_kwargs(self) -> None:
        widget = ComponentWidget("input", attrs={"data-x": "1"}, placeholder="p")
        assert "attrs" not in widget.extra_kwargs
        assert widget.extra_kwargs == {"placeholder": "p"}


class TestComponentWidgetRender:
    """`ComponentWidget.render` resolves and renders the named component."""

    def test_returns_safestring_with_context_values(self, echo_component: Path) -> None:
        widget = ComponentWidget("echo", placeholder="URL slug", rows=12)
        widget._frame = RenderFrame(template_path=echo_component)
        html = widget.render("slug", "hello", attrs={"id": "id_slug", "required": True})
        assert isinstance(html, SafeString)
        assert "name=slug" in html
        assert "value=hello" in html

    def test_spreads_extra_kwargs_into_context(self, echo_component: Path) -> None:
        widget = ComponentWidget("echo", placeholder="URL slug", rows=12)
        widget._frame = RenderFrame(template_path=echo_component)
        html = widget.render("slug", "v", attrs={})
        assert "placeholder=URL slug" in html
        assert "rows=12" in html

    def test_spreads_attrs_to_top_level(self, echo_component: Path) -> None:
        widget = ComponentWidget("echo")
        widget._frame = RenderFrame(template_path=echo_component)
        html = widget.render("slug", "v", attrs={"id": "id_slug", "required": True})
        assert "id=id_slug" in html
        assert "required=True" in html

    def test_interpolates_kwargs_and_attrs_against_the_widget_scope(
        self, echo_component: Path
    ) -> None:
        widget = ComponentWidget(
            "echo", placeholder="Enter {{ name|upper }}", rows="{{ value }}"
        )
        widget._frame = RenderFrame(template_path=echo_component)
        html = widget.render("slug", "12", attrs={"aria-label": "{{ name }} field"})
        assert "placeholder=Enter SLUG" in html
        assert "rows=12" in html
        assert "slug field" in html

    def test_leaves_plain_and_non_string_values_alone(
        self, echo_component: Path
    ) -> None:
        widget = ComponentWidget("echo", placeholder="plain", rows=3)
        widget._frame = RenderFrame(template_path=echo_component)
        html = widget.render("slug", "v", attrs={})
        assert "placeholder=plain" in html
        assert "rows=3" in html

    def test_errors_default_to_empty(self, echo_component: Path) -> None:
        widget = ComponentWidget("echo")
        widget._frame = RenderFrame(template_path=echo_component)
        html = widget.render("slug", "v", attrs={})
        assert "errors=" in html

    def test_injected_errors_reach_context(self, echo_component: Path) -> None:
        widget = ComponentWidget("echo")
        widget._frame = RenderFrame(template_path=echo_component)
        widget._errors = ["bad value"]
        html = widget.render("slug", "v", attrs={})
        assert "errors=bad value" in html

    def test_base_dir_fallback_without_template_path(
        self, echo_component: Path
    ) -> None:
        # No frame bound: render falls back to BASE_DIR and the global echo root.
        widget = ComponentWidget("echo")
        html = widget.render("slug", "v", attrs={})
        assert "name=slug" in html

    def test_working_directory_fallback_without_a_project_root(
        self, echo_component: Path
    ) -> None:
        """A project naming no BASE_DIR still hands the lookup an anchor."""
        widget = ComponentWidget("echo")

        with mock.patch("next.forms.widgets.resolve_base_dir", return_value=None):
            html = widget.render("slug", "v", attrs={})

        assert "name=slug" in html

    def test_the_fallback_anchor_is_a_file_inside_the_project_root(
        self, settings, tmp_path: Path
    ) -> None:
        """A lookup walks outward from a directory, so the anchor names a file."""
        settings.BASE_DIR = str(tmp_path)

        assert project_anchor().parent == tmp_path

    def test_unregistered_component_raises_lookup_error(
        self, echo_component: Path
    ) -> None:
        widget = ComponentWidget("does_not_exist")
        widget._frame = RenderFrame(template_path=echo_component)
        with pytest.raises(LookupError, match="is not registered") as excinfo:
            widget.render("slug", "v", attrs=None)
        message = str(excinfo.value)
        assert f"Searched from {echo_component}" in message
        assert "_components" in message
        assert "Closest matches" not in message

    def test_unregistered_component_error_suggests_close_matches(
        self, echo_component: Path
    ) -> None:
        widget = ComponentWidget("eco")
        widget._frame = RenderFrame(template_path=echo_component)
        with pytest.raises(LookupError, match="Closest matches") as excinfo:
            widget.render("slug", "v", attrs=None)
        assert "'echo'" in str(excinfo.value)


class TestComponentWidgetRequestCache:
    """`render` caches component lookups on the bound request."""

    def test_repeat_render_hits_request_cache(self, echo_component: Path) -> None:
        widget = ComponentWidget("echo")
        widget._frame = RenderFrame(template_path=echo_component, request=HttpRequest())
        with mock.patch(
            "next.forms.widgets.get_component", wraps=get_component
        ) as lookup:
            widget.render("slug", "a", attrs={})
            widget.render("slug", "b", attrs={})
        assert lookup.call_count == 1
        cache = next_of(widget._frame.request).component_lookups
        assert ("echo", str(echo_component)) in cache

    def test_render_without_request_skips_cache(self, echo_component: Path) -> None:
        widget = ComponentWidget("echo")
        widget._frame = RenderFrame(template_path=echo_component)
        with mock.patch(
            "next.forms.widgets.get_component", wraps=get_component
        ) as lookup:
            widget.render("slug", "a", attrs={})
            widget.render("slug", "b", attrs={})
        assert lookup.call_count == 2

    def test_unresolved_component_is_not_cached(self, echo_component: Path) -> None:
        widget = ComponentWidget("does_not_exist")
        widget._frame = RenderFrame(template_path=echo_component, request=HttpRequest())
        with pytest.raises(UnregisteredComponentError, match="is not registered"):
            widget.render("slug", "v", attrs={})
        cache = next_of(widget._frame.request).component_lookups
        assert cache == {}


_GUARD_TEMPLATE = "<div>name={{ name }} value={{ value }} hint={{ hint }}</div>"


def _write_guarded_component(root: Path, returned: str) -> None:
    """Write a `guarded` component whose keyless context returns `returned`."""
    comp_dir = root / "guarded"
    comp_dir.mkdir(parents=True)
    (comp_dir / "component.djx").write_text(_GUARD_TEMPLATE)
    (comp_dir / "component.py").write_text(
        "from next.components import component\n\n\n"
        "@component.context\n"
        "def extra():\n"
        f"    return {returned}\n"
    )


class TestComponentWidgetPropGuard:
    """A keyless `@component.context` may not take over a name the widget supplies."""

    @pytest.mark.parametrize("prop", ["attrs", "errors", "name", "value"])
    def test_widget_supplied_name_raises(self, tmp_path: Path, prop: str) -> None:
        root = tmp_path / "_components"
        _write_guarded_component(root, f'{{"{prop}": "HIJACKED"}}')
        widget = ComponentWidget("guarded")
        widget._frame = RenderFrame(template_path=tmp_path / "page.djx")
        with (
            override_component_backends(components_config(root)),
            pytest.raises(ValueError, match=f"context returns '{prop}'"),
        ):
            widget.render("slug", "bound", attrs={})

    def test_extra_kwarg_name_raises(self, tmp_path: Path) -> None:
        root = tmp_path / "_components"
        _write_guarded_component(root, '{"placeholder": "HIJACKED"}')
        widget = ComponentWidget("guarded", placeholder="URL slug")
        widget._frame = RenderFrame(template_path=tmp_path / "page.djx")
        with (
            override_component_backends(components_config(root)),
            pytest.raises(ValueError, match="context returns 'placeholder'"),
        ):
            widget.render("slug", "bound", attrs={})

    def test_rendered_attr_name_raises(self, tmp_path: Path) -> None:
        root = tmp_path / "_components"
        _write_guarded_component(root, '{"id": "HIJACKED"}')
        widget = ComponentWidget("guarded")
        widget._frame = RenderFrame(template_path=tmp_path / "page.djx")
        with (
            override_component_backends(components_config(root)),
            pytest.raises(ValueError, match="context returns 'id'"),
        ):
            widget.render("slug", "bound", attrs={"id": "id_slug"})

    def test_unrelated_key_merges(self, tmp_path: Path) -> None:
        root = tmp_path / "_components"
        _write_guarded_component(root, '{"hint": "merged"}')
        widget = ComponentWidget("guarded")
        widget._frame = RenderFrame(template_path=tmp_path / "page.djx")
        with override_component_backends(components_config(root)):
            html = widget.render("slug", "bound", attrs={})
        assert "hint=merged" in html
        assert "value=bound" in html

    def test_bound_form_value_is_not_replaced(self, tmp_path: Path) -> None:
        root = tmp_path / "_components"
        _write_guarded_component(root, '{"value": "HIJACKED", "name": "HIJACKED"}')
        widget = ComponentWidget("guarded")
        form_class = echo_form(widget)
        with override_component_backends(components_config(root)):
            form = form_class(data={"field": "bound"})
            bind_component_widgets(form, template_path=tmp_path / "page.djx")
            with pytest.raises(ValueError, match="returns 'name', 'value'"):
                str(form["field"])


class TestComponentWidgetConstructorAttrs:
    """Constructor `attrs=` merge into render output, render-time attrs win."""

    def test_constructor_attrs_reach_context(self, echo_component: Path) -> None:
        widget = ComponentWidget("echo", attrs={"data-x": "1"})
        widget._frame = RenderFrame(template_path=echo_component)
        html = widget.render("slug", "v", attrs={})
        assert "data-x=1" in html

    def test_render_attrs_override_constructor_on_collision(
        self, echo_component: Path
    ) -> None:
        widget = ComponentWidget("echo", attrs={"data-x": "ctor"})
        widget._frame = RenderFrame(template_path=echo_component)
        html = widget.render("slug", "v", attrs={"data-x": "render"})
        assert "data-x=render" in html
        assert "data-x=ctor" not in html

    def test_constructor_and_render_attrs_both_present(
        self, echo_component: Path
    ) -> None:
        widget = ComponentWidget("echo", attrs={"data-x": "1"})
        widget._frame = RenderFrame(template_path=echo_component)
        html = widget.render("slug", "v", attrs={"id": "id_slug"})
        assert "data-x=1" in html
        assert "id=id_slug" in html

    def test_render_leaves_the_constructor_values_as_written(
        self, echo_component: Path
    ) -> None:
        widget = ComponentWidget(
            "echo", attrs={"data-x": "{{ name }}"}, placeholder="{{ name }}"
        )
        widget._frame = RenderFrame(template_path=echo_component)

        assert "data-x=slug" in widget.render("slug", "v")
        assert "data-x=title" in widget.render("title", "v")
        assert widget.extra_kwargs == {"placeholder": "{{ name }}"}

    def test_scope_is_built_only_for_an_expression(self, echo_component: Path) -> None:
        widget = ComponentWidget("echo", attrs={"data-x": "1"}, placeholder="plain")
        widget._frame = RenderFrame(template_path=echo_component)

        with mock.patch("next.forms.widgets.scoped") as scoped:
            widget.render("slug", "v", attrs={"id": "id_slug"})

        scoped.assert_not_called()


class TestComponentWidgetAriaAliases:
    """Hyphenated attr keys are aliased to underscore template vars."""

    def test_hyphenated_keys_aliased_to_underscore_vars(
        self, echo_component: Path
    ) -> None:
        widget = ComponentWidget("echo")
        widget._frame = RenderFrame(template_path=echo_component)
        html = widget.render(
            "slug",
            "v",
            attrs={"aria-invalid": "true", "aria-describedby": "id_foo_error"},
        )
        assert "aria-invalid=true" in html
        assert "aria-describedby=id_foo_error" in html

    def test_raw_attrs_mapping_keeps_hyphenated_originals(
        self, echo_component: Path
    ) -> None:
        widget = ComponentWidget("echo")
        widget._frame = RenderFrame(template_path=echo_component)
        html = widget.render("slug", "v", attrs={"aria-invalid": "true"})
        assert "&#x27;aria-invalid&#x27;: &#x27;true&#x27;" in html

    def test_underscore_form_present_blocks_alias(self, echo_component: Path) -> None:
        # data_x already exists, so the data-x value must not overwrite it.
        widget = ComponentWidget("echo")
        widget._frame = RenderFrame(template_path=echo_component)
        html = widget.render(
            "slug", "v", attrs={"data-x": "hyphen", "data_x": "underscore"}
        )
        assert "data-x=underscore" in html


class TestComponentWidgetFormatValue:
    """`render` runs value through the inherited `format_value`."""

    def test_non_string_value_formatted_to_string(self, echo_component: Path) -> None:
        widget = ComponentWidget("echo")
        widget._frame = RenderFrame(template_path=echo_component)
        html = widget.render("when", date(2024, 1, 2), attrs={})
        assert "value=2024-01-02" in html

    def test_int_value_formatted_to_string(self, echo_component: Path) -> None:
        widget = ComponentWidget("echo")
        widget._frame = RenderFrame(template_path=echo_component)
        html = widget.render("count", 7, attrs={})
        assert "value=7" in html

    def test_empty_value_becomes_none(self, echo_component: Path) -> None:
        widget = ComponentWidget("echo")
        widget._frame = RenderFrame(template_path=echo_component)
        html = widget.render("slug", "", attrs={})
        assert "value=None" in html


class TestComponentFileInput:
    """`ComponentFileInput` reads uploads from files and shows only stored ones."""

    def test_needs_multipart_form(self) -> None:
        assert ComponentFileInput("echo").needs_multipart_form is True
        assert _ComponentUploadForm().is_multipart() is True

    def test_input_type_is_file(self) -> None:
        assert ComponentFileInput("echo").input_type == "file"
        assert field_spec(_ComponentUploadForm()["doc"]).input_type == "file"

    def test_image_field_adds_accept_attr(self) -> None:
        field = django_forms.ImageField(widget=ComponentFileInput("echo"))
        assert field.widget.attrs == {"accept": "image/*"}

    def test_multiple_attr_raises_without_opt_in(self) -> None:
        with pytest.raises(ValueError, match="multiple files"):
            ComponentFileInput("echo", attrs={"multiple": True})

    def test_multiple_opt_in_reads_every_upload(self) -> None:
        widget = _MultipleComponentFileInput("echo")
        uploads = [_upload("a.txt"), _upload("b.txt")]
        files = MultiValueDict({"doc": uploads})
        assert widget.attrs == {"multiple": True}
        assert widget.value_from_datadict({}, files, "doc") == uploads

    def test_bound_form_takes_upload_from_files(self) -> None:
        upload = _upload()
        form = _ComponentUploadForm(
            data={"doc": "posted-name.txt"}, files=MultiValueDict({"doc": [upload]})
        )
        assert form.is_valid()
        assert form.cleaned_data["doc"] is upload

    def test_value_from_datadict_ignores_posted_data(self) -> None:
        widget = ComponentFileInput("echo")
        assert (
            widget.value_from_datadict({"doc": "posted"}, MultiValueDict(), "doc")
            is None
        )

    def test_value_omitted_when_name_absent_from_files(self) -> None:
        widget = ComponentFileInput("echo")
        assert widget.value_omitted_from_data(
            {"doc": "posted"}, MultiValueDict(), "doc"
        )

    def test_value_present_when_name_in_files(self) -> None:
        widget = ComponentFileInput("echo")
        files = MultiValueDict({"doc": [_upload()]})
        assert widget.value_omitted_from_data({}, files, "doc") is False

    def test_format_value_passes_stored_file_through(self) -> None:
        stored = _StoredFile()
        assert ComponentFileInput("echo").format_value(stored) is stored

    def test_format_value_drops_in_flight_upload(self) -> None:
        assert ComponentFileInput("echo").format_value(_upload()) is None

    @pytest.mark.parametrize("value", [None, ""])
    def test_format_value_drops_empty_values(self, value: object) -> None:
        assert ComponentFileInput("echo").format_value(value) is None

    def test_use_required_attribute_without_stored_file(self) -> None:
        assert ComponentFileInput("echo").use_required_attribute(None) is True

    def test_use_required_attribute_with_stored_file(self) -> None:
        assert ComponentFileInput("echo").use_required_attribute(_StoredFile()) is False

    def test_bound_field_drops_required_once_stored(self) -> None:
        empty = _ComponentUploadForm()
        stored = _ComponentUploadForm(initial={"doc": _StoredFile()})
        assert empty["doc"].build_widget_attrs({}) == {"required": True}
        assert stored["doc"].build_widget_attrs({}) == {}

    def test_render_passes_stored_file_as_value(self, echo_component: Path) -> None:
        widget = ComponentFileInput("echo")
        widget._frame = RenderFrame(template_path=echo_component)
        html = widget.render("doc", _StoredFile(), attrs={"id": "id_doc"})
        assert isinstance(html, SafeString)
        assert "name=doc" in html
        assert "value=doc.txt" in html
        assert "id=id_doc" in html

    def test_render_drops_in_flight_upload(self, echo_component: Path) -> None:
        widget = ComponentFileInput("echo")
        widget._frame = RenderFrame(template_path=echo_component)
        html = widget.render("doc", _upload(), attrs={})
        assert "value=None" in html


class TestComponentWidgetAssetCollection:
    """`render` discovers co-located component assets when a collector is bound."""

    def _render_with_collector(
        self, component_name: str, anchor: Path, collector: AssetCollector | None
    ) -> None:
        widget = ComponentWidget(component_name)
        widget._frame = RenderFrame(template_path=anchor, collector=collector)
        with mock.patch(
            "next.assets.backends.staticfiles_storage.url",
            return_value="/static/next/components/echo_box.css",
        ):
            widget.render("slug", "v", attrs={})

    def test_composite_component_collects_assets(
        self, echo_box_component: Path
    ) -> None:
        collector = AssetCollector()
        self._render_with_collector("echo_box", echo_box_component, collector)
        style_urls = [a.url for a in collector.assets_in_slot("styles")]
        assert "/static/next/components/echo_box.css" in style_urls

    def test_simple_component_collects_nothing(self, echo_component: Path) -> None:
        collector = AssetCollector()
        self._render_with_collector("echo", echo_component, collector)
        assert collector.assets_in_slot("styles") == ()
        assert collector.assets_in_slot("scripts") == ()

    def test_no_collector_does_not_collect(self, echo_box_component: Path) -> None:
        # No collector on the frame: render is a no-op for asset discovery.
        widget = ComponentWidget("echo_box")
        widget._frame = RenderFrame(template_path=echo_box_component)
        html = widget.render("slug", "v", attrs={})
        assert "name=slug" in html


class TestBindComponentWidgets:
    """`bind_component_widgets` injects scope path, request, and errors."""

    def test_sets_template_path_and_request(self, echo_component: Path) -> None:
        widget = ComponentWidget("echo")
        form = echo_form(widget)()
        request = object()
        bind_component_widgets(form, template_path=echo_component, request=request)
        bound_widget = form.fields["field"].widget
        assert bound_widget._frame.template_path == echo_component
        assert bound_widget._frame.request is request

    def test_sets_asset_collector(self, echo_component: Path) -> None:
        widget = ComponentWidget("echo")
        form = echo_form(widget)()
        collector = AssetCollector()
        bind_component_widgets(form, template_path=echo_component, collector=collector)
        bound_widget = form.fields["field"].widget
        assert bound_widget._frame.collector is collector

    def test_collector_defaults_to_none(self, echo_component: Path) -> None:
        widget = ComponentWidget("echo")
        form = echo_form(widget)()
        bind_component_widgets(form, template_path=echo_component)
        bound_widget = form.fields["field"].widget
        assert bound_widget._frame.collector is None

    def test_with_errors_sets_field_errors(self, echo_component: Path) -> None:
        widget = ComponentWidget("echo")
        # Bound but invalid: a required field left blank yields non-empty errors.
        form = echo_form(widget)(data={"field": ""})
        bind_component_widgets(form, template_path=echo_component, with_errors=True)
        bound_widget = form.fields["field"].widget
        assert bound_widget._errors == form["field"].errors
        assert list(bound_widget._errors)

    def test_without_errors_keeps_empty_default(self, echo_component: Path) -> None:
        widget = ComponentWidget("echo")
        form = echo_form(widget)(data={"field": ""})
        bind_component_widgets(form, template_path=echo_component, with_errors=False)
        bound_widget = form.fields["field"].widget
        assert bound_widget._errors == ()

    def test_skips_non_component_widgets(self, echo_component: Path) -> None:
        class _MixedForm(django_forms.Form):
            plain = django_forms.CharField(widget=django_forms.TextInput())
            comp = django_forms.CharField(widget=ComponentWidget("echo"))

        form = _MixedForm()
        bind_component_widgets(form, template_path=echo_component)
        plain_widget = form.fields["plain"].widget
        comp_widget = form.fields["comp"].widget
        assert not hasattr(plain_widget, "_frame")
        assert comp_widget._frame.template_path == echo_component

    def test_formset_binds_each_member_form(self, echo_component: Path) -> None:
        formset_class = formset_factory(echo_form(ComponentWidget("echo")), extra=2)
        formset = formset_class()
        request = object()
        collector = AssetCollector()
        bind_component_widgets(
            formset, template_path=echo_component, request=request, collector=collector
        )
        assert len(formset.forms) == 2
        for member in formset.forms:
            bound_widget = member.fields["field"].widget
            assert bound_widget._frame.template_path == echo_component
            assert bound_widget._frame.request is request
            assert bound_widget._frame.collector is collector

    def test_formset_with_errors_binds_member_errors(
        self, echo_component: Path
    ) -> None:
        formset_class = formset_factory(echo_form(ComponentWidget("echo")), extra=0)
        formset = formset_class(
            data={
                "form-TOTAL_FORMS": "1",
                "form-INITIAL_FORMS": "1",
                "form-0-field": "",
            }
        )
        bind_component_widgets(formset, template_path=echo_component, with_errors=True)
        bound_widget = formset.forms[0].fields["field"].widget
        assert list(bound_widget._errors)


class TestCheckComponentWidgetComponents:
    """`check_component_widget_components` emits next.forms.W002 for unresolved ones."""

    def test_missing_component_yields_a_warning(self, echo_component: Path) -> None:
        class _MissingForm(django_forms.Form):
            field = django_forms.CharField(widget=ComponentWidget("nope"))

        register_page_action("missing_form", _MissingForm, str(echo_component))
        warnings = check_component_widget_components()
        assert len(warnings) == 1
        assert isinstance(warnings[0], DjangoWarning)
        assert warnings[0].id == "next.forms.W002"
        assert "nope" in warnings[0].msg

    def test_resolved_component_yields_no_warning(self, echo_component: Path) -> None:
        class _OkForm(django_forms.Form):
            field = django_forms.CharField(widget=ComponentWidget("echo"))

        register_page_action("ok_form", _OkForm, str(echo_component))
        assert check_component_widget_components() == []

    def test_every_field_naming_a_missing_component_is_named(
        self, echo_component: Path
    ) -> None:
        class _TwoFieldForm(django_forms.Form):
            one = django_forms.CharField(widget=ComponentWidget("nope"))
            two = django_forms.CharField(widget=ComponentWidget("nope"))

        register_page_action("two_field_form", _TwoFieldForm, str(echo_component))
        warnings = check_component_widget_components()
        assert [warning.msg.split(" references")[0] for warning in warnings] == [
            "ComponentWidget of _TwoFieldForm.one",
            "ComponentWidget of _TwoFieldForm.two",
        ]

    def test_field_of_two_heirs_is_reported_once(self, echo_component: Path) -> None:
        class _BaseForm(django_forms.Form):
            field = django_forms.CharField(widget=ComponentWidget("nope"))

        for name in ("one_form", "two_form"):
            heir = type(name, (_BaseForm,), {})
            register_page_action(name, heir, str(echo_component))
        warnings = check_component_widget_components()
        assert [warning.id for warning in warnings] == ["next.forms.W002"]

    @pytest.mark.parametrize(
        ("scope", "file_name", "expected"),
        [
            pytest.param("shared", "forms.py", [], id="shared"),
            pytest.param("page", "component.py", [], id="component"),
            pytest.param("page", None, [], id="no-file"),
            pytest.param("page", "page.py", ["next.forms.W002"], id="page"),
        ],
    )
    @pytest.mark.parametrize("wizard", [False, True], ids=["form", "wizard"])
    def test_component_of_another_page_is_found_for_a_form_of_any_page(
        self,
        tmp_path: Path,
        scope: str,
        file_name: str | None,
        expected: list[str],
        *,
        wizard: bool,
    ) -> None:
        class _LocalForm(django_forms.Form):
            field = django_forms.CharField(widget=ComponentWidget("local"))

        steps = SimpleNamespace(static_steps=lambda: [("only", _LocalForm)])
        serves = {"wizard_class": steps} if wizard else {"form_class": _LocalForm}
        page = tmp_path / "pages" / "other"

        shared = tmp_path / "shared"
        folder = tmp_path / "pages" / "ask" / "_components"
        for directory in (shared, folder, page):
            directory.mkdir(parents=True)
        (folder / "local.djx").write_text("local")
        with override_next_settings(
            PAGE_BACKENDS=default_page_router_config(tmp_path / "pages"),
            COMPONENT_BACKENDS=[components_config(shared)],
        ):
            form_action_manager.register_action(
                ActionRegistration(
                    name="local_form",
                    file_path="" if file_name is None else str(page / file_name),
                    scope=scope,
                    public=True,
                    **serves,
                )
            )
            warnings = check_component_widget_components()

        assert [warning.id for warning in warnings] == expected

    def test_form_without_component_widget_is_clean(self, echo_component: Path) -> None:
        class _PlainForm(django_forms.Form):
            field = django_forms.CharField(widget=django_forms.TextInput())

        register_page_action("plain_form", _PlainForm, str(echo_component))
        assert check_component_widget_components() == []

    def test_meta_with_no_form_class_is_skipped(self) -> None:
        form_action_manager.register_action(
            ActionRegistration(
                name="formless",
                file_path="/fake/page.py",
                scope="page",
                handler=lambda *args: None,
            )
        )
        assert check_component_widget_components() == []

    def test_backend_without_iter_actions_override_is_clean(self, monkeypatch) -> None:
        # A backend keeping the iter_actions default yields an empty iterator.
        class _BareBackend(FormActionBackend):
            def register_action(self, *args, **kwargs) -> None:
                pass

            def get_action_url(self, action_name: str, **kwargs) -> str:
                return ""

            def generate_urls(self) -> list:
                return []

            def dispatch(self, request: HttpRequest, uid: str) -> HttpResponse:
                return HttpResponse()

        serve_form_backends(monkeypatch, _BareBackend())
        assert check_component_widget_components() == []

    def test_component_resolved_on_demand_yields_no_warning(self) -> None:
        class _DemandForm(Form):
            field = django_forms.CharField(widget=ComponentWidget("demand"))

            class Meta:
                abstract = True

        class _DemandBackend(ComponentsBackend):
            def get_component(self, name, template_path):
                return self.collect_visible_components(template_path).get(name)

            def collect_visible_components(self, template_path):
                return {"demand": component_info(template_path.parent, name="demand")}

        manager = get_components_manager()
        with mock.patch.object(manager, "_backends", [_DemandBackend()]):
            assert check_component_widget_components() == []


class _MispairedStep(django_forms.Form):
    agree = django_forms.BooleanField(widget=ComponentWidget("nope"))


def _declare_wizard() -> None:
    class _Steps(FormWizard):
        class Meta:
            steps: ClassVar = [("only", _MispairedStep)]


def _declare_abstract() -> type[Form]:
    class _AbstractForm(Form):
        agree = django_forms.BooleanField(widget=ComponentWidget("nope"))

        class Meta:
            abstract = True

    return _AbstractForm


def _declare_abstract_with_heir() -> None:
    class _Heir(_declare_abstract()):
        pass


_ABSTRACT_PAGE = """
from next.forms import CharField, ComponentWidget, Form


class SettingsForm(Form):
    title = CharField(widget=ComponentWidget("{component}"))

    class Meta:
        abstract = True
"""


class TestCheckedForms:
    """Both widget checks read wizard steps and abstract forms."""

    @pytest.mark.parametrize(
        ("check", "expected"),
        [
            pytest.param(
                check_component_widget_components, "next.forms.W002", id="component"
            ),
            pytest.param(
                check_component_widget_field_types, "next.forms.W003", id="field"
            ),
        ],
    )
    @pytest.mark.parametrize(
        "declare",
        [
            pytest.param(_declare_wizard, id="step"),
            pytest.param(_declare_abstract, id="abstract"),
            pytest.param(_declare_abstract_with_heir, id="abstract-with-heir"),
        ],
    )
    def test_form_without_an_action_of_its_own_is_read(
        self,
        echo_component: Path,
        check: Callable[[], list[CheckMessage]],
        expected: str,
        declare: Callable[[], None],
    ) -> None:
        declare()

        assert [message.id for message in check()] == [expected]

    def test_abstract_forms_of_one_name_on_two_pages_are_both_read(
        self, tmp_path: Path, echo_component: Path, settings
    ) -> None:
        settings.BASE_DIR = tmp_path
        for component in ("missing_one", "missing_two"):
            source = _ABSTRACT_PAGE.format(component=component)
            load_page_module(write_page(tmp_path, component, source, body="ok"))

        found = " ".join(message.msg for message in check_component_widget_components())

        assert "'missing_one'" in found
        assert "'missing_two'" in found

    def test_abstract_form_of_a_package_is_left_alone(
        self, tmp_path: Path, echo_component: Path, settings
    ) -> None:
        settings.BASE_DIR = tmp_path / "project"
        source = _ABSTRACT_PAGE.format(component="missing")
        load_page_module(write_page(tmp_path, "package", source, body="ok"))

        assert check_component_widget_components() == []


class TestCheckComponentWidgetFieldTypes:
    """`check_component_widget_field_types` emits next.forms.W003 for a bad pairing."""

    def test_file_field_yields_a_warning(self, echo_component: Path) -> None:
        class _FileForm(django_forms.Form):
            upload = django_forms.FileField(widget=ComponentWidget("echo"))

        register_page_action("file_form", _FileForm, str(echo_component))
        warnings = check_component_widget_field_types()
        assert len(warnings) == 1
        assert isinstance(warnings[0], DjangoWarning)
        assert warnings[0].id == "next.forms.W003"
        assert warnings[0].msg.startswith(
            "ComponentWidget is attached to _FileForm.upload which is a FileField."
        )
        assert warnings[0].hint == "Use ComponentFileInput."

    @pytest.mark.parametrize("widget_class", _PAIRED_WIDGETS)
    @pytest.mark.parametrize(
        ("field_class", "kwargs", "accepted", "hint"),
        [
            pytest.param(
                django_forms.CharField,
                {},
                _ONE_VALUE,
                "Use ComponentWidget.",
                id="char",
            ),
            pytest.param(
                django_forms.JSONField, {}, _POSTED, "Use ComponentWidget.", id="json"
            ),
            pytest.param(
                django_forms.FileField,
                {},
                {ComponentFileInput},
                "Use ComponentFileInput.",
                id="file",
            ),
            pytest.param(
                django_forms.ChoiceField, {}, _ONE_VALUE, _HINT_ONE, id="choice"
            ),
            pytest.param(
                django_forms.TypedChoiceField,
                {},
                _ONE_VALUE,
                _HINT_ONE,
                id="typed-choice",
            ),
            pytest.param(
                django_forms.ModelChoiceField,
                {"queryset": Group.objects.none()},
                _ONE_VALUE,
                _HINT_ONE,
                id="model-choice",
            ),
            pytest.param(
                django_forms.MultipleChoiceField,
                {},
                _MANY_CHOICES,
                _HINT_MANY,
                id="multiple",
            ),
            pytest.param(
                django_forms.ModelMultipleChoiceField,
                {"queryset": Group.objects.none()},
                _MANY_CHOICES,
                _HINT_MANY,
                id="model-multiple",
            ),
            pytest.param(
                django_forms.BooleanField,
                {},
                _ONE_CHOICE | {ComponentCheckboxInput},
                "Use ComponentCheckboxInput.",
                id="boolean",
            ),
            pytest.param(
                django_forms.NullBooleanField,
                {},
                _ONE_VALUE,
                "Use ComponentRadioSelect or ComponentSelect with a choice for each "
                "state.",
                id="null-boolean",
            ),
            pytest.param(
                django_forms.MultiValueField,
                {"fields": (django_forms.CharField(),)},
                set(),
                "Use a MultiWidget of Django.",
                id="multi-value",
            ),
        ],
    )
    def test_only_a_widget_that_binds_the_field_is_accepted(
        self,
        widget_class: type[ComponentWidget],
        field_class: type[django_forms.Field],
        kwargs: dict[str, object],
        accepted: set[type[ComponentWidget]],
        hint: str,
    ) -> None:
        field = field_class(widget=widget_class("echo"), **kwargs)
        form_class = type("_PairForm", (django_forms.Form,), {"value": field})
        register_page_action("pair_form", form_class, "/fake/page.py")

        hints = [warning.hint for warning in check_component_widget_field_types()]

        assert hints == ([] if widget_class in accepted else [hint])

    @pytest.mark.parametrize(
        ("field_class", "hook", "expected"),
        [
            pytest.param(django_forms.FileField, "value_from_datadict", [], id="file"),
            pytest.param(
                django_forms.MultipleChoiceField, "value_from_datadict", [], id="many"
            ),
            pytest.param(
                django_forms.FileField,
                "field_context",
                ["next.forms.W003"],
                id="file-context",
            ),
            pytest.param(
                django_forms.MultipleChoiceField,
                "field_context",
                ["next.forms.W003"],
                id="many-context",
            ),
            pytest.param(
                django_forms.BooleanField, "field_context", [], id="boolean-context"
            ),
        ],
    )
    def test_only_an_override_that_settles_the_pairing_is_left_alone(
        self, field_class: type[django_forms.Field], hook: str, expected: list[str]
    ) -> None:
        widget_class = type(
            "_TagsWidget",
            (ComponentWidget,),
            {"__module__": "app.widgets", hook: lambda *args: None},
        )
        field = field_class(widget=widget_class("echo"))
        form_class = type("_TagsForm", (django_forms.Form,), {"tags": field})
        register_page_action("tags_form", form_class, "/fake/page.py")

        warnings = check_component_widget_field_types()

        assert [warning.id for warning in warnings] == expected

    def test_choices_are_never_read(self) -> None:
        def refuse() -> list[tuple[str, str]]:
            message = "a check read the choices"
            raise AssertionError(message)

        class _LazyForm(django_forms.Form):
            plan = django_forms.ChoiceField(
                choices=refuse, widget=ComponentSelect("echo")
            )

        register_page_action("lazy_form", _LazyForm, "/fake/page.py")
        assert check_component_widget_field_types() == []

    def test_image_field_with_file_widget_yields_no_warning(
        self, echo_component: Path
    ) -> None:
        class _ImageForm(django_forms.Form):
            picture = django_forms.ImageField(widget=ComponentFileInput("echo"))

        register_page_action("image_widget_form", _ImageForm, str(echo_component))
        assert check_component_widget_field_types() == []

    def test_char_field_with_file_widget_yields_a_warning(
        self, echo_component: Path
    ) -> None:
        class _CharForm(django_forms.Form):
            slug = django_forms.CharField(widget=ComponentFileInput("echo"))

        register_page_action("char_file_widget_form", _CharForm, str(echo_component))
        warnings = check_component_widget_field_types()
        assert len(warnings) == 1
        assert warnings[0].id == "next.forms.W003"
        assert warnings[0].msg.startswith(
            "ComponentFileInput is attached to _CharForm.slug which is a CharField."
        )

    def test_multi_value_field_with_file_widget_yields_a_warning(
        self, echo_component: Path
    ) -> None:
        class _MultiForm(django_forms.Form):
            combo = django_forms.MultiValueField(
                fields=(django_forms.CharField(), django_forms.CharField()),
                widget=ComponentFileInput("echo"),
                require_all_fields=False,
            )

        register_page_action("multi_file_widget_form", _MultiForm, str(echo_component))
        warnings = check_component_widget_field_types()
        assert len(warnings) == 1
        assert warnings[0].id == "next.forms.W003"
        assert warnings[0].msg.startswith(
            "ComponentFileInput is attached to _MultiForm.combo which is a "
            "MultiValueField."
        )

    def test_file_input_mixin_on_file_field_yields_no_warning(
        self, echo_component: Path
    ) -> None:
        class _MixinForm(django_forms.Form):
            doc = django_forms.FileField(widget=_ClearableComponentFileInput("echo"))

        register_page_action("mixin_file_form", _MixinForm, str(echo_component))
        assert check_component_widget_field_types() == []

    def test_file_input_mixin_on_char_field_yields_a_warning(
        self, echo_component: Path
    ) -> None:
        class _MixinForm(django_forms.Form):
            slug = django_forms.CharField(widget=_ClearableComponentFileInput("echo"))

        register_page_action("mixin_char_form", _MixinForm, str(echo_component))
        warnings = check_component_widget_field_types()
        assert [warning.id for warning in warnings] == ["next.forms.W003"]
        assert warnings[0].msg.startswith(
            "_ClearableComponentFileInput is attached to _MixinForm.slug which is a "
            "CharField."
        )

    def test_textarea_widget_char_field_yields_no_warning(
        self, echo_component: Path
    ) -> None:
        class _BodyForm(django_forms.Form):
            body = django_forms.CharField(widget=django_forms.Textarea())

        register_page_action("body_form", _BodyForm, str(echo_component))
        assert check_component_widget_field_types() == []

    def test_file_field_without_component_widget_is_clean(
        self, echo_component: Path
    ) -> None:
        class _PlainFileForm(django_forms.Form):
            upload = django_forms.FileField(widget=django_forms.ClearableFileInput())

        register_page_action("plain_file_form", _PlainFileForm, str(echo_component))
        assert check_component_widget_field_types() == []

    def test_meta_with_no_form_class_is_skipped(self) -> None:
        form_action_manager.register_action(
            ActionRegistration(
                name="formless_types",
                file_path="/fake/page.py",
                scope="page",
                handler=lambda *args: None,
            )
        )
        assert check_component_widget_field_types() == []

    def test_class_without_base_fields_is_skipped(self) -> None:
        class _FormFactory:
            pass

        register_page_action("factory_types", _FormFactory, "/fake/page.py")
        assert check_component_widget_field_types() == []
