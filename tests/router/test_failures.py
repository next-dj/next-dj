import json
from collections.abc import Iterator
from pathlib import Path
from typing import ClassVar
from unittest import mock

import pytest
from asgiref.sync import async_to_sync
from django.http import (
    Http404,
    HttpRequest,
    HttpResponse,
    HttpResponseForbidden,
    StreamingHttpResponse,
)
from django.template.response import SimpleTemplateResponse
from django.test import RequestFactory

from next.pages import page
from next.partial.headers import CONTENT_TYPE
from next.router import ZoneShed
from next.router.navigation import errs, failed, passed
from next.testing import AsyncNextClient, NextClient, override_next_settings
from tests.support import routed, unified_view
from tests.support.navigation import NAVIGATION, get_page, navigate, write_layout_page


_ERROR_PAGE = (
    "<!doctype html><html><head><title> No \n entry &amp; more </title></head>"
    '<body class="error"><main><p>refused</p></main></body></html>'
)
_MISSING = "from django.http import Http404\n@context('boom')\ndef boom():\n    raise Http404('gone')\n"
_GUARDED = (
    "from django.http import HttpResponse\n"
    "@context('gate', guard=True)\n"
    "def gate():\n"
    f"    return HttpResponse({_ERROR_PAGE!r}, status=403)\n"
)
_ANSWERED = (
    "from django.http import HttpResponse\n"
    "from next.pages.graph import GuardAnswer\n"
    "@context('late')\n"
    "def late():\n"
    "    raise GuardAnswer(HttpResponse('<p>teapot</p>', status=418))\n"
)


def _request(**headers: str) -> HttpRequest:
    return RequestFactory().get("/sec/b/", headers={**NAVIGATION, **headers})


def _envelope(response: HttpResponse) -> dict[str, object]:
    assert response["Content-Type"].startswith(CONTENT_TYPE)
    return json.loads(response.content)


class Shedding(ZoneShed):
    """A project policy shedding every zone request it is asked about."""

    seen: ClassVar[list[str]] = []

    def waited(self, request: HttpRequest, page_path: Path) -> float | None:
        self.seen.append(request.method or "")
        return 1.5


@pytest.mark.usefixtures("router_on")
class TestFailed:
    """An error page a navigation meets lands as an envelope that keeps its status."""

    def test_an_html_page_morphs_the_body_with_its_title(self) -> None:
        response = HttpResponseForbidden(_ERROR_PAGE)
        response["WWW-Authenticate"] = "Bearer"
        response.set_cookie("seen", "1")
        sent = failed(response, _request())
        assert sent.status_code == 403
        assert sent["Cache-Control"] == "private, no-store"
        assert sent["WWW-Authenticate"] == "Bearer"
        assert sent.cookies["seen"].value == "1"
        envelope = _envelope(sent)
        assert envelope["layouts"] == []
        assert envelope["ops"] == [
            {
                "op": "morph",
                "target": {"body": True},
                "html": "<main><p>refused</p></main>",
            },
            {"op": "url", "action": "push", "href": "/sec/b/"},
            {"op": "meta", "title": "No entry & more"},
        ]

    def test_the_page_the_client_shows_replaces_its_entry(self) -> None:
        sent = failed(
            HttpResponse("<p>x</p>", status=500),
            _request(**{"X-Next-Origin": "/sec/b/"}),
        )
        url = [op for op in _envelope(sent)["ops"] if op["op"] == "url"]
        assert url == [{"op": "url", "action": "replace", "href": "/sec/b/"}]

    def test_a_fragment_lands_whole_without_a_title(self) -> None:
        sent = failed(HttpResponse("<p>gone</p>", status=404), _request())
        morph, _url, meta = _envelope(sent)["ops"]
        assert morph["html"] == "<p>gone</p>"
        assert meta == {"op": "meta", "title": ""}

    def test_other_text_is_escaped(self) -> None:
        response = HttpResponse("<b>no</b>", status=400, content_type="text/plain")
        morph = _envelope(failed(response, _request()))["ops"][0]
        assert morph["html"] == "&lt;b&gt;no&lt;/b&gt;"

    def test_an_unrendered_template_response_renders_first(self) -> None:
        template = mock.Mock(render=mock.Mock(return_value="<body><p>7</p></body>"))
        response = SimpleTemplateResponse(template, status=404)
        morph = _envelope(failed(response, _request()))["ops"][0]
        assert morph["html"] == "<p>7</p>"

    def test_a_stream_goes_out_as_it_is(self) -> None:
        response = StreamingHttpResponse(iter([b"x"]), status=503)
        assert failed(response, _request()) is response

    def test_a_script_no_swap_runs_goes_out_as_it_is(self) -> None:
        response = HttpResponse("<body><script>run()</script></body>", status=500)
        assert failed(response, _request()) is response

    def test_passed_lands_an_error_and_errs_reads_the_status(self) -> None:
        sent = passed(HttpResponse("<p>x</p>", status=404), _request())
        assert sent.status_code == 404
        assert _envelope(sent)["layouts"] == []
        assert errs(HttpResponse(status=400)) is True
        assert errs(HttpResponse(status=399)) is False


