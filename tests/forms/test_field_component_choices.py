from collections.abc import Generator, Iterator
from pathlib import Path
from unittest import mock

import pytest
from django import forms as django_forms
from django.contrib.auth.models import Group, User
from django.db import models
from django.forms import formset_factory
from django.forms.models import ModelChoiceIterator
from django.http import QueryDict

from next.forms.widgets import (
    ComponentCheckboxInput,
    ComponentCheckboxSelectMultiple,
    ComponentChoiceWidget,
    ComponentFileInput,
    ComponentRadioSelect,
    ComponentSelect,
    ComponentSelectMultiple,
    ComponentWidget,
    bind_component_widgets,
)
from tests.support.components import serve_components


_OPTIONS = (
    "{% for option in options %}"
    '<input type="{{ option.type }}" value="{{ option.value }}"{{ option.attrs_html }}>'
    "{{ option.label }};"
    "{% endfor %}"
)
_GROUPED = (
    "{% for group in options.groups %}"
    "[{{ group.label|default_if_none:'-' }}:"
    "{% for option in group.options %}"
    "{{ option.value }}{% if option.selected %}*{% endif %} "
    "{% endfor %}]"
    "{% endfor %}"
    "{{ options|length }}"
)
_PICKED = (
    "{% for option in options %}"
    "{{ option.value }}{% if option.selected %}*{% endif %}"
    "{% if option.disabled %}!{% endif %} "
    "{% endfor %}|{{ value|default_if_none:'none' }}|{{ errors|join:',' }}"
)
_TEMPLATES = {
    "options": _OPTIONS,
    "grouped": _GROUPED,
    "picked": _PICKED,
    "toggle": "{{ name }} {% if value is True %}on{% elif value is False %}off{% endif %}",
    "silent": "{{ name }}{% if multiple %} multiple{% endif %}{% if required %} required{% endif %}",
    "twice": "{% for option in options %}{% endfor %}{{ options.groups|length }}",
    "ids": "{% for option in options %}{{ option.id|default:'-' }} {% endfor %}",
    "context": "{{ name }} {{ seen }} {{ options|length }}",
    "indexed": "{{ options.1.value }}",
    "first": "{% with option=options|first %}{{ option.value }}{% endwith %}",
    "sliced": "{% for option in options|slice:':1' %}{{ option.value }}{% endfor %}",
    "reversed": "{% for option in options reversed %}{{ option.value }} {% endfor %}",
}
_LETTERS = [("a", "A"), ("b", "B")]
_GROUPS = [("", "Pick"), ("Audio", [("v", "Vinyl"), ("c", "CD")]), ("x", "Other")]
_CHOICE_WIDGETS = [
    ComponentSelect,
    ComponentRadioSelect,
    ComponentSelectMultiple,
    ComponentCheckboxSelectMultiple,
]


@pytest.fixture()
def anchor(tmp_path: Path) -> Generator[Path, None, None]:
    """Register the components of this module and yield the page they render on."""
    with serve_components(tmp_path, _TEMPLATES) as page:
        yield page


def _form(
    field: django_forms.Field, anchor: Path, data: str | None = None, **kwargs: object
) -> django_forms.Form:
    """Return a form whose one field is `field`, ready to render on the page."""
    form_class = type("_OneFieldForm", (django_forms.Form,), {"field": field})
    form = form_class(None if data is None else QueryDict(data), **kwargs)
    bind_component_widgets(form, template_path=anchor, with_errors=data is not None)
    return form


class _NoEmptyRow(ModelChoiceIterator):
    def __iter__(self) -> Iterator[tuple[object, str]]:
        return (self.choice(row) for row in self.queryset)


class _Preference(models.Model):
    enabled = models.BooleanField(default=True)
    tags = models.JSONField(default=lambda: ["a"], blank=True)

    class Meta:
        app_label = "tests_preferences"
        managed = False

    def __str__(self) -> str:
        return f"enabled={self.enabled}"


