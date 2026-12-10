import asyncio
import zlib
from inspect import iscoroutinefunction
from pathlib import Path
from unittest.mock import patch

import pytest
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import ImproperlyConfigured
from django.http import HttpRequest, HttpResponse, StreamingHttpResponse
from django.test import AsyncClient, Client, RequestFactory, override_settings

from next.compression.backends import forget_codec_libraries
from next.compression.manager import compression_manager
from next.csrf import token_contract
from next.middleware import CompressionMiddleware, SharedCacheGuardMiddleware
from next.pages.responses import SHARED_CACHE_GUARD, mark_personal_render
from next.testing import override_next_settings
from tests.support import routed, write_page
from tests.support.compressors import install


LANDING = """
from next.pages import page

page.public()

cache = {"public": True, "max_age": 60, "s_maxage": 300}
"""
SHARED = "public, max-age=60, s-maxage=300"
PRIVATE = "private, max-age=60"
BELOW_THE_GUARD = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.http.ConditionalGetMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
]
CONDITIONAL = [SHARED_CACHE_GUARD, *BELOW_THE_GUARD]


def _copy(response: HttpResponse) -> HttpResponse:
    """Return another response object with the body, the headers and the cookies."""
    copy = HttpResponse(response.content, status=response.status_code)
    for name, value in response.items():
        copy[name] = value
    copy.cookies.update(response.cookies)
    return copy


def replacing(get_response):
    """Answer every request with a new response object that copies the inner one."""

    def middleware(request: HttpRequest) -> HttpResponse:
        return _copy(get_response(request))

    return middleware


def replacing_with_a_cookie(get_response):
    """Answer with a new response object and set a cookie on it, as an A/B mark is."""

    def middleware(request: HttpRequest) -> HttpResponse:
        copy = _copy(get_response(request))
        copy.set_cookie("bucket", "b")
        return copy

    return middleware


def failing(get_response):
    """Answer with an error that keeps every header of the page it replaces."""

    def middleware(request: HttpRequest) -> HttpResponse:
        copy = _copy(get_response(request))
        copy.status_code = 503
        return copy

    return middleware


class Cautious(SharedCacheGuardMiddleware):
    """A project guard that counts a request header as following the visitor."""

    def settle(self, request, response):
        if "X-Tenant" in request.headers:
            mark_personal_render(request)
        return super().settle(request, response)


def _foreign(cache_control: str) -> HttpResponse:
    response = HttpResponse("x")
    response["Cache-Control"] = cache_control
    response.set_cookie("sessionid", "abc", secure=True, httponly=True)
    return response


@pytest.fixture(autouse=True)
def _rearmed():
    with override_next_settings():
        yield


@pytest.fixture()
def landing(root: Path) -> Path:
    write_page(root, "lp", LANDING, body="<p>landing</p>")
    return root


def _signed_in() -> Client:
    client = Client()
    client.force_login(get_user_model().objects.create_user("ada", password="p"))
    return client


