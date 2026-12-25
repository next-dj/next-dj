from collections.abc import Callable, Generator
from datetime import UTC, datetime
from pathlib import Path
from typing import ClassVar

import pytest
from django import forms as django_forms
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, User
from django.contrib.messages import get_messages
from django.forms import BaseFormSet, formset_factory, modelformset_factory
from django.http import HttpResponse, HttpResponseRedirect

from next.forms import ActionGuard, ActionRegistration, Form, ModelForm, action
from next.forms.build import form_action_context_callable
from next.forms.formsets import submitted_rows
from next.forms.manager import form_action_manager
from next.forms.signals import form_access_denied
from next.forms.uid import ORIGIN_FIELD_NAME
from next.pages.loaders import _load_python_module
from next.permissions import add_perm
from next.testing import NextClient, SignalRecorder, capture_signals
from tests.support import bound_dependency, routed, write_page
from tests.support.cases.formset_actions import (
    DENIAL_CASES,
    ROWS_CASES,
    SCOPED_MODEL_FORMSETS,
    DenialCase,
    GroupRows,
    NameRow,
    NameRows,
    RowsCase,
    empty_kwargs_factory,
    kwargs_factory,
    plain_factory,
    unscoped_factory,
)


_ACTION = "rows_action"
_EDIT = "auth.edit_group"
_JOINED = datetime(2026, 1, 2, tzinfo=UTC)

pytestmark = pytest.mark.django_db()


def _serve(
    form_class: object, *, saves: bool = False, guard: ActionGuard | None = None
) -> list:
    """Register a handler over `form_class` and return the list of forms it gets."""
    handled: list = []

    def handler(form: object) -> HttpResponseRedirect:
        handled.append(form)
        if saves:
            form.save()
        return HttpResponseRedirect("/done/")

    form_action_manager.register_action(
        ActionRegistration(
            name=_ACTION,
            file_path=__file__,
            scope="shared",
            handler=handler,
            form_class=form_class,
            guard=guard,
            public=guard is None,
        )
    )
    return handled


def _rows(*names: str, saved: tuple[Group, ...] = ()) -> dict[str, str]:
    """Return the POST data of a formset, its leading rows naming the `saved` groups."""
    data = {"form-TOTAL_FORMS": str(len(names)), "form-INITIAL_FORMS": str(len(saved))}
    data.update({f"form-{index}-name": name for index, name in enumerate(names)})
    data.update({f"form-{index}-id": str(row.pk) for index, row in enumerate(saved)})
    return data


def _post(client, data: dict[str, str]) -> HttpResponse:
    url = form_action_manager.get_action_url(_ACTION)
    return client.post(url, data={ORIGIN_FIELD_NAME: "/", **data})


def _saved(*names: str) -> tuple[Group, ...]:
    return tuple(Group.objects.create(name=name) for name in names)


def _case_data(case: RowsCase) -> dict[str, str]:
    """Save the groups of `case` and return its POST data."""
    return _rows(*case.saved.values(), *case.fresh, saved=_saved(*case.saved))


def _names() -> list[str]:
    return list(Group.objects.order_by("pk").values_list("name", flat=True))


def _layers(recorder: SignalRecorder) -> list[tuple[str, str]]:
    return [
        (event.kwargs["layer"], event.kwargs["reason"])
        for event in recorder.events_for(form_access_denied)
    ]


@pytest.fixture()
def denials() -> Generator[SignalRecorder]:
    with capture_signals(form_access_denied) as recorder:
        yield recorder


class _PlainForm(django_forms.Form):
    """A Django form with no hook of the framework."""

    name = django_forms.CharField(max_length=20)


class _HookedForm(Form):
    """A form whose `get_initial` seeds its name."""

    name = django_forms.CharField(max_length=20)

    class Meta:
        """Unregistered, the tests build its action themselves."""

        abstract = True

    @classmethod
    def get_initial(cls) -> dict[str, str]:
        return {"name": "hooked"}