class TestDjangoSemantics:
    """Each component widget binds exactly as the Django widget it is named after."""

    @pytest.mark.parametrize(
        ("component_class", "django_class"),
        [
            pytest.param(ComponentWidget, django_forms.Widget, id="widget"),
            pytest.param(ComponentFileInput, django_forms.FileInput, id="file"),
            pytest.param(ComponentCheckboxInput, django_forms.CheckboxInput, id="box"),
            pytest.param(ComponentSelect, django_forms.Select, id="select"),
            pytest.param(ComponentRadioSelect, django_forms.RadioSelect, id="radio"),
            pytest.param(
                ComponentSelectMultiple, django_forms.SelectMultiple, id="multiple"
            ),
            pytest.param(
                ComponentCheckboxSelectMultiple,
                django_forms.CheckboxSelectMultiple,
                id="boxes",
            ),
        ],
    )
    @pytest.mark.parametrize("posted", ["", "f=a", "f=a&f=b", "f=false", "f=on"])
    def test_reads_and_labels_as_django(
        self,
        component_class: type[ComponentWidget],
        django_class: type[django_forms.Widget],
        posted: str,
    ) -> None:
        ours, theirs = component_class("echo"), django_class()
        for widget in (ours, theirs):
            if hasattr(widget, "choices"):
                widget.choices = _LETTERS
        data = QueryDict(posted)

        assert isinstance(ours, django_class)
        assert ours.value_from_datadict(data, {}, "f") == theirs.value_from_datadict(
            data, {}, "f"
        )
        assert ours.value_omitted_from_data(
            data, {}, "f"
        ) == theirs.value_omitted_from_data(data, {}, "f")
        assert ours.use_required_attribute(None) == theirs.use_required_attribute(None)
        assert ours.id_for_label("id_f") == theirs.id_for_label("id_f")
        assert ours.use_fieldset == theirs.use_fieldset
        assert ours.needs_multipart_form == theirs.needs_multipart_form


