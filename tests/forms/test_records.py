import re
from collections.abc import Callable, Generator
from pathlib import Path
from typing import ClassVar

import pytest
from django import forms as django_forms
from django.contrib.auth.models import Group, Permission, User
from django.contrib.contenttypes.forms import generic_inlineformset_factory
from django.contrib.contenttypes.models import ContentType
from django.db import connection
from django.db.models import (
    CASCADE,
    CharField,
    CompositePrimaryKey,
    IntegerField,
    Model,
    OneToOneField,
)
from django.http import HttpResponseRedirect, QueryDict
from django.template import Context
from django.test.utils import CaptureQueriesContext, isolate_apps

from next.deps.objects import SCOPE_DEPENDENCY
from next.forms import (
    FormWizard,
    ModelForm,
    formset_factory,
    inlineformset_factory,
    modelformset_factory,
)
from next.forms.build import construct_form
from next.forms.records import RECORD_FIELD_NAME, record_name
from next.pages.loaders import _load_python_module
from next.partial.headers import VALIDATE
from next.testing import NextClient, envelope_of
from next.wire import RECORD_ATTR
from tests.support import bound_dependency, routed, write_page


_NAMED = re.compile(rf'{RECORD_ATTR}="([^"]*)"')
_FIELDS = re.compile(rf'name="{RECORD_FIELD_NAME}" value="([^"]*)"')

_PAGE = """
from types import SimpleNamespace

from django import forms
from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.http import HttpRequest, HttpResponse
from django.template import Context, Engine

from next.deps import DObject
from next.forms import Form, ModelForm, action
from next.pages import context
from next.partial import Patches


class RecordForm(ModelForm):
    class Meta:
        model = Group
        fields = ("name",)
        abstract = True

    @classmethod
    def get_initial(cls, group: DObject[Group]) -> Group:
        return group


@action("record_save", form_class=RecordForm)
def record_save(form: RecordForm) -> HttpResponse:
    form.save()
    raise ValidationError("Taken")


class NewForm(ModelForm):
    class Meta:
        model = Group
        fields = ("name",)
        abstract = True


@action("record_add", form_class=NewForm)
def record_add(form: NewForm) -> HttpResponse:
    form.save()
    raise ValidationError("Taken")


class ChosenForm(ModelForm):
    class Meta:
        model = Group
        fields = ("name",)
        abstract = True

    @classmethod
    def get_initial(cls, request: HttpRequest) -> Group | dict[str, str]:
        chosen = request.POST.get("chosen")
        return Group.objects.get(pk=chosen) if chosen else {}


@action("record_chosen", form_class=ChosenForm)
def record_chosen(form: ChosenForm) -> None:
    form.save()


@context("held")
def held() -> list[SimpleNamespace]:
    rows = Group.objects.order_by("name")
    return [SimpleNamespace(form=ChosenForm(instance=row)) for row in rows]


class SwitchedForm(ModelForm):
    class Meta:
        model = Group
        fields = ("name",)
        abstract = True

    @classmethod
    def get_initial(cls, request: HttpRequest, group: DObject[Group]) -> Group:
        chosen = request.POST.get("chosen")
        return Group.objects.get(pk=chosen) if chosen else group


@action("record_switched", form_class=SwitchedForm)
def record_switched(request: HttpRequest, form: SwitchedForm) -> HttpResponse:
    form.save()
    url = f"/{form.instance.pk}/"
    return Patches(request).morph_url(url, "switched").response()


class NextForm(ModelForm):
    class Meta:
        model = Group
        fields = ("name",)
        abstract = True

    @classmethod
    def get_initial(cls) -> Group:
        return Group.objects.exclude(name="t:closed").order_by("name").first()


_DRAWN = Engine(builtins=["next.templatetags.forms"]).from_string(
    '{% form "record_next" %}{% endform %}{% form "record_save" %}{% endform %}'
    '{% with record_next=sent %}{% form "record_next" %}{% endform %}{% endwith %}'
)


@action("record_next", form_class=NextForm)
def record_next(request: HttpRequest, form: NextForm) -> HttpResponse:
    if form.cleaned_data["name"] == "t:closed":
        form.save()
    sent = SimpleNamespace(form=form)
    known = {"request": request, "sent": sent, "current_page_module_path": __file__}
    html = _DRAWN.render(Context(known))
    return Patches(request).replace({"css": "b"}, html).response()


class MadeForm(ModelForm):
    class Meta:
        model = Group
        fields = ("name",)
        abstract = True

    @classmethod
    def get_initial(cls) -> Group | dict[str, str]:
        return Group.objects.filter(name="t:made").first() or {}


@action("record_made", form_class=MadeForm)
def record_made(form: MadeForm) -> None:
    form.save()


class PlainForm(Form):
    name = forms.CharField()

    class Meta:
        abstract = True


@action("record_plain", form_class=PlainForm)
def record_plain(form: PlainForm) -> HttpResponse:
    raise ValidationError("Taken")
"""