@pytest.mark.parametrize(
    ("form_class", "built", "initial"),
    [
        pytest.param(NameRows, NameRows, None, id="formset"),
        pytest.param(plain_factory, NameRows, None, id="factory"),
        pytest.param(empty_kwargs_factory, NameRows, None, id="empty-kwargs"),
        pytest.param(kwargs_factory, NameRows, [{"name": "Draft"}], id="kwargs"),
        pytest.param(_PlainForm, _PlainForm, {}, id="django-form"),
        pytest.param(_HookedForm, _HookedForm, {"name": "hooked"}, id="hooked"),
        pytest.param(
            lambda: (_HookedForm, {}),
            _HookedForm,
            {"name": "hooked"},
            id="hooked-empty-kwargs",
        ),
    ],
)
def test_a_get_and_a_post_build_the_same_form(
    client_no_csrf, rf, form_class: object, built: type, initial: object
) -> None:
    handled = _serve(form_class)
    shown = form_action_context_callable(form_class)(rf.get("/")).form
    response = _post(client_no_csrf, {"name": "Ada", **_rows("Ada")})
    assert (response.status_code, response["Location"]) == (302, "/done/")
    [posted] = handled
    assert (type(shown), type(posted)) == (built, built)
    assert (shown.initial, posted.initial) == (initial, initial)
    assert (shown.is_bound, posted.is_bound) == (False, True)


class TestUnscopedModelFormset:
    """A model formset that names no rows is refused, since Django takes the table."""

    @pytest.mark.parametrize(
        "form_class",
        [
            pytest.param(GroupRows, id="class"),
            pytest.param(lambda: GroupRows, id="factory"),
            pytest.param(unscoped_factory, id="factory-kwargs"),
        ],
    )
    def test_no_queryset_raises(self, client_no_csrf, rf, form_class: object) -> None:
        handled = _serve(form_class)
        with pytest.raises(TypeError, match=r'Group\w+Set .*{"queryset": \.\.\.}'):
            form_action_context_callable(form_class, _ACTION)(rf.get("/"))
        with pytest.raises(TypeError, match=rf"^Action '{_ACTION}': Group\w+Set"):
            _post(client_no_csrf, _rows("Ada"))
        assert handled == []

    @pytest.mark.parametrize(
        "form_class", SCOPED_MODEL_FORMSETS.values(), ids=SCOPED_MODEL_FORMSETS
    )
    def test_named_rows_are_served(self, rf, form_class: object) -> None:
        _saved("hidden")
        shown = form_action_context_callable(form_class)(rf.get("/")).form
        assert shown.initial_form_count() == 0


class _WordedRows(BaseFormSet):
    """A formset that words its own success message."""

    def get_success_message(self, cleaned_data: list[dict[str, object]]) -> str:
        return f"Saved {', '.join(str(row['name']) for row in cleaned_data)}."


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("form_class", "flashed"),
    [
        pytest.param(NameRows, [], id="no-hook"),
        pytest.param(
            formset_factory(NameRow, formset=_WordedRows),
            ["Saved Ada, Bob."],
            id="hook",
        ),
    ],
)
def test_a_success_message_reads_the_rows_of_its_formset(
    client_no_csrf, form_class: type, flashed: list[str]
) -> None:
    _serve(form_class)
    response = _post(client_no_csrf, _rows("Ada", "Bob"))
    assert response.status_code == 302
    assert [m.message for m in get_messages(response.wsgi_request)] == flashed


def _gated_rows(answers: dict[str, object], asked: list[str]) -> type:
    """Return a formset whose class and row form both declare `check_permissions`."""

    def answer(owner: str) -> object:
        asked.append(owner)
        return answers.get(owner)

    class GatedRow(django_forms.Form):
        name = django_forms.CharField(max_length=20)

        @classmethod
        def check_permissions(cls) -> object:
            return answer("row")

    class GatedRows(BaseFormSet):
        @classmethod
        def check_permissions(cls) -> object:
            return answer("set")

    return formset_factory(GatedRow, formset=GatedRows)


