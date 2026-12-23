from pathlib import Path

import pytest
from django.http.response import HttpResponseBase

from next.forms.dispatch.responses import MISSING_ORIGIN, refused_origin
from next.forms.origin import resolve_url_to_page
from next.pages.loaders import load_page_module
from next.testing import NextClient
from tests.support import routed, write_page
from tests.support.access import PAGE_HEAD


_ACTIONS = """
from django.http import HttpResponse

from next.forms import action
from next.pages import page

page.public()


@action("shout")
def shout() -> HttpResponse:
    return HttpResponse("done")


@action("member", login_required=True)
def member() -> HttpResponse:
    return HttpResponse("done")
"""
_GATED = """
from django.http import HttpResponse

from next.forms import action
from next.pages import context, page

page.public()


@context("gate", guard=True)
def gate() -> str:
    return "open"


@action("gated")
def gated() -> HttpResponse:
    return HttpResponse("done")
"""
_HIDDEN = """
from django.http import Http404, HttpRequest

from next.pages import context, page

page.public()


@context("gate", guard=True)
def gate(request: HttpRequest) -> str:
    if not request.user.is_staff:
        raise Http404
    return "open"
"""
_BARRED = f"{PAGE_HEAD}page.public()\npage.protocol(enabled=False)\n"

_ABSENT = "/absent/"
_ORIGINS = (_ABSENT, "/hidden/", "/barred/")
"""Addresses of one length, as an answer may repeat the one it was sent."""


@pytest.fixture()
def root(tmp_path: Path) -> Path:
    pages = tmp_path / "pages"
    for trail, source in (
        ("open", _ACTIONS),
        ("gated", _GATED),
        ("hidden", _HIDDEN),
        ("barred", _BARRED),
    ):
        load_page_module(write_page(pages, trail, source, body="<p>x</p>"))
    return pages


def _shown(response: HttpResponseBase, origin: str) -> tuple[object, ...]:
    """Return the whole answer with the origin it was sent replaced by a mark."""
    return (
        response.status_code,
        response.content.replace(origin.encode(), b"@"),
        tuple((name, value.replace(origin, "@")) for name, value in response.items()),
        response.cookies.output(),
    )


@pytest.mark.django_db()
class TestHiddenOrigin:
    """An origin its visitor may not see answers a POST as an address of no page."""

    @pytest.mark.parametrize(
        ("action", "partial", "status"),
        [
            pytest.param("shout", False, 400, id="public"),
            pytest.param("shout", True, 400, id="public-partial"),
            pytest.param("member", False, 302, id="login"),
            pytest.param("member", True, 200, id="login-partial"),
            pytest.param("gated", False, 400, id="guarded-owner"),
            pytest.param("gated", True, 400, id="guarded-owner-partial"),
        ],
    )
    def test_every_answer_is_the_one_of_a_missing_address(
        self, root: Path, action: str, partial, status: int
    ) -> None:
        with routed(root):
            absent, *unseen = (
                _shown(
                    NextClient().post_action(
                        action, {}, origin=origin, partial=partial
                    ),
                    origin,
                )
                for origin in _ORIGINS
            )
        assert absent[0] == status
        assert unseen == [absent, absent]

    @pytest.mark.parametrize(
        ("rule", "member"),
        [
            pytest.param("", False, id="no-rule"),
            pytest.param("page.login_required()\n", False, id="login"),
            pytest.param(
                'page.permission_required("auth.add_user")\n', True, id="permission"
            ),
        ],
    )
    def test_no_refusal_of_an_intercept_tells_its_target_hides(
        self, root: Path, rule: str, member, django_user_model
    ) -> None:
        body = '{% zone "peek" %}<b>peek</b>{% endzone %}'
        write_page(root, "(.)hidden", f"{PAGE_HEAD}{rule}", body=body)
        client = NextClient()
        if member:
            client.force_login(django_user_model.objects.create_user("visitor"))
        with routed(root):
            absent, hidden = (
                _shown(
                    client.post_action("shout", {}, origin=origin, partial="peek"),
                    origin,
                )
                for origin in (_ABSENT, "/hidden/")
            )
        assert absent[0] == 400
        assert hidden == absent

    @pytest.mark.parametrize("action", ["shout", "gated"])
    def test_an_open_origin_runs_the_action(self, root: Path, action: str) -> None:
        origin = "/gated/" if action == "gated" else "/open/"
        with routed(root):
            response = NextClient().post_action(action, {}, origin=origin)
        assert (response.status_code, response.content) == (200, b"done")

    @pytest.mark.parametrize(
        ("url", "trail"), [("/open/", "open"), ("/barred/", None), (_ABSENT, None)]
    )
    def test_an_address_outside_the_protocol_names_no_page(
        self, root: Path, rf, url: str, trail: str | None
    ) -> None:
        expected = None if trail is None else root / trail / "page.py"
        with routed(root):
            assert resolve_url_to_page(url, rf.get("/")) == expected


def test_a_request_without_a_session_is_refused_alike(rf) -> None:
    assert str(refused_origin(rf.post("/"))) == MISSING_ORIGIN
