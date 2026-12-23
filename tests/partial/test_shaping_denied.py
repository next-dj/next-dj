from pathlib import Path

import pytest
from django.contrib.auth.models import Group
from django.http import HttpResponse
from django.test import override_settings

from next.forms.signals import action_dispatched
from next.pages.loaders import load_page_module
from next.partial.headers import CONTENT_TYPE, REQUEST_FLAG, ROUTER, VALIDATE
from next.testing import NextClient, capture_signals, envelope_of
from tests.support import routed, write_page
from tests.support.access import client_as
from tests.support.cases.admission import RAN


pytestmark = pytest.mark.django_db

_OPEN = """
from django import forms
from django.contrib.auth import logout
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.middleware.csrf import rotate_token

from next.forms import Form, action
from next.pages import page

page.public()


class PaywalledForm(Form):
    name = forms.CharField()

    @classmethod
    def check_permissions(cls) -> HttpResponse:
        return HttpResponseRedirect("/paywall/")


class PaywalledRowForm(Form):
    name = forms.CharField()

    def has_object_permission(self) -> HttpResponse:
        return HttpResponseRedirect("/paywall/")


class UnsafeForm(Form):
    name = forms.CharField()

    @classmethod
    def check_permissions(cls) -> HttpResponse:
        return HttpResponse(status=302, headers={"Location": "javascript:alert(1)"})


class UnpaidForm(Form):
    name = forms.CharField()

    @classmethod
    def check_permissions(cls) -> HttpResponse:
        return HttpResponse("unpaid", status=402)


class LadenForm(Form):
    name = forms.CharField()

    @classmethod
    def check_permissions(cls, request: HttpRequest) -> HttpResponse:
        rotate_token(request)
        response = HttpResponseRedirect("/paywall/")
        response["X-Gate"] = "shut"
        response["Vary"] = "Accept-Language, Cookie"
        response["Cache-Control"] = "public, max-age=60"
        response.set_cookie("plan", "none", httponly=True)
        return response


def paywalled_factory() -> tuple[type[Form], dict[str, object]]:
    return PaywalledForm, {"initial": {}}


@action("needs_login", login_required=True)
def needs_login() -> HttpResponse:
    return HttpResponse("ran")


@action("needs_plan", form_class=paywalled_factory)
def needs_plan(form: PaywalledForm) -> HttpResponse:
    return HttpResponse("ran")


@action("laden_redirect")
def laden_redirect(request: HttpRequest) -> HttpResponse:
    return LadenForm.check_permissions(request)


@action("moved")
def moved(request: HttpRequest) -> HttpResponse:
    status = int(request.POST["status"])
    return HttpResponse(status=status, headers={"Location": request.POST["to"]})


class DivertedForm(Form):
    age = forms.IntegerField()

    def on_invalid(self, request: HttpRequest) -> HttpResponse:
        logout(request)
        response = HttpResponseRedirect("/help/")
        response.set_cookie("hint", "age")
        return response


class ResentForm(Form):
    name = forms.CharField()

    @classmethod
    def check_permissions(cls) -> HttpResponse:
        return HttpResponse(status=307, headers={"Location": "/paywall/"})
"""

_MEMBERS = """
from django.http import HttpResponse

from next.forms import action
from next.pages import page

page.login_required()


@action("member_note")
def member_note() -> HttpResponse:
    return HttpResponse("ran")
"""

_GATED = """
from django.http import HttpResponse, HttpResponseRedirect

from next.forms import action
from next.pages import context, page

page.public()


@context("plan", guard=True)
def plan() -> HttpResponse:
    return HttpResponseRedirect("/paywall/")


@action("gated_note")
def gated_note() -> HttpResponse:
    return HttpResponse("ran")
"""

_CLUB = """
from django import forms
from django.contrib.auth import logout
from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect

from next.forms import Form
from next.pages import context, page

page.public()


@context("member", guard=True)
def member(request: HttpRequest) -> str | HttpResponse:
    return "member" if request.user.is_authenticated else redirect("/welcome/")


class LeaveForm(Form):
    note = forms.CharField(max_length=3)

    def on_valid(self, request: HttpRequest) -> None:
        logout(request)


class WithdrawForm(Form):
    note = forms.CharField(max_length=3)

    def on_valid(self, request: HttpRequest) -> None:
        Group.objects.create(name="withdrawn")
        logout(request)
        raise ValidationError("Too late")


class ExpireForm(Form):
    note = forms.CharField(max_length=3)

    def on_invalid(self, request: HttpRequest) -> None:
        logout(request)
"""

