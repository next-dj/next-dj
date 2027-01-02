from pathlib import Path

import pytest
from django.test import Client

from next.components.registry import DeferredComponents
from next.partial.headers import STREAM_ACCEPT
from next.testing import NextClient, boundary_errors, override_next_settings
from tests.support import CLOSED_SITE, routed, write_page
from tests.support.access import COMPONENTS
from tests.support.cases.headers import HEADER_CASES, HeaderCase
from tests.support.components import write_component
from tests.support.navigation import declare, layouts_of
from tests.support.streams import streaming


pytestmark = pytest.mark.django_db()


_LAYOUT = (
    "<!DOCTYPE html><html><head>{% collect_styles %}</head>"
    "<body>{% template %}{% collect_scripts %}</body></html>"
)
_SLOW = """
from next.components import component


@component.context("waited")
def waited() -> str:
    return "yes"
"""
_BROKEN = """
from next.components import component


@component.context("value")
def value() -> str:
    raise ValueError("down")
"""
_CARD = """
from next.components import component

component.defer("load")
"""
_CAUGHT = """
from next.pages import context

cache = {"public": True, "max_age": 60}


@context("value")
def value():
    raise ValueError("context")
"""
_SHARED = 'cache = {"public": True, "max_age": 60}\n'
_PRIVATE = "x = 1\n"
_SLOW_CALL = "{% component 'slow' %}"
_BROKEN_CALL = "{% component 'broken' %}"
_STREAMED_PAGES = frozenset({"streamed", "both"})


def _zoned(*calls: str) -> str:
    return '<main>{% zone "z" %}<div>' + "".join(calls) + "</div>{% endzone %}</main>"


@pytest.fixture()
def pages(tmp_path: Path, fresh_deferred_components: DeferredComponents) -> Path:
    """Write a page of every outcome, the shared ones declaring a minute of cache."""
    root = tmp_path / "pages"
    root.mkdir()
    (root / "layout.djx").write_text(_LAYOUT)
    (root / "error.djx").write_text("<p>caught</p>")
    write_component(root, "slow", module=_SLOW)
    write_component(root, "broken", module=_BROKEN, loading=None, error="<p>x</p>")
    write_component(root, "card", module=_CARD, body=f"<section>{_SLOW_CALL}</section>")
    write_page(root, "plain", _SHARED, body=_zoned())
    write_page(root, "undeclared", _PRIVATE, body=_zoned())
    write_page(root, "aged", "cache = 60\n", body=_zoned())
    write_page(root, "degraded", _SHARED, body=_zoned(_BROKEN_CALL))
    write_page(root, "caught", _CAUGHT, body=_zoned("{{ value }}"))
    write_page(root, "streamed", _PRIVATE, body=_zoned(_SLOW_CALL))
    write_page(root, "both", _PRIVATE, body=_zoned(_SLOW_CALL, _BROKEN_CALL))
    write_page(root, "card", _PRIVATE, body="<main>{% component 'card' %}</main>")
    return root


def _headers(case: HeaderCase, client: Client) -> dict[str, str]:
    """Return the headers the browser or the client runtime sends for `case`."""
    sent = {"Accept": STREAM_ACCEPT} if case.stream else {}
    if case.kind == "page":
        return sent
    sent["X-Next-Request"] = "1"
    if case.kind == "zone":
        sent["X-Next-Zone"] = "z"
    elif case.kind == "navigate":
        sent["X-Next-Navigate"] = "1"
        sent["X-Next-Layouts"] = declare(layouts_of(client.get("/plain/")))
        sent["X-Next-Origin"] = "/plain/"
        sent["Sec-Fetch-Site"] = "same-origin"
    else:
        sent["X-Next-Zone"] = "b-00000000-0"
        token = NextClient().boundary_token(f"/{case.page}/", case.target)
        sent["X-Next-Boundary"] = token
    return sent


class TestCachingHeaders:
    """Every finish that writes `Cache-Control` adds to what an earlier one set."""

    @pytest.mark.parametrize("case", HEADER_CASES, ids=lambda case: case.id)
    def test_the_final_headers(self, pages: Path, case: HeaderCase, client) -> None:
        with (
            routed(pages, COMPONENT_BACKENDS=COMPONENTS),
            override_next_settings(ROUTER={"ENABLED": True}),
            streaming(),
            boundary_errors("render"),
        ):
            response = client.get(f"/{case.page}/", headers=_headers(case, client))
            if response.streaming:
                b"".join(response.streaming_content)
                response.close()
        varied = {name.strip() for name in response["Vary"].split(",")}
        streamed = case.stream or (case.kind == "page" and case.page in _STREAMED_PAGES)
        assert response.streaming is streamed
        assert response.status_code == case.status
        assert response["Cache-Control"] == case.cache_control
        assert varied == case.vary


