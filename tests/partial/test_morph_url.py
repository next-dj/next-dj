from collections.abc import Generator
from pathlib import Path
from typing import Any

import pytest
from django.core.exceptions import PermissionDenied

from next.pages.loaders import load_page_module
from next.partial import ForeignPageNotAuthorizedError, Patches, UnknownZoneError
from next.partial.errors import CrossSiteHrefError, DynamicForeignPageError
from next.testing import NextClient, envelope_of
from tests.support import partial_request, routed, write_page


_LIST_PAGE = """
from django.core.exceptions import PermissionDenied
from django.http import HttpRequest, HttpResponse

from next.forms import action
from next.pages import context, page
from next.partial import Patches

page.public()

ASKED: list[str] = []
LIVE: list[tuple[str, str, str]] = []


@context("allowed", guard=True)
def allowed(request: HttpRequest) -> bool:
    term = request.GET.get("q", "-")
    ASKED.append(term)
    if term == "secret":
        raise PermissionDenied
    return True


@context("term", serialize=True)
def term(request: HttpRequest) -> str:
    return request.GET.get("q", "-")


@action("apply_term")
def apply_term(request: HttpRequest) -> HttpResponse:
    patches = Patches(request).morph_url("/list/?q=cheap", "results", "count")
    LIVE.append((request.method, request.path, request.GET.urlencode()))
    return patches.response()


@action("apply_secret")
def apply_secret(request: HttpRequest) -> HttpResponse:
    return Patches(request).morph_url("/list/?q=secret", "results").response()


@action("open_board")
def open_board(request: HttpRequest) -> HttpResponse:
    return Patches(request).morph_url("/board/?q=x", "nav").response()


@action("apply_members")
def apply_members(request: HttpRequest) -> HttpResponse:
    return Patches(request).morph_url("/members/", "roster").response()
"""

_LIST_BODY = (
    '<h1>list</h1>{% zone "results" %}<p>results {{ term }}</p>{% endzone %}'
    '{% zone "count" %}<b>{{ term }}</b>{% endzone %}'
)

_MEMBERS_PAGE = """
from next.pages import page

page.login_required()
"""

_MEMBERS_BODY = '{% zone "roster" %}<p>roster</p>{% endzone %}'

_BOARD_PAGE = """
from next.pages import page

page.public()
"""

_NAV = '<nav><a href="/list/">List</a><a href="/board/">Board</a></nav>'

_BOARD_BODY = f'{{% zone "nav" %}}{_NAV}{{% endzone %}}'

_CURRENT = 'aria-current="page"'

_DYNAMIC_PAGE = """
def render():
    return {"title": "dynamic"}
"""


@pytest.fixture()
def pages(tmp_path: Path) -> Generator[Path, None, None]:
    """Route a list page whose zones and guard step read the query of the request."""
    root = tmp_path / "pages"
    list_page = write_page(root, "list", _LIST_PAGE, body=_LIST_BODY)
    module = _module(list_page)
    module.ASKED.clear()
    module.LIVE.clear()
    _module(write_page(root, "members", _MEMBERS_PAGE, body=_MEMBERS_BODY))
    _module(write_page(root, "board", _BOARD_PAGE, body=_BOARD_BODY))
    _module(write_page(root, "dynamic", _DYNAMIC_PAGE))
    with routed(root):
        yield list_page


def _module(page_file: Path):
    module, error = load_page_module(page_file)
    assert error is None
    return module