_STEPS = """
from typing import ClassVar

from django import forms
from django.contrib.auth.models import Group
from django.http import HttpResponse, HttpResponseRedirect

from next.forms import Form, FormWizard
from next.pages import page
from tests.support.cases.admission import RAN

page.public()


class IdentityStep(Form):
    name = forms.CharField()

    class Meta:
        abstract = True


class PaywalledStep(IdentityStep):
    def has_object_permission(self) -> HttpResponse:
        return HttpResponseRedirect("/paywall/")

    class Meta:
        abstract = True


class PaywalledWizard(FormWizard):
    class Meta:
        steps: ClassVar = [("identity", IdentityStep)]

    @classmethod
    def check_permissions(cls) -> HttpResponse:
        return HttpResponseRedirect("/paywall/")

    def done(self) -> HttpResponse:
        return HttpResponse("ran")


class PaywalledStepWizard(FormWizard):
    class Meta:
        steps: ClassVar = [("identity", PaywalledStep)]

    def done(self) -> HttpResponse:
        return HttpResponse("ran")


class LapsingStep(IdentityStep):
    def has_object_permission(self) -> HttpResponse | None:
        lapsed = Group.objects.filter(name="lapsed").exists()
        return HttpResponseRedirect("/paywall/") if lapsed else None

    class Meta:
        abstract = True


class LapsingWizard(FormWizard):
    class Meta:
        steps: ClassVar = [("identity", LapsingStep), ("scope", IdentityStep)]

    def done(self) -> HttpResponse:
        RAN.append("done")
        return HttpResponse("ran")
"""

_CLUB_BODY = (
    '{% form "leave_form" %}{{ form.note }}{% endform %}'
    '{% form "withdraw_form" %}{{ form.note }}{% endform %}'
    '{% form "expire_form" %}{{ form.note }}{% endform %}'
)
_LOGIN = "/accounts/login/?next="

_DENIALS = [
    pytest.param("needs_login", "/open/", f"{_LOGIN}/open/", id="action-login"),
    pytest.param("member_note", "/members/", f"{_LOGIN}/members/", id="page-rule"),
    pytest.param("gated_note", "/gated/", "/paywall/", id="page-guard"),
    pytest.param("paywalled_form", "/open/", "/paywall/", id="view-hook"),
    pytest.param("needs_plan", "/open/", "/paywall/", id="factory-view-hook"),
    pytest.param("paywalled_row_form", "/open/", "/paywall/", id="object-hook"),
    pytest.param("paywalled_wizard", "/steps/identity/", "/paywall/", id="wizard-hook"),
    pytest.param(
        "paywalled_step_wizard", "/steps/identity/", "/paywall/", id="wizard-step"
    ),
]


@pytest.fixture()
def site(tmp_path: Path) -> Path:
    """Write pages whose actions each meet one permission layer that redirects."""
    root = tmp_path / "pages"
    pages = {
        "open": (_OPEN, "<p>open</p>"),
        "members": (_MEMBERS, "<p>members</p>"),
        "gated": (_GATED, "<p>gated</p>"),
        "club": (_CLUB, _CLUB_BODY),
        "steps/[step]": (_STEPS, "<p>steps</p>"),
    }
    with override_settings(BASE_DIR=tmp_path):
        for trail, (source, body) in pages.items():
            load_page_module(write_page(root, trail, source, body=body))
    return root


def _post(
    site: Path,
    name: str,
    origin: str,
    *,
    kind: str = "anonymous",
    partial: bool | str = True,
    note: str = "ok",
    headers: dict[str, str] | None = None,
    client: NextClient | None = None,
    **data: object,
) -> HttpResponse:
    with routed(site):
        return (client or client_as(kind)).post_action(
            name,
            {"name": "Ada", "note": note, **data},
            origin=origin,
            partial=partial,
            headers=headers,
        )


