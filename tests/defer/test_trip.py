import logging
import re
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from django.contrib.auth.models import AnonymousUser, User
from django.core.cache import caches

from next.boundaries.calls import DeferredCall
from next.boundaries.failures import BoundaryFailure, ErrorKind
from next.boundaries.options import BoundaryOptions, DeferMode
from next.components.info import ComponentInfo
from next.components.trip import TripInput
from next.defer import trip
from next.defer.errors import BoundaryPropsError, BoundaryStorageError
from next.defer.tokens import BoundaryTokenBackend
from next.defer.tokens.props import DEFAULT_LIMIT
from next.diagnostics import reset_failure_logs
from next.pages.responses import personal_render
from next.pages.visits import visit_request
from next.testing import freeze_token_clock, override_next_settings
from tests.support.boundaries import make_call, make_site
from tests.support.logs import logged
from tests.support.tokens import fail_cache


_INFO = ComponentInfo(
    name="card",
    scope_root=Path("/nowhere"),
    scope_relative="",
    template_path=None,
    module_path=None,
    is_simple=True,
)
_FAILURE = BoundaryFailure(ErrorKind.ERROR, "d", None, retry=True)


class _Renderer:
    """A call renderer that names a fixed trip input."""

    def __init__(self, held: TripInput | None) -> None:
        self.held = held

    def loading(self, context):
        return "", None

    def body(self, context):
        return "", None

    def error(self, context, kind):
        return "", _FAILURE

    def trip_input(self) -> TripInput | None:
        return self.held

    def retry_input(self, failure: BoundaryFailure) -> TripInput | None:
        return self.held


def _call(renderer: object, mode: DeferMode = DeferMode.LOAD) -> DeferredCall:
    return make_call(
        site=make_site(mode=mode, origin=""),
        options=BoundaryOptions(mode=mode),
        renderer=renderer,
    )


class _Foreign(BoundaryTokenBackend):
    """A backend beyond the shipped stack, which mints one fixed token."""

    def issue(self, request, claims, *, tokens=()) -> str:
        return "t"

    def open(self, request, token, *, tokens=()):
        raise NotImplementedError

    def settle(self, request, claims, target):
        raise NotImplementedError


class _Shared(_Foreign):
    """A backend beyond the stack whose tokens bind nobody."""

    def bound(self, request, tokens=()) -> bool:
        return False


def _input(**props: object) -> TripInput:
    return TripInput(_INFO, DeferMode.LOAD, props)


class TestRoute:
    def test_the_kwargs_a_view_noted_win(self, rf) -> None:
        request = rf.get("/")
        trip.note_route(request, {"id": 3})
        assert trip.route_kwargs(request) == {"id": 3}

    def test_the_resolver_match_answers_otherwise(self, rf) -> None:
        request = rf.get("/")
        request.resolver_match = SimpleNamespace(kwargs={"slug": "x"})
        assert trip.route_kwargs(request) == {"slug": "x"}

    @pytest.mark.parametrize(
        ("match", "kwargs"),
        [
            pytest.param(None, {"id": 3}, id="the-same-page"),
            pytest.param(
                SimpleNamespace(kwargs={"id": 7}), {"id": 7}, id="another-page"
            ),
        ],
    )
    def test_the_match_of_a_visit_leads_the_noted_kwargs(
        self, rf, match, kwargs: dict[str, int]
    ) -> None:
        request = rf.get("/shelf/3/")
        trip.note_route(request, {"id": 3})
        assert trip.route_kwargs(visit_request(request, "/", match)) == kwargs

    def test_no_route_reads_as_no_kwargs(self, rf) -> None:
        assert trip.route_kwargs(rf.get("/")) == {}


