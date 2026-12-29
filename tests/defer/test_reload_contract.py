import json
import logging
import re
import secrets
from contextlib import AbstractContextManager
from dataclasses import replace
from pathlib import Path
from typing import ClassVar

import pytest
from django.contrib.auth.models import User
from django.core.cache import caches
from django.http import HttpRequest, HttpResponse
from django.test import Client, override_settings

from next.components.registry import DeferredComponents
from next.defer import BoundaryTokenError, TokenRejection, boundary_token_rejected
from next.defer.reload import (
    EXPIRED_SIGNAL,
    REFUSED_SIGNAL,
    REJECTED_HEADER,
    RELOAD_HEADER,
)
from next.defer.tokens import (
    VERSION,
    BoundaryClaims,
    BoundaryTarget,
    BoundaryTokenBackend,
    backends as token_backends,
)
from next.defer.tokens.claims import Pairs
from next.diagnostics import reset_failure_logs
from next.testing import capture_signals
from tests.support import routed, write_page
from tests.support.access import COMPONENTS
from tests.support.cases.admission import RENDERED
from tests.support.components import write_component
from tests.support.tokens import fail_cache


pytestmark = pytest.mark.django_db()

_CARD = """
from next.components import component

component.defer("load", props=("sku",))


@component.context("title")
def title(sku: str) -> str:
    return f"card {sku}"
"""

_PUBLIC = "from next import page\n\npage.public()\n"
_WRAPPER = re.compile(
    r'<div id="(?P<id>b-[0-9a-f]{8}-[0-9]+)" data-next-boundary="(?P=id)" '
    r'[^>]*data-next-token="(?P<token>[^"]+)"(?P<rest>[^>]*)>'
)
_CACHED = {"STORAGE": "next.defer.CacheStorage"}


class MemoryTokenBackend(BoundaryTokenBackend):
    """A backend that implements the abstract contract alone, its claims in memory."""

    held: ClassVar[dict[str, BoundaryClaims]] = {}

    def issue(
        self,
        request: HttpRequest,
        claims: BoundaryClaims,
        *,
        tokens: Pairs[object] = (),
    ) -> str:
        token = secrets.token_urlsafe(8)
        self.held[token] = claims
        return token

    def open(
        self, request: HttpRequest, token: str, *, tokens: Pairs[object] = ()
    ) -> BoundaryClaims:
        claims = self.held.get(token)
        if claims is None:
            raise BoundaryTokenError(TokenRejection.STORAGE_MISS)
        return claims

    def settle(
        self, request: HttpRequest, claims: BoundaryClaims, target: BoundaryTarget
    ) -> BoundaryClaims:
        if not target.matches(claims):
            raise BoundaryTokenError(TokenRejection.URL_MISMATCH)
        return claims


@pytest.fixture()
def pages(tmp_path: Path, fresh_deferred_components: DeferredComponents) -> Path:
    root = tmp_path / "pages"
    root.mkdir()
    (root / "layout.djx").write_text("<html><body>{% template %}</body></html>")
    write_component(
        root, "card", module=_CARD, body="<p>{{ title }}</p>", loading="<i>wait</i>"
    )
    write_page(root, "home", _PUBLIC, body='{% component "card" sku="a" %}')
    return root


@pytest.fixture(autouse=True)
def _quiet_logs() -> None:
    reset_failure_logs()
    caches["default"].clear()


def _routed(pages: Path, **tokens: object) -> AbstractContextManager[None]:
    return routed(pages, COMPONENT_BACKENDS=COMPONENTS, DEFER={"TOKENS": tokens})


def _wrapper(client: Client, url: str = "/home/") -> re.Match[str]:
    found = _WRAPPER.search(client.get(url).content.decode())
    assert found is not None
    return found


def _reload(
    client: Client, found: re.Match[str], token: str = "", *, url: str = "/home/"
) -> HttpResponse:
    headers = {
        "X-Next-Request": "1",
        "X-Next-Zone": found["id"],
        "X-Next-Boundary": token or found["token"],
    }
    return client.get(url, headers=headers)


