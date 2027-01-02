from collections.abc import Callable

import pytest
from django.core.exceptions import ImproperlyConfigured
from django.http import HttpRequest, HttpResponse
from django.test import RequestFactory

from next.pages.visits import visit_request
from next.partial import in_layer, is_partial_request, partial_intent
from next.partial.headers import (
    ACCEPT,
    CONTENT_TYPE,
    STREAM_ACCEPT,
    VARY_HEADERS,
    MergeMode,
    PartialIntent,
    accepts_event_stream,
    drop_intent,
    set_partial_vary,
    set_stream_vary,
)
from next.requests import PrefetchDepth, next_of
from next.testing import NextClient


def _request_with_headers(**headers: str) -> HttpRequest:
    meta = {}
    for name, value in headers.items():
        meta["HTTP_" + name.upper().replace("-", "_")] = value
    return RequestFactory().get("/", **meta)


class TestPartialIntentParsing:
    """`partial_intent` parses every request header of the wire protocol."""

    def test_absent_flag_is_not_partial(self) -> None:
        request = RequestFactory().get("/")
        intent = partial_intent(request)
        assert intent == PartialIntent()
        assert intent.partial is False
        assert is_partial_request(request) is False

    def test_flag_other_than_one_is_not_partial(self) -> None:
        request = _request_with_headers(**{"X-Next-Request": "0"})
        assert partial_intent(request).partial is False

    def test_flag_one_is_partial(self) -> None:
        request = _request_with_headers(**{"X-Next-Request": "1"})
        intent = partial_intent(request)
        assert intent.partial is True
        assert is_partial_request(request) is True

    def test_zones_split_on_comma(self) -> None:
        request = _request_with_headers(
            **{"X-Next-Request": "1", "X-Next-Zone": "a, b ,c"}
        )
        assert partial_intent(request).zones == ("a", "b", "c")

    def test_empty_zone_header_yields_empty(self) -> None:
        request = _request_with_headers(**{"X-Next-Request": "1", "X-Next-Zone": " , "})
        assert partial_intent(request).zones == ()

    def test_an_empty_segment_between_names_is_dropped(self) -> None:
        # a bare comma from an empty zone slot must not look up the zone ""
        request = _request_with_headers(
            **{"X-Next-Request": "1", "X-Next-Zone": "a,,b"}
        )
        assert partial_intent(request).zones == ("a", "b")

    def test_a_trailing_comma_does_not_add_a_name(self) -> None:
        request = _request_with_headers(**{"X-Next-Request": "1", "X-Next-Zone": "a,"})
        assert partial_intent(request).zones == ("a",)

    def test_validate_fields_split(self) -> None:
        request = _request_with_headers(
            **{"X-Next-Request": "1", "X-Next-Validate": "email,name"}
        )
        assert partial_intent(request).validate_fields == ("email", "name")

    def test_merge_append(self) -> None:
        request = _request_with_headers(
            **{"X-Next-Request": "1", "X-Next-Merge": "append"}
        )
        assert partial_intent(request).merge is MergeMode.APPEND

    def test_merge_prepend(self) -> None:
        request = _request_with_headers(
            **{"X-Next-Request": "1", "X-Next-Merge": "prepend"}
        )
        assert partial_intent(request).merge is MergeMode.PREPEND

    def test_merge_unknown_is_none(self) -> None:
        request = _request_with_headers(
            **{"X-Next-Request": "1", "X-Next-Merge": "bogus"}
        )
        assert partial_intent(request).merge is None

    def test_merge_absent_is_none(self) -> None:
        request = _request_with_headers(**{"X-Next-Request": "1"})
        assert partial_intent(request).merge is None

    def test_version_request_id_origin(self) -> None:
        request = _request_with_headers(
            **{
                "X-Next-Request": "1",
                "X-Next-Version": "9f3c2e1b",
                "X-Next-Request-Id": "r1",
                "X-Next-Origin": "/kanban/board/7/",
            }
        )
        intent = partial_intent(request)
        assert intent.version == "9f3c2e1b"
        assert intent.request_id == "r1"
        assert intent.origin == "/kanban/board/7/"