class TestViewPermissions:
    """`check_permissions` of a formset and of its row form answers before any row."""

    @pytest.mark.parametrize("case", DENIAL_CASES, ids=lambda case: case.id)
    @pytest.mark.parametrize("produced", [False, True], ids=["class", "factory"])
    @pytest.mark.parametrize(
        ("refuses", "expected"),
        [
            pytest.param("set", ["set"], id="set"),
            pytest.param("row", ["set", "row"], id="row"),
        ],
    )
    def test_the_first_refusal_answers(
        self,
        client_no_csrf,
        denials,
        case: DenialCase,
        refuses: str,
        expected: list[str],
        *,
        produced: bool,
    ) -> None:
        asked: list[str] = []
        rows = _gated_rows({refuses: case.refuse()}, asked)
        handled = _serve((lambda: rows) if produced else rows)
        response = _post(client_no_csrf, _rows("Ada"))
        assert response.status_code == case.status
        assert response.get("Location") == case.location
        assert asked == expected
        assert handled == []
        assert _layers(denials) == [("view", case.reason)]

    def test_both_allowing_reach_the_handler(self, client_no_csrf) -> None:
        asked: list[str] = []
        handled = _serve(_gated_rows({}, asked))
        assert _post(client_no_csrf, _rows("Ada")).status_code == 302
        assert asked == ["set", "row"]
        assert len(handled) == 1


def _hooked_rows(
    base: type, answer: Callable[[str | None], object], **options: object
) -> Callable[[], object]:
    """Return a factory of a model formset whose row form puts each row to `answer`."""

    class GroupRow(base):
        class Meta:
            model = Group
            fields: ClassVar[list[str]] = ["name"]
            abstract = True

        def has_object_permission(self) -> object:
            return answer(self.instance.name or None)

    rows = modelformset_factory(Group, form=GroupRow, **options)
    return lambda: (rows, {"queryset": Group.objects.order_by("pk")})


class TestRowHooks:
    """`has_object_permission` of the row form answers for every row a save reaches."""

    @pytest.mark.parametrize(
        "base",
        [
            pytest.param(ModelForm, id="framework-row"),
            pytest.param(django_forms.ModelForm, id="django-row"),
        ],
    )
    @pytest.mark.parametrize("case", ROWS_CASES, ids=lambda case: case.id)
    def test_each_row_is_asked(
        self, client_no_csrf, base: type, case: RowsCase
    ) -> None:
        asked: list[str | None] = []
        handled = _serve(_hooked_rows(base, asked.append))
        assert _post(client_no_csrf, _case_data(case)).status_code == 302
        assert asked == case.asked
        assert len(handled) == 1

    @pytest.mark.parametrize("case", DENIAL_CASES, ids=lambda case: case.id)
    def test_the_first_refusal_refuses_the_whole_set(
        self, client_no_csrf, denials, case: DenialCase
    ) -> None:
        asked: list[str | None] = []

        def answer(name: str | None) -> object:
            asked.append(name)
            return case.refuse() if name == "bob" else True

        handled = _serve(_hooked_rows(ModelForm, answer), saves=True)
        saved = _saved("ada", "bob", "cid")
        response = _post(client_no_csrf, _rows("eve", "bob", "cid", saved=saved))
        assert response.status_code == case.status
        assert response.get("Location") == case.location
        assert asked == ["ada", "bob"]
        assert handled == []
        assert _names() == ["ada", "bob", "cid"]
        assert _layers(denials) == [("object", case.reason)]

    @pytest.mark.parametrize("claimed", ["1", "0"], ids=["honest", "forged"])
    @pytest.mark.parametrize(
        ("base", "prefill"),
        [
            pytest.param(
                NameRow, lambda: {"initial": [{"name": "Draft"}]}, id="initial"
            ),
            pytest.param(
                django_forms.modelform_factory(Group, fields=["name"]),
                lambda: {"form_kwargs": {"instance": Group(name="Draft")}},
                id="instance",
            ),
        ],
    )
    def test_a_prefilled_new_row_is_asked_unchanged(
        self, client_no_csrf, denials, base: type, prefill: Callable, claimed: str
    ) -> None:
        class PrivateRow(base):
            def has_object_permission(self) -> bool:
                return False

        rows = formset_factory(PrivateRow, extra=0)
        handled = _serve(lambda: (rows, prefill()))
        data = {**_rows("Draft"), "form-INITIAL_FORMS": claimed}
        assert _post(client_no_csrf, data).status_code == 403
        assert handled == []
        assert _layers(denials) == [("object", "denied")]

    @pytest.mark.parametrize(
        ("prefill", "count"),
        [
            pytest.param({}, 0, id="blank"),
            pytest.param({"initial": [{"date_joined": _JOINED}]}, 1, id="initial"),
            pytest.param(
                {"form_kwargs": {"instance": User(date_joined=_JOINED)}},
                1,
                id="instance",
            ),
        ],
    )
    def test_a_field_with_a_default_worked_out_per_row_may_prefill_it(
        self, prefill: dict[str, object], count: int
    ) -> None:
        rows = modelformset_factory(User, fields=["date_joined"])
        joined = {"form-0-date_joined_0": "", "form-0-date_joined_1": ""}
        formset = rows(
            {"form-TOTAL_FORMS": "1", "form-INITIAL_FORMS": "0", **joined},
            queryset=User.objects.none(),
            **prefill,
        )
        [row] = formset.forms
        row.changed_data = []
        assert len(submitted_rows(formset)) == count

    def test_blank_rows_cost_no_query(self, django_assert_num_queries) -> None:
        rows = modelformset_factory(Group, fields=["name", "permissions"])
        formset = rows(_rows("", "", ""), queryset=Group.objects.none())
        assert len(formset.forms) == 3
        with django_assert_num_queries(0):
            assert submitted_rows(formset) == []

    def test_a_row_marked_for_deletion_is_asked(self, client_no_csrf, denials) -> None:
        rows = _hooked_rows(ModelForm, lambda _name: False, can_delete=True)
        _serve(rows, saves=True)
        data = {**_rows("ada", saved=_saved("ada")), "form-0-DELETE": "on"}
        assert _post(client_no_csrf, data).status_code == 403
        assert _names() == ["ada"]
        assert _layers(denials) == [("object", "denied")]


