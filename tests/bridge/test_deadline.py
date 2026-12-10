import time

from next.bridge.deadline import deadline, due, remaining
from next.testing import override_next_settings


class TestRemaining:
    def test_no_deadline_answers_none(self) -> None:
        assert remaining() is None

    def test_a_deadline_answers_the_seconds_left(self) -> None:
        with deadline(time.monotonic() + 60):
            left = remaining()
        assert left is not None
        assert 0 < left <= 60
        assert remaining() is None

    def test_a_passed_deadline_answers_zero(self) -> None:
        with deadline(time.monotonic() - 1):
            assert remaining() == 0.0

    def test_a_nested_none_lifts_the_deadline_for_its_block(self) -> None:
        with deadline(time.monotonic() + 60):
            with deadline(None):
                assert remaining() is None
            assert remaining() is not None


class TestDue:
    def test_a_job_deadline_is_the_instant(self) -> None:
        at = time.monotonic() + 60
        with deadline(at):
            assert due() == at

    def test_outside_a_job_the_bridge_default_counts_from_now(self) -> None:
        before = time.monotonic()
        with override_next_settings(BRIDGE={"DEADLINE": "2s"}):
            found = due()
        assert found is not None
        assert before + 2 <= found <= time.monotonic() + 2

    def test_a_none_default_leaves_the_wait_unbounded(self) -> None:
        with override_next_settings(BRIDGE={"DEADLINE": None}):
            assert due() is None