@pytest.mark.usefixtures("pages")
class TestMorphUrl:
    """`morph_url` renders zones for a GET visit of a URL and moves the address."""

    def test_the_zones_read_the_query_of_the_visit(self) -> None:
        envelope = (
            Patches(partial_request("/list/"))
            .morph_url("/list/?q=cheap", "results", "count")
            .envelope()
        )
        morphs = [op.as_dict() for op in envelope.ops if op.op == "morph"]
        assert morphs == [
            {
                "op": "morph",
                "target": {"zone": "results"},
                "html": '<div data-next-zone="results"><p>results cheap</p></div>',
            },
            {
                "op": "morph",
                "target": {"zone": "count"},
                "html": '<div data-next-zone="count"><b>cheap</b></div>',
            },
        ]

    def test_the_live_request_is_untouched(self) -> None:
        request = partial_request("/list/")
        path = request.path
        Patches(request).morph_url("/list/?q=cheap", "results")
        assert request.method == "POST"
        assert request.path == path
        assert not request.GET

    def test_the_address_moves_first_in_the_same_envelope(self) -> None:
        envelope = (
            Patches(partial_request("/list/"))
            .morph_url("/list/?q=cheap", "results")
            .envelope()
        )
        assert [op.op for op in envelope.ops] == ["url", "morph", "context"]
        assert envelope.ops[0].extras == {"action": "push", "href": "/list/?q=cheap"}

    def test_replace_moves_the_address_without_a_history_entry(self) -> None:
        envelope = (
            Patches(partial_request("/list/"))
            .morph_url("/list/?q=cheap", "results", history="replace")
            .envelope()
        )
        assert envelope.ops[0].extras == {"action": "replace", "href": "/list/?q=cheap"}

    def test_the_client_context_follows_the_visit(self) -> None:
        envelope = (
            Patches(partial_request("/list/"))
            .morph_url("/list/?q=cheap", "results")
            .envelope()
        )
        assert envelope.ops[-1].extras == {"data": {"term": "cheap"}}

    @pytest.mark.parametrize(
        ("href", "pushed"),
        [
            pytest.param("?q=cheap", "/list/?q=cheap", id="query"),
            pytest.param("?q=cheap#count", "/list/?q=cheap#count", id="fragment"),
        ],
    )
    def test_a_relative_href_resolves_against_the_origin(
        self, href: str, pushed: str
    ) -> None:
        envelope = (
            Patches(partial_request("/list/")).morph_url(href, "count").envelope()
        )
        assert envelope.ops[0].extras["href"] == pushed
        assert envelope.ops[1].html == '<div data-next-zone="count"><b>cheap</b></div>'

    def test_the_guard_step_answers_the_visit_once(self, pages: Path) -> None:
        Patches(partial_request("/list/")).morph_url("/list/?q=cheap", "results")
        assert _module(pages).ASKED == ["cheap"]

    def test_the_zone_marks_its_links_for_the_visited_url(self) -> None:
        envelope = (
            Patches(partial_request("/list/"))
            .morph_url("/board/?q=x", "nav")
            .envelope()
        )
        html = envelope.ops[1].html
        assert f'<a href="/board/" {_CURRENT}' in html
        assert f'<a href="/list/" {_CURRENT}' not in html

    def test_a_cross_site_url_is_refused(self) -> None:
        patches = Patches(partial_request("/list/"))
        with pytest.raises(CrossSiteHrefError):
            patches.morph_url("https://evil.example.com/list/?q=x", "results")
        assert patches.envelope().ops == ()

    def test_a_refusing_guard_step_raises_403(self) -> None:
        patches = Patches(partial_request("/list/"))
        with pytest.raises(ForeignPageNotAuthorizedError) as caught:
            patches.morph_url("/list/?q=secret", "results")
        assert caught.value.status_code == 403
        assert patches.envelope().ops == ()

    def test_a_login_rule_refuses_an_anonymous_visit(self) -> None:
        with pytest.raises(ForeignPageNotAuthorizedError) as caught:
            Patches(partial_request("/list/")).morph_url("/members/", "roster")
        assert caught.value.status_code == 302

    def test_an_unrouted_url_raises_lookup(self) -> None:
        with pytest.raises(LookupError, match="No page resolves the URL"):
            Patches(partial_request("/list/")).morph_url("/nowhere/", "results")

    def test_a_dynamic_page_raises(self) -> None:
        with pytest.raises(DynamicForeignPageError):
            Patches(partial_request("/list/")).morph_url("/dynamic/", "results")

    def test_an_unknown_zone_beside_a_known_one_raises(self) -> None:
        patches = Patches(partial_request("/list/"))
        with pytest.raises(UnknownZoneError, match='Unknown zone "counts"'):
            patches.morph_url("/list/", "results", "counts")
        assert patches.envelope().ops == ()

    def test_no_zone_raises(self) -> None:
        with pytest.raises(TypeError, match="at least one zone"):
            Patches(partial_request("/list/")).morph_url("/list/")

    def test_an_unknown_history_mode_raises(self) -> None:
        mode: Any = "back"
        with pytest.raises(ValueError, match="history='back'"):
            Patches(partial_request("/list/")).morph_url(
                "/list/", "results", history=mode
            )


@pytest.mark.django_db()
@pytest.mark.usefixtures("pages")
class TestMorphUrlAction:
    """An action answers with the zones of the URL it moves the address bar to."""

    def test_the_envelope_carries_the_url_and_the_zones(self, pages: Path) -> None:
        response = NextClient().post_action(
            "apply_term", {}, origin="/list/", partial=True
        )
        envelope = envelope_of(response)
        assert response.status_code == 200
        assert envelope.op_verbs() == ["url", "morph", "morph", "context"]
        assert envelope.ops[0]["href"] == "/list/?q=cheap"
        assert "results cheap" in envelope.html_for_zone("results")
        module = _module(pages)
        (live,) = module.LIVE
        assert live == ("POST", response.request["PATH_INFO"], "")
        assert module.ASKED == ["-", "cheap"]

    def test_the_action_marks_the_zone_for_the_url_not_the_origin(self) -> None:
        response = NextClient().post_action(
            "open_board", {}, origin="/list/", partial=True
        )
        html = envelope_of(response).html_for_zone("nav")
        assert f'<a href="/board/" {_CURRENT}' in html
        assert f'<a href="/list/" {_CURRENT}' not in html

    def test_a_refusing_page_answers_403(self) -> None:
        response = NextClient().post_action(
            "apply_secret", {}, origin="/list/", partial=True
        )
        assert response.status_code == 403

    def test_a_login_rule_answers_403_on_the_action_path(self) -> None:
        response = NextClient().post_action(
            "apply_members", {}, origin="/list/", partial=True
        )
        assert response.status_code == 403


def test_a_refused_morph_is_a_permission_denial() -> None:
    assert issubclass(ForeignPageNotAuthorizedError, PermissionDenied)