_BODY = (
    '{% zone "own" %}{% form "record_save" %}{{ form }}{% endform %}{% endzone %}'
    '{% zone "keyed" %}{% form "record_save" key="row" %}{{ form }}{% endform %}'
    '{% endzone %}{% zone "new" %}{% form "record_add" %}{{ form }}{% endform %}'
    '{% endzone %}{% zone "plain" %}{% form "record_plain" %}{{ form }}{% endform %}'
    '{% endzone %}{% zone "chosen" %}{% form "record_save" %}{% endform %}'
    '{% form "record_chosen" key="one" %}{% endform %}{% form "record_chosen" key="two" %}'
    '{% endform %}{% endzone %}{% zone "made" %}{% form "record_made" %}{% endform %}'
    '{% endzone %}{% zone "switched" %}{% form "record_switched" %}{% endform %}'
    '{% endzone %}{% zone "held" %}{% for record_chosen in held %}'
    '{% form "record_chosen" key=forloop.counter %}{% endform %}{% endfor %}'
    '{% form "record_chosen" key="jump" %}{% endform %}'
    '{% endzone %}{% zone "next" %}{% form "record_next" %}{% endform %}'
    "{% endzone %}"
)


class _GroupForm(django_forms.ModelForm):
    class Meta:
        model = Group
        fields = ("name",)


class RecordStep(ModelForm):
    """A form over a saved group, posted alone or as the step of a wizard."""

    class Meta:
        """Open to everyone on purpose."""

        public = True
        model = Group
        fields = ("name",)

    @classmethod
    def get_initial(cls) -> Group:
        return Group.objects.get(name="stepped")


class RecordWizard(FormWizard):
    """A wizard whose step edits a saved group."""

    class Meta:
        """Open to everyone on purpose."""

        public = True
        steps: ClassVar = [("only", RecordStep)]

    def get_form_kwargs(self, step: str) -> dict[str, object]:
        return {"instance": RecordStep.get_initial()}

    def done(self, request, cleaned_data) -> HttpResponseRedirect:
        return HttpResponseRedirect("/done/")


class _PlainForm(django_forms.Form):
    name = django_forms.CharField()


@pytest.fixture()
def record_page(tmp_path: Path, scoped_models: None) -> Generator[None, None, None]:
    """Route a page whose forms edit a record, add one and know none."""
    root = tmp_path / "pages"
    page = write_page(root, "[int:group]", _PAGE)
    (page.parent / "template.djx").write_text(_BODY)
    _load_python_module(page)
    with bound_dependency(SCOPE_DEPENDENCY, lambda: "t"), routed(root):
        yield


def _forms(html: str) -> list[tuple[str, ...]]:
    """Return the name on the opening tag of each form and the one in its field."""
    return [
        ("".join(_NAMED.findall(form)), *_FIELDS.findall(form))
        for form in html.split("<form ")[1:]
    ]


def _page_forms(group: Group, zone: str) -> list[tuple[str, ...]]:
    answer = NextClient().get_zones(f"/{group.pk}/", zone)
    return _forms(envelope_of(answer).html_for_zone(zone))


def _shown(group: Group) -> str:
    [(name, _field)] = _page_forms(group, "own")
    return name