class TestSingleChoice:
    """A component of a single choice gets its value and its options."""

    @pytest.mark.parametrize("widget_class", [ComponentSelect, ComponentRadioSelect])
    @pytest.mark.parametrize(
        ("data", "initial", "expected"),
        [
            pytest.param(None, None, "* a b |none|", id="unbound"),
            pytest.param(None, "b", " a b* |b|", id="initial"),
            pytest.param("field=a", None, " a* b |a|", id="bound"),
            pytest.param("field=", None, "* a b |none|", id="empty"),
            pytest.param("", None, "* a b |none|", id="missing"),
        ],
    )
    def test_marks_the_current_option(
        self,
        anchor: Path,
        widget_class: type[ComponentChoiceWidget],
        data: str | None,
        initial: str | None,
        expected: str,
    ) -> None:
        field = django_forms.ChoiceField(
            choices=[("", "Pick"), *_LETTERS],
            widget=widget_class("picked"),
            required=False,
            initial=initial,
        )

        assert str(_form(field, anchor, data)["field"]) == expected

    def test_forged_option_is_echoed_escaped_and_selects_nothing(
        self, anchor: Path
    ) -> None:
        field = django_forms.ChoiceField(
            choices=_LETTERS, widget=ComponentRadioSelect("picked")
        )

        html = str(_form(field, anchor, "field=<b>")["field"])

        assert html.startswith("a b |&lt;b&gt;|Select a valid choice.")

    def test_empty_list_as_a_value_chooses_nothing(self, anchor: Path) -> None:
        field = django_forms.ChoiceField(
            choices=_LETTERS, widget=ComponentSelect("picked"), initial=[]
        )

        assert str(_form(field, anchor)["field"]) == "a b |none|"

    def test_options_keep_the_groups_of_the_field(self, anchor: Path) -> None:
        field = django_forms.ChoiceField(
            choices=_GROUPS, widget=ComponentSelect("grouped"), initial="c"
        )

        assert str(_form(field, anchor)["field"]) == "[-: ][Audio:v c* ][-:x ]4"

    @pytest.mark.parametrize(
        ("component", "expected"),
        [
            pytest.param("indexed", "b", id="index"),
            pytest.param("first", "a", id="first"),
            pytest.param("sliced", "a", id="slice"),
            pytest.param("reversed", "b a ", id="reversed"),
        ],
    )
    def test_options_read_as_a_sequence(
        self, anchor: Path, component: str, expected: str
    ) -> None:
        field = django_forms.ChoiceField(
            choices=_LETTERS, widget=ComponentSelect(component)
        )

        assert str(_form(field, anchor)["field"]) == expected

    def test_options_narrowed_in_init_reach_the_component(self, anchor: Path) -> None:
        field = django_forms.ChoiceField(
            choices=_LETTERS, widget=ComponentSelect("picked"), required=False
        )
        form = _form(field, anchor)
        form.fields["field"].choices = [("z", "Z")]

        assert str(form["field"]) == "z |none|"
        assert str(_form(field, anchor)["field"]) == "a b |none|"

    def test_callable_choices_run_when_the_template_reads_them(
        self, anchor: Path
    ) -> None:
        choices = mock.Mock(return_value=_LETTERS)
        read = django_forms.ChoiceField(
            choices=choices, widget=ComponentRadioSelect("picked")
        )
        unread = django_forms.ChoiceField(
            choices=choices, widget=ComponentRadioSelect("silent")
        )

        assert str(_form(unread, anchor)["field"]) == "field required"
        choices.assert_not_called()
        assert str(_form(read, anchor)["field"]) == "a b |none|"

    def test_disabled_field_shows_its_initial(self, anchor: Path) -> None:
        field = django_forms.ChoiceField(
            choices=_LETTERS,
            widget=ComponentRadioSelect("picked"),
            initial="b",
            disabled=True,
        )

        assert str(_form(field, anchor, "field=a")["field"]) == "a! b*! |b|"

    def test_option_value_is_not_localized(self, anchor: Path, settings) -> None:
        settings.USE_THOUSAND_SEPARATOR = True
        field = django_forms.TypedChoiceField(
            choices=[(1000, "K")], coerce=int, widget=ComponentSelect("picked")
        )

        assert str(_form(field, anchor, initial={"field": 1000})["field"]) == (
            "1000* |1000|"
        )


class TestMultipleChoice:
    """A component of a multiple choice binds every value the visitor picked."""

    @pytest.mark.parametrize(
        "widget_class", [ComponentSelectMultiple, ComponentCheckboxSelectMultiple]
    )
    @pytest.mark.parametrize(
        ("data", "expected", "cleaned"),
        [
            pytest.param("field=a&field=b", "a* b* |['a', 'b']|", ["a", "b"], id="two"),
            pytest.param("field=b", "a b* |['b']|", ["b"], id="one"),
            pytest.param("", "a b |[]|", [], id="none"),
        ],
    )
    def test_binds_the_list(
        self,
        anchor: Path,
        widget_class: type[ComponentChoiceWidget],
        data: str,
        expected: str,
        cleaned: list[str],
    ) -> None:
        field = django_forms.MultipleChoiceField(
            choices=_LETTERS, widget=widget_class("picked"), required=False
        )
        form = _form(field, anchor, data)

        assert form.is_valid()
        assert form.cleaned_data == {"field": cleaned}
        assert str(form["field"]).replace("&#x27;", "'") == expected

    @pytest.mark.parametrize(
        ("widget_class", "expected"),
        [
            pytest.param(
                ComponentSelectMultiple, "field multiple required", id="select"
            ),
            pytest.param(ComponentCheckboxSelectMultiple, "field", id="checkboxes"),
        ],
    )
    def test_names_the_attributes_of_its_control(
        self, anchor: Path, widget_class: type[ComponentChoiceWidget], expected: str
    ) -> None:
        field = django_forms.MultipleChoiceField(
            choices=_LETTERS, widget=widget_class("silent")
        )

        assert str(_form(field, anchor)["field"]) == expected

    def test_empty_group_overrides_the_default_of_the_model(self) -> None:
        class _TagsForm(django_forms.ModelForm):
            tags = django_forms.MultipleChoiceField(
                choices=_LETTERS,
                widget=ComponentCheckboxSelectMultiple("picked"),
                required=False,
            )

            class Meta:
                model = _Preference
                fields = ("tags",)

        form = _TagsForm(QueryDict(""))

        assert form.is_valid()
        assert form.instance.tags == []


