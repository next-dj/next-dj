from pathlib import Path

import pytest
from django.http import HttpRequest, HttpResponse
from django.http.response import HttpResponseBase
from django.test import AsyncClient, Client, override_settings

from next.components.registry import DeferredComponents
from next.defer.tokens.carrier import CARRIERS, FIELD
from next.partial.headers import is_partial_request
from next.requests import Purpose, purpose_of
from tests.support import routed, touch_later, write_page
from tests.support.access import COMPONENTS, PAGE_HEAD, write_guard
from tests.support.cases.bare import (
    LAYOUT,
    PROBE_REQUESTS,
    PROBES,
    ROBOTS_SITE,
    ROUTED,
    SITE_CASES,
    Probe,
    SiteCase,
)
from tests.support.cases.protocol import HIDING_GUARD, INSIDE, OUTSIDE
from tests.support.components import write_component
from tests.support.streams import streaming
from tests.urls import urls_namespaced


pytestmark = pytest.mark.django_db()


_RAISES = """
from django.http import Http404


def render():
    raise Http404("gone")
"""
_ANSWERS_404 = """
from django.http import HttpResponse


def render():
    return HttpResponse("gone", status=404)
"""
_ANSWERS_200 = """
from django.http import HttpResponse


def render():
    return HttpResponse("ok", headers={"Cache-Control": "public, max-age=60"})
"""
_ASYNC = """
async def render():
    return "async"
"""
_ROW = """
from next.urls import DUrl


def render(id: DUrl[int]) -> str:
    return f"row {id}"
"""
_MEMBERS = f"{PAGE_HEAD}page.login_required()\n"

_ABSENT = "/absent/"
_ANSWERED = (
    "/out/raises/",
    "/out/gone/",
    "/out/ready/",
    "/out/shown/",
    "/out/async/",
    "/out/rows/7/",
    "/out/guarded/",
)
_HIDDEN = ("/out/raises/", "/out/guarded/", "/hidden/", "/unkept/")
_FORM = "application/x-www-form-urlencoded"

type _Shown = tuple[int, bytes, tuple[tuple[str, str], ...], str]


@pytest.fixture()
def root(tmp_path: Path) -> Path:
    pages = tmp_path / "pages"
    pages.mkdir()
    (pages / "layout.djx").write_text(LAYOUT)
    write_guard(pages / "out", "page.protocol(enabled=False)\n")
    write_page(pages, "out/raises", _RAISES)
    write_page(pages, "out/gone", _ANSWERS_404)
    write_page(pages, "out/ready", _ANSWERS_200)
    write_page(pages, "out/shown", "x = 1\n", body="<p>shown</p>")
    write_page(pages, "out/async", _ASYNC)
    write_page(pages, "out/rows/[int:id]", _ROW)
    write_page(pages, "out/members", _MEMBERS, body="<p>members</p>")
    write_page(pages, "out/guarded", HIDING_GUARD, body="<p>guarded</p>")
    write_page(pages, "hidden", HIDING_GUARD, body="<p>hidden</p>")
    unkept = f"{HIDING_GUARD}\npage.router(prefetch=False, snapshot=False)\n"
    write_page(pages, "unkept", unkept, body="<p>unkept</p>")
    return pages


def _shown(response: HttpResponseBase) -> _Shown:
    headers = tuple(response.items())
    return response.status_code, response.content, headers, response.cookies.output()


def _sent(
    client: Client, method: str, url: str, probe: Probe, *, probed: bool = True
) -> _Shown:
    """Return the answer to a request, its headers left out unless it is `probed`."""
    body = probe.body if method in {"POST", "PUT"} else ""
    headers = probe.headers if probed else {}
    return _shown(
        client.generic(method, url + probe.query, body, _FORM, headers=headers)
    )


@pytest.mark.parametrize("site", SITE_CASES, ids=lambda site: site.id)
class TestOnEverySite:
    """A hidden page tells nothing to a request spelled as one of the protocol."""

    @pytest.mark.parametrize("url", [*_ANSWERED, "/out/members/"])
    def test_a_page_outside_the_protocol_answers_as_to_a_plain_request(
        self, root: Path, site: SiteCase, url: str
    ) -> None:
        with routed(root, **site.framework), override_settings(MIDDLEWARE=site.stack):
            client = Client()
            told = [
                (method, probe.id)
                for method, probe in PROBE_REQUESTS
                if _sent(client, method, url, probe)
                != _sent(Client(), method, url, probe, probed=False)
            ]
        assert told == []

    @pytest.mark.parametrize("url", _HIDDEN)
    def test_a_page_raising_a_404_answers_as_a_missing_address(
        self, root: Path, site: SiteCase, url: str
    ) -> None:
        with routed(root, **site.framework), override_settings(MIDDLEWARE=site.stack):
            client = Client()
            told = [
                (method, probe.id)
                for method, probe in PROBE_REQUESTS
                if _sent(client, method, url, probe)
                != _sent(Client(), method, _ABSENT, probe, probed=False)
            ]
            missing = client.get(_ABSENT)
        assert told == []
        assert missing.status_code == 404