@pytest.mark.django_db()
@pytest.mark.usefixtures("record_page")
class TestTheOpeningTag:
    """`{% form %}` names the saved record its form edits, and no other form."""

    @pytest.mark.parametrize(
        ("zone", "named"),
        [
            pytest.param("own", True, id="record"),
            pytest.param("keyed", True, id="keyed-record"),
            pytest.param("new", False, id="new"),
        ],
    )
    def test_a_model_form_says_in_its_field_what_its_tag_does(
        self, zone: str, *, named: bool
    ) -> None:
        group = Group.objects.create(name="t:old")
        name = record_name(_GroupForm(instance=group)) if named else ""
        [(shown, field)] = _page_forms(group, zone)
        assert (shown, field.partition(":")[2]) == (name, name)

    def test_a_plain_form_says_nothing_of_a_record(self) -> None:
        assert _page_forms(Group.objects.create(name="t:old"), "plain") == [("",)]

    def test_two_records_differ_and_the_name_hides_the_key(self) -> None:
        groups = [Group.objects.create(pk=pk, name=f"t:{pk}") for pk in (4711, 4712)]
        first, second = map(_shown, groups)
        assert first != second
        assert re.fullmatch(r"[0-9a-f]{16}", first)

    @pytest.mark.parametrize(
        ("data", "headers"),
        [
            pytest.param({"name": ""}, {}, id="invalid"),
            pytest.param({"name": "t:new"}, {}, id="refused"),
            pytest.param({"name": ""}, {VALIDATE: "name"}, id="validated"),
        ],
    )
    @pytest.mark.parametrize("zone", ["own", "keyed"])
    @pytest.mark.parametrize("by", ["browser", "script"])
    def test_an_answer_names_the_record_of_the_page(
        self, zone: str, by: str, data: dict[str, str], headers: dict[str, str]
    ) -> None:
        group = Group.objects.create(name="t:old")
        shown = _page_forms(group, zone)
        sent = {RECORD_FIELD_NAME: shown[0][1]} if by == "browser" else {}
        answer = NextClient().post_action(
            "record_save",
            {**data, **sent},
            origin=f"/{group.pk}/",
            partial=zone,
            headers=headers,
        )
        assert _forms(envelope_of(answer).html_for_zone(zone)) == shown

    @pytest.mark.parametrize("name", ["", "t:new"], ids=["invalid", "refused"])
    def test_a_refused_create_names_no_record(self, name: str) -> None:
        group = Group.objects.create(name="t:old")
        answer = NextClient().post_action(
            "record_add", {"name": name}, origin=f"/{group.pk}/", partial="new"
        )
        assert _NAMED.findall(envelope_of(answer).html_for_zone("new")) == []

    @pytest.mark.parametrize(
        "headers",
        [
            pytest.param({}, id="invalid"),
            pytest.param({VALIDATE: "name"}, id="validated"),
        ],
    )
    @pytest.mark.parametrize(
        ("action", "zone", "key"),
        [
            pytest.param("record_chosen", "chosen", "one", id="unnamed-on-the-page"),
            pytest.param("record_chosen", "held", "jump", id="beside-rows-of-the-page"),
            pytest.param("record_switched", "switched", None, id="another-record"),
        ],
    )
    def test_a_record_the_body_chose_changes_no_name_of_the_page(
        self, action: str, zone: str, key: str | None, headers: dict[str, str]
    ) -> None:
        group, chosen = (Group.objects.create(name=f"t:{name}") for name in "ab")
        shown = _page_forms(group, zone)
        data = {"name": "", "chosen": chosen.pk, RECORD_FIELD_NAME: shown[-1][1]}
        answer = NextClient().post_action(
            action,
            data if key is None else {**data, "_next_form_key": key},
            origin=f"/{group.pk}/",
            partial=zone,
            headers=headers,
        )
        assert _forms(envelope_of(answer).html_for_zone(zone)) == shown

    def test_a_page_visited_by_an_answer_names_its_own_record(self) -> None:
        group, chosen = (Group.objects.create(name=f"t:{name}") for name in "ab")
        [(_name, field)] = _page_forms(group, "switched")
        answer = NextClient().post_action(
            "record_switched",
            {"name": "t:new", "chosen": chosen.pk, RECORD_FIELD_NAME: field},
            origin=f"/{group.pk}/",
            partial="switched",
        )
        html = envelope_of(answer).html_for_zone("switched")
        assert _forms(html) == _page_forms(chosen, "switched")

    @pytest.mark.parametrize(
        ("name", "drawn"),
        [
            pytest.param("t:b", "b", id="kept"),
            pytest.param("t:closed", "c", id="closed"),
        ],
    )
    def test_a_form_drawn_on_the_post_keeps_the_name_for_its_record_alone(
        self, name: str, drawn: str
    ) -> None:
        rows = {row: Group.objects.create(name=f"t:{row}") for row in "abc"}
        names = {
            row: record_name(_GroupForm(instance=group)) for row, group in rows.items()
        }
        [(shown, field)] = _page_forms(rows["b"], "next")
        assert shown == names["a"]
        rows["a"].delete()
        answer = NextClient().post_action(
            "record_next",
            {"name": name, RECORD_FIELD_NAME: field},
            origin=f"/{rows['b'].pk}/",
            partial=True,
        )
        [built, other, sent] = _forms(envelope_of(answer).ops[0]["html"])
        assert built[0] == (names["a"] if drawn == "b" else names[drawn])
        assert (other[0], sent[0]) == (names["b"], names["a"])

    def test_a_create_form_drawn_on_the_post_takes_no_name_of_the_page(self) -> None:
        group = Group.objects.create(name="t:closed")
        last = Group.objects.create(name="t:last")
        [(shown, field)] = _page_forms(group, "next")
        last.delete()
        answer = NextClient().post_action(
            "record_next",
            {"name": "t:more", RECORD_FIELD_NAME: field},
            origin=f"/{group.pk}/",
            partial=True,
        )
        [built, _other, sent] = _forms(envelope_of(answer).ops[0]["html"])
        assert (built[0], sent[0]) == ("", shown)

    @pytest.mark.parametrize("other", ["new", "switched"])
    def test_a_button_of_another_form_brings_no_name(self, other: str) -> None:
        group, chosen = (Group.objects.create(name=f"t:{name}") for name in "ab")
        [(_name, field)] = _page_forms(chosen, other)
        answer = NextClient().post_action(
            "record_save",
            {"name": "", RECORD_FIELD_NAME: field},
            origin=f"/{group.pk}/",
            partial="own",
        )
        html = envelope_of(answer).html_for_zone("own")
        assert _forms(html) == _page_forms(group, "own")

    @pytest.mark.parametrize("name", ['"><b>', "a" * 17, "A" * 16, "0" * 15 + "\n"])
    def test_a_name_no_page_gives_is_not_shown(self, name: str) -> None:
        group = Group.objects.create(name="t:old")
        [(_name, own)] = _page_forms(group, "own")
        field = own.partition(":")[0] + ":" + name
        answer = NextClient().post_action(
            "record_save",
            {"name": "", RECORD_FIELD_NAME: field},
            origin=f"/{group.pk}/",
            partial="own",
        )
        html = envelope_of(answer).html_for_zone("own")
        assert _forms(html) == _page_forms(group, "own")

    def test_the_answer_to_a_create_names_the_record_it_made(self) -> None:
        group = Group.objects.create(name="t:old")
        answer = NextClient().post_action(
            "record_made", {"name": "t:made"}, origin=f"/{group.pk}/", partial="made"
        )
        made = Group.objects.get(name="t:made")
        names = _NAMED.findall(envelope_of(answer).html_for_zone("made"))
        assert names == [record_name(_GroupForm(instance=made))]