class TestBoolean:
    """A component of a boolean field gets a real boolean."""

    @pytest.mark.parametrize(
        ("data", "initial", "expected"),
        [
            pytest.param(None, None, "field off", id="unbound"),
            pytest.param(None, False, "field off", id="initial-false"),
            pytest.param(None, True, "field on", id="initial-true"),
            pytest.param("field=on", False, "field on", id="on"),
            pytest.param("field=false", True, "field off", id="false"),
            pytest.param("", True, "field off", id="missing"),
        ],
    )
    def test_value_is_the_state_of_the_box(
        self, anchor: Path, *, data: str | None, initial: bool | None, expected: str
    ) -> None:
        field = django_forms.BooleanField(
            required=False, initial=initial, widget=ComponentCheckboxInput("toggle")
        )

        assert str(_form(field, anchor, data)["field"]) == expected

    @pytest.mark.parametrize("stored", [False, True])
    def test_untouched_form_keeps_the_stored_flag(
        self, anchor: Path, *, stored: bool
    ) -> None:
        form_class = django_forms.modelform_factory(
            _Preference,
            fields=("enabled",),
            widgets={"enabled": ComponentCheckboxInput("toggle")},
        )
        form = form_class(instance=_Preference(enabled=stored))
        bind_component_widgets(form, template_path=anchor)
        html = str(form["enabled"])
        posted = form_class(
            QueryDict("enabled=on" if html.endswith("on") else ""),
            instance=_Preference(enabled=stored),
        )

        assert posted.is_valid()
        assert posted.instance.enabled is stored

    def test_unticked_box_overrides_the_default_of_the_model(self) -> None:
        form_class = django_forms.modelform_factory(
            _Preference,
            fields=("enabled",),
            widgets={"enabled": ComponentCheckboxInput("toggle")},
        )
        form = form_class(QueryDict(""))

        assert form.is_valid()
        assert form.instance.enabled is False

    @pytest.mark.parametrize(
        ("field_class", "choices", "expected"),
        [
            pytest.param(
                django_forms.BooleanField,
                [(True, "Yes"), (False, "No")],
                "True False* |False|",
                id="two-states",
            ),
            pytest.param(
                django_forms.NullBooleanField,
                [("", "Any"), (True, "Yes"), (False, "No")],
                " True False* |False|",
                id="three-states",
            ),
        ],
    )
    def test_boolean_drawn_as_a_choice(
        self,
        anchor: Path,
        field_class: type[django_forms.Field],
        choices: list[tuple[object, str]],
        expected: str,
    ) -> None:
        field = field_class(
            required=False, widget=ComponentRadioSelect("picked", choices=choices)
        )
        form = _form(field, anchor, "field=False")

        assert form.is_valid()
        assert form.cleaned_data == {"field": False}
        assert str(form["field"]) == expected

    def test_mixed_widget_keeps_the_choices_it_builds(self, anchor: Path) -> None:
        class _States(ComponentChoiceWidget, django_forms.NullBooleanSelect):
            pass

        field = django_forms.NullBooleanField(widget=_States("picked"))

        assert str(_form(field, anchor, "field=true")["field"]) == (
            "unknown true* false |true|"
        )


