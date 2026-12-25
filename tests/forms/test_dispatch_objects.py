import logging
from collections.abc import Callable, Generator
from pathlib import Path
from typing import Any, ClassVar, Literal

import pytest
from django import forms as django_forms
from django.contrib.auth.models import Group
from django.core.exceptions import BadRequest
from django.db import connection
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.test import RequestFactory
from django.test.utils import CaptureQueriesContext

from next.deps import DObject, UnboundObjectError
from next.deps.objects import SCOPE_DEPENDENCY
from next.forms import (
    ActionRegistration,
    Form,
    FormWizard,
    PermissionOutcome,
    RegistryFormActionBackend,
)
from next.forms.dispatch import FormActionDispatch
from next.forms.dispatch.responses import MISSING_ORIGIN
from next.forms.signals import action_dispatched
from next.forms.uid import ORIGIN_FIELD_NAME
from next.pages.loaders import _load_python_module
from next.partial.headers import VALIDATE
from next.testing import NextClient, capture_signals, envelope_of
from tests.support import bound_dependency, routed, write_page
from tests.support.access import client_as
from tests.support.cases.admission import RAN
from tests.support.statements import group_reads


_FAKE_FILE = "/fake/myapp/forms.py"
_ACTION = "object_action"
_DISPATCH_LOGGER = "next.forms.dispatch"


@pytest.fixture()
def origins(tmp_path: Path) -> Generator[None, None, None]:
    """Route a page without URL kwargs and a page capturing an int `group`."""
    root = tmp_path / "pages"
    write_page(root, "plain")
    write_page(root, "[int:group]")
    with routed(root):
        yield


def _redirect() -> HttpResponseRedirect:
    return HttpResponseRedirect("/done/")


def _handler_object(group: DObject[Group]) -> HttpResponseRedirect:
    return _redirect()


def _handler_parent(
    group: DObject[Group, Literal["permissions"]],
) -> HttpResponseRedirect:
    return _redirect()


def _form_handler(form: Form) -> HttpResponseRedirect:
    return _redirect()


class _InitialObjectForm(Form):
    """Form whose `get_initial` loads a row by the origin URL kwarg."""

    name = django_forms.CharField(required=False)

    class Meta:
        """Unregistered, so the project-wide `DObject` checks never see it."""

        abstract = True

    @classmethod
    def get_initial(cls, group: DObject[Group]) -> dict[str, Any]:
        return {"name": group.name}


class _KwargsObjectForm(Form):
    """Form whose `get_form_kwargs` loads a row by the origin URL kwarg."""

    name = django_forms.CharField(required=False)

    class Meta:
        """Unregistered, so the project-wide `DObject` checks never see it."""

        abstract = True

    @classmethod
    def get_form_kwargs(
        cls, request: HttpRequest, group: DObject[Group]
    ) -> dict[str, Any]:
        return {"initial": {"name": group.name}}


class _ObjectStep(Form):
    """Single wizard step."""

    class Meta:
        """Open to everyone on purpose."""

        public = True

    name = django_forms.CharField(required=False)


class _ObjectWizard(FormWizard):
    """Wizard whose view gate loads a row by the origin URL kwarg."""

    class Meta:
        """One step, unregistered so the global manager never sees it."""

        abstract = True
        steps: ClassVar = [("only", _ObjectStep)]

    @classmethod
    def check_permissions(cls, group: DObject[Group]) -> PermissionOutcome:
        return True


def _with_handler(handler: Callable[..., object]) -> ActionRegistration:
    return ActionRegistration(
        name=_ACTION, file_path=_FAKE_FILE, scope="shared", handler=handler, public=True
    )


def _with_form(form_class: type[Form]) -> ActionRegistration:
    return ActionRegistration(
        name=_ACTION,
        file_path=_FAKE_FILE,
        scope="shared",
        handler=_form_handler,
        form_class=form_class,
        public=True,
    )


def _with_wizard() -> ActionRegistration:
    return ActionRegistration(
        name=_ACTION,
        file_path=_FAKE_FILE,
        scope="shared",
        wizard_class=_ObjectWizard,
        public=True,
    )


_LOADERS = (
    pytest.param(_with_handler(_handler_object), id="handler"),
    pytest.param(_with_form(_InitialObjectForm), id="get_initial"),
    pytest.param(_with_form(_KwargsObjectForm), id="get_form_kwargs"),
)
_BRANCHES = pytest.mark.parametrize(
    "registration", [*_LOADERS, pytest.param(_with_wizard(), id="wizard")]
)