@pytest.mark.django_db()
@pytest.mark.parametrize(
    ("action", "named"),
    [
        pytest.param("record_step", True, id="form"),
        pytest.param("record_wizard", False, id="wizard"),
    ],
)
def test_a_wizard_over_a_saved_record_names_none(
    form_engine, csrf_request, action: str, *, named: bool
) -> None:
    Group.objects.create(name="stepped")
    template = form_engine.from_string(
        f'{{% form "{action}" %}}{{{{ form.name }}}}{{% endform %}}'
    )
    html = template.render(
        Context({"request": csrf_request, "current_page_module_path": __file__})
    )
    assert "stepped" in html
    assert (RECORD_ATTR in html) is named


def _inline(parent: Group) -> django_forms.BaseFormSet:
    rows = inlineformset_factory(Group, User.groups.through, fields=("user",))
    return rows(instance=parent)


def _generic_inline(parent: Group) -> django_forms.BaseFormSet:
    rows = generic_inlineformset_factory(
        Permission, ct_field="content_type", fk_field="codename", fields=("name",)
    )
    return rows(instance=parent)


def _rows(_parent: Group) -> django_forms.BaseFormSet:
    return modelformset_factory(Group, fields=("name",))(queryset=Group.objects.all())


def _plain_rows(_parent: Group) -> django_forms.BaseFormSet:
    return formset_factory(_PlainForm)()