class TestADeniedActionAnswersARefusedVisit:
    """A redirect sent in place of the action reaches the runtime as a refused visit."""

    @pytest.mark.parametrize("partial", [True, "box"], ids=["form", "zone"])
    @pytest.mark.parametrize(("name", "origin", "href"), _DENIALS)
    def test_the_runtime_gets_one_refused_visit(
        self,
        site: Path,
        django_capture_on_commit_callbacks,
        name: str,
        origin: str,
        href: str,
        *,
        partial: bool | str,
    ) -> None:
        with (
            capture_signals(action_dispatched) as recorder,
            django_capture_on_commit_callbacks(execute=True),
        ):
            response = _post(site, name, origin, partial=partial)
        assert response.status_code == 200
        assert response["Content-Type"] == CONTENT_TYPE
        assert envelope_of(response).ops == [
            {"op": "visit", "href": href, "refused": True}
        ]
        assert recorder.events == []

    @pytest.mark.parametrize(("name", "origin", "href"), _DENIALS)
    def test_without_the_runtime_the_redirect_stays(
        self, site: Path, name: str, origin: str, href: str
    ) -> None:
        response = _post(site, name, origin, partial=False)
        assert (response.status_code, response["Location"]) == (302, href)

    @pytest.mark.parametrize(("name", "origin", "href"), _DENIALS)
    def test_a_background_check_moves_no_page(
        self, site: Path, name: str, origin: str, href: str
    ) -> None:
        response = _post(site, name, origin, headers={VALIDATE: "name"})
        assert response.status_code == 200
        assert envelope_of(response).ops == []

    @override_settings(LOGIN_URL="https://id.example.com/login/")
    def test_a_login_on_another_host_is_an_external_visit(self, site: Path) -> None:
        response = _post(site, "needs_login", "/open/")
        assert envelope_of(response).ops == [
            {
                "op": "visit",
                "href": (
                    "https://id.example.com/login/?next=http%3A//testserver/open/"
                ),
                "external": True,
                "refused": True,
            }
        ]

    def test_an_unsafe_target_is_a_bad_request(self, site: Path) -> None:
        assert _post(site, "unsafe_form", "/open/").status_code == 400

    def test_a_denial_that_is_no_redirect_passes_as_it_is(self, site: Path) -> None:
        response = _post(site, "unpaid_form", "/open/")
        assert (response.status_code, response.content) == (402, b"unpaid")


class TestTheEnvelopeCarriesWhatTheRedirectDid:
    """The headers, the cookies and the rotated token of a redirect are not lost."""

    @pytest.mark.parametrize(
        ("name", "headers", "ops"),
        [
            pytest.param(
                "laden_form",
                {},
                [{"op": "visit", "href": "/paywall/", "refused": True}],
                id="denied",
            ),
            pytest.param("laden_form", {VALIDATE: "name"}, [], id="validated"),
            pytest.param(
                "laden_redirect",
                {},
                [{"op": "visit", "href": "/paywall/"}],
                id="handler",
            ),
        ],
    )
    def test_nothing_is_lost(
        self, site: Path, name: str, headers: dict[str, str], ops: list[dict]
    ) -> None:
        response = _post(site, name, "/open/", headers=headers)
        envelope = envelope_of(response)
        varied = {part.strip() for part in response["Vary"].split(",")}
        assert envelope.ops == ops
        assert envelope.data["csrf"]["token"]
        assert response["X-Gate"] == "shut"
        assert response["Cache-Control"] == "private, no-store"
        assert {REQUEST_FLAG, "Accept-Language", "Cookie"} <= varied
        assert response.cookies["plan"].value == "none"
        assert response.cookies["plan"]["httponly"] is True
        assert "Location" not in response


