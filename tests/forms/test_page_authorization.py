from pathlib import Path

import pytest
from django.contrib.auth.models import AnonymousUser, User
from django.core.exceptions import PermissionDenied
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.test import override_settings

from next.forms.backends import ActionMeta
from next.forms.dispatch import FormActionDispatch
from next.forms.dispatch.permissions import check_tree_access
from next.forms.origin import OriginMatch
from next.forms.signals import action_dispatched, form_access_denied
from next.pages.loaders import _load_python_module, load_page_module
from next.testing import NextClient, capture_signals, envelope_of
from tests.support import routed, write_page
from tests.support.access import client_as
from tests.support.cases.admission import RENDERED


_SITE_PAGES = Path(__file__).resolve().parent.parent / "site_pages"
_GUARDED_PAGE = _SITE_PAGES / "guarded" / "page.py"
_OPEN_PAGE = _SITE_PAGES / "board_forms" / "page.py"


@pytest.fixture(autouse=True)
def _guarded_page_action() -> None:
    """Register the guarded page's form, dropped again by the registry snapshot."""
    _load_python_module(_GUARDED_PAGE)


@pytest.fixture()
def next_client() -> NextClient:
    """Test client that posts form fields manually, without CSRF checks."""
    return NextClient(enforce_csrf_checks=False)


def _post_note(client: NextClient, note: str, **kwargs) -> HttpResponse:
    return client.post_action(
        "guarded_note_form", {"note": note}, origin="/guarded/", **kwargs
    )


def _post_guarded(client: NextClient, origin: str | None) -> HttpResponse:
    if origin is None:
        url = client.get_action_url("guarded_note_form")
        return client.post(url, {"note": "ok"})
    return client.post_action("guarded_note_form", {"note": "ok"}, origin=origin)


@pytest.mark.django_db()
class TestAnonymousSubmissionIsRefusedByThePage:
    """A guard step of the origin page answers a submission the page would refuse."""

    @pytest.mark.parametrize("note", ["x" * 20, "ok"], ids=["invalid", "valid"])
    def test_a_submission_gets_the_403_of_the_guard(
        self, next_client: NextClient, note: str
    ) -> None:
        assert _post_note(next_client, note).status_code == 403

    def test_no_page_context_value_reaches_the_body(
        self, next_client: NextClient
    ) -> None:
        response = _post_note(next_client, "x" * 20)
        assert b"classified" not in response.content

    @pytest.mark.parametrize("partial", [True, "guarded-zone"], ids=["form", "zone"])
    def test_a_partial_submission_is_refused_before_anything_renders(
        self, next_client: NextClient, partial
    ) -> None:
        response = _post_note(next_client, "x" * 20, partial=partial)
        assert response.status_code == 403
        assert b"classified" not in response.content

    def test_validate_probe_is_refused(self, next_client: NextClient) -> None:
        response = _post_note(
            next_client, "x" * 20, partial=True, headers={"X-Next-Validate": "note"}
        )
        assert response.status_code == 403


@pytest.mark.django_db()
class TestAuthorizedSubmissionIsUntouched:
    """A visitor the page would serve keeps the whole re-render behaviour."""

    @pytest.fixture()
    def member(self, next_client: NextClient) -> User:
        user = User.objects.create_user("member", password="pw")
        next_client.force_login(user)
        return user

    def test_invalid_submission_re_renders_the_origin(
        self, next_client: NextClient, member: User
    ) -> None:
        response = _post_note(next_client, "x" * 20)
        assert response.status_code == 200
        assert response["X-Next-Form"] == "invalid"

    def test_re_render_carries_the_page_context(
        self, next_client: NextClient, member: User
    ) -> None:
        response = _post_note(next_client, "x" * 20)
        assert b"classified" in response.content

    def test_zone_morph_renders_the_guarded_zone(
        self, next_client: NextClient, member: User
    ) -> None:
        response = _post_note(next_client, "x" * 20, partial="guarded-zone")
        assert response.status_code == 200
        assert envelope_of(response).zone_targets() == ["guarded-zone"]

    def test_valid_submission_runs_the_success_funnel(
        self, next_client: NextClient, member: User
    ) -> None:
        response = _post_note(next_client, "ok")
        assert response.status_code == 200
        assert b"classified" in response.content