class TestOptionAttributes:
    """An option carries the attributes Django gives it and the ones a project adds."""

    def test_create_option_adds_attributes(self, anchor: Path) -> None:
        class _Priced(ComponentRadioSelect):
            def create_option(self, *args, **kwargs):
                option = super().create_option(*args, **kwargs)
                option["attrs"]["data-price"] = f'{option["label"]}"'
                option["attrs"]["disabled"] = option["value"] == "b"
                return option

        field = django_forms.ChoiceField(
            choices=[("a", "{{ name }}"), ("b", "B")], widget=_Priced("options")
        )

        assert str(_form(field, anchor, initial={"field": "a"})["field"]) == (
            '<input type="radio" value="a" data-price="{{ name }}&quot;" id="id_field_0"'
            " checked required>{{ name }};"
            '<input type="radio" value="b" data-price="B&quot;" id="id_field_1"'
            " disabled required>B;"
        )

    @pytest.mark.parametrize(
        ("expression", "resolved"),
        [
            pytest.param("{{ name }}", "field", id="name"),
            pytest.param("{{ options|length }}", "1", id="options"),
        ],
    )
    def test_shared_attribute_resolves_before_it_reaches_an_option(
        self, anchor: Path, expression: str, resolved: str
    ) -> None:
        field = django_forms.ChoiceField(
            choices=[("a", "A")],
            widget=ComponentRadioSelect("options", attrs={"data-of": expression}),
        )

        assert f'data-of="{resolved}"' in str(_form(field, anchor)["field"])

    @pytest.mark.parametrize(
        ("widget_class", "expected"),
        [
            pytest.param(ComponentRadioSelect, "id_field_0 id_field_1 ", id="radio"),
            pytest.param(ComponentSelect, "- - ", id="select"),
        ],
    )
    def test_option_names_the_id_of_its_control(
        self, anchor: Path, widget_class: type[ComponentChoiceWidget], expected: str
    ) -> None:
        field = django_forms.ChoiceField(choices=_LETTERS, widget=widget_class("ids"))

        assert str(_form(field, anchor)["field"]) == expected

    def test_field_context_adds_names_beside_the_ones_of_the_widget(
        self, anchor: Path
    ) -> None:
        class _Counted(ComponentRadioSelect):
            def field_context(self, name, value, attrs):
                attrs["data-extra"] = "x"
                own = super().field_context(name, value, attrs)
                return {**own, "name": "mine", "seen": attrs["data-of"]}

        field = django_forms.ChoiceField(
            choices=_LETTERS,
            widget=_Counted("context", attrs={"data-of": "{{ value }}"}),
        )

        html = str(_form(field, anchor, initial={"field": "b"})["field"])

        assert html == "field b 2"

    @pytest.mark.parametrize("widget_class", _CHOICE_WIDGETS)
    def test_prop_never_replaces_the_options(
        self, anchor: Path, widget_class: type[ComponentChoiceWidget]
    ) -> None:
        field = django_forms.MultipleChoiceField(
            choices=_LETTERS, widget=widget_class("grouped", options="mine")
        )

        assert str(_form(field, anchor)["field"]) == "[-:a ][-:b ]2"


class TestFormsets:
    """A member of a formset and its empty form draw options of their own."""

    def test_option_ids_carry_the_prefix(self, anchor: Path) -> None:
        class _Row(django_forms.Form):
            plan = django_forms.ChoiceField(
                choices=[("a", "A")], widget=ComponentRadioSelect("options")
            )

        formset = formset_factory(_Row, extra=1)()
        frame = bind_component_widgets(formset, template_path=anchor)
        empty = formset.empty_form
        empty.fields["plan"].widget.bind(frame)

        assert 'id="id_form-0-plan_0"' in str(formset.forms[0]["plan"])
        assert 'id="id_form-__prefix__-plan_0"' in str(empty["plan"])