@pytest.mark.parametrize(
    "case",
    [
        case
        for case in HEADER_CASES
        if case.id in {"page", "page-caught", "navigate", "navigate-caught"}
    ],
    ids=lambda case: case.id,
)
def test_a_closed_site_marks_what_rendered_and_no_error(
    pages: Path, case: HeaderCase, client
) -> None:
    with (
        routed(pages, COMPONENT_BACKENDS=COMPONENTS, **CLOSED_SITE),
        override_next_settings(ROUTER={"ENABLED": True}),
        boundary_errors("render"),
    ):
        response = client.get(f"/{case.page}/", headers=_headers(case, client))
    assert response.status_code == case.status
    marked = "noindex, nofollow" if case.status == 200 else None
    assert response.get("X-Robots-Tag") == marked


_GUARD_ANSWERS = """
from django.http import HttpResponse

from next.pages import context, page

page.public()
template = "page"
cache = {"public": True, "max_age": 60}


@context("gate", guard=True)
def gate() -> object:
    return HttpResponse("guard")
"""
_GATED_SHARED = """
from next.pages import page

page.permission_required("auth.view_user")
template = "page"
cache = {"public": True, "s_maxage": 600}
"""


_GUARD_PASSES = """
from next.pages import context, page

page.public()
template = "page"
cache = {"public": True, "max_age": 60}


@context("gate", guard=True)
def gate() -> str:
    return "open"
"""
_OPEN_SHARED = """
template = "page"
cache = {"public": True, "max_age": 60}
"""


class TestRefusalCache:
    """A refused full page is never stored, and a gated page is never shared."""

    def test_a_guard_answer_on_a_full_page_is_never_stored(
        self, tmp_path: Path
    ) -> None:
        root = tmp_path / "pages"
        write_page(root, "d", _GUARD_ANSWERS)
        with routed(root):
            response = NextClient().get("/d/")
        assert response.status_code == 200
        assert response.content == b"guard"
        assert response["Cache-Control"] == "private, no-store"

    def test_a_login_refusal_on_a_full_page_is_never_stored(
        self, tmp_path: Path
    ) -> None:
        root = tmp_path / "pages"
        write_page(root, "d", _GATED_SHARED)
        with routed(root):
            response = NextClient().get("/d/")
        assert response.status_code == 302
        assert response["Cache-Control"] == "private, no-store"

    def test_a_guarded_page_is_sent_private_for_all_its_shared_cache(
        self, tmp_path: Path
    ) -> None:
        root = tmp_path / "pages"
        write_page(root, "d", _GUARD_PASSES)
        with routed(root):
            response = NextClient().get("/d/")
        assert response.status_code == 200
        assert _directives(response) == {"private", "max-age=60"}

    def test_an_open_page_keeps_its_shared_cache(self, tmp_path: Path) -> None:
        root = tmp_path / "pages"
        write_page(root, "d", _OPEN_SHARED)
        with routed(root):
            response = NextClient().get("/d/")
        assert _directives(response) == {"public", "max-age=60"}


_LAZY = """
from django.http import HttpRequest
from django.template import engines
from django.template.response import TemplateResponse

{cache}

def render(request: HttpRequest) -> TemplateResponse:
    template = engines["templates"].from_string({source!r})
    return TemplateResponse(request, template)
"""
_ASKS_CONSENT = (
    "{% load scripts %}"
    '{% #consented "marketing" %}on{% else %}<b>in</b>{% /consented %}'
)
_CONSENT = {"SERVER_RENDER": True, "CATEGORIES": ["necessary", "marketing"]}
_READS_COOKIE = """
from django.http import HttpRequest

from next.pages import context
from next.requests import COOKIE, mark_vary

template = "page"
cache = {"public": True, "max_age": 60}


@context("gate", guard=True)
def gate(request: HttpRequest) -> str:
    mark_vary(request, COOKIE)
    return "open"
"""


class TestMarkedVary:
    """The view names `Cookie` last, after a render and a guard that read one."""

    @pytest.mark.parametrize(
        ("source", "varies"),
        [
            pytest.param(_ASKS_CONSENT, True, id="asks"),
            pytest.param("<b>in</b>", False, id="asks-nothing"),
        ],
    )
    @pytest.mark.parametrize(
        ("cache", "private", "public"),
        [
            pytest.param("", {"private"}, {"private"}, id="undeclared"),
            pytest.param(
                _SHARED,
                {"private", "max-age=60"},
                {"public", "max-age=60"},
                id="shared",
            ),
        ],
    )
    def test_a_lazy_response_that_reads_consent_while_it_renders(
        self,
        tmp_path: Path,
        source: str,
        cache: str,
        private: set[str],
        public: set[str],
        *,
        varies: bool,
    ) -> None:
        root = tmp_path / "pages"
        write_page(root, "d", _LAZY.format(cache=cache, source=source))
        with routed(root, CONSENT=_CONSENT):
            response = NextClient().get("/d/")
        assert b"<b>in</b>" in response.content
        assert ("Cookie" in response["Vary"]) is varies
        assert _directives(response) == (private if varies else public)

    def test_a_shared_page_whose_guard_read_a_cookie(self, tmp_path: Path) -> None:
        root = tmp_path / "pages"
        write_page(root, "d", _READS_COOKIE)
        with routed(root):
            response = NextClient().get("/d/")
        assert "Cookie" in response["Vary"]
        assert _directives(response) == {"private", "max-age=60"}


def _directives(response) -> set[str]:
    return {part.strip() for part in response["Cache-Control"].split(",")}
