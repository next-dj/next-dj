import logging
import sys
from collections.abc import Iterator
from contextvars import copy_context

import pytest
from django.core.exceptions import BadRequest, PermissionDenied, SuspiciousOperation
from django.core.signals import got_request_exception, request_started
from django.http import Http404
from django.http.multipartparser import MultiPartParserError
from django.test import RequestFactory

from next.apps.areas import ROOT
from next.caches import DEFAULT_CACHE_SIZE
from next.checks import CHECKING
from next.conf import next_framework_settings
from next.diagnostics import (
    INTENDED_EXCEPTIONS,
    QUIET_PERIOD,
    BackendReadLog,
    Capture,
    FailureLog,
    degraded,
    degraded_status,
    exception_text,
    mark_degraded,
    report_request_exception,
    reset_failure_logs,
    status_kept,
    watch_degraded,
    watch_request,
)
from next.errors import SettingShapeError
from next.testing import ManualClock, override_next_settings
from next.utils import exception_response
from tests.support.logs import logged


class _Backend:
    """Stand-in for the third-party backend a watch layer reads."""


_BOOM = RuntimeError("boom")


def _raise(error: Exception = _BOOM) -> list[int]:
    raise error


@pytest.fixture()
def clock() -> Iterator[ManualClock]:
    with ManualClock() as held:
        yield held


@pytest.fixture()
def log() -> BackendReadLog:
    return BackendReadLog(logging.getLogger("next.tests.diagnostics"))