@pytest.mark.usefixtures("router_on")
class TestNavigationErrors:
    """A navigation the page refuses, fails or answers with an error is an envelope."""

    def test_a_guard_refusal_is_an_envelope(
        self, layout_pages: dict[str, Path]
    ) -> None:
        page_file = write_layout_page(
            layout_pages["a"].parent.parent / "gated", "<p>in</p>", _GUARDED
        )
        response = navigate(page_file, "/sec/gated/")
        assert response.status_code == 403
        assert response["Cache-Control"] == "private, no-store"
        ops = _envelope(response)["ops"]
        assert ops[0]["html"] == "<main><p>refused</p></main>"

    def test_a_raised_404_is_an_envelope(self, layout_pages: dict[str, Path]) -> None:
        page_file = write_layout_page(
            layout_pages["a"].parent.parent / "missing", "<p>{{ boom }}</p>", _MISSING
        )
        response = navigate(page_file, "/sec/missing/")
        assert response.status_code == 404
        assert _envelope(response)["layouts"] == []

    def test_a_guard_answer_past_admission_is_its_response(
        self, layout_pages: dict[str, Path]
    ) -> None:
        page_file = write_layout_page(
            layout_pages["a"].parent.parent / "tea", "<p>{{ late }}</p>", _ANSWERED
        )
        response = navigate(page_file, "/sec/tea/")
        assert response.status_code == 418
        assert _envelope(response)["ops"][0]["html"] == "<p>teapot</p>"

    def test_a_document_leaves_a_raised_404_to_django(
        self, layout_pages: dict[str, Path]
    ) -> None:
        page_file = write_layout_page(
            layout_pages["a"].parent.parent / "missing", "<p>{{ boom }}</p>", _MISSING
        )
        with pytest.raises(Http404):
            get_page(page_file, "/sec/missing/")

    def test_a_document_leaves_a_404_raised_by_render_to_django(
        self, tmp_path: Path
    ) -> None:
        directory = tmp_path / "gone"
        directory.mkdir()
        page_file = directory / "page.py"
        page_file.write_text(
            "from django.http import Http404\n"
            "def render():\n"
            "    raise Http404('gone')\n"
        )
        with pytest.raises(Http404):
            get_page(page_file, "/gone/")

    def test_a_404_raised_by_render_is_an_envelope(self, tmp_path: Path) -> None:
        directory = tmp_path / "lost"
        directory.mkdir()
        page_file = directory / "page.py"
        page_file.write_text(
            "from django.http import Http404\n"
            "def render():\n"
            "    raise Http404('lost')\n"
        )
        response = navigate(page_file, "/lost/")
        assert response.status_code == 404
        assert response["Cache-Control"] == "private, no-store"
        assert _envelope(response)["layouts"] == []

    def test_a_render_error_response_is_an_envelope(self, tmp_path: Path) -> None:
        directory = tmp_path / "raw"
        directory.mkdir()
        page_file = directory / "page.py"
        page_file.write_text(
            "from django.http import HttpResponse\n"
            "def render():\n"
            "    return HttpResponse('<p>nope</p>', status=404)\n"
        )
        response = navigate(page_file, "/raw/")
        assert response.status_code == 404
        assert _envelope(response)["ops"][0]["html"] == "<p>nope</p>"

    def test_a_static_page_raising_is_an_envelope(self, tmp_path: Path) -> None:
        directory = tmp_path / "static"
        directory.mkdir()
        page_file = directory / "page.py"
        page_file.write_text(
            _MISSING.replace("@context", "from next.pages import context\n@context")
        )
        (directory / "template.djx").write_text("<p>{{ boom }}</p>")
        view = unified_view(page, page_file)
        response = view(RequestFactory().get("/static/", headers=NAVIGATION))
        assert response.status_code == 404