@pytest.mark.parametrize("carrier", CARRIERS)
@pytest.mark.parametrize("url", [*_ANSWERED, "/hidden/"])
def test_the_token_field_in_the_url_changes_nothing(
    root: Path, carrier: str, url: str, client
) -> None:
    tokens = {"TOKENS": {"OPTIONS": {"CARRIER": carrier}}}
    with routed(root, **ROUTED, DEFER=tokens):
        plain = _shown(client.get(url))
        carrying = _shown(client.get(f"{url}?{FIELD}=1"))
    assert carrying == plain


@pytest.mark.parametrize(
    ("url", "compared"),
    [
        *((url, url) for url in (*_ANSWERED, "/out/members/")),
        *((url, _ABSENT) for url in _HIDDEN),
    ],
)
async def test_the_answers_are_alike_under_asgi(
    root: Path, url: str, compared: str
) -> None:
    told = []
    with (
        routed(root, **ROBOTS_SITE.framework),
        override_settings(MIDDLEWARE=ROBOTS_SITE.stack),
    ):
        client = AsyncClient()
        for probe in PROBES:
            probed = await client.get(url + probe.query, headers=probe.headers)
            plain = await client.get(compared + probe.query)
            if _shown(probed) != _shown(plain):
                told.append(probe.id)
    assert told == []


@pytest.mark.parametrize(
    ("rule", "added"),
    [
        pytest.param("", set(), id="no-rule"),
        pytest.param("page.login_required()\n", {("Vary", "Cookie")}, id="login"),
    ],
)
def test_an_intercept_over_a_hidden_page_answers_the_404_of_a_missing_address(
    root: Path, rule: str, added: set[tuple[str, str]], client
) -> None:
    body = '{% zone "peek" %}<b>peek</b>{% endzone %}'
    write_page(root, "(.)hidden", f"{PAGE_HEAD}{rule}", body=body)
    headers = {"X-Next-Request": "1", "X-Next-Zone": "peek"}
    with routed(root, **ROUTED):
        hidden = client.get("/hidden/", headers=headers)
        missing = client.get(_ABSENT, headers=headers)
    assert (hidden.status_code, hidden.content) == (404, missing.content)
    assert set(hidden.items()) ^ set(missing.items()) == added


@pytest.mark.parametrize("url", [*_HIDDEN, _ABSENT])
def test_a_handler404_reads_the_request_as_one_of_a_missing_address(
    root: Path, url: str, client, monkeypatch: pytest.MonkeyPatch
) -> None:
    read: list[tuple[bool, Purpose]] = []

    def missing(
        request: HttpRequest, exception: Exception | None = None
    ) -> HttpResponse:
        read.append((is_partial_request(request), purpose_of(request)))
        return HttpResponse(b"missing", status=404)

    monkeypatch.setattr(urls_namespaced, "handler404", missing, raising=False)
    headers = {"X-Next-Request": "1", "X-Next-Navigate": "1"}
    with routed(root, **ROUTED):
        client.get(url, headers=headers)
    assert read == [(True, Purpose.DOCUMENT)]


_FOREIGN_NAVIGATION = {
    "X-Next-Request": "1",
    "X-Next-Navigate": "1",
    "Sec-Fetch-Site": "cross-site",
}


class TestInheritance:
    """The closest `page.py` that makes the call decides for a page and all below."""

    @pytest.fixture()
    def tree(self, tmp_path: Path) -> Path:
        pages = tmp_path / "pages"
        write_page(pages, "open", "x = 1\n", body="<p>open</p>")
        write_guard(pages / "out", "page.protocol(enabled=False)\n")
        write_page(pages, "out/plain", "x = 1\n", body="<p>plain</p>")
        write_page(pages, "out/back", INSIDE, body="<p>back</p>")
        for trail in ("out/lone", "out/back/lone"):
            folder = pages / trail
            folder.mkdir()
            (folder / "template.djx").write_text("<p>lone</p>")
        return pages

    @pytest.mark.parametrize(
        ("url", "spoken"),
        [
            pytest.param("/open/", True, id="undeclared"),
            pytest.param("/out/plain/", False, id="below"),
            pytest.param("/out/lone/", False, id="template-alone"),
            pytest.param("/out/back/", True, id="brought-back"),
            pytest.param("/out/back/lone/", True, id="template-below-one-back"),
        ],
    )
    def test_a_refused_navigation_and_a_missing_slash_tell_the_side(
        self, tree: Path, url: str, spoken, client
    ) -> None:
        with routed(tree, **ROUTED):
            navigated = client.get(url, headers=_FOREIGN_NAVIGATION)
            slashless = client.get(url.removesuffix("/"))
        assert navigated.status_code == (403 if spoken else 200)
        assert slashless.status_code == (301 if spoken else 404)