class TestTheName:
    """The name follows the model and the primary key, and never asks the database."""

    @pytest.mark.django_db()
    @pytest.mark.parametrize(
        ("build", "named"),
        [
            pytest.param(_inline, True, id="inline"),
            pytest.param(_generic_inline, True, id="generic-inline"),
            pytest.param(_rows, False, id="model-rows"),
            pytest.param(_plain_rows, False, id="plain-rows"),
        ],
    )
    def test_an_inline_formset_takes_the_name_of_its_parent(
        self, build: Callable[[Group], django_forms.BaseFormSet], *, named: bool
    ) -> None:
        parent = Group.objects.create(name="parent")
        expected = record_name(_GroupForm(instance=parent)) if named else None
        assert named is (expected is not None)
        assert record_name(build(parent)) == expected

    @pytest.mark.django_db()
    def test_a_partly_loaded_record_costs_no_query(self) -> None:
        group = Group.objects.create(name="whole")
        whole = record_name(_GroupForm(instance=group))
        form = _GroupForm(instance=Group.objects.only("pk").get(pk=group.pk))
        with CaptureQueriesContext(connection) as queries:
            name = record_name(form)
        assert (name, len(queries)) == (whole, 0)

    @pytest.mark.parametrize(
        "form",
        [
            pytest.param(None, id="no-form"),
            pytest.param(_PlainForm(), id="plain"),
            pytest.param(_GroupForm(), id="unsaved"),
            pytest.param(_GroupForm(instance=Group(pk=7)), id="unsaved-with-a-key"),
        ],
    )
    def test_a_form_that_edits_no_saved_record_has_no_name(self, form: object) -> None:
        assert record_name(form) is None

    def test_a_record_without_its_key_has_no_name(self) -> None:
        group = Group(name="lost")
        group._state.adding = False
        assert record_name(_GroupForm(instance=group)) is None

    def test_a_key_the_form_edits_keeps_the_name_the_page_showed(self) -> None:
        class RenameForm(django_forms.ModelForm):
            class Meta:
                model = ContentType
                fields = ("app_label", "model")

        def record() -> ContentType:
            found = ContentType(pk=3, app_label="a", model="b")
            found._state.adding = False
            return found

        shown = record_name(RenameForm(instance=record()))

        class Request:
            POST = QueryDict("")
            FILES = QueryDict("")

        form = construct_form(RenameForm, {"instance": record()}, request=Request())
        form.instance.pk = 4
        assert record_name(form) == shown

    @isolate_apps("django.contrib.contenttypes")
    def test_a_relation_and_a_composite_key_name_the_record(self) -> None:
        class Shelf(Model):
            code = CharField(primary_key=True, max_length=9)

            class Meta:
                app_label = "contenttypes"

            def __str__(self) -> str:
                return self.code

        class Label(Model):
            shelf = OneToOneField(Shelf, CASCADE, primary_key=True)
            text = CharField(max_length=9)

            class Meta:
                app_label = "contenttypes"

            def __str__(self) -> str:
                return self.text

        class Slot(Model):
            pk = CompositePrimaryKey("shelf", "place")
            shelf = CharField(max_length=9)
            place = IntegerField()
            text = CharField(max_length=9)

            class Meta:
                app_label = "contenttypes"

            def __str__(self) -> str:
                return self.text

        def named(model: type[Model], *values: object) -> str | None:
            record = model.from_db("default", None, values)
            form_class = django_forms.modelform_factory(model, fields=("text",))
            return record_name(form_class(instance=record))

        names = [
            named(Label, "a", "x"),
            named(Label, "b", "x"),
            named(Slot, "a", 1, "x"),
            named(Slot, "a", 11, "x"),
            named(Slot, "a1", 1, "x"),
        ]
        assert None not in names
        assert len(set(names)) == len(names)
        assert named(Slot, "a", None, "x") is None