@pytest.fixture()
def site(layout_pages: dict[str, Path], tmp_path: Path) -> Iterator[Path]:
    page_file = write_layout_page(
        layout_pages["a"].parent.parent / "missing", "<p>{{ boom }}</p>", _MISSING
    )
    with routed(tmp_path / "pages", ROUTER={"ENABLED": True}):
        yield page_file


class TestServedErrors:
    """A navigation error answers alike over WSGI and ASGI."""

    def test_wsgi(self, site: Path) -> None:
        navigation = NextClient().navigate("/sec/missing/", layouts="")
        assert navigation.response.status_code == 404
        assert navigation.envelope is not None

    def test_asgi(self, site: Path) -> None:
        navigation = async_to_sync(AsyncNextClient().navigate)(
            "/sec/missing/", layouts=""
        )
        assert navigation.response.status_code == 404
        assert navigation.envelope is not None


@pytest.mark.usefixtures("router_on")
class TestZoneGate:
    """Every zone request passes the trust verdict, and a busy pool sheds its reads."""

    _ZONE: ClassVar[dict[str, str]] = {"X-Next-Request": "1", "X-Next-Zone": "flash"}

    def test_a_zone_read_from_another_site_is_refused(
        self, layout_pages: dict[str, Path]
    ) -> None:
        response = get_page(
            layout_pages["a"],
            "/sec/a/",
            **self._ZONE,
            **{"Sec-Fetch-Site": "same-site"},
        )
        assert response.status_code == 403
        assert response.content == b""
        assert response["Cache-Control"] == "private, no-store"

    def test_a_busy_pool_sheds_a_zone_read(self, layout_pages: dict[str, Path]) -> None:
        Shedding.seen.clear()
        policy = f"{__name__}.Shedding"
        with override_next_settings(ROUTER={"ENABLED": True, "SHED": policy}):
            response = get_page(layout_pages["a"], "/sec/a/", **self._ZONE)
        assert response.status_code == 429
        assert response["Retry-After"] == "2"
        assert Shedding.seen == ["GET"]

    @pytest.mark.django_db()
    def test_a_zone_mutation_is_never_shed(self, layout_pages: dict[str, Path]) -> None:
        policy = f"{__name__}.Shedding"
        request = RequestFactory().post("/sec/a/", headers=self._ZONE)
        Shedding.seen.clear()
        with (
            override_next_settings(ROUTER={"ENABLED": True, "SHED": policy}),
            mock.patch("next.partial.view.zone_response", return_value=HttpResponse()),
        ):
            unified_view(page, layout_pages["a"])(request)
        assert Shedding.seen == []


def test_a_document_render_raising_goes_to_django(tmp_path: Path) -> None:
    directory = tmp_path / "raw"
    directory.mkdir()
    page_file = directory / "page.py"
    page_file.write_text(
        "from django.http import Http404\ndef render():\n    raise Http404('no')\n"
    )
    with pytest.raises(Http404):
        get_page(page_file, "/raw/")