def _carried(
    client: Client, found: re.Match[str], carrier: str, query: str
) -> HttpResponse:
    """Reload the boundary of the echo page with its token where `carrier` puts it."""
    url = f"/echo/{query}"
    headers = {"X-Next-Request": "1", "X-Next-Zone": found["id"]}
    if carrier == "body":
        return client.post(url, {"_nb": found["token"]}, headers=headers)
    return client.get(url, headers={**headers, "X-Next-Boundary": found["token"]})


def _html(response: HttpResponse) -> str:
    return json.loads(response.content)["ops"][0]["html"]


class TestAbstractContract:
    """A backend that implements `issue`, `open` and `settle` serves a reload."""

    def test_only_the_three_methods_the_core_calls_are_abstract(self) -> None:
        assert BoundaryTokenBackend.__abstractmethods__ == {"issue", "open", "settle"}

    def test_a_minted_token_reloads_through_a_project_backend(
        self, pages: Path, client
    ) -> None:
        with _routed(pages, BACKEND=f"{__name__}.MemoryTokenBackend"):
            response = _reload(client, _wrapper(client))
        assert response.status_code == 200
        assert _html(response) == "<p>card a</p>"

    def test_a_project_backend_refusal_answers_one_announced_403(
        self, pages: Path, client
    ) -> None:
        with _routed(pages, BACKEND=f"{__name__}.MemoryTokenBackend"):
            found = _wrapper(client)
            MemoryTokenBackend.held[found["token"]] = BoundaryClaims.of(
                "card", "elsewhere", url_path="/home/"
            )
            with capture_signals(boundary_token_rejected) as recorder:
                response = _reload(client, found)
        assert response.status_code == 403
        (event,) = recorder
        assert event.sender is MemoryTokenBackend
        assert event.kwargs["reason"] is TokenRejection.URL_MISMATCH
        assert event.kwargs["component"] == "card"


class TestBodyCarrier:
    """The body carrier answers a reload `POST` that carries the token field."""

    def test_a_token_in_its_form_field_reloads(self, pages: Path, client) -> None:
        with _routed(pages, OPTIONS={"CARRIER": "body"}):
            found = _wrapper(client)
            assert 'data-next-carrier="body:_nb"' in found["rest"]
            response = client.post(
                "/home/",
                {"_nb": found["token"]},
                headers={"X-Next-Request": "1", "X-Next-Zone": found["id"]},
            )
        assert response.status_code == 200
        assert _html(response) == "<p>card a</p>"


