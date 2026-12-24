import re
from pathlib import Path

import pytest
from django.core.exceptions import ImproperlyConfigured

from next.defer.lifecycle import boundary_token
from next.partial.headers import PartialIntent, partial_intent
from next.requests import (
    PrefetchDepth,
    Purpose,
    RequestKind,
    depth_of,
    next_of,
    purpose_of,
)
from next.testing import override_next_settings
from next.views import kinds
from next.views.kinds import bare_request, note_purpose, page_classifier, route_request
from tests.support import build_page_request, build_zone_request
from tests.support.cases.bare import PROBES, Probe


_PARTIAL = {"HTTP_X_NEXT_REQUEST": "1"}


class TestRequestKind:
    """The kinds of response a page URL answers with."""

    def test_values_are_the_lowercase_names(self) -> None:
        assert all(member == member.name.lower() for member in RequestKind)


def decide_route(request) -> RequestKind:
    """Route `request` and name its kind, as the page view does first."""
    return route_request(request)


def token_of(request) -> str | None:
    return boundary_token(request)


class TestDecideRoute:
    """A token with the partial switch is `BOUNDARY`, zones `ZONE`, the rest `PAGE`."""

    def test_a_zone_request_takes_the_zone_route(self) -> None:
        assert decide_route(build_zone_request("z")) is RequestKind.ZONE

    def test_a_plain_request_takes_the_page_route(self) -> None:
        assert decide_route(build_page_request()) is RequestKind.PAGE

    def test_a_token_header_with_the_switch_takes_the_boundary_route(self, rf) -> None:
        request = rf.get(
            "/",
            HTTP_X_NEXT_BOUNDARY="1.1.abc",
            HTTP_X_NEXT_ZONE="b-0a0b0c0d-0",
            **_PARTIAL,
        )
        assert decide_route(request) is RequestKind.BOUNDARY
        assert token_of(request) == "1.1.abc"

    def test_a_token_without_the_switch_is_a_page(self, rf) -> None:
        request = rf.get("/", HTTP_X_NEXT_BOUNDARY="1.1.abc")
        assert decide_route(request) is RequestKind.PAGE
        assert token_of(request) is None

    @pytest.mark.parametrize(
        ("carrier", "build"),
        [
            pytest.param(
                "query", lambda rf: rf.get("/?_nb=1.1.abc", **_PARTIAL), id="query"
            ),
            pytest.param(
                "body",
                lambda rf: rf.post("/", {"_nb": "1.1.abc"}, **_PARTIAL),
                id="body",
            ),
        ],
    )
    def test_a_field_carrier_reads_the_token(self, rf, carrier: str, build) -> None:
        with override_next_settings(
            DEFER={"TOKENS": {"OPTIONS": {"CARRIER": carrier}}}
        ):
            request = build(rf)
            assert decide_route(request) is RequestKind.BOUNDARY
            assert token_of(request) == "1.1.abc"

    def test_the_token_is_read_once(self, rf) -> None:
        request = rf.get("/", HTTP_X_NEXT_BOUNDARY="t", **_PARTIAL)
        assert token_of(request) == "t"
        request.META["HTTP_X_NEXT_BOUNDARY"] = "other"
        assert token_of(request) == "t"

    def test_a_partial_request_without_a_token_keeps_nothing(self, rf) -> None:
        request = rf.get("/", **_PARTIAL)
        partial_intent(request)
        assert token_of(request) is None
        assert token_of(request) is None
        assert next_of(request).boundary_token is None
        assert not [name for name in vars(request) if name.startswith("_next_")]

    def test_an_empty_token_field_is_still_carried(self, rf) -> None:
        with override_next_settings(
            DEFER={"TOKENS": {"OPTIONS": {"CARRIER": "query"}}}
        ):
            request = rf.get("/?_nb=", **_PARTIAL)
            assert decide_route(request) is RequestKind.BOUNDARY
            assert token_of(request) == ""


class TestBareRequest:
    """A request to a page outside the protocol is `BARE`, whatever it carries."""

    @pytest.mark.parametrize("probe", PROBES, ids=lambda probe: probe.id)
    def test_it_keeps_the_intent_of_a_plain_request(self, rf, probe: Probe) -> None:
        request = rf.get("/", headers=probe.headers)
        partial_intent(request)
        assert bare_request(request) is RequestKind.BARE
        assert partial_intent(request) == PartialIntent(cross_site=probe.foreign)
        assert (purpose_of(request), depth_of(request)) == (Purpose.DOCUMENT, None)
        assert token_of(request) is None


class TestPageClassifier:
    """A page is told in or out of the protocol once, a broken one per request."""

    @pytest.fixture()
    def declared(self, monkeypatch: pytest.MonkeyPatch) -> dict[str, bool]:
        held = {"enabled": True}
        monkeypatch.setattr(kinds, "page_protocol", lambda _path: held["enabled"])
        return held

    @pytest.mark.parametrize(
        ("enabled", "expected"),
        [
            pytest.param(True, route_request, id="inside"),
            pytest.param(False, bare_request, id="outside"),
        ],
    )
    def test_a_settled_page_gets_its_classifier(
        self, declared: dict[str, bool], enabled, expected
    ) -> None:
        declared["enabled"] = enabled
        assert page_classifier(Path("page.py"), settled=True) is expected

    def test_an_unsettled_page_asks_the_declaration_again(
        self, declared: dict[str, bool]
    ) -> None:
        classify = page_classifier(Path("page.py"), settled=False)
        spoken = classify(build_zone_request("z"))
        declared["enabled"] = False
        assert (spoken, classify(build_zone_request("z"))) == (
            RequestKind.ZONE,
            RequestKind.BARE,
        )


class TestNotePurpose:
    """A navigation is a prefetch at a depth or a plain navigation, the rest no depth."""

    @pytest.mark.parametrize(
        ("value", "purpose", "depth"),
        [
            ("1", Purpose.PREFETCH, PrefetchDepth.SHELL),
            ("full", Purpose.PREFETCH, PrefetchDepth.FULL),
            ("deep", Purpose.NAVIGATE, None),
            (None, Purpose.NAVIGATE, None),
        ],
    )
    def test_a_navigation(self, value, purpose, depth, rf) -> None:
        headers = {"X-Next-Request": "1", "X-Next-Navigate": "1"}
        if value is not None:
            headers["X-Next-Prefetch"] = value
        request = rf.get("/", headers=headers)
        note_purpose(request, RequestKind.NAVIGATE)
        assert (purpose_of(request), depth_of(request)) == (purpose, depth)

    @pytest.mark.parametrize(
        ("headers", "purpose"),
        [({}, Purpose.DOCUMENT), ({"Sec-Purpose": "prefetch"}, Purpose.SPECULATION)],
    )
    def test_a_page_has_no_depth(self, headers, purpose, rf) -> None:
        request = rf.get("/", headers=headers)
        note_purpose(request, RequestKind.PAGE)
        assert (purpose_of(request), depth_of(request)) == (purpose, None)


def remember_redirect(get_response):
    """Store a redirect target under `request.next`, as a login flow might."""

    def middleware(request):
        request.next = "/home"
        return get_response(request)

    return middleware


class TestForeignRequestNext:
    """A project middleware that claims `request.next` fails the page view by name."""

    def test_the_page_view_names_the_attribute(self, settings, client) -> None:
        settings.MIDDLEWARE = [*settings.MIDDLEWARE, f"{__name__}.remember_redirect"]
        owned = re.escape("next.dj owns request.next and refuses any other value")
        with pytest.raises(ImproperlyConfigured, match=owned):
            client.get("/")