@pytest.mark.django_db()
class TestModelChoiceQueries:
    """The options of a queryset cost one query, and none while nothing reads them."""

    @pytest.fixture(autouse=True)
    def _groups(self) -> None:
        Group.objects.create(name="editors")
        Group.objects.create(name="writers")

    @pytest.mark.parametrize("widget_class", [ComponentSelect, ComponentRadioSelect])
    @pytest.mark.parametrize("empty_label", [None, "Pick"])
    @pytest.mark.parametrize(
        ("component", "queries"),
        [
            pytest.param("silent", 0, id="unread"),
            pytest.param("picked", 1, id="read"),
            pytest.param("twice", 1, id="read-twice"),
        ],
    )
    def test_render_reads_the_table_at_most_once(
        self,
        anchor: Path,
        django_assert_num_queries,
        widget_class: type[ComponentChoiceWidget],
        empty_label: str | None,
        component: str,
        queries: int,
    ) -> None:
        field = django_forms.ModelChoiceField(
            Group.objects.all(), widget=widget_class(component), empty_label=empty_label
        )
        form = _form(field, anchor)

        with django_assert_num_queries(queries):
            str(form["field"])

    @pytest.mark.parametrize("empty_label", [None, "Pick"])
    @pytest.mark.parametrize("iterator", [ModelChoiceIterator, _NoEmptyRow])
    def test_select_is_required_when_django_says_so(
        self, iterator: type[ModelChoiceIterator], empty_label: str | None
    ) -> None:
        field_class = type(
            "_Field", (django_forms.ModelChoiceField,), {"iterator": iterator}
        )
        rows = Group.objects.all()
        ours = field_class(
            rows, widget=ComponentSelect("silent"), empty_label=empty_label
        )
        theirs = field_class(rows, empty_label=empty_label)

        assert ours.widget.use_required_attribute(
            None
        ) == theirs.widget.use_required_attribute(None)

    def test_required_radio_group_has_no_empty_option(self, anchor: Path) -> None:
        editors, writers = Group.objects.order_by("name")
        field = django_forms.ModelChoiceField(
            Group.objects.order_by("name"), widget=ComponentRadioSelect("picked")
        )

        html = str(_form(field, anchor, initial={"field": writers})["field"])

        assert html == f"{editors.pk} {writers.pk}* |{writers.pk}|"

    def test_queryset_narrowed_in_init_reaches_the_component(
        self, anchor: Path
    ) -> None:
        editors = Group.objects.get(name="editors")
        field = django_forms.ModelChoiceField(
            Group.objects.all(), widget=ComponentRadioSelect("picked")
        )
        form = _form(field, anchor)
        form.fields["field"].queryset = Group.objects.filter(pk=editors.pk)

        assert str(form["field"]) == f"{editors.pk} |none|"

    def test_option_attribute_reads_the_row(self, anchor: Path) -> None:
        class _Named(ComponentCheckboxSelectMultiple):
            def create_option(self, name, value, *args, **kwargs):
                option = super().create_option(name, value, *args, **kwargs)
                option["attrs"]["data-name"] = value.instance.name
                return option

        field = django_forms.ModelMultipleChoiceField(
            Group.objects.all(), widget=_Named("options")
        )

        html = str(_form(field, anchor)["field"])

        assert 'data-name="editors"' in html
        assert 'data-name="writers"' in html

    def test_many_to_many_of_an_instance_is_marked(self, anchor: Path) -> None:
        user = User.objects.create(username="ada")
        editors = Group.objects.get(name="editors")
        user.groups.add(editors)
        form_class = django_forms.modelform_factory(
            User,
            fields=("groups",),
            widgets={"groups": ComponentCheckboxSelectMultiple("picked")},
        )
        form = form_class(instance=user)
        bind_component_widgets(form, template_path=anchor)

        assert f"{editors.pk}* " in str(form["groups"])