_OWNER = """
from django.core.exceptions import PermissionDenied
from django.http import HttpRequest, HttpResponse

from next.forms import action
from next.pages import context


@context("member", guard=True)
def member(request: HttpRequest) -> bool:
    if not request.user.is_authenticated:
        raise PermissionDenied
    return True


@action("owned_note")
def owned_note() -> HttpResponse:
    return HttpResponse("saved")
"""


@pytest.fixture()
def guard_tree(tmp_path: Path) -> Path:
    """Write a page whose guard step guards its action, a page below it and another."""
    root = tmp_path / "pages"
    load_page_module(write_page(root, "notes", _OWNER, body="<h1>notes</h1>"))
    write_page(root, "notes/child")
    write_page(root, "open")
    return root


_METHOD_READING = """
from django import forms
from django.core.exceptions import PermissionDenied
from django.http import HttpRequest

from next.forms import Form
from next.pages import context


@context("seen", guard=True)
def seen(request: HttpRequest) -> str:
    if request.method != "GET":
        raise PermissionDenied
    return f"seen {request.method} {request.path}"


@context("live")
def live(request: HttpRequest) -> str:
    return f"live {request.method}"


class VisitNoteForm(Form):
    note = forms.CharField()

    def on_valid(self) -> None:
        return None
"""

_METHOD_READING_BODY = (
    '{% zone "seen" %}{{ seen }} {{ live }}{% endzone %}'
    '{% form "visit_note_form" zone="seen" %}{{ form.note }}{% endform %}'
)


@pytest.fixture()
def method_reading(tmp_path: Path) -> Path:
    """Write a page whose guard step refuses any method but the GET of a visit."""
    root = tmp_path / "pages"
    page_file = write_page(root, "visited", _METHOD_READING, body=_METHOD_READING_BODY)
    with override_settings(BASE_DIR=tmp_path):
        load_page_module(page_file)
    return root


@pytest.mark.django_db()
class TestGuardStepsAfterAHandler:
    """A render after the handler asks a guard step on the GET visit, not the POST."""

    def test_the_origin_re_render_asks_the_visit(self, method_reading: Path) -> None:
        with routed(method_reading):
            response = client_as("visitor").post_action(
                "visit_note_form", {"note": "ok"}, origin="/visited/"
            )
        assert response.status_code == 200
        assert b"seen GET /visited/ live POST" in response.content

    def test_the_zone_morph_asks_the_visit(self, method_reading: Path) -> None:
        with routed(method_reading):
            response = client_as("visitor").post_action(
                "visit_note_form", {"note": "ok"}, origin="/visited/", partial="seen"
            )
        assert response.status_code == 200
        html = envelope_of(response).html_for_zone("seen")
        assert "seen GET /visited/ live POST" in html


_LEAVING = """
from django import forms
from django.contrib.auth import SESSION_KEY, logout
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect

from next.forms import Form
from next.pages import context, page

page.public()


@context("member", guard=True)
DEF member(request: HttpRequest) -> str | HttpResponse:
    if SIGNED_OUT:
        return redirect("/login/")
    return "member"


@context("secret")
def secret(request: HttpRequest) -> str:
    return f"secret for {request.user}"


class LeaveForm(Form):
    note = forms.CharField()

    def on_valid(self, request: HttpRequest) -> None:
        logout(request)
"""

_LEAVING_BODY = (
    '{{ secret }} {{ member }}{% form "leave_form" %}{{ form.note }}{% endform %}'
)


@pytest.fixture(params=["sync", "async"])
def leaving(request: pytest.FixtureRequest, tmp_path: Path) -> Path:
    """Write a page whose guard step redirects a visitor its form action signs out."""
    source = (
        _LEAVING.replace("DEF", "def").replace(
            "SIGNED_OUT", "not request.user.is_authenticated"
        )
        if request.param == "sync"
        else _LEAVING.replace("DEF", "async def").replace(
            "SIGNED_OUT", "await request.session.aget(SESSION_KEY) is None"
        )
    )
    root = tmp_path / "pages"
    page_file = write_page(root, "club", source, body=_LEAVING_BODY)
    with override_settings(BASE_DIR=tmp_path):
        load_page_module(page_file)
    return root