class TestARedirectOfAnyStatus:
    """A handler redirect is a visit, unless its status asks to send the body again."""

    @pytest.mark.parametrize(
        ("status", "to", "visit"),
        [
            pytest.param(301, "/new/", {"href": "/new/"}, id="permanent"),
            pytest.param(303, "/new/", {"href": "/new/"}, id="see-other"),
            pytest.param(
                301,
                "https://shop.example.com/",
                {"href": "https://shop.example.com/", "external": True},
                id="permanent-other-host",
            ),
            pytest.param(
                307,
                "https://shop.example.com/",
                {"href": "https://shop.example.com/", "external": True},
                id="resent-other-host",
            ),
            pytest.param(
                307,
                "//shop.example.com/pay/",
                {"href": "//shop.example.com/pay/", "external": True},
                id="resent-other-host-without-a-scheme",
            ),
            pytest.param(
                308,
                "https://testserver/new/",
                {"href": "https://testserver/new/"},
                id="resent-other-scheme",
            ),
        ],
    )
    def test_a_handler_redirect_is_a_visit(
        self, site: Path, status: int, to: str, visit: dict[str, object]
    ) -> None:
        response = _post(site, "moved", "/open/", status=status, to=to)
        assert envelope_of(response).ops == [{"op": "visit", **visit}]

    @pytest.mark.parametrize("status", [307, 308])
    @pytest.mark.parametrize(
        "to", ["/new/", "http://testserver/new/", "//testserver/new/"]
    )
    def test_a_body_sent_again_to_this_host_keeps_its_redirect(
        self, site: Path, status: int, to: str
    ) -> None:
        response = _post(site, "moved", "/open/", status=status, to=to)
        assert (response.status_code, response["Location"]) == (status, to)

    def test_a_denied_action_sends_its_body_nowhere(self, site: Path) -> None:
        assert envelope_of(_post(site, "resent_form", "/open/")).ops == [
            {"op": "visit", "href": "/paywall/", "refused": True}
        ]


class TestARedirectOfAnInvalidHook:
    """A redirect `on_invalid` chose is an ordinary visit that refuses nothing."""

    def test_the_runtime_gets_a_visit_and_all_it_carried(self, site: Path) -> None:
        response = _post(site, "diverted_form", "/open/")
        assert response.status_code == 200
        assert envelope_of(response).ops == [{"op": "visit", "href": "/help/"}]
        assert response[ROUTER] == "clear"
        assert response.cookies["hint"].value == "age"

    def test_without_the_runtime_the_redirect_stays(self, site: Path) -> None:
        response = _post(site, "diverted_form", "/open/", partial=False)
        assert (response.status_code, response["Location"]) == (302, "/help/")

    def test_a_background_check_never_asks_the_hook(self, site: Path) -> None:
        response = _post(site, "diverted_form", "/open/", headers={VALIDATE: "age"})
        assert response.status_code == 200
        assert "visit" not in {op["op"] for op in envelope_of(response).ops}
        assert ROUTER not in response


class TestAnActionThatKeptNothing:
    """A redirect after the handler began still refuses an action that was undone."""

    def test_a_stored_step_that_lapsed_never_reaches_done(self, site: Path) -> None:
        RAN.clear()
        client = client_as("visitor")
        _post(site, "lapsing_wizard", "/steps/identity/", client=client, partial=False)
        Group.objects.create(name="lapsed")
        response = _post(site, "lapsing_wizard", "/steps/scope/", client=client)
        assert envelope_of(response).ops == [
            {"op": "visit", "href": "/paywall/", "refused": True}
        ]
        assert RAN == []

    def test_a_refusal_raised_after_a_sign_out_rolls_back(self, site: Path) -> None:
        response = _post(site, "withdraw_form", "/club/", kind="visitor")
        assert envelope_of(response).ops == [
            {"op": "visit", "href": "/welcome/", "refused": True}
        ]
        assert not Group.objects.filter(name="withdrawn").exists()


class TestAGuardAskedAgainByTheReRender:
    """A guard redirect after the session ended is refused only if no action ran."""

    @pytest.mark.parametrize(
        ("name", "note", "visit"),
        [
            pytest.param(
                "leave_form", "bye", {"op": "visit", "href": "/welcome/"}, id="ran"
            ),
            pytest.param(
                "expire_form",
                "too long",
                {"op": "visit", "href": "/welcome/", "refused": True},
                id="invalid",
            ),
        ],
    )
    def test_the_visit_says_whether_the_action_ran(
        self, site: Path, name: str, note: str, visit: dict[str, object]
    ) -> None:
        response = _post(site, name, "/club/", kind="visitor", note=note)
        assert envelope_of(response).ops == [visit]