def _dispatch(registration: ActionRegistration, origin: str | None) -> HttpResponse:
    backend = RegistryFormActionBackend()
    backend.register_action(registration)
    meta = backend.get_meta(_ACTION)
    assert meta is not None
    data = {} if origin is None else {ORIGIN_FIELD_NAME: origin}
    request = RequestFactory().post("/_next/form/x/", data)
    return FormActionDispatch.dispatch(backend, request, _ACTION, meta)


@pytest.mark.usefixtures("scoped_models", "origins")
@pytest.mark.django_db()
class TestUnboundObjectOnDispatch:
    """A `DObject` kwarg the posted origin lacks is a bad request, not a crash."""

    @_BRANCHES
    def test_an_origin_without_the_kwarg_is_a_bad_request(
        self, registration: ActionRegistration, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level(logging.WARNING, logger=_DISPATCH_LOGGER):
            response = _dispatch(registration, "/plain/")
        assert response.status_code == 400
        assert f"{_ACTION!r}" in response.content.decode()
        assert any(
            _ACTION in record.getMessage() and "'group'" in record.getMessage()
            for record in caplog.records
        )

    @pytest.mark.parametrize("registration", _LOADERS)
    def test_a_missing_origin_is_a_bad_request(
        self, registration: ActionRegistration
    ) -> None:
        with pytest.raises(BadRequest, match=MISSING_ORIGIN):
            _dispatch(registration, None)

    def test_a_missing_parent_still_raises(self) -> None:
        with pytest.raises(UnboundObjectError) as caught:
            _dispatch(_with_handler(_handler_parent), "/7/")
        assert caught.value.parent is True
        assert caught.value.key == "permissions"


_EDIT_PAGE = """
from django import forms
from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.http import HttpResponse

from next import context
from next.deps import Depends, DObject
from next.forms import Form, ModelForm, action, formset_factory

template = "<h1>{{ shown.name }}</h1>{{ title }}"


@context("shown")
def shown(group: DObject[Group]) -> Group:
    return group


@context("title")
def title(group: DObject[Group]) -> str:
    return f"<p>{group.name}</p>"


class GroupEditForm(ModelForm):
    confirm = forms.CharField()

    class Meta:
        model = Group
        fields = ("name",)
        abstract = True

    @classmethod
    def get_initial(cls, group: DObject[Group]) -> Group:
        return group


@action("group_edit", form_class=GroupEditForm)
def update_group(form: GroupEditForm) -> HttpResponse:
    form.save()
    return HttpResponse(form.instance.name)


class GroupMarkForm(Form):
    note = forms.CharField()

    class Meta:
        abstract = True

    @classmethod
    def get_initial(cls, group: DObject[Group]) -> dict[str, str]:
        group.name = "t:marked"
        return {"note": group.name}


@action("group_mark", form_class=GroupMarkForm)
def mark_group(form: GroupMarkForm) -> HttpResponse:
    return HttpResponse("marked")


@action("group_refuse", form_class=GroupEditForm)
def refuse_group(group: DObject[Group]) -> HttpResponse:
    group.name = "t:changed"
    group.save()
    raise ValidationError("Taken")


class GroupToldForm(GroupEditForm):
    class Meta(GroupEditForm.Meta):
        pass

    def on_invalid(self, group: DObject[Group]) -> HttpResponse:
        return HttpResponse(f"told {group.name}")


@action("group_told", form_class=GroupToldForm)
def tell_group(group: DObject[Group]) -> HttpResponse:
    return refuse_group(group)


class GroupRowForm(GroupEditForm):
    class Meta(GroupEditForm.Meta):
        abstract = True


def group_rows(group: DObject[Group]) -> tuple[type, dict[str, object]]:
    return formset_factory(GroupRowForm), {"form_kwargs": {"instance": group}}


@action("group_rows", form_class=group_rows)
def save_group_rows(form) -> HttpResponse:
    return HttpResponse("saved")


class GroupsToldForm(Form):
    class Meta:
        abstract = True

    def on_invalid(self, groups=Depends("groups")) -> HttpResponse:
        return HttpResponse(",".join(group.name for group in groups))


@action("groups_told", form_class=GroupsToldForm)
def tell_groups(groups=Depends("groups")) -> HttpResponse:
    for group in groups:
        group.name = "t:changed"
    raise ValidationError("Taken")
"""

_RULED_EDIT_PAGE = "from next.pages import page\n" + _EDIT_PAGE.replace(
    '@context("shown")',
    'page.permission_required("auth.change_group", obj=DObject[Group])\n\n\n'
    '@context("shown", guard=True)',
)


@pytest.fixture()
def ruled_edit_page(
    tmp_path: Path, scoped_models: None
) -> Generator[NextClient, None, None]:
    """Route an edit page whose rule loads the row its guard step returns."""
    root = tmp_path / "pages"
    _load_python_module(write_page(root, "[int:group]", _RULED_EDIT_PAGE))
    with bound_dependency(SCOPE_DEPENDENCY, lambda: "t"), routed(root):
        yield client_as("superuser")


@pytest.mark.django_db()
@pytest.mark.parametrize(
    ("partial", "headers"),
    [
        pytest.param(False, {}, id="full"),
        pytest.param(True, {}, id="partial"),
        pytest.param(True, {VALIDATE: "name"}, id="validated"),
    ],
)
@pytest.mark.parametrize(
    ("action", "data"),
    [
        pytest.param("group_edit", {"name": "t:new"}, id="form"),
        pytest.param(
            "group_rows",
            {
                "form-TOTAL_FORMS": "1",
                "form-INITIAL_FORMS": "0",
                "form-0-name": "t:new",
            },
            id="formset",
        ),
    ],
)
def test_a_guard_answer_the_form_wrote_into_is_asked_again(
    ruled_edit_page: NextClient,
    action: str,
    data: dict[str, str],
    headers: dict[str, str],
    *,
    partial: bool,
) -> None:
    group = Group.objects.create(name="t:old")
    response = ruled_edit_page.post_action(
        action, data, origin=f"/{group.pk}/", partial=partial, headers=headers
    )
    assert response.status_code == 200
    assert "<h1>t:old</h1>" in response.content.decode()


@pytest.fixture()
def edit_page(tmp_path: Path, scoped_models: None) -> Generator[None, None, None]:
    """Route an edit page whose context and `ModelForm` load one `DObject` row."""
    root = tmp_path / "pages"
    _load_python_module(write_page(root, "[int:group]", _EDIT_PAGE))
    with bound_dependency(SCOPE_DEPENDENCY, lambda: "t"), routed(root):
        yield


@pytest.mark.django_db()
@pytest.mark.usefixtures("edit_page")
class TestInvalidModelFormRerender:
    """An invalid or refused `ModelForm` re-renders its origin over the stored row."""

    @pytest.mark.parametrize("partial", [False, True], ids=["full", "partial"])
    @pytest.mark.parametrize(
        ("action", "data"),
        [
            pytest.param("group_edit", {"name": "t:new"}, id="invalid"),
            pytest.param(
                "group_refuse", {"name": "t:new", "confirm": "y"}, id="refused"
            ),
        ],
    )
    def test_the_page_shows_the_stored_row(
        self, action: str, data: dict[str, str], *, partial: bool
    ) -> None:
        group = Group.objects.create(name="t:old")
        response = NextClient().post_action(
            action, data, origin=f"/{group.pk}/", partial=partial
        )
        assert response.status_code == 200
        assert response["X-Next-Form"] == "invalid"
        html = response.content.decode()
        assert "<h1>t:old</h1>" in html
        assert "t:new" not in html
        assert "t:changed" not in html
        assert Group.objects.get(pk=group.pk).name == "t:old"

    @pytest.mark.parametrize("partial", [False, True], ids=["full", "partial"])
    @pytest.mark.parametrize(
        ("action", "data"),
        [
            pytest.param("group_edit", {"name": "t:new"}, id="edited-by-the-form"),
            pytest.param("group_mark", {}, id="changed-by-a-hook"),
        ],
    )
    def test_the_re_render_reads_the_admission_row_without_a_query(
        self, action: str, data: dict[str, str], *, partial: bool
    ) -> None:
        group = Group.objects.create(name="t:old")

        with CaptureQueriesContext(connection) as queries:
            response = NextClient().post_action(
                action, data, origin=f"/{group.pk}/", partial=partial
            )

        assert (response["X-Next-Form"], len(group_reads(queries))) == ("invalid", 2)
        assert "<h1>t:old</h1>" in response.content.decode()

    @pytest.mark.parametrize("confirm", ["", "y"], ids=["invalid", "refused"])
    def test_an_on_invalid_hook_reads_the_stored_row(self, confirm: str) -> None:
        group = Group.objects.create(name="t:old")
        response = NextClient().post_action(
            "group_told", {"name": "t:new", "confirm": confirm}, origin=f"/{group.pk}/"
        )
        assert response.content == b"told t:old"

    def test_an_on_invalid_hook_reads_a_stored_queryset(self) -> None:
        group = Group.objects.create(name="t:old")
        with bound_dependency("groups", Group.objects.all):
            response = NextClient().post_action(
                "groups_told", {}, origin=f"/{group.pk}/"
            )
        assert response.content == b"t:old"

    def test_a_valid_post_saves_through_the_shared_row(self) -> None:
        group = Group.objects.create(name="t:old")
        response = NextClient().post_action(
            "group_edit", {"name": "t:new", "confirm": "y"}, origin=f"/{group.pk}/"
        )
        assert response.content == b"t:new"
        group.refresh_from_db()
        assert group.name == "t:new"


_GUARDED_ZONE = """
from django import forms
from django.contrib.auth.models import Group
from django.core.exceptions import BadRequest, PermissionDenied
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect

from next.deps import Depends, DObject
from next.forms import Form, action
from next.pages import context, page
from next.partial import Patches
from tests.support.cases.admission import RAN

page.public()

RAISED = {
    "t:barred": PermissionDenied,
    "t:garbled": BadRequest,
    "t:broken": RuntimeError,
}


def verb(request: HttpRequest) -> str:
    return request.method or ""


@context("alive", guard=True)
def alive(group: int, method: str = Depends(verb)) -> bool | HttpResponseRedirect:
    row = Group.objects.filter(pk=group).first()
    if row is None:
        raise Http404
    if row.name in RAISED:
        raise RAISED[row.name]
    if row.name == "t:retired":
        return HttpResponseRedirect("/retired/")
    return True


@context("label")
def label(request: HttpRequest) -> str:
    RAN.append(f"label {request.method}")
    return request.method or ""


@context("name")
def name(request: HttpRequest, group: DObject[Group]) -> str:
    RAN.append(f"name {request.method}")
    return group.name


class GroupNoteForm(Form):
    note = forms.CharField()

    class Meta:
        abstract = True


@action("group_note", form_class=GroupNoteForm)
def group_note(form: GroupNoteForm) -> HttpResponse:
    return HttpResponse("noted")


@action("group_verb")
def group_verb(method: str = Depends(verb)) -> HttpResponse:
    return HttpResponse(method)


@action("group_rename")
def group_rename(request: HttpRequest, group: DObject[Group]) -> HttpResponse:
    RAN.append("handler")
    group.name = "t:new"
    group.save()
    return Patches(request).morph(zone="shown").morph(zone="shown").response()


@action("group_bump")
def group_bump(request: HttpRequest, group: int) -> HttpResponse:
    Group.objects.filter(pk=group).update(name="t:bumped")
    return Patches(request).morph(zone="shown").response()


@action("group_retire")
def group_retire(request: HttpRequest, group: DObject[Group]) -> HttpResponse:
    group.name = "t:retired"
    group.save()
    return Patches(request).morph(zone="shown").response()


@action("group_retire_loose", atomic=False)
def group_retire_loose(request: HttpRequest, group: DObject[Group]) -> HttpResponse:
    return group_retire(request, group)


@action("group_close", form_class=GroupNoteForm)
def group_close(group: DObject[Group], form: GroupNoteForm) -> None:
    group.name = "t:retired"
    group.save()


@action("group_end", form_class=GroupNoteForm)
def group_end(group: DObject[Group], form: GroupNoteForm) -> None:
    note = form.cleaned_data["note"]
    if note == "deleted":
        Group.objects.filter(pk=group.pk).delete()
    else:
        Group.objects.filter(pk=group.pk).update(name=f"t:{note}")


@action("group_drop")
def group_drop(request: HttpRequest, group: DObject[Group]) -> HttpResponse:
    Group.objects.filter(pk=group.pk).delete()
    return Patches(request).morph(zone="shown").response()
"""

_SHOWN = '<h1>group</h1>{% zone "shown" %}<p>{{ name }}</p>{% endzone %}'


@pytest.fixture()
def guarded_zone(tmp_path: Path, scoped_models: None) -> Generator[Group, None, None]:
    """Route a page whose guard step reads the row its actions write."""
    root = tmp_path / "pages"
    _load_python_module(write_page(root, "[int:group]", _GUARDED_ZONE, body=_SHOWN))
    RAN.clear()
    with bound_dependency(SCOPE_DEPENDENCY, lambda: "t"), routed(root):
        yield Group.objects.create(name="t:old")


@pytest.mark.django_db()
class TestGuardStepValuesAcrossAHandler:
    """A guard step is asked once before a handler and read again once it ran."""

    @pytest.mark.parametrize(
        ("action", "name"),
        [
            pytest.param("group_rename", "t:new", id="through-the-row"),
            pytest.param("group_bump", "t:bumped", id="past-the-row"),
        ],
    )
    def test_a_morph_after_the_write_shows_the_new_value(
        self, guarded_zone: Group, action: str, name: str
    ) -> None:
        response = NextClient().post_action(
            action, {}, origin=f"/{guarded_zone.pk}/", partial="shown"
        )
        html = envelope_of(response).html_for_zone("shown")
        assert name in html
        assert "t:old" not in html

    def test_the_dispatch_loads_the_row_and_each_morph_runs_the_body(
        self, guarded_zone: Group
    ) -> None:
        NextClient().post_action(
            "group_rename", {}, origin=f"/{guarded_zone.pk}/", partial="shown"
        )
        assert RAN == ["handler", "name GET", "name GET"]

    def test_a_re_render_without_a_handler_reuses_only_the_guard_answers(
        self, guarded_zone: Group
    ) -> None:
        response = NextClient().post_action(
            "group_note", {"note": ""}, origin=f"/{guarded_zone.pk}/"
        )
        assert response["X-Next-Form"] == "invalid"
        assert b"<p>t:old</p>" in response.content
        assert RAN == ["label GET", "name GET"]

    def test_a_handler_resolves_its_dependencies_on_the_post(
        self, guarded_zone: Group
    ) -> None:
        response = NextClient().post_action(
            "group_verb", {}, origin=f"/{guarded_zone.pk}/"
        )
        assert response.content == b"POST"

    @pytest.mark.parametrize(
        ("name", "stored"),
        [
            pytest.param("group_retire", "t:old", id="rolled-back"),
            pytest.param("group_retire_loose", "t:retired", id="no-transaction"),
        ],
    )
    def test_a_guard_redirect_that_stops_the_handler_refuses_the_action(
        self,
        guarded_zone: Group,
        django_capture_on_commit_callbacks,
        name: str,
        stored: str,
    ) -> None:
        with (
            capture_signals(action_dispatched) as recorder,
            django_capture_on_commit_callbacks(execute=True),
        ):
            response = NextClient().post_action(
                name, {}, origin=f"/{guarded_zone.pk}/", partial="shown"
            )
        assert envelope_of(response).ops == [
            {"op": "visit", "href": "/retired/", "refused": True}
        ]
        assert recorder.events == []
        guarded_zone.refresh_from_db()
        assert guarded_zone.name == stored

    @pytest.mark.parametrize(
        ("partial", "status"),
        [
            pytest.param("shown", 200, id="runtime"),
            pytest.param(False, 302, id="no-runtime"),
        ],
    )
    def test_a_guard_redirect_after_the_commit_reports_the_action_once(
        self,
        guarded_zone: Group,
        django_capture_on_commit_callbacks,
        partial,
        status: int,
    ) -> None:
        with (
            capture_signals(action_dispatched) as recorder,
            django_capture_on_commit_callbacks(execute=True),
        ):
            response = NextClient().post_action(
                "group_close",
                {"note": "x"},
                origin=f"/{guarded_zone.pk}/",
                partial=partial,
            )
        assert response.status_code == status
        if partial:
            assert envelope_of(response).ops == [{"op": "visit", "href": "/retired/"}]
        assert [e.kwargs["response_status"] for e in recorder.events] == [status]
        guarded_zone.refresh_from_db()
        assert guarded_zone.name == "t:retired"

    @pytest.mark.parametrize("partial", ["shown", False], ids=["runtime", "no-runtime"])
    @pytest.mark.parametrize(
        ("note", "status"),
        [
            pytest.param("deleted", 404, id="not-found"),
            pytest.param("barred", 403, id="forbidden"),
            pytest.param("garbled", 400, id="bad-request"),
            pytest.param("broken", 500, id="error"),
        ],
    )
    def test_a_guard_raising_after_the_commit_reports_the_action_once(
        self,
        guarded_zone: Group,
        django_capture_on_commit_callbacks,
        note: str,
        status: int,
        partial,
    ) -> None:
        with (
            capture_signals(action_dispatched) as recorder,
            django_capture_on_commit_callbacks(execute=True),
        ):
            response = NextClient(raise_request_exception=False).post_action(
                "group_end",
                {"note": note},
                origin=f"/{guarded_zone.pk}/",
                partial=partial,
            )
        assert response.status_code == status
        assert [e.kwargs["response_status"] for e in recorder.events] == [status]

    def test_a_row_the_handler_deleted_answers_as_a_fresh_get(
        self, guarded_zone: Group
    ) -> None:
        response = NextClient().post_action(
            "group_drop", {}, origin=f"/{guarded_zone.pk}/", partial="shown"
        )
        assert response.status_code == 404