class TestPartialIntentMemoised:
    """The parsed intent is memoised on the request object."""

    def test_returns_same_instance(self) -> None:
        request = _request_with_headers(**{"X-Next-Request": "1"})
        first = partial_intent(request)
        second = partial_intent(request)
        assert first is second

    def test_memoised_value_survives_header_mutation(self) -> None:
        request = _request_with_headers(**{"X-Next-Request": "1", "X-Next-Zone": "a"})
        first = partial_intent(request)
        request.META["HTTP_X_NEXT_ZONE"] = "b"
        assert partial_intent(request) is first
        assert partial_intent(request).zones == ("a",)

    def test_the_intent_lives_in_the_namespace(self) -> None:
        request = _request_with_headers(**{"X-Next-Request": "1"})
        assert partial_intent(request) is next_of(request).intent
        assert not [name for name in vars(request) if name.startswith("_next_")]

    def test_a_foreign_value_under_next_is_refused(self) -> None:
        request = _request_with_headers(**{"X-Next-Request": "1"})
        request.next = "/after-login/"
        with pytest.raises(ImproperlyConfigured, match=r"owns request\.next"):
            partial_intent(request)

    def test_parses_only_once(self) -> None:
        request = _request_with_headers(**{"X-Next-Request": "1"})
        assert partial_intent(request) is partial_intent(request)


class TestNonPartialIntentShared:
    """Non-partial requests share one immutable intent instead of building one."""

    def test_two_plain_requests_get_the_same_object(self) -> None:
        first = partial_intent(RequestFactory().get("/"))
        second = partial_intent(RequestFactory().get("/other/"))
        assert first is second

    def test_partial_request_gets_its_own_object(self) -> None:
        plain = partial_intent(RequestFactory().get("/"))
        partial = partial_intent(_request_with_headers(**{"X-Next-Request": "1"}))
        assert partial is not plain


class TestVaryHeaders:
    """`set_partial_vary` stamps the protective Vary header."""

    def test_vary_includes_merge(self) -> None:
        assert "X-Next-Merge" in VARY_HEADERS

    def test_vary_includes_request_and_zone(self) -> None:
        assert "X-Next-Request" in VARY_HEADERS
        assert "X-Next-Zone" in VARY_HEADERS

    def test_vary_includes_version(self) -> None:
        assert "X-Next-Version" in VARY_HEADERS

    def test_set_partial_vary_adds_all(self) -> None:
        response = HttpResponse()
        set_partial_vary(response)
        vary = response["Vary"]
        assert "X-Next-Request" in vary
        assert "X-Next-Zone" in vary
        assert "X-Next-Merge" in vary
        assert "X-Next-Version" in vary

    def test_set_partial_vary_preserves_existing(self) -> None:
        response = HttpResponse()
        response["Vary"] = "Cookie"
        set_partial_vary(response)
        assert "Cookie" in response["Vary"]
        assert "X-Next-Merge" in response["Vary"]


class TestZoneResponseVary:
    """A zone GET response stamps the protective partial Vary header."""

    @pytest.mark.parametrize(
        "header", ["X-Next-Request", "X-Next-Zone", "X-Next-Merge", "X-Next-Version"]
    )
    def test_zone_response_varies_on_partial_header(self, header: str) -> None:
        response = NextClient().get_zones("/zoned/", "alpha")
        assert header in response.get("Vary", "")


class TestProtocolConstants:
    """The vendor MIME and Accept header match the wire protocol."""

    def test_content_type(self) -> None:
        assert CONTENT_TYPE == "application/vnd.next.patches+json"

    def test_accept_lists_vendor_mime_first(self) -> None:
        assert ACCEPT.startswith("application/vnd.next.patches+json")


