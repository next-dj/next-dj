import asyncio
from inspect import iscoroutinefunction
from unittest import mock

from django.http import Http404, HttpRequest, HttpResponse
from django.test import RequestFactory, override_settings

from next.site.middleware import RobotsHeaderMiddleware


def _live_only(request: HttpRequest | None) -> bool:
    return request is None or request.get_host() == "acme.example"


def _raising(request: HttpRequest | None) -> bool:
    raise RuntimeError


def _not_found(request: HttpRequest | None) -> bool:
    raise Http404


def _blank(request) -> HttpResponse:
    return HttpResponse()


def _answer(request) -> HttpResponse:
    response = HttpResponse("admin")
    response["X-Robots-Tag"] = "all"
    return response


class TestRobotsHeaderMiddleware:
    """The middleware closes every response of a closed site, pages or not."""

    def test_a_closed_site_overwrites_the_header(self) -> None:
        middleware = RobotsHeaderMiddleware(_answer)
        with override_settings(NEXT_FRAMEWORK={"SITE": {"INDEXABLE": False}}):
            response = middleware(RequestFactory().get("/admin/"))
        assert response["X-Robots-Tag"] == "noindex, nofollow"

    def test_an_open_site_leaves_the_response_alone(self) -> None:
        response = RobotsHeaderMiddleware(_answer)(RequestFactory().get("/admin/"))
        assert response["X-Robots-Tag"] == "all"

    def test_a_callable_closes_only_the_other_hosts(self) -> None:
        middleware = RobotsHeaderMiddleware(_blank)
        factory = RequestFactory()
        site = {"SITE": {"INDEXABLE": _live_only}}
        with override_settings(
            NEXT_FRAMEWORK=site, ALLOWED_HOSTS=["acme.example", "preview.example"]
        ):
            live = middleware(factory.get("/", HTTP_HOST="acme.example"))
            preview = middleware(factory.get("/", HTTP_HOST="preview.example"))
        assert "X-Robots-Tag" not in live
        assert preview["X-Robots-Tag"] == "noindex, nofollow"

    def test_a_raising_rule_closes_the_response(self) -> None:
        middleware = RobotsHeaderMiddleware(_answer)
        with override_settings(NEXT_FRAMEWORK={"SITE": {"INDEXABLE": _raising}}):
            response = middleware(RequestFactory().get("/admin/"))
        assert response["X-Robots-Tag"] == "noindex, nofollow"

    def test_a_404_from_the_rule_closes_the_response(self) -> None:
        middleware = RobotsHeaderMiddleware(_answer)
        with override_settings(NEXT_FRAMEWORK={"SITE": {"INDEXABLE": _not_found}}):
            response = middleware(RequestFactory().get("/admin/"))
        assert response.status_code == 200
        assert response["X-Robots-Tag"] == "noindex, nofollow"


async def _async_answer(request) -> HttpResponse:
    return _answer(request)


class TestRobotsHeaderMiddlewareAsync:
    """Under an async handler the middleware stays on the loop for a settled rule."""

    def test_an_async_handler_makes_the_middleware_a_coroutine(self) -> None:
        middleware = RobotsHeaderMiddleware(_async_answer)
        assert iscoroutinefunction(middleware)

    def test_a_bool_rule_stamps_without_a_thread_hop(self) -> None:
        with (
            override_settings(NEXT_FRAMEWORK={"SITE": {"INDEXABLE": False}}),
            mock.patch("next.site.middleware.sync_to_async") as hop,
        ):
            middleware = RobotsHeaderMiddleware(_async_answer)
            response = asyncio.run(middleware(RequestFactory().get("/admin/")))
        assert response["X-Robots-Tag"] == "noindex, nofollow"
        hop.assert_not_called()

    def test_a_callable_rule_is_asked_off_the_loop(self) -> None:
        factory = RequestFactory()
        site = {"SITE": {"INDEXABLE": _live_only}}
        with override_settings(
            NEXT_FRAMEWORK=site, ALLOWED_HOSTS=["acme.example", "preview.example"]
        ):
            middleware = RobotsHeaderMiddleware(_async_answer)
            live = asyncio.run(middleware(factory.get("/", HTTP_HOST="acme.example")))
            preview = asyncio.run(
                middleware(factory.get("/", HTTP_HOST="preview.example"))
            )
        assert live["X-Robots-Tag"] == "all"
        assert preview["X-Robots-Tag"] == "noindex, nofollow"

    def test_the_auto_rule_follows_debug(self) -> None:
        middleware = RobotsHeaderMiddleware(_async_answer)
        with override_settings(DEBUG=True):
            closed = asyncio.run(middleware(RequestFactory().get("/")))
        opened = asyncio.run(middleware(RequestFactory().get("/")))
        assert closed["X-Robots-Tag"] == "noindex, nofollow"
        assert opened["X-Robots-Tag"] == "all"