@pytest.mark.django_db()
class TestAGuardStepAnswersTheReRenderAfterASignOut:
    """A guard step answering the re-render after a sign-out answers the POST."""

    def test_the_member_sees_the_page(self, leaving: Path) -> None:
        with routed(leaving):
            response = client_as("visitor").get("/club/")
        assert response.status_code == 200
        assert b"secret for visitor member" in response.content

    def test_the_re_render_answers_with_the_redirect(self, leaving: Path) -> None:
        with routed(leaving):
            response = client_as("visitor").post_action(
                "leave_form", {"note": "bye"}, origin="/club/"
            )
        assert response.status_code == 302
        assert response["Location"] == "/login/"
        assert b"secret" not in response.content

    def test_the_next_visit_answers_with_the_redirect(self, leaving: Path) -> None:
        client = client_as("visitor")
        with routed(leaving):
            client.post_action("leave_form", {"note": "bye"}, origin="/club/")
            response = client.get("/club/")
        assert response.status_code == 302
        assert response["Location"] == "/login/"


def _match(page_path: Path | None, origin: str) -> OriginMatch:
    return OriginMatch(page_path=page_path, url_kwargs={}, origin=origin)


def _tree_denial(
    request: HttpRequest,
    file_path: str,
    match: OriginMatch,
    *,
    scope: str = "page",
    public: bool = False,
) -> HttpResponseRedirect | None:
    meta = ActionMeta(
        name="a", uid="u", file_path=file_path, scope=scope, public=public
    )
    return check_tree_access(request, meta, match, {}, action_name="a", sender=object)


@pytest.mark.django_db()
class TestOwnerGuardStepsGuardTheAction:
    """The guard steps of the owner page answer its action whatever origin is posted."""

    @pytest.mark.parametrize(
        ("origin", "status"),
        [("/guarded/", 403), ("/", 403), ("/_next/csrf/", 403), (None, 400)],
    )
    def test_anonymous_submission_never_runs_the_action(
        self, next_client: NextClient, origin: str | None, status: int
    ) -> None:
        with capture_signals(action_dispatched) as recorder:
            response = _post_guarded(next_client, origin)
        assert response.status_code == status
        assert recorder.events == []

    @pytest.mark.parametrize(
        ("origin", "status"), [("/", 403), ("/_next/csrf/", 403), (None, 400)]
    )
    def test_a_member_still_needs_an_origin_in_the_subtree(
        self, next_client: NextClient, origin: str | None, status: int
    ) -> None:
        next_client.force_login(User.objects.create_user("member", password="pw"))
        with capture_signals(action_dispatched) as recorder:
            response = _post_guarded(next_client, origin)
        assert response.status_code == status
        assert recorder.events == []

    @pytest.mark.parametrize("origin", ["/guarded/", "/", "/_next/csrf/"])
    def test_the_refusal_is_audited(self, next_client: NextClient, origin: str) -> None:
        with capture_signals(form_access_denied) as recorder:
            _post_guarded(next_client, origin)
        assert [event.kwargs["reason"] for event in recorder.events] == ["denied"]

    @pytest.mark.parametrize(
        ("kind", "origin", "status", "reasons"),
        [
            ("anonymous", "/notes/child/", 403, ["denied"]),
            ("visitor", "/notes/child/", 200, []),
            ("anonymous", "/notes/", 403, ["denied"]),
            ("visitor", "/notes/", 200, []),
            ("visitor", "/open/", 403, ["denied"]),
        ],
    )
    def test_an_origin_answers_to_the_owner_guard(
        self, guard_tree: Path, kind: str, origin: str, status: int, reasons: list[str]
    ) -> None:
        with routed(guard_tree), capture_signals(form_access_denied) as recorder:
            response = client_as(kind).post_action("owned_note", {}, origin=origin)
        assert response.status_code == status
        assert [event.kwargs["reason"] for event in recorder.events] == reasons

    @pytest.mark.parametrize(
        ("file_path", "public"), [(str(_OPEN_PAGE), False), ("/elsewhere/x.py", True)]
    )
    def test_an_owner_without_a_guard_step_adds_nothing(
        self, http_request, file_path: str, public
    ) -> None:
        match = _match(None, "/_next/csrf/")
        assert _tree_denial(http_request(), file_path, match, public=public) is None

    def test_an_action_nothing_owns_or_states_is_refused(self, http_request) -> None:
        match = _match(None, "/_next/csrf/")
        with (
            capture_signals(form_access_denied) as recorder,
            pytest.raises(PermissionDenied),
        ):
            _tree_denial(http_request(), "/elsewhere/x.py", match)
        assert [event.kwargs["layer"] for event in recorder.events] == ["page"]

    def test_a_shared_action_answers_to_no_guard_step(self, rf) -> None:
        request = rf.post("/_next/form/x/")
        request.user = AnonymousUser()
        match = _match(_OPEN_PAGE, "/board/")
        denial = _tree_denial(request, str(_GUARDED_PAGE), match, scope="shared")
        assert denial is None

    def test_an_origin_through_a_symlink_runs_the_guard(self, rf, tmp_path) -> None:
        alias = tmp_path / "alias"
        alias.symlink_to(_GUARDED_PAGE.parent, target_is_directory=True)
        match = _match(alias / "child" / "page.py", "/alias/child/")
        request = rf.post("/_next/form/x/")
        request.user = AnonymousUser()
        with pytest.raises(PermissionDenied):
            _tree_denial(request, str(_GUARDED_PAGE), match)