class TestAcceptsEventStream:
    """An explicit `text/event-stream` above zero and no lower than JSON asks for one."""

    @pytest.mark.parametrize(
        ("accept", "streams"),
        [
            pytest.param(STREAM_ACCEPT, True, id="the-client-default"),
            pytest.param("TEXT/EVENT-STREAM", True, id="any-case"),
            pytest.param("text/event-stream;charset=utf-8", True, id="other-params"),
            pytest.param(
                "application/json;q=0.5, text/event-stream;q=0.5", True, id="a-tie"
            ),
            pytest.param(
                "text/event-stream;q=0.8, application/json;q=0.2", True, id="ranked"
            ),
            pytest.param(
                "text/event-stream, text/event-stream;q=0", True, id="first-listed"
            ),
            pytest.param(
                "application/json, text/event-stream;q=0.1", False, id="json-ranked"
            ),
            pytest.param(
                "application/json, text/event-stream", True, id="equal-implicit"
            ),
            pytest.param("text/event-stream;q=bad", False, id="unreadable-q"),
            pytest.param("text/event-stream;q=2", False, id="q-above-one"),
            pytest.param("text/event-stream;q=nan", False, id="q-not-a-number"),
            pytest.param(
                "text/event-stream, application/json;q=bad", True, id="bad-json-q"
            ),
            pytest.param("text/event-stream;q=0", False, id="refused"),
            pytest.param(
                "text/event-stream; q=0.0, application/json", False, id="zero"
            ),
            pytest.param("*/*", False, id="wildcard"),
            pytest.param("text/*", False, id="type-wildcard"),
            pytest.param("application/json", False, id="json-only"),
            pytest.param("", False, id="empty"),
        ],
    )
    def test_the_ranking_decides(self, accept: str, *, streams: bool) -> None:
        request = RequestFactory().get("/", HTTP_ACCEPT=accept)
        assert accepts_event_stream(request) is streams

    def test_a_request_without_accept_reads_none(self) -> None:
        assert accepts_event_stream(RequestFactory().get("/")) is False


class TestStreamVary:
    """`set_stream_vary` adds `Accept`, keeping what the response already varies on."""

    def test_accept_joins_the_partial_headers(self) -> None:
        response = HttpResponse()
        set_partial_vary(response)
        set_stream_vary(response)
        varied = [name.strip() for name in response["Vary"].split(",")]
        assert varied == [*VARY_HEADERS, "Accept"]


_FLAG = {"X-Next-Request": "1"}
_UNDER = {"X-Next-Origin": "/a/"}
_LAYERED = {**_FLAG, **_UNDER}


