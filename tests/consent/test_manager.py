import logging
import re

import pytest
from django.core.exceptions import ImproperlyConfigured
from django.http import Http404
from django.test import override_settings

from next.consent import (
    NECESSARY,
    UNDECIDED,
    Consent,
    ConsentBackend,
    consent_categories,
    get_consent,
)
from next.consent.manager import (
    consent_backend_manager,
    consent_configured,
    consent_payload,
    server_mode,
    server_render,
)
from next.diagnostics import QUIET_PERIOD, degraded, watch_degraded
from next.errors import SettingBuildError
from next.pages.responses import mark_shared_render, shared_render
from next.requests import next_of
from next.testing import ManualClock, override_next_settings
from tests.support import consent_request
from tests.support.logs import count_logged, logged


class HeaderConsentBackend(ConsentBackend):
    """A backend that reads no cookie the runtime writes."""

    def read(self, request):
        return UNDECIDED


class BrokenInitBackend(ConsentBackend):
    """A backend that cannot be built."""

    def __init__(self, config: object = None) -> None:
        """Refuse to be built."""
        msg = "no init"
        raise RuntimeError(msg)

    def read(self, request):  # pragma: no cover - never built
        return UNDECIDED


class RaisingReadBackend(ConsentBackend):
    """A backend whose read raises."""

    def read(self, request):
        msg = "no read"
        raise RuntimeError(msg)


class NotFoundBackend(ConsentBackend):
    """A backend that answers 404 on purpose."""

    def read(self, request):
        raise Http404


class WrongTypeBackend(ConsentBackend):
    """A backend that answers no `Consent`."""

    def read(self, request):
        return {"analytics": True}


class CountingConfigBackend(ConsentBackend):
    """A backend that counts how often its runtime entries are read."""

    reads = 0

    def read(self, request):
        return UNDECIDED

    def client_config(self):
        type(self).reads += 1
        return {"endpoint": "/consent/"}


class RaisingConfigBackend(ConsentBackend):
    """A backend whose runtime entries raise."""

    def read(self, request):
        return UNDECIDED

    def client_config(self):
        msg = "no config"
        raise RuntimeError(msg)


class WrongConfigBackend(ConsentBackend):
    """A backend whose runtime entries are no mapping, and try to shadow the choice."""

    def read(self, request):
        return UNDECIDED

    def client_config(self):
        return ["cookie"]


class ShadowingConfigBackend(ConsentBackend):
    """A backend naming an entry of its own and one the choice owns."""

    def read(self, request):
        return Consent(frozenset({NECESSARY}), decided=True)

    def client_config(self):
        return {"endpoint": "/consent/", "decided": False}


# The `storedChoice` pattern of `consent.ts`, matched whole as JS `$` ends the string.
CLIENT_CHOICE = re.compile(r"2:([^:]*):[^:]*")
LOGGER = "next.consent.manager"


class TestSettings:
    """The `CONSENT` scope is read through its check predicates, a misfit refused."""

    def test_the_defaults(self) -> None:
        assert consent_categories() == ("necessary",)
        assert server_render() is None
        assert not consent_configured()

    def test_necessary_leads_wherever_it_is_listed(self) -> None:
        with override_next_settings(
            CONSENT={"CATEGORIES": ["ads", "necessary", "ads"]}
        ):
            assert consent_categories() == ("necessary", "ads")
            assert consent_configured()

    @pytest.mark.parametrize(
        "listed", [["ads"], ["necessary", 3], ["necessary", ""], "necessary", None]
    )
    def test_a_list_of_no_usable_shape_refuses_the_read(self, listed) -> None:
        with (
            override_next_settings(CONSENT={"CATEGORIES": listed}),
            pytest.raises(ImproperlyConfigured, match=r"\['CATEGORIES'\] must be"),
        ):
            consent_categories()

    def test_a_reload_moves_whether_it_is_configured(self) -> None:
        assert not consent_configured()
        with override_next_settings(CONSENT={}):
            assert consent_configured()
        assert not consent_configured()

    @pytest.mark.parametrize("mode", [True, False])
    def test_the_render_mode(self, mode) -> None:
        with override_next_settings(CONSENT={"SERVER_RENDER": mode}):
            assert server_render() is mode

    def test_auto_reads_as_none(self) -> None:
        with override_next_settings(CONSENT={"SERVER_RENDER": "auto"}):
            assert server_render() is None

    @pytest.mark.parametrize("mode", ["yes", None, 1])
    def test_an_unusable_mode_refuses_the_read(self, mode) -> None:
        with (
            override_next_settings(CONSENT={"SERVER_RENDER": mode}),
            pytest.raises(ImproperlyConfigured, match=r"\['SERVER_RENDER'\] must be"),
        ):
            server_render()

    def test_a_scope_without_the_mode_reads_the_default(self) -> None:
        with override_next_settings(CONSENT={"CATEGORIES": ["necessary", "analytics"]}):
            assert server_render() is None