def _group_rows() -> object:
    return GroupRows, {"queryset": Group.objects.order_by("pk")}


@pytest.mark.usefixtures("isolated_permissions", "object_permission_backend")
class TestRegisteredPermission:
    """A registered guard permission answers for each row, or once for a set of none."""

    @pytest.fixture()
    def asked(self) -> list[str | None]:
        return []

    @pytest.fixture()
    def member(self, client_no_csrf, asked: list[str | None]):
        """Sign in a user whom the permission refuses the group `bob` and no object."""

        def edits(user: object, obj: Group | None) -> bool:
            asked.append(None if obj is None else obj.name)
            return obj is not None and obj.name != "bob"

        add_perm(_EDIT, edits)
        client_no_csrf.force_login(get_user_model().objects.create_user("ada"))
        return client_no_csrf

    @pytest.fixture()
    def handled(self) -> list:
        guard = ActionGuard(permissions=(_EDIT,))
        return _serve(_group_rows, saves=True, guard=guard)

    def test_every_allowed_row_is_saved(self, member, handled, asked) -> None:
        saved = _saved("ada", "cid")
        response = _post(member, _rows("eve", "cid", saved=saved))
        assert response.status_code == 302
        assert asked == ["ada", "cid"]
        assert len(handled) == 1
        assert _names() == ["eve", "cid"]

    @pytest.mark.parametrize(
        ("names", "expected"),
        [
            pytest.param(("eve", "bob", "cid"), ["ada", "bob"], id="unchanged-row"),
            pytest.param(("eve", "dan", "cid"), ["ada", "bob"], id="changed-row"),
        ],
    )
    def test_one_refused_row_refuses_the_set(
        self, member, handled, asked, denials, names: tuple[str, ...], expected: list
    ) -> None:
        saved = _saved("ada", "bob", "cid")
        assert _post(member, _rows(*names, saved=saved)).status_code == 403
        assert asked == expected
        assert handled == []
        assert _names() == ["ada", "bob", "cid"]
        assert _layers(denials) == [("object", "denied")]

    @pytest.mark.parametrize(
        "data",
        [
            pytest.param({}, id="no-management-form"),
            pytest.param({"form-TOTAL_FORMS": "x"}, id="broken-management-form"),
            pytest.param(_rows(), id="no-rows"),
            pytest.param(_rows(""), id="blank-row"),
            pytest.param(_rows("eve"), id="new-row"),
            pytest.param(
                {**_rows("eve"), "form-INITIAL_FORMS": "1", "form-0-id": "0"},
                id="foreign-row",
            ),
        ],
    )
    def test_a_set_of_no_saved_row_is_asked_without_an_object(
        self, member, handled, asked, denials, data: dict[str, str]
    ) -> None:
        assert _post(member, data).status_code == 403
        assert asked == [None]
        assert handled == []
        assert _names() == []
        assert _layers(denials) == [("object", "denied")]