@pytest.mark.django_db()
class TestTheSharedCacheOnTheLastSeam:
    """Whatever a middleware does to the response, the guard decides on what leaves."""

    @override_settings(MIDDLEWARE=CONDITIONAL, SESSION_SAVE_EVERY_REQUEST=True)
    def test_a_304_that_sets_the_session_cookie_is_private(
        self, landing, client
    ) -> None:
        with routed(landing):
            first = client.get("/lp/")
            visitor = _signed_in()
            full = visitor.get("/lp/")
            revalidated = visitor.get("/lp/", headers={"If-None-Match": first["ETag"]})
        assert (first.status_code, first["Cache-Control"]) == (200, SHARED)
        assert not first.cookies
        assert (full.status_code, full["Cache-Control"]) == (200, PRIVATE)
        assert revalidated.status_code == 304
        assert "sessionid" in revalidated.cookies
        assert revalidated["Cache-Control"] == PRIVATE

    @override_settings(MIDDLEWARE=CONDITIONAL, SESSION_SAVE_EVERY_REQUEST=True)
    def test_a_304_of_nobody_in_particular_is_as_shared_as_its_200(
        self, landing
    ) -> None:
        with routed(landing):
            first = Client().get("/lp/")
            revalidated = Client().get("/lp/", headers={"If-None-Match": first["ETag"]})
        assert revalidated.status_code == 304
        assert not revalidated.cookies
        assert revalidated["Cache-Control"] == first["Cache-Control"] == SHARED

    @pytest.mark.parametrize(
        ("replacer", "cache_control"),
        [(replacing, SHARED), (replacing_with_a_cookie, PRIVATE), (failing, PRIVATE)],
        ids=["a_copy", "a_copy_with_a_cookie", "an_error"],
    )
    def test_a_replaced_response_is_judged_as_it_leaves(
        self, landing, replacer, cache_control: str, client
    ) -> None:
        middleware = [
            SHARED_CACHE_GUARD,
            f"{__name__}.{replacer.__name__}",
            *BELOW_THE_GUARD,
        ]
        with override_settings(MIDDLEWARE=middleware), routed(landing):
            response = client.get("/lp/")
        assert response["Cache-Control"] == cache_control

    @override_settings(SESSION_SAVE_EVERY_REQUEST=True)
    def test_a_stack_without_the_guard_shares_nothing(self, landing, client) -> None:
        with override_settings(MIDDLEWARE=BELOW_THE_GUARD), routed(landing):
            first = client.get("/lp/")
            visitor = _signed_in()
            revalidated = visitor.get("/lp/", headers={"If-None-Match": first["ETag"]})
        assert first["Cache-Control"] == PRIVATE
        assert revalidated.status_code == 304
        assert revalidated["Cache-Control"] == PRIVATE

    def test_an_async_stack_grants_and_withholds_alike(self, landing) -> None:
        async def visit() -> tuple[str, str]:
            anonymous = await AsyncClient().get("/lp/")
            signed = await AsyncClient().get(
                "/lp/", headers={"Authorization": "Bearer t0ken"}
            )
            return anonymous["Cache-Control"], signed["Cache-Control"]

        with routed(landing):
            assert asyncio.run(visit()) == (SHARED, PRIVATE)

    def test_a_subclass_marks_more_responses_personal(self, landing) -> None:
        middleware = [f"{__name__}.Cautious", *settings.MIDDLEWARE[1:]]
        with override_settings(MIDDLEWARE=middleware), routed(landing):
            plain = Client().get("/lp/")
            tenant = Client().get("/lp/", headers={"X-Tenant": "acme"})
        assert (plain["Cache-Control"], tenant["Cache-Control"]) == (SHARED, PRIVATE)


class TestSharedCacheGuardMiddleware:
    """The middleware settles the response on sync and async stacks alike."""

    def test_a_sync_stack(self) -> None:
        middleware = SharedCacheGuardMiddleware(lambda _request: _foreign("public"))
        assert middleware(RequestFactory().get("/"))["Cache-Control"] == "private"

    def test_an_async_stack(self) -> None:
        async def view(request):
            return _foreign("public")

        middleware = SharedCacheGuardMiddleware(view)
        assert iscoroutinefunction(middleware)
        response = asyncio.run(middleware(RequestFactory().get("/")))
        assert response["Cache-Control"] == "private"

    def test_a_django_whose_token_state_reads_wrong_is_refused(self) -> None:
        token_contract.cache_clear()
        try:
            with (
                patch("next.csrf.get_token", lambda _request: "masked"),
                pytest.raises(ImproperlyConfigured, match="CSRF_COOKIE_NEEDS_UPDATE"),
            ):
                SharedCacheGuardMiddleware(lambda _request: HttpResponse())
        finally:
            token_contract.cache_clear()


PAGE = "<html><body>" + "<p>row</p>" * 300 + "</body></html>"


@pytest.fixture()
def gzip_only(monkeypatch):
    """Refuse every optional codec library, so gzip is the one coding offered."""
    install(monkeypatch)
    forget_codec_libraries()
    compression_manager.reset()
    yield
    forget_codec_libraries()
    compression_manager.reset()