class TestGetConsent:
    """The consent of a request is read once and kept to the configured categories."""

    def test_anything_but_a_request_is_undecided(self) -> None:
        assert get_consent(None) == UNDECIDED

    def test_a_foreign_value_under_next_is_refused(self) -> None:
        request = consent_request("2:analytics:1")
        request.next = "/after-login/"
        with pytest.raises(ImproperlyConfigured, match=r"owns request\.next"):
            get_consent(request)

    def test_the_cookie_is_read_and_held(self) -> None:
        request = consent_request("2:analytics|unknown:1")
        with override_next_settings(CONSENT={"CATEGORIES": ["necessary", "analytics"]}):
            consent = get_consent(request)
        assert consent == Consent(frozenset({NECESSARY, "analytics"}), decided=True)
        request.COOKIES["next_consent"] = "2::1"
        assert get_consent(request) is consent
        assert next_of(request).consent is consent


class TestClientParity:
    """The server reads a cookie exactly as `storedChoice` in `consent.ts` does."""

    @pytest.mark.parametrize(
        "value",
        [
            "2:analytics:1700",
            "2:analytics|marketing:1",
            "2:analytics,marketing:1",
            "2::1",
            "2:|analytics|:1",
            "2:necessary:1",
            "2:analytics:",
            "2:||analytics||:1",
            "2:|:1",
            "2: analytics :1",
            "2:analytics |marketing:1",
            "2:Analytics:1",
            "2:ANALYTICS|marketing:1",
            "2:unknown|analytics:1",
            "2:analytics:1:extra",
            "2:analytics:1700:",
            "2:a:b:c:d",
            "2:analytics",
            "2",
            " 2:analytics:1",
            "2 :analytics:1",
            "02:analytics:1",
            "1:analytics:1",
            "1:analytics,marketing:1",
            "3:analytics:1",
            "::",
            ":",
            "",
        ],
    )
    def test_the_cookie_reads_alike_on_both_sides(self, value: str) -> None:
        match = CLIENT_CHOICE.fullmatch(value)
        consent = get_consent(consent_request(value))
        if match is None:
            assert consent == UNDECIDED
            return
        categories = consent_categories()
        listed = match.group(1).split("|")
        granted = {name for name in listed if name in categories}
        assert consent == Consent(frozenset({NECESSARY, *granted}), decided=True)


class TestPayload:
    """The `$consent` entry carries the cookie, the categories and the choice."""

    def test_the_entry_of_a_decided_visitor(self) -> None:
        consent = Consent(frozenset({NECESSARY, "marketing"}), decided=True)
        with override_next_settings(
            CONSENT={"CATEGORIES": ["necessary", "marketing", "ads"]}
        ):
            payload = consent_payload(consent)
        assert payload["categories"] == ["necessary", "marketing", "ads"]
        assert payload["decided"] is True
        assert payload["granted"] == ["necessary", "marketing"]
        assert payload["cookie"] == consent_backend_manager.get().cookie()
        assert "cookies" not in payload

    def test_a_backend_without_the_cookie_names_none(self) -> None:
        backend = f"{__name__}.HeaderConsentBackend"
        with override_next_settings(CONSENT={"BACKEND": backend}):
            payload = consent_payload(UNDECIDED)
        assert "cookie" not in payload
        assert payload["decided"] is False


def _consent_of(backend: type, *, debug: bool = False):
    path = f"{__name__}.{backend.__name__}"
    with (
        override_next_settings(
            CONSENT={"BACKEND": path, "CATEGORIES": ["necessary", "ads"]}
        ),
        override_settings(DEBUG=debug),
    ):
        return [get_consent(consent_request("2:ads:1")) for _ in range(2)]