def _rows_over(**access: object) -> type[BaseFormSet]:
    """Return a formset whose abstract row form states `access` in its `Meta`."""

    class GroupRow(ModelForm):
        class Meta:
            model = Group
            fields: ClassVar[list[str]] = ["name"]
            abstract = True

    for key, value in access.items():
        setattr(GroupRow.Meta, key, value)
    return modelformset_factory(Group, form=GroupRow, extra=0)


@pytest.mark.usefixtures("isolated_permissions", "object_permission_backend")
class TestMetaGuardOfTheRowForm:
    """The `Meta` guard of a form given to `@action` holds for the action."""

    @pytest.fixture(params=["class", "factory"])
    def serve(self, request) -> Callable[..., None]:
        """Declare an action that saves rows of a form stating the given access."""

        def declare(**access: object) -> None:
            rows = _rows_over(**access)

            class Scoped(rows):
                def __init__(self, *args: object, **kwargs: object) -> None:
                    queryset = Group.objects.order_by("pk")
                    super().__init__(*args, **{**kwargs, "queryset": queryset})

            produced = request.param == "factory"

            @action(
                _ACTION,
                form_class=(lambda: Scoped) if produced else Scoped,
                public=True,
            )
            def save(form: BaseFormSet) -> HttpResponseRedirect:
                form.save()
                return HttpResponseRedirect("/done/")

        return declare

    def test_an_anonymous_post_is_sent_to_the_login(
        self, client_no_csrf, serve
    ) -> None:
        serve(login_required=True)
        response = _post(client_no_csrf, _rows("eve", saved=_saved("ada")))
        assert response.status_code == 302
        assert response["Location"].startswith("/accounts/login/")
        assert _names() == ["ada"]

    @pytest.mark.parametrize(
        ("access", "status", "names"),
        [
            pytest.param({"login_required": True}, 302, ["eve"], id="login"),
            pytest.param(
                {"permission_required": "auth.change_group"}, 403, ["ada"], id="model"
            ),
            pytest.param(
                {"permission_required": _EDIT}, 403, ["ada"], id="registered-refused"
            ),
        ],
    )
    def test_a_member_is_held_to_the_permission(
        self,
        client_no_csrf,
        serve,
        access: dict[str, object],
        status: int,
        names: list[str],
    ) -> None:
        add_perm(_EDIT, lambda _user, obj: obj is not None and obj.name != "ada")
        client_no_csrf.force_login(User.objects.create_user("member"))
        serve(**access)
        response = _post(client_no_csrf, _rows("eve", saved=_saved("ada")))
        assert response.status_code == status
        assert _names() == names


_PAGE = """
from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.forms import modelformset_factory

from next import action, context
from next.deps import Depends

template = "<h1>{{ names }}</h1>"

GroupRows = modelformset_factory(Group, fields=["name"], extra=0)


@context("names")
def names(groups=Depends("groups")) -> str:
    return ",".join(group.name for group in groups)


def build_rows(groups=Depends("groups")):
    return GroupRows, {"queryset": groups}


@action("save_rows", form_class=build_rows)
def save_rows(form) -> None:
    form.save()


@action("refuse_rows", form_class=build_rows)
def refuse_rows(form) -> None:
    form.save()
    raise ValidationError("Taken")
"""


@pytest.mark.parametrize(
    ("action", "names"),
    [
        pytest.param("save_rows", ("eve", ""), id="invalid"),
        pytest.param("refuse_rows", ("eve", "dan"), id="refused"),
    ],
)
def test_a_failed_model_formset_re_renders_the_stored_rows(
    tmp_path: Path, action: str, names: tuple[str, ...]
) -> None:
    root = tmp_path / "pages"
    _load_python_module(write_page(root, "groups", _PAGE))
    data = _rows(*names, saved=_saved("ada", "bob"))
    with bound_dependency("groups", lambda: Group.objects.order_by("pk")), routed(root):
        response = NextClient().post_action(action, data, origin="/groups/")
    assert response.status_code == 200
    assert response["X-Next-Form"] == "invalid"
    assert "<h1>ada,bob</h1>" in response.content.decode()
    assert _names() == ["ada", "bob"]