class TestRefusals:
    """A refused reload stays one answer whatever a receiver or the cache does."""

    def test_a_raising_receiver_leaves_the_403(self, pages: Path, client) -> None:
        def broken(**kwargs: object) -> None:
            msg = "receiver failed"
            raise RuntimeError(msg)

        boundary_token_rejected.connect(broken, weak=False)
        try:
            with _routed(pages):
                response = _reload(client, _wrapper(client), "1.1.forged")
        finally:
            boundary_token_rejected.disconnect(broken)
        assert response.status_code == 403
        assert response[RELOAD_HEADER] == REFUSED_SIGNAL

    def test_debug_names_the_reason_of_a_refusal(
        self, pages: Path, caplog: pytest.LogCaptureFixture, client
    ) -> None:
        with (
            _routed(pages),
            override_settings(DEBUG=True),
            caplog.at_level(logging.WARNING, logger="next.defer"),
        ):
            response = _reload(client, _wrapper(client), "1.1.forged")
        assert response.status_code == 403
        assert response[REJECTED_HEADER] == "malformed"
        assert response.content == b""
        assert "its text is not one the token backend mints" in caplog.text

    def test_production_names_no_reason(self, pages: Path, client) -> None:
        with _routed(pages):
            response = _reload(client, _wrapper(client), "1.1.forged")
        assert response.status_code == 403
        assert response.content == b""
        assert REJECTED_HEADER not in response

    def test_a_token_of_another_claims_version_reloads_the_page(
        self, pages: Path, monkeypatch: pytest.MonkeyPatch, client
    ) -> None:
        with _routed(pages):
            found = _wrapper(client)
            monkeypatch.setattr(token_backends, "VERSIONS", (VERSION + 1,))
            with capture_signals(boundary_token_rejected) as recorder:
                response = _reload(client, found)
        assert response.status_code == 409
        assert response[RELOAD_HEADER] == EXPIRED_SIGNAL
        assert recorder.first_for(boundary_token_rejected).kwargs["reason"] is (
            TokenRejection.VERSION
        )

    def test_a_cache_down_at_reload_reloads_the_page_and_logs(
        self,
        pages: Path,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
        client,
    ) -> None:
        with _routed(pages, OPTIONS=_CACHED):
            found = _wrapper(client)
            monkeypatch.setattr(caches["default"], "get", fail_cache)
            with caplog.at_level(logging.ERROR, logger="next.defer"):
                response = _reload(client, found)
        assert response.status_code == 409
        assert response[RELOAD_HEADER] == EXPIRED_SIGNAL
        [record] = [r for r in caplog.records if "storage_down" in r.getMessage()]
        assert isinstance(record.exc_info[1].__cause__, ConnectionError)

    def test_a_cache_down_at_mint_renders_the_page_without_a_token(
        self, pages: Path, monkeypatch: pytest.MonkeyPatch, client
    ) -> None:
        monkeypatch.setattr(caches["default"], "set", fail_cache)
        with _routed(pages, OPTIONS=_CACHED):
            response = client.get("/home/")
        html = response.content.decode()
        assert response.status_code == 200
        assert "data-next-token" not in html
        assert "<p>card a</p>" in html


_GATED = """
from django.core.exceptions import PermissionDenied
from django.http import (
    Http404,
    HttpRequest,
    HttpResponse,
    HttpResponseForbidden,
    HttpResponseRedirect,
)

from next import context, page
from next.djx import Template
from tests.support.cases.admission import RENDERED

page.public()


@context("gate", guard=True)
def gate(request: HttpRequest) -> str | HttpResponse:
    held = request.COOKIES.get("gate", "")
    if held == "deny":
        raise PermissionDenied
    if held == "gone":
        raise Http404
    if held == "away":
        return HttpResponseRedirect("/away/")
    if held == "forbid":
        return HttpResponseForbidden()
    if held == "unknown":
        return HttpResponse(status=401)
    return held


def render(request: HttpRequest) -> Template | HttpResponseRedirect:
    RENDERED.append(request.COOKIES.get("gate", ""))
    if request.COOKIES.get("gate") == "login":
        return HttpResponseRedirect("/login/")
    return Template('{% component "card" sku="a" %}')
"""

_MEMBERS = "from next import page\n\npage.login_required()\n"

_ECHO = """
from django.http import HttpRequest

from next.components import component

component.defer("load")


@component.context("seen")
def seen(request: HttpRequest) -> str:
    fields = ",".join(sorted(request.POST))
    return f"{request.method} {request.get_full_path()} [{fields}] {len(request.body)}"
"""


@pytest.fixture()
def gated(tmp_path: Path, fresh_deferred_components: DeferredComponents) -> Path:
    root = tmp_path / "pages"
    root.mkdir()
    (root / "layout.djx").write_text("<html><body>{% template %}</body></html>")
    write_component(
        root, "card", module=_CARD, body="<p>{{ title }}</p>", loading="<i>wait</i>"
    )
    write_component(
        root, "echo", module=_ECHO, body="<p>{{ seen }}</p>", loading="<i>wait</i>"
    )
    write_page(root, "home", _GATED)
    write_page(root, "members", _MEMBERS, body='{% component "card" sku="a" %}')
    write_page(root, "echo", _PUBLIC, body='{% component "echo" %}')
    RENDERED.clear()
    return root