_ANSWERING_OWNER = """
from django.http import HttpRequest, HttpResponse

from next.forms import action
from next.pages import page
from tests.support.cases.admission import RENDERED

page.public()


@action("exported_note")
def exported_note() -> HttpResponse:
    return HttpResponse("saved")


def render(request: HttpRequest) -> HttpResponse:
    RENDERED.append(request.path)
    return {answer}
"""

_ANSWERS = [
    'HttpResponse("paywall")',
    'HttpResponse("{}", content_type="application/json", status=403)',
    'HttpResponse(status=302, headers={"Location": "/login/"})',
]


@pytest.mark.django_db()
class TestRenderNeverAnswersAnAction:
    """A `render()` builds the body of its own page and never runs for an action."""

    @pytest.mark.parametrize("answer", _ANSWERS, ids=["html", "json-403", "redirect"])
    def test_the_action_runs_whatever_render_would_answer(
        self, tmp_path: Path, answer: str
    ) -> None:
        root = tmp_path / "pages"
        source = _ANSWERING_OWNER.format(answer=answer)
        page_path = write_page(root, "export", source)
        _load_python_module(page_path)
        RENDERED.clear()
        with routed(root), capture_signals(form_access_denied) as recorder:
            response = client_as("anonymous").post_action(
                "exported_note", {}, origin="/export/", page=page_path
            )
        assert (response.status_code, response.content) == (200, b"saved")
        assert recorder.events == []
        assert RENDERED == []


@pytest.mark.django_db()
class TestPageDenialIsAudited:
    """A refusal at the page layer reaches the same audit signal as a hook denial."""

    def test_the_denial_emits_its_own_layer(self, next_client: NextClient) -> None:
        with capture_signals(form_access_denied) as recorder:
            _post_note(next_client, "x" * 20)
        assert [event.kwargs["layer"] for event in recorder.events] == ["page"]

    def test_the_denial_names_the_action_and_the_sender(
        self, next_client: NextClient
    ) -> None:
        with capture_signals(form_access_denied) as recorder:
            _post_note(next_client, "x" * 20)
        event = recorder.events[0]
        assert event.sender is FormActionDispatch
        assert event.kwargs["action_name"] == "guarded_note_form"
        assert event.kwargs["reason"] == "denied"

    def test_an_authorized_submission_emits_nothing(
        self, next_client: NextClient
    ) -> None:
        user = User.objects.create_user("auditor", password="pw")
        next_client.force_login(user)
        with capture_signals(form_access_denied) as recorder:
            _post_note(next_client, "x" * 20)
        assert recorder.events == []