def _records(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    """Return the records of the logger the logs under test write to."""
    return logged(caplog, "next.tests.diagnostics")


def _count(caplog: pytest.LogCaptureFixture, text: str) -> int:
    """Count the messages of that logger holding `text`."""
    return sum(text in record.getMessage() for record in _records(caplog))


class TestBackendReadLog:
    """A read answers the backend, or the default plus one report."""

    def test_a_sound_answer_reaches_the_caller(self, log: BackendReadLog) -> None:
        answer = log.read(
            _Backend(), "watched trees", lambda: [1, 2], valid=bool, default=[]
        )

        assert answer == [1, 2]

    def test_a_raising_read_answers_the_default(
        self, log: BackendReadLog, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level(logging.ERROR, logger="next.tests.diagnostics"):
            answer = log.read(
                _Backend(), "watched trees", _raise, valid=bool, default=[]
            )

        assert answer == []
        assert "failed to report its watched trees" in caplog.text
        assert "boom" in caplog.text

    def test_a_mistyped_setting_yields_to_its_own_check(
        self, log: BackendReadLog, caplog: pytest.LogCaptureFixture
    ) -> None:
        def read() -> list[str]:
            return log.read(
                _Backend(),
                "watched trees",
                lambda: next_framework_settings.URLCONFS,
                valid=lambda _names: True,
                default=[],
            )

        def checked() -> None:
            CHECKING.set(True)
            with pytest.raises(SettingShapeError, match="URLCONFS"):
                read()

        with (
            override_next_settings(URLCONFS=[5]),
            caplog.at_level(logging.ERROR, logger="next.tests.diagnostics"),
        ):
            copy_context().run(checked)
            assert read() == []

        assert _records(caplog) == []

    def test_a_malformed_answer_is_reported_without_a_traceback(
        self, log: BackendReadLog, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level(logging.ERROR, logger="next.tests.diagnostics"):
            answer = log.read(
                _Backend(),
                "watched trees",
                lambda: ["nope"],
                valid=lambda roots: all(isinstance(r, int) for r in roots),
                default=[],
            )

        assert answer == []
        assert "reported watched trees of the wrong type" in caplog.text
        assert _records(caplog)[0].exc_info is None

    def test_a_raising_check_counts_as_a_failing_read(
        self, log: BackendReadLog, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Inspecting what came back is itself a read of the backend's own code."""
        with caplog.at_level(logging.ERROR, logger="next.tests.diagnostics"):
            answer = log.read(
                _Backend(), "watched trees", lambda: [1], valid=_raise, default=[]
            )

        assert answer == []
        assert "failed to report its watched trees" in caplog.text

    def test_the_same_failure_is_reported_once(
        self, log: BackendReadLog, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level(logging.ERROR, logger="next.tests.diagnostics"):
            for _ in range(3):
                log.read(_Backend(), "watched trees", _raise, valid=bool, default=[])

        assert _count(caplog, "failed to report its watched trees") == 1

    def test_the_same_malformed_answer_is_reported_once(
        self, log: BackendReadLog, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level(logging.ERROR, logger="next.tests.diagnostics"):
            for _ in range(3):
                answer = log.read(
                    _Backend(),
                    "watched trees",
                    lambda: ["nope"],
                    valid=lambda roots: all(isinstance(r, int) for r in roots),
                    default=[],
                )

        assert answer == []
        assert _count(caplog, "reported watched trees of the wrong type") == 1

    def test_another_subject_of_one_source_reports_again(
        self, log: BackendReadLog, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level(logging.ERROR, logger="next.tests.diagnostics"):
            log.read(_Backend(), "watched trees", _raise, valid=bool, default=[])
            log.read(_Backend(), "page roots", _raise, valid=bool, default=[])

        assert _count(caplog, "failed to report its") == 2

    def test_a_reconfigure_re_arms_the_diagnostic(
        self, log: BackendReadLog, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level(logging.ERROR, logger="next.tests.diagnostics"):
            log.read(_Backend(), "watched trees", _raise, valid=bool, default=[])
            next_framework_settings.reload()
            log.read(_Backend(), "watched trees", _raise, valid=bool, default=[])

        assert _count(caplog, "failed to report its watched trees") == 2

    def test_a_failure_that_keeps_failing_is_reported_after_the_quiet_period(
        self, log: BackendReadLog, clock: ManualClock, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level(logging.ERROR, logger="next.tests.diagnostics"):
            for _ in range(3):
                log.read(_Backend(), "watched trees", _raise, valid=bool, default=[])
            clock.advance(QUIET_PERIOD)
            log.read(_Backend(), "watched trees", _raise, valid=bool, default=[])

        records = _records(caplog)
        assert [record.suppressed for record in records] == [0, 2]
        assert "occurred 2 more times" in records[1].getMessage()
        assert records[1].exc_info is not None


@pytest.fixture()
def failures() -> FailureLog:
    return FailureLog(logging.getLogger("next.tests.diagnostics"))


def _contained(failures: FailureLog, key: object, error: Exception = _BOOM) -> str:
    """Run a call raising `error` through a guard, answering the caller's fallback."""
    with failures.guard(key, "items() in %s raised", "sitemap.py"):
        _raise(error)
    return "fallback"


class TestFailureLog:
    """User code that raises is loud under DEBUG and logged once otherwise."""

    def test_production_logs_the_first_failure_with_its_traceback(
        self, failures: FailureLog, caplog: pytest.LogCaptureFixture, settings
    ) -> None:
        settings.DEBUG = False
        with caplog.at_level(logging.ERROR, logger="next.tests.diagnostics"):
            first = _contained(failures, "items")
            second = _contained(failures, "items")

        assert first == second == "fallback"
        assert _count(caplog, "items() in sitemap.py raised") == 1
        assert _records(caplog)[0].exc_info is not None

    def test_debug_reraises_with_the_source_as_a_note(
        self, failures: FailureLog, settings
    ) -> None:
        settings.DEBUG = True
        with pytest.raises(RuntimeError) as info:
            _contained(failures, "items")

        assert "items() in sitemap.py raised" in info.value.__notes__
        del info.value.__notes__

    def test_strict_loading_reraises_outside_debug(
        self, failures: FailureLog, settings
    ) -> None:
        settings.DEBUG = False
        with (
            override_next_settings(STRICT_LOADING=True),
            pytest.raises(RuntimeError) as info,
        ):
            _contained(failures, "items")

        assert "items() in sitemap.py raised" in info.value.__notes__
        del info.value.__notes__

    def test_a_reconfigure_rearms_the_report(
        self, failures: FailureLog, caplog: pytest.LogCaptureFixture, settings
    ) -> None:
        settings.DEBUG = False
        with caplog.at_level(logging.ERROR, logger="next.tests.diagnostics"):
            _contained(failures, "items")
            next_framework_settings.reload()
            _contained(failures, "items")

        assert _count(caplog, "items() in sitemap.py raised") == 2

    def test_warn_reports_once_per_key(
        self, failures: FailureLog, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level(logging.WARNING, logger="next.tests.diagnostics"):
            failures.warn("a", "missing %s", "x.js")
            failures.warn("a", "missing %s", "x.js")
            failures.warn("b", "missing %s", "y.js")

        assert _count(caplog, "missing x.js") == 1
        assert "missing y.js" in caplog.text

    def test_an_intended_exception_propagates_in_production(
        self, failures: FailureLog, caplog: pytest.LogCaptureFixture, settings
    ) -> None:
        """A 404 a user callable raises stays a 404, not a logged degradation."""
        settings.DEBUG = False
        watch_degraded()
        with (
            caplog.at_level(logging.ERROR, logger="next.tests.diagnostics"),
            pytest.raises(Http404),
        ):
            _contained(failures, "items", Http404())

        assert _records(caplog) == []
        assert degraded() is False

    def test_a_malformed_multipart_body_keeps_the_django_400(
        self, failures: FailureLog, caplog: pytest.LogCaptureFixture, settings
    ) -> None:
        """A block reading an unparsable upload lets Django answer it, unlogged here."""
        settings.DEBUG = False
        watch_degraded()
        request = RequestFactory().generic(
            "POST", "/", b"x", content_type="multipart/form-data"
        )
        with (
            caplog.at_level(logging.ERROR, logger="next.tests.diagnostics"),
            pytest.raises(MultiPartParserError) as info,
            failures.guard("items", "items() raised"),
        ):
            request.POST.get("name")

        assert _records(caplog) == []
        assert degraded() is False
        assert exception_response(request, info.value).status_code == 400

    def test_an_empty_pass_through_contains_an_intended_exception(
        self, failures: FailureLog, caplog: pytest.LogCaptureFixture, settings
    ) -> None:
        """A call site outside any view contains a 404 like any other failure."""
        settings.DEBUG = False
        watch_degraded()
        with (
            caplog.at_level(logging.ERROR, logger="next.tests.diagnostics"),
            failures.guard("items", "items() raised", pass_through=()),
        ):
            _raise(Http404())

        assert [record.getMessage() for record in _records(caplog)] == [
            "items() raised"
        ]
        assert degraded() is True
        watch_degraded()

    def test_warn_degrades_nothing(self, failures: FailureLog) -> None:
        watch_degraded()
        failures.warn("a", "missing %s", "x.js")
        assert degraded() is False

    def test_the_guard_holds_what_it_contained(
        self, failures: FailureLog, settings
    ) -> None:
        settings.DEBUG = False
        guard = failures.guard("items", "items() raised")
        with guard:
            _raise()
        assert guard.failed
        assert guard.error is _BOOM
        watch_degraded()

    def test_a_clean_block_leaves_the_guard_unfailed(
        self, failures: FailureLog
    ) -> None:
        guard = failures.guard("items", "items() raised")
        with guard:
            pass
        assert not guard.failed
        assert guard.error is None

    def test_an_exception_outside_catch_propagates(
        self, failures: FailureLog, caplog: pytest.LogCaptureFixture, settings
    ) -> None:
        settings.DEBUG = False
        with (
            caplog.at_level(logging.ERROR, logger="next.tests.diagnostics"),
            pytest.raises(RuntimeError),
            failures.guard("items", "items() raised", catch=(ValueError,)),
        ):
            _raise()

        assert _records(caplog) == []

    def test_a_base_exception_always_propagates(
        self, failures: FailureLog, settings
    ) -> None:
        settings.DEBUG = False
        with (
            pytest.raises(KeyboardInterrupt),
            failures.guard("items", "items() raised", pass_through=()),
        ):
            raise KeyboardInterrupt

    def test_detail_extends_the_message_but_never_the_key(
        self, failures: FailureLog, caplog: pytest.LogCaptureFixture, settings
    ) -> None:
        settings.DEBUG = False
        with caplog.at_level(logging.ERROR, logger="next.tests.diagnostics"):
            for error in (_BOOM, ValueError("/secret/1"), ValueError("/secret/2")):
                with failures.guard(
                    "items", "items() raised %s", detail=exception_text
                ):
                    _raise(error)
        watch_degraded()

        assert [record.getMessage() for record in _records(caplog)] == [
            "items() raised boom"
        ]

    def test_intended_exceptions_name_the_http_answers(self) -> None:
        assert set(INTENDED_EXCEPTIONS) == {
            Http404,
            PermissionDenied,
            SuspiciousOperation,
            BadRequest,
            MultiPartParserError,
        }


class TestCapture:
    """A capture holds the exception it catches and never logs or re-raises it."""

    def test_a_caught_exception_is_held(self, settings) -> None:
        settings.DEBUG = True
        capture = Capture()
        with capture:
            _raise()
        assert capture.error is _BOOM

    def test_an_uncaught_exception_propagates(self) -> None:
        capture = Capture((ValueError,))
        with pytest.raises(RuntimeError), capture:
            _raise()
        assert not capture.failed


class TestQuietPeriod:
    """A key that keeps failing is logged again once per quiet period, with a count."""

    def test_repeats_within_the_period_stay_quiet(
        self,
        failures: FailureLog,
        clock: ManualClock,
        caplog: pytest.LogCaptureFixture,
        settings,
    ) -> None:
        settings.DEBUG = False
        with caplog.at_level(logging.ERROR, logger="next.tests.diagnostics"):
            _contained(failures, "items")
            clock.advance(QUIET_PERIOD - 1)
            _contained(failures, "items")

        (record,) = _records(caplog)
        assert record.suppressed == 0

    def test_the_first_repeat_after_the_period_carries_the_count(
        self,
        failures: FailureLog,
        clock: ManualClock,
        caplog: pytest.LogCaptureFixture,
        settings,
    ) -> None:
        settings.DEBUG = False
        with caplog.at_level(logging.ERROR, logger="next.tests.diagnostics"):
            for _ in range(4):
                _contained(failures, "items")
            clock.advance(QUIET_PERIOD)
            _contained(failures, "items")
            _contained(failures, "items")

        records = _records(caplog)
        assert [record.suppressed for record in records] == [0, 3]
        assert records[1].getMessage() == (
            "items() in sitemap.py raised The same failure occurred 3 more times "
            "since it was last logged."
        )
        assert records[1].exc_info is not None

    def test_a_repeat_after_a_silent_period_carries_no_count(
        self, failures: FailureLog, clock: ManualClock, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level(logging.WARNING, logger="next.tests.diagnostics"):
            failures.warn("a", "missing %s", "x.js")
            clock.advance(QUIET_PERIOD * 3)
            failures.warn("a", "missing %s", "x.js")

        assert [record.getMessage() for record in _records(caplog)] == [
            "missing x.js",
            "missing x.js",
        ]

    def test_a_message_without_arguments_keeps_its_percent_sign(
        self, failures: FailureLog, clock: ManualClock, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level(logging.WARNING, logger="next.tests.diagnostics"):
            failures.warn("a", "100% of x.js is missing")
            failures.warn("a", "100% of x.js is missing")
            clock.advance(QUIET_PERIOD)
            failures.warn("a", "100% of x.js is missing")

        assert _records(caplog)[1].getMessage() == (
            "100% of x.js is missing The same failure occurred 1 more times since it "
            "was last logged."
        )

    def test_extra_rides_on_the_record_beside_the_count(
        self, failures: FailureLog, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level(logging.ERROR, logger="next.tests.diagnostics"):
            failures.emit(logging.ERROR, "a", "failed %s", ("x",), extra={"tag": 1})

        (record,) = _records(caplog)
        assert record.tag == 1
        assert record.suppressed == 0

    def test_a_quiet_level_logs_each_left_out_occurrence(
        self, failures: FailureLog, clock: ManualClock, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level(logging.DEBUG, logger="next.tests.diagnostics"):
            for tag in (1, 2, 3):
                failures.emit(
                    logging.ERROR,
                    "a",
                    "failed %s",
                    ("x",),
                    _BOOM,
                    extra={"tag": tag},
                    quiet=logging.DEBUG,
                )
            clock.advance(QUIET_PERIOD)
            failures.emit(
                logging.ERROR, "a", "failed %s", ("x",), extra={"tag": 4}, quiet=10
            )

        records = _records(caplog)
        assert [(r.levelno, r.tag) for r in records] == [
            (logging.ERROR, 1),
            (logging.DEBUG, 2),
            (logging.DEBUG, 3),
            (logging.ERROR, 4),
        ]
        assert records[1].getMessage() == "failed x"
        assert records[1].exc_info is not None
        assert records[3].getMessage() == (
            "failed x The same failure occurred 2 more times since it was last logged."
        )

    def test_without_a_quiet_level_a_left_out_occurrence_logs_nothing(
        self, failures: FailureLog, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level(logging.DEBUG, logger="next.tests.diagnostics"):
            failures.emit(logging.ERROR, "a", "failed", ())
            failures.emit(logging.ERROR, "a", "failed", ())

        assert len(_records(caplog)) == 1

    def test_first_failure_answers_at_the_same_rate(
        self, failures: FailureLog, clock: ManualClock
    ) -> None:
        answers = [failures.first_failure("a", "serves")]
        answers.append(failures.first_failure("a", "serves"))
        clock.advance(QUIET_PERIOD)
        answers.append(failures.first_failure("a", "serves"))
        answers.append(failures.first_failure("a", "serves"))

        assert answers == [True, False, True, False]

    def test_the_held_keys_are_bounded(self, failures: FailureLog) -> None:
        """A caller that mints keys without end cannot grow the log without end."""
        for number in range(DEFAULT_CACHE_SIZE + 10):
            failures.first_failure(number)

        assert failures.first_failure(0) is True
        assert failures.first_failure(DEFAULT_CACHE_SIZE + 9) is False


class TestResetFailureLogs:
    """One call re-arms every failure log of the process."""

    def test_every_log_reports_again(self, caplog: pytest.LogCaptureFixture) -> None:
        first = FailureLog(logging.getLogger("next.tests.diagnostics"))
        second = BackendReadLog(logging.getLogger("next.tests.diagnostics"))
        with caplog.at_level(logging.WARNING, logger="next.tests.diagnostics"):
            first.warn("a", "missing %s", "x.js")
            second.warn("a", "missing %s", "y.js")
            reset_failure_logs()
            first.warn("a", "missing %s", "x.js")
            second.warn("a", "missing %s", "y.js")

        assert _count(caplog, "missing x.js") == 2
        assert _count(caplog, "missing y.js") == 2


class TestDegraded:
    """A containment marks the render it degrades, a new render starts clean."""

    def test_a_contained_failure_degrades_the_render(
        self, failures: FailureLog, settings
    ) -> None:
        settings.DEBUG = False
        watch_degraded()
        assert degraded() is False
        _contained(failures, "items")
        assert degraded() is True
        watch_degraded()
        assert degraded() is False

    def test_a_loud_failure_degrades_nothing(
        self, failures: FailureLog, settings
    ) -> None:
        settings.DEBUG = True
        watch_degraded()
        with pytest.raises(RuntimeError) as info:
            _contained(failures, "items")
        del info.value.__notes__
        assert degraded() is False


class TestWatchRequest:
    """Every request starts clean, whatever entry point it reaches."""

    @pytest.mark.django_db()
    def test_a_started_request_clears_an_earlier_mark(self) -> None:
        mark_degraded(503)
        request_started.send(sender=None, environ={})
        assert degraded() is False
        assert degraded_status() is None

    @pytest.mark.parametrize("status", [None, 503])
    def test_a_mark_connects_nothing(self, status: int | None) -> None:
        before = list(request_started.receivers)
        mark_degraded(status)
        assert request_started.receivers == before

    def test_the_root_manifest_wires_the_reset_once(self) -> None:
        assert (request_started, watch_request) in ROOT.connects


class TestDegradedStatus:
    """A contained failure may give the response a status, kept until the next watch."""

    def test_a_clean_render_has_no_status(self) -> None:
        watch_degraded()

        assert degraded_status() is None
        assert degraded() is False

    def test_a_plain_mark_degrades_without_a_status(self) -> None:
        watch_degraded()
        mark_degraded()

        assert degraded() is True
        assert degraded_status() is None
        watch_degraded()

    def test_a_status_mark_degrades_with_its_status(self) -> None:
        watch_degraded()
        mark_degraded(500)

        assert degraded() is True
        assert degraded_status() == 500
        watch_degraded()

    def test_a_later_plain_mark_keeps_the_status(self) -> None:
        watch_degraded()
        mark_degraded(500)
        mark_degraded()

        assert degraded_status() == 500
        watch_degraded()

    def test_the_watch_drops_the_status(self) -> None:
        mark_degraded(500)
        watch_degraded()

        assert degraded_status() is None


class TestStatusKept:
    """A block keeps the status its contained failures set off the response."""

    def test_a_status_set_inside_degrades_without_it(self) -> None:
        watch_degraded()
        with status_kept():
            mark_degraded(500)

        assert degraded() is True
        assert degraded_status() is None
        watch_degraded()

    def test_a_status_set_before_survives_the_block(self) -> None:
        watch_degraded()
        mark_degraded(503)
        with status_kept():
            mark_degraded(500)

        assert degraded_status() == 503
        watch_degraded()

    def test_a_clean_block_leaves_the_render_clean(self) -> None:
        watch_degraded()
        with status_kept():
            pass

        assert degraded() is False


@pytest.fixture()
def handled() -> Iterator[list[BaseException | None]]:
    """Record the exception being handled as each `got_request_exception` goes out."""
    seen: list[BaseException | None] = []

    def receiver(**kwargs: object) -> None:
        seen.append(sys.exception())

    got_request_exception.connect(receiver, weak=False)
    try:
        yield seen
    finally:
        got_request_exception.disconnect(receiver)


def _settled() -> RuntimeError:
    """Return an exception raised and caught, as a settled job hands one over."""
    try:
        _raise(RuntimeError("settled"))
    except RuntimeError as error:
        return error
    raise AssertionError


class TestReportRequestException:
    """An exception a response survived is reported as Django reports an uncaught one."""

    def test_a_settled_exception_is_the_one_handled_for_its_receivers(
        self, handled: list[BaseException | None]
    ) -> None:
        error = _settled()
        traceback, context = error.__traceback__, error.__context__
        report_request_exception(error, None, ("k",), "failed", ())
        assert handled == [error]
        assert error.__traceback__ is traceback
        assert error.__context__ is context

    def test_another_exception_being_handled_leaves_no_context_behind(
        self, handled: list[BaseException | None]
    ) -> None:
        error = _settled()
        try:
            _raise(KeyError("other"))
        except KeyError:
            report_request_exception(error, None, ("k",), "failed", ())
        assert handled == [error]
        assert error.__context__ is None

    def test_the_exception_being_handled_is_sent_as_it_is(
        self, handled: list[BaseException | None]
    ) -> None:
        held: list[RuntimeError] = []
        try:
            _raise()
        except RuntimeError as error:
            held.append(error)
            traceback = error.__traceback__
            report_request_exception(error, None, ("k",), "failed", ())
        assert handled == held
        assert held[0].__traceback__ is traceback

    def test_the_record_keeps_a_bounded_rate_and_django_request_extras(
        self, rf: RequestFactory, caplog: pytest.LogCaptureFixture
    ) -> None:
        request = rf.get("/")
        with caplog.at_level(logging.DEBUG, "django.request"):
            for _ in range(2):
                report_request_exception(
                    _settled(), request, ("k",), "failed %s", ("x",)
                )
        records = [r for r in caplog.records if r.name == "django.request"]
        assert [r.levelno for r in records] == [logging.ERROR, logging.DEBUG]
        assert (records[0].request, records[0].status_code) == (request, 500)
        assert records[0].getMessage() == "failed x"