class TestInLayer:
    """`in_layer` tells a request sent from inside a layer from every other one."""

    @pytest.mark.parametrize(
        ("method", "headers", "inside"),
        [
            pytest.param("GET", {}, False, id="document"),
            pytest.param("POST", {}, False, id="form-without-the-runtime"),
            pytest.param("POST", _UNDER, False, id="origin-without-the-runtime"),
            pytest.param("GET", {**_FLAG, "X-Next-Zone": "z"}, False, id="zone"),
            pytest.param("POST", _FLAG, False, id="form"),
            pytest.param("GET", {**_LAYERED, "X-Next-Zone": "z"}, True, id="body"),
            pytest.param(
                "GET",
                {**_LAYERED, "X-Next-Zone": "z", "X-Next-Merge": "append"},
                True,
                id="batch",
            ),
            pytest.param(
                "GET",
                {**_LAYERED, "X-Next-Zone": "z", "X-Next-Prefetch": "1"},
                True,
                id="prefetched-body",
            ),
            pytest.param("POST", _LAYERED, True, id="form-in-a-layer"),
            pytest.param(
                "GET", {**_LAYERED, "X-Next-Navigate": "1"}, False, id="navigation"
            ),
            pytest.param(
                "GET",
                {**_LAYERED, "X-Next-Navigate": "1", "X-Next-Prefetch": "1"},
                False,
                id="prefetched-navigation",
            ),
        ],
    )
    def test_the_headers_decide(
        self, method: str, headers: dict[str, str], *, inside: bool
    ) -> None:
        request = RequestFactory().generic(method, "/a/", headers=headers)
        assert in_layer(request) is inside

    @pytest.mark.parametrize(
        ("method", "read", "named"),
        [
            pytest.param("GET", in_layer, ("X-Next-Origin",), id="get"),
            pytest.param("HEAD", in_layer, ("X-Next-Origin",), id="head"),
            pytest.param("POST", in_layer, (), id="post"),
            pytest.param("GET", is_partial_request, (), id="another-question"),
        ],
    )
    @pytest.mark.parametrize("headers", [{}, _LAYERED], ids=["plain", "layered"])
    def test_a_safe_request_is_marked_by_the_question(
        self,
        method: str,
        read: Callable[[HttpRequest], bool],
        named: tuple[str, ...],
        headers: dict[str, str],
    ) -> None:
        request = RequestFactory().generic(method, "/a/", headers=headers)
        read(request)
        assert next_of(request).vary == named

    def test_the_render_after_a_form_of_a_layer_reads_its_post(self) -> None:
        sent = RequestFactory().post("/_next/form/uid/", headers=_LAYERED)
        partial_intent(sent)
        assert in_layer(visit_request(sent, "/a/")) is True

    def test_a_page_outside_the_protocol_is_neither_inside_nor_marked(self) -> None:
        request = RequestFactory().get("/a/", headers=_LAYERED)
        drop_intent(request)
        assert in_layer(request) is False
        assert next_of(request).vary == ()


class TestNavigationIntent:
    """A navigation names itself, its declared layouts and a prefetch."""

    def test_a_navigation(self) -> None:
        request = _request_with_headers(
            **{
                "X-Next-Request": "1",
                "X-Next-Navigate": "1",
                "X-Next-Layouts": "a.b",
                "X-Next-Prefetch": "1",
            }
        )
        intent = partial_intent(request)
        assert (intent.navigate, intent.layouts, intent.prefetch) == (
            True,
            "a.b",
            PrefetchDepth.SHELL,
        )

    def test_layouts_and_prefetch_need_the_navigation(self) -> None:
        request = _request_with_headers(
            **{"X-Next-Request": "1", "X-Next-Layouts": "a.b", "X-Next-Prefetch": "1"}
        )
        intent = partial_intent(request)
        assert (intent.navigate, intent.layouts, intent.prefetch) == (False, None, None)

    @pytest.mark.parametrize(
        ("value", "depth"),
        [
            ("1", PrefetchDepth.SHELL),
            ("full", PrefetchDepth.FULL),
            ("deep", None),
            (None, None),
        ],
    )
    def test_the_prefetch_depth(self, value, depth) -> None:
        headers = {"X-Next-Request": "1", "X-Next-Navigate": "1"}
        if value is not None:
            headers["X-Next-Prefetch"] = value
        intent = partial_intent(_request_with_headers(**headers))
        assert intent.prefetch is depth

    def test_a_full_prefetch_needs_the_navigation(self) -> None:
        request = _request_with_headers(
            **{"X-Next-Request": "1", "X-Next-Prefetch": "full"}
        )
        assert partial_intent(request).prefetch is None

    @pytest.mark.parametrize(
        ("value", "depth"),
        [
            ("1", PrefetchDepth.FULL),
            ("full", PrefetchDepth.FULL),
            ("deep", None),
            (None, None),
        ],
    )
    def test_a_zone_prefetch_is_always_full(self, value, depth) -> None:
        headers = {"X-Next-Request": "1", "X-Next-Zone": "sheet"}
        if value is not None:
            headers["X-Next-Prefetch"] = value
        assert partial_intent(_request_with_headers(**headers)).prefetch is depth

    def test_the_navigation_headers_are_varied(self) -> None:
        assert {"X-Next-Navigate", "X-Next-Layouts", "X-Next-Prefetch"} <= set(
            VARY_HEADERS
        )