def _gzip_request(method: str = "GET"):
    return RequestFactory().generic(method, "/", HTTP_ACCEPT_ENCODING="gzip, br")


def _run(middleware: CompressionMiddleware):
    return asyncio.run(middleware(_gzip_request()))


@pytest.mark.usefixtures("gzip_only")
class TestCompressionMiddleware:
    """The middleware compresses on sync and async stacks, buffered and streamed."""

    def test_a_sync_stack_follows_the_handler(self) -> None:
        middleware = CompressionMiddleware(lambda _request: HttpResponse(PAGE))
        assert not iscoroutinefunction(middleware)
        response = middleware(_gzip_request())
        assert response["Content-Encoding"] == "gzip"
        assert response["Vary"] == "Accept-Encoding"
        assert zlib.decompress(response.content, 31).startswith(PAGE.encode())
        assert response["Content-Length"] == str(len(response.content))

    def test_an_async_stack_follows_the_handler(self) -> None:
        async def view(request):
            return HttpResponse(PAGE, headers={"ETag": '"v"'})

        middleware = CompressionMiddleware(view)
        assert iscoroutinefunction(middleware)
        response = _run(middleware)
        assert response["Content-Encoding"] == "gzip"
        assert response["ETag"] == 'W/"v"'

    def test_a_sync_stream_without_a_window_is_flushed_per_chunk(self) -> None:
        chunks = [b"<main>", b"<p>one</p>", b"<p>two</p></main>"]
        middleware = CompressionMiddleware(
            lambda _request: StreamingHttpResponse(iter(chunks))
        )
        with override_next_settings(COMPRESSION={"COALESCE": 0}):
            response = middleware(_gzip_request())
        reader = zlib.decompressobj(31)
        decoded = [reader.decompress(part) for part in response]
        assert b"".join(decoded) == b"".join(chunks)
        assert decoded[: len(chunks)] == chunks
        assert "Content-Length" not in response

    def test_an_async_stream_is_flushed_per_chunk(self) -> None:
        chunks = [b"<main>", b"<p>one</p></main>"]

        async def source():
            for chunk in chunks:
                yield chunk

        async def view(request):
            return StreamingHttpResponse(source())

        async def read():
            response = await CompressionMiddleware(view)(_gzip_request())
            reader = zlib.decompressobj(31)
            return [reader.decompress(part) async for part in response]

        decoded = asyncio.run(read())
        assert decoded[: len(chunks)] == chunks

    def test_a_self_encoded_stream_passes_untouched(self) -> None:
        response = StreamingHttpResponse(iter([b"raw"]), content_type="text/html")
        response["Content-Encoding"] = "zstd"
        middleware = CompressionMiddleware(lambda _request: response)
        assert middleware(_gzip_request()) is response
        assert list(response) == [b"raw"]
        assert "Vary" not in response

    def test_no_transform_is_respected(self) -> None:
        middleware = CompressionMiddleware(
            lambda _request: HttpResponse(
                PAGE, headers={"Cache-Control": "no-transform"}
            )
        )
        assert "Content-Encoding" not in middleware(_gzip_request())

    def test_a_small_body_stays_plain(self) -> None:
        middleware = CompressionMiddleware(lambda _request: HttpResponse("<p>hi</p>"))
        response = middleware(_gzip_request())
        assert response.content == b"<p>hi</p>"
        assert "Content-Encoding" not in response
        assert "Vary" not in response

    def test_an_image_stays_plain(self) -> None:
        middleware = CompressionMiddleware(
            lambda _request: HttpResponse(b"x" * 5000, content_type="image/png")
        )
        response = middleware(_gzip_request())
        assert "Content-Encoding" not in response
        assert "Vary" not in response

    def test_disabled_is_a_pass_through(self) -> None:
        middleware = CompressionMiddleware(lambda _request: HttpResponse(PAGE))
        with override_next_settings(COMPRESSION={"ENABLED": False}):
            response = middleware(_gzip_request())
        assert response.content == PAGE.encode()