class TestPageAdmission:
    """A reload asks the page for its admission of a visit and never runs `render()`."""

    def _reload_gated(self, gated: Path, gate: str, **tokens: object) -> HttpResponse:
        with _routed(gated, **tokens):
            client = Client()
            found = _wrapper(client)
            client.cookies["gate"] = gate
            return _reload(client, found)

    def test_a_guard_denial_answers_the_refused_signal(self, gated: Path) -> None:
        response = self._reload_gated(gated, "deny")
        assert response.status_code == 403
        assert response[RELOAD_HEADER] == REFUSED_SIGNAL
        assert b"card" not in response.content

    def test_a_guard_404_carries_no_header_of_a_reload(self, gated: Path) -> None:
        response = self._reload_gated(gated, "gone")
        assert response.status_code == 404
        assert "Cache-Control" not in response
        assert RELOAD_HEADER not in response
        assert "X-Next-Boundary" not in response.get("Vary", "")
        assert RENDERED == [""]

    def test_a_guard_redirect_reaches_the_client_private(self, gated: Path) -> None:
        response = self._reload_gated(gated, "away")
        assert (response.status_code, response["Location"]) == (302, "/away/")
        assert "no-store" in response["Cache-Control"]
        assert RENDERED == [""]

    def test_a_returned_403_answers_the_refused_signal(self, gated: Path) -> None:
        response = self._reload_gated(gated, "forbid")
        assert response.status_code == 403
        assert response[RELOAD_HEADER] == REFUSED_SIGNAL
        assert RENDERED == [""]

    def test_a_returned_401_reaches_the_client_private(self, gated: Path) -> None:
        response = self._reload_gated(gated, "unknown")
        assert response.status_code == 401
        assert "no-store" in response["Cache-Control"]
        assert b"card" not in response.content

    def test_a_rule_refusal_reaches_the_client_private(
        self, gated: Path, client
    ) -> None:
        with _routed(gated):
            client.force_login(User.objects.create_user("member", password="x"))
            found = _wrapper(client, "/members/")
            client.logout()
            response = _reload(client, found, url="/members/")
        assert response.status_code == 302
        assert response["Location"].endswith("?next=/members/")
        assert "no-store" in response["Cache-Control"]

    @pytest.mark.parametrize("gate", ["open", "login"])
    def test_an_admitted_reload_never_runs_render(self, gated: Path, gate: str) -> None:
        response = self._reload_gated(gated, gate)
        assert response.status_code == 200
        assert _html(response) == "<p>card a</p>"
        assert RENDERED == [""]

    @pytest.mark.parametrize("carrier", ["header", "body"])
    @pytest.mark.parametrize(
        ("query", "shown"),
        [
            pytest.param("", "", id="none"),
            pytest.param("?q=1", "?q=1", id="one"),
            pytest.param("?a=%C3%A9&b&a=2", "?a=%C3%A9&amp;b&amp;a=2", id="as-sent"),
            pytest.param("?q=1&_nb=own", "?q=1&amp;_nb=own", id="named-as-the-field"),
        ],
    )
    def test_the_component_renders_against_a_visit_of_the_url_as_sent(
        self, gated: Path, carrier: str, query: str, shown: str, client
    ) -> None:
        with _routed(gated, OPTIONS={"CARRIER": carrier}):
            found = _wrapper(client, f"/echo/{query}")
            response = _carried(client, found, carrier, query)
        assert response.status_code == 200
        assert _html(response) == f"<p>GET /echo/{shown} [] 0</p>"

    def test_unheld_perms_refuse_an_admitted_reload(self, gated: Path, client) -> None:
        with _routed(gated, BACKEND=f"{__name__}.MemoryTokenBackend"):
            found = _wrapper(client)
            held = MemoryTokenBackend.held[found["token"]]
            MemoryTokenBackend.held[found["token"]] = replace(
                held, perms=("app.unheld",)
            )
            response = _reload(client, found)
        assert response.status_code == 403
        assert response[RELOAD_HEADER] == REFUSED_SIGNAL
