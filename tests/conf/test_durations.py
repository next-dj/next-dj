import pytest

from next.conf.durations import (
    MAX_DURATION,
    MAX_DURATION_MS,
    duration_ms,
    parse_duration,
)
from next.errors import DurationError


class TestParseDuration:
    @pytest.mark.parametrize(
        ("value", "seconds"),
        [
            (0, 0.0),
            (3, 3.0),
            (0.25, 0.25),
            ("2s", 2.0),
            ("1.5s", 1.5),
            ("500ms", 0.5),
            ("0ms", 0.0),
            (86_400, 86_400.0),
            ("86400s", 86_400.0),
        ],
    )
    def test_a_usable_duration_reads_as_seconds(self, value, seconds) -> None:
        assert parse_duration(value) == seconds

    @pytest.mark.parametrize(
        "value",
        [True, None, [1], -1, float("inf"), float("nan"), "5", "2 s", "-2s", "2m", ""],
    )
    def test_an_unusable_duration_is_refused(self, value) -> None:
        with pytest.raises(DurationError, match="duration"):
            parse_duration(value)

    @pytest.mark.parametrize(
        ("value", "shown"),
        [
            pytest.param(86_401, "86401", id="above-a-day"),
            pytest.param(86_400.5, "86400.5", id="float-above-a-day"),
            pytest.param("86401s", "'86401s'", id="literal-above-a-day"),
            pytest.param("9" * 400 + "s", "'99999", id="infinite-literal"),
            pytest.param(10**400, "a very large integer", id="overflowing-integer"),
            pytest.param(-(10**400), "a very large integer", id="negative-overflow"),
        ],
    )
    def test_a_duration_past_one_day_is_refused(self, value, shown: str) -> None:
        with pytest.raises(DurationError, match="up to one day") as caught:
            parse_duration(value)
        assert shown in str(caught.value)

    def test_the_cap_is_one_day(self) -> None:
        assert MAX_DURATION == 86_400
        assert MAX_DURATION_MS == duration_ms(MAX_DURATION) == 86_400_000


@pytest.mark.parametrize(
    ("value", "ms"),
    [(0, 0), (0.25, 250), ("2s", 2000), ("570ms", 570), ("1.0004s", 1000)],
)
def test_a_duration_travels_in_whole_milliseconds(value, ms: int) -> None:
    assert duration_ms(value) == ms
    assert type(duration_ms(value)) is int