class TestFailingBackend:
    """A backend that fails denies every category but necessary, logged once."""

    @pytest.mark.parametrize(
        ("backend", "fragment"),
        [
            (BrokenInitBackend, "failed to load"),
            (RaisingReadBackend, "RaisingReadBackend.read() of"),
            (WrongTypeBackend, "answered 'dict', not a next.consent.Consent"),
        ],
    )
    def test_production_reads_undecided_and_logs_once(
        self, backend: type, fragment: str, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level(logging.WARNING, LOGGER):
            assert _consent_of(backend) == [UNDECIDED, UNDECIDED]
        (record,) = logged(caplog, LOGGER)
        assert fragment in record.getMessage()
        assert "NEXT_FRAMEWORK['CONSENT']['BACKEND']" in record.getMessage()

    def test_an_unimportable_path_reads_undecided(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        with (
            override_next_settings(CONSENT={"BACKEND": "no.such.Backend"}),
            caplog.at_level(logging.ERROR, LOGGER),
        ):
            assert get_consent(consent_request("2::1")) == UNDECIDED
            assert "cookie" not in consent_payload(UNDECIDED)
        assert count_logged(caplog, LOGGER, "failed to load") == 1

    @pytest.mark.parametrize(
        ("backend", "error"),
        [
            (BrokenInitBackend, SettingBuildError),
            (RaisingReadBackend, RuntimeError),
            (WrongTypeBackend, TypeError),
        ],
    )
    def test_debug_raises_naming_the_setting(self, backend: type, error) -> None:
        with pytest.raises(error) as caught:
            _consent_of(backend, debug=True)
        text = str(caught.value) + "".join(getattr(caught.value, "__notes__", []))
        assert "NEXT_FRAMEWORK['CONSENT']['BACKEND']" in text

    def test_an_unimportable_path_is_imported_once_per_reload(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        get = consent_backend_manager.get
        calls: list[None] = []

        def counted():
            calls.append(None)
            return get()

        monkeypatch.setattr(consent_backend_manager, "get", counted)
        with override_next_settings(CONSENT={"BACKEND": "no.such.Backend"}):
            for _ in range(2):
                get_consent(consent_request("2::1"))
                consent_payload(UNDECIDED)
            assert len(calls) == 1
        get_consent(consent_request("2::1"))
        assert len(calls) == 2

    def test_an_intended_answer_passes(self) -> None:
        with pytest.raises(Http404):
            _consent_of(NotFoundBackend)


class TestClientConfig:
    """`$consent` carries what the backend adds, the choice winning a clash."""

    def _payload(self, backend: type, *, debug: bool = False):
        path = f"{__name__}.{backend.__name__}"
        with (
            override_next_settings(CONSENT={"BACKEND": path}),
            override_settings(DEBUG=debug),
        ):
            return [consent_payload(UNDECIDED) for _ in range(2)]

    def test_a_backend_entry_joins_the_choice(self) -> None:
        payload, _again = self._payload(ShadowingConfigBackend)
        assert payload["endpoint"] == "/consent/"
        assert payload["decided"] is False

    @pytest.mark.parametrize(
        ("backend", "fragment"),
        [(RaisingConfigBackend, "raised"), (WrongConfigBackend, "not a mapping")],
    )
    def test_a_failing_backend_entry_adds_nothing_and_logs_once(
        self, backend: type, fragment: str, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level(logging.WARNING, LOGGER):
            payloads = self._payload(backend)
        assert all(
            set(payload) == {"categories", "decided", "granted"} for payload in payloads
        )
        (record,) = logged(caplog, LOGGER)
        assert fragment in record.getMessage()

    def test_the_entries_are_read_once_per_backend(self) -> None:
        CountingConfigBackend.reads = 0
        payloads = self._payload(CountingConfigBackend)
        assert [payload["endpoint"] for payload in payloads] == ["/consent/"] * 2
        assert CountingConfigBackend.reads == 1
        self._payload(CountingConfigBackend)
        assert CountingConfigBackend.reads == 2

    def test_a_raising_backend_entry_raises_under_debug(self) -> None:
        with pytest.raises(RuntimeError, match="no config"):
            self._payload(RaisingConfigBackend, debug=True)


class TestMemoisedFailure:
    """Every render that reuses a memoised failure is degraded, and it is logged again."""

    @pytest.mark.parametrize(
        ("backend", "read"),
        [
            (BrokenInitBackend, lambda: get_consent(consent_request("2::1"))),
            (RaisingConfigBackend, lambda: consent_payload(UNDECIDED)),
        ],
        ids=["load", "client_config"],
    )
    def test_every_render_is_degraded_and_the_failure_is_logged_again(
        self, backend: type, read, caplog: pytest.LogCaptureFixture
    ) -> None:
        marks = []
        with (
            ManualClock() as clock,
            override_next_settings(
                CONSENT={"BACKEND": f"{__name__}.{backend.__name__}"}
            ),
            caplog.at_level(logging.WARNING, LOGGER),
        ):
            for _ in range(3):
                watch_degraded()
                read()
                marks.append(degraded())
            clock.advance(QUIET_PERIOD)
            read()
        watch_degraded()
        assert marks == [True, True, True]
        records = logged(caplog, LOGGER)
        assert len(records) == 2
        assert "still" in records[1].getMessage()
        assert records[1].suppressed == 3


class TestRenderMode:
    """A render follows the cookie unless a shared cache or the setting says no."""

    def test_the_mode_follows_the_setting_and_the_request(self) -> None:
        request = consent_request()
        assert server_mode(None)
        assert server_mode(request)
        mark_shared_render(request)
        assert shared_render(request)
        assert not server_mode(request)
        with override_next_settings(CONSENT={"SERVER_RENDER": True}):
            assert server_mode(request)
        with override_next_settings(CONSENT={"SERVER_RENDER": False}):
            assert not server_mode(consent_request())