class TestMint:
    def test_claims_carry_the_call_and_the_url(self, rf) -> None:
        request = rf.get("/shop/")
        trip.note_route(request, {"id": 5})
        claims = trip.claims_for(
            request,
            TripInput(_INFO, DeferMode.LOAD, {"sku": "a"}, ("x.y",)),
            DEFAULT_LIMIT,
        )
        assert claims.component == "card"
        assert claims.props == (("sku", "a"),)
        assert claims.url_path == "/shop/"
        assert claims.url_kwargs == (("id", "5"),)
        assert claims.perms == ("x.y",)

    def test_an_unbound_token_keeps_the_render_shared(self, rf) -> None:
        request = rf.get("/")
        assert trip.mint(request, _input())
        assert not personal_render(request)

    def test_a_backend_beyond_the_stack_counts_as_bound(
        self, rf, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        backend = _Foreign()
        monkeypatch.setattr(trip.defer_manager, "tokens", lambda: backend)
        request = rf.get("/")
        assert trip.mint(request, _input()) == "t"
        assert personal_render(request)

    def test_a_backend_beyond_the_stack_that_binds_nobody_keeps_it_shared(
        self, rf, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        backend = _Shared()
        monkeypatch.setattr(trip.defer_manager, "tokens", lambda: backend)
        request = rf.get("/")
        assert trip.mint(request, _input()) == "t"
        assert not personal_render(request)

    @pytest.mark.parametrize("binding", ["user", "auto"])
    def test_a_signed_in_visitor_makes_the_render_private(
        self, rf, binding: str
    ) -> None:
        request = rf.get("/")
        request.user = User(pk=4, username="ada", password="x")
        with override_next_settings(
            DEFER={"TOKENS": {"OPTIONS": {"BINDING": binding}}}
        ):
            assert trip.mint(request, _input())
        assert personal_render(request)

    @pytest.mark.parametrize("binding", ["user", "auto"])
    def test_an_anonymous_visitor_keeps_the_render_shared(
        self, rf, binding: str
    ) -> None:
        request = rf.get("/")
        request.user = AnonymousUser()
        with override_next_settings(
            DEFER={"TOKENS": {"OPTIONS": {"BINDING": binding}}}
        ):
            assert trip.mint(request, _input())
        assert not personal_render(request)

    def test_the_default_binds_the_user_the_request_carries(self, rf) -> None:
        request = rf.get("/")
        request.user = User(pk=4, username="ada", password="x")
        assert trip.mint(request, _input())
        assert personal_render(request)

    def test_an_unencodable_prop_raises(self, rf) -> None:
        with pytest.raises(BoundaryPropsError, match="a mapping"):
            trip.mint(rf.get("/"), _input(sku={"a": 1}))

    def test_inline_claims_cap_a_prop_at_max_bytes(self, rf) -> None:
        with pytest.raises(BoundaryPropsError, match="over 2048 characters"):
            trip.mint(rf.get("/"), _input(sku="x" * 3000))

    def test_spilled_claims_carry_a_prop_past_max_bytes(self, rf) -> None:
        spill = {"TOKENS": {"OPTIONS": {"STORAGE": "next.defer.SpillStorage"}}}
        with override_next_settings(DEFER=spill):
            token = trip.mint(rf.get("/"), _input(sku="x" * 3000))
        assert len(token) <= DEFAULT_LIMIT


class TestAttributes:
    def test_the_header_carrier_is_left_unnamed(self) -> None:
        assert trip.token_attributes("a.b") == ' data-next-token="a.b"'

    def test_a_body_place_is_written(self) -> None:
        with override_next_settings(DEFER={"TOKENS": {"OPTIONS": {"CARRIER": "body"}}}):
            text = trip.token_attributes("a")
        assert text == ' data-next-token="a" data-next-carrier="body:_nb"'


class TestTripInput:
    def test_a_trip_renderer_of_a_client_mode_names_its_input(self) -> None:
        held = _input()
        assert trip.trip_input(_call(_Renderer(held))) is held

    def test_a_stream_call_names_none(self) -> None:
        assert trip.trip_input(_call(_Renderer(_input()), DeferMode.STREAM)) is None

    def test_a_plain_renderer_names_none(self) -> None:
        assert trip.trip_input(_call(object())) is None


class TestShellToken:
    def test_no_request_streams_instead(self) -> None:
        assert trip.shell_token(None, _input()) is None

    def test_a_request_gets_the_attributes(self, rf) -> None:
        text = trip.shell_token(rf.get("/"), _input())
        assert text is not None
        assert text.startswith(' data-next-token="')

    def test_a_refusing_binding_streams_instead(self, rf) -> None:
        with override_next_settings(
            DEFER={"TOKENS": {"OPTIONS": {"BINDING": "session"}}}
        ):
            assert trip.shell_token(rf.get("/"), _input()) is None

    def test_oversized_props_stream_instead_with_a_warning(
        self, rf, caplog: pytest.LogCaptureFixture
    ) -> None:
        reset_failure_logs()
        with caplog.at_level(logging.WARNING, logger="next.defer"):
            assert trip.shell_token(rf.get("/"), _input(sku="x" * 3000)) is None
        (record,) = logged(caplog, "next.defer")
        assert record.levelno == logging.WARNING
        assert "outgrow the token" in record.getMessage()

    def test_a_non_finite_prop_streams_instead_with_its_own_warning(
        self, rf, caplog: pytest.LogCaptureFixture
    ) -> None:
        reset_failure_logs()
        with caplog.at_level(logging.WARNING, logger="next.defer"):
            assert trip.shell_token(rf.get("/"), _input(sku=float("inf"))) is None
        (record,) = logged(caplog, "next.defer")
        assert record.levelno == logging.WARNING
        assert "a number no token carries" in record.getMessage()
        assert "holds inf" in record.getMessage()

    def test_a_failed_storage_streams_instead_with_an_error(
        self, rf, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        reset_failure_logs()
        monkeypatch.setattr(caches["default"], "set", fail_cache)
        cache = {"TOKENS": {"OPTIONS": {"STORAGE": "next.defer.CacheStorage"}}}
        with (
            override_next_settings(DEFER=cache),
            caplog.at_level(logging.WARNING, logger="next.defer"),
        ):
            assert trip.shell_token(rf.get("/"), _input()) is None
        (record,) = logged(caplog, "next.defer")
        assert record.levelno == logging.ERROR
        assert "its token storage failed" in record.getMessage()
        assert isinstance(record.exc_info[1], BoundaryStorageError)

    def test_a_failed_storage_drops_the_retry(
        self, rf, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(caches["default"], "set", fail_cache)
        cache = {"TOKENS": {"OPTIONS": {"STORAGE": "next.defer.CacheStorage"}}}
        with override_next_settings(DEFER=cache):
            assert trip.retry_attributes(rf.get("/"), _input()) == ""

    def test_a_prop_no_token_carries_still_raises(self, rf) -> None:
        with pytest.raises(BoundaryPropsError, match="a mapping"):
            trip.shell_token(rf.get("/"), _input(sku={"a": 1}))


_ASKED = TripInput(_INFO, DeferMode.LOAD, {"sku": "1"}, ("x.y",), "site")
_ASKS = re.compile(r' data-next-asks="([0-9a-f]{16})"')


def _asks(
    rf, trip_input: TripInput = _ASKED, url: str = "/shop/?q=a", pk: int = 5
) -> str:
    request = rf.get(url)
    trip.note_route(request, {"id": pk})
    text = trip.shell_token(request, trip_input)
    assert text is not None
    (value,) = _ASKS.findall(text)
    return value


class TestAsks:
    """A wrapper names the question its component answers, whoever asks it and when."""

    @pytest.mark.parametrize(
        "changed",
        [
            pytest.param({"url": "/shelf/?q=a"}, id="path"),
            pytest.param({"url": "/shop/?q=b"}, id="query"),
            pytest.param({"url": "/shop/?q=a&page=2"}, id="longer-query"),
            pytest.param({"url": "/shop/"}, id="no-query"),
            pytest.param({"pk": 6}, id="kwargs"),
            pytest.param(
                {"trip_input": replace(_ASKED, props={"sku": "2"})}, id="prop"
            ),
            pytest.param(
                {"trip_input": replace(_ASKED, props={"sku": 1})}, id="prop-type"
            ),
            pytest.param(
                {"trip_input": replace(_ASKED, props={"name": "1"})}, id="prop-name"
            ),
            pytest.param({"trip_input": replace(_ASKED, perms=())}, id="perms"),
            pytest.param({"trip_input": replace(_ASKED, site="other")}, id="site"),
            pytest.param(
                {"trip_input": replace(_ASKED, info=replace(_INFO, name="panel"))},
                id="component",
            ),
            pytest.param(
                {
                    "trip_input": replace(
                        _ASKED, info=replace(_INFO, scope_relative="shop")
                    )
                },
                id="directory",
            ),
        ],
    )
    def test_another_question_has_another_value(
        self, rf, changed: dict[str, Any]
    ) -> None:
        assert _asks(rf, **changed) != _asks(rf)

    @pytest.mark.parametrize("signed_in", [False, True], ids=["anonymous", "signed-in"])
    def test_the_token_the_time_and_the_user_stay_out(
        self, rf, *, signed_in: bool
    ) -> None:
        request = rf.get("/shop/?q=a")
        trip.note_route(request, {"id": 5})
        if signed_in:
            request.user = User(pk=4, username="ada", password="x")
        texts = []
        for at in (1_000, 2_000):
            with freeze_token_clock(at):
                texts.append(trip.shell_token(request, _ASKED))
        assert texts[0] != texts[1]
        assert [_ASKS.findall(text) for text in texts] == [[_asks(rf)], [_asks(rf)]]

    def test_the_mode_stays_out(self, rf) -> None:
        manual = replace(_ASKED, mode=DeferMode.MANUAL)
        assert _asks(rf, manual) == _asks(rf)

    def test_a_retry_asks_the_same(self, rf) -> None:
        request = rf.get("/shop/?q=a")
        trip.note_route(request, {"id": 5})
        text = trip.retry_token(request, _call(_Renderer(_ASKED)), _FAILURE)
        assert _ASKS.findall(text) == [_asks(rf)]

    def test_a_visit_of_the_page_asks_the_same_as_a_get_of_it(self, rf) -> None:
        match = SimpleNamespace(kwargs={"id": 5})
        visit = visit_request(rf.post("/_next/form/x/"), "/shop/?q=a", match)
        text = trip.shell_token(visit, _ASKED)
        assert text is not None
        assert _ASKS.findall(text) == [_asks(rf)]


class TestRetryToken:
    @pytest.mark.parametrize(
        ("asked", "renderer"),
        [
            pytest.param(False, _Renderer(_input()), id="no_request"),
            pytest.param(True, object(), id="plain_renderer"),
            pytest.param(True, _Renderer(None), id="renderer_without_input"),
        ],
    )
    def test_nothing_to_retry_offers_none(self, rf, asked, renderer) -> None:
        request = rf.get("/") if asked else None
        assert trip.retry_token(request, _call(renderer), _FAILURE) == ""

    def test_an_input_offers_its_attributes(self, rf) -> None:
        call = _call(_Renderer(_input()))
        text = trip.retry_token(rf.get("/"), call, _FAILURE)
        assert "data-next-token" in text

    def test_an_unencodable_prop_drops_the_retry_with_a_warning(
        self, rf, caplog: pytest.LogCaptureFixture
    ) -> None:
        reset_failure_logs()
        call = _call(_Renderer(_input(sku={"a": 1})))
        with caplog.at_level(logging.WARNING, logger="next.defer"):
            assert trip.retry_token(rf.get("/"), call, _FAILURE) == ""
        (record,) = logged(caplog, "next.defer")
        assert record.levelno == logging.WARNING
        assert "offers no retry token" in record.getMessage()
        assert "'sku'" in record.getMessage()