class TestBrokenAtBuild:
    """A page built over a module that fails reads the declaration once it is fixed."""

    @pytest.mark.parametrize(
        "broken",
        [pytest.param("late/leaf", id="own"), pytest.param("late", id="above")],
    )
    def test_the_first_request_after_the_fix_leaves_the_protocol(
        self, tmp_path: Path, broken: str
    ) -> None:
        pages = tmp_path / "pages"
        write_page(pages, "late/leaf", "x = 1\n", body="<p>leaf</p>")
        module = write_page(pages, broken, "raise RuntimeError('boom')\n")
        client = Client(raise_request_exception=False)
        with routed(pages, **ROUTED):
            failed = client.get("/late/leaf/")
            touch_later(module, OUTSIDE)
            fixed = client.get("/late/leaf/", headers=_FOREIGN_NAVIGATION)
        assert failed.status_code == 500
        assert fixed.status_code == 200
        assert b"<p>leaf</p>" in fixed.content


_SLOW = """
from next.components import component


@component.context("waited")
def waited() -> str:
    return "waited"
"""
_CARD = """
from next.components import component

component.defer("load")
"""
_FLAKY = """
from next.components import component

component.props("q")


@component.context("value")
def value(q: str) -> str:
    raise ValueError(q)
"""
_LATE = """
from next.pages import context, page

page.public()


@context("late")
def late() -> str:
    return "settled"
"""
_PUBLIC = f"{PAGE_HEAD}page.public()\n"


class TestDeferredParts:
    """Every deferred part of a page outside the protocol settles where it stands."""

    @pytest.fixture()
    def parts(
        self, tmp_path: Path, fresh_deferred_components: DeferredComponents
    ) -> Path:
        pages = tmp_path / "pages"
        pages.mkdir()
        (pages / "layout.djx").write_text(LAYOUT)
        write_component(pages, "slow", module=_SLOW, body="<p>{{ waited }}</p>")
        write_component(pages, "card", module=_CARD, body="<p>card</p>")
        write_component(
            pages,
            "flaky",
            module=_FLAKY,
            body="<p>{{ value }}</p>",
            loading=None,
            error="<b data-next-retry>failed</b>",
        )
        write_component(
            pages,
            "both",
            module=_FLAKY,
            body="<p>{{ value }}</p>",
            error="<b data-next-retry>failed</b>",
        )
        for side in ("in", "out"):
            for name, call in (
                ("stream", "{% component 'slow' %}"),
                ("trip", "{% component 'card' %}"),
                ("plain-failure", "{% component 'flaky' q='x' %}"),
                ("deferred-failure", "{% component 'both' q='x' %}"),
            ):
                body = f"<main>{call}</main>"
                write_page(pages, f"{side}/{name}", _PUBLIC, body=body)
            late = write_page(pages, f"{side}/late", _LATE, body="<p>{{ late }}</p>")
            (late.parent / "loading.djx").write_text("<p>loading</p>")
        write_guard(pages / "out", "page.protocol(enabled=False)\n")
        return pages

    def _document(self, pages: Path, url: str) -> tuple[bool, str]:
        """Return whether the page streamed, and the whole HTML it answered with."""
        with routed(pages, COMPONENT_BACKENDS=COMPONENTS, **ROUTED), streaming():
            response = Client(raise_request_exception=False).get(url)
            if not response.streaming:
                return False, response.content.decode()
            html = b"".join(response.streaming_content).decode()
            response.close()
        return True, html

    @pytest.mark.parametrize(
        ("name", "shown"),
        [
            ("stream", "<p>waited</p>"),
            ("trip", "<p>card</p>"),
            ("plain-failure", "failed</b>"),
            ("deferred-failure", "failed</b>"),
            ("late", "<p>settled</p>"),
        ],
    )
    def test_a_part_is_whole_in_the_document(
        self, parts: Path, name: str, shown: str
    ) -> None:
        streamed, html = self._document(parts, f"/out/{name}/")
        assert streamed is False
        assert shown in html
        assert "<p>loading</p>" not in html
        assert "data-next-token" not in html
        assert "<noscript>" not in html

    @pytest.mark.parametrize(
        ("name", "expected_stream", "mark"),
        [
            ("stream", True, "<p>loading</p>"),
            ("trip", False, "<noscript>"),
            ("plain-failure", False, "data-next-token"),
            ("deferred-failure", True, "<p>loading</p>"),
            ("late", True, "<p>loading</p>"),
        ],
    )
    def test_the_same_page_in_the_protocol_defers_it(
        self, parts: Path, name: str, expected_stream, mark: str
    ) -> None:
        streamed, html = self._document(parts, f"/in/{name}/")
        assert streamed is expected_stream
        assert mark in html
