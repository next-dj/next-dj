import datetime as dt
import enum
import math
import uuid
from decimal import Decimal

import pytest
from django.db.models import IntegerChoices, TextChoices
from django.utils.functional import lazy
from django.utils.translation import gettext_lazy

from tests.support.serializers import cycle, nested


UUID = uuid.UUID("12345678-1234-5678-1234-567812345678")
PAST_RECURSION = 200_000


class _Size(TextChoices):
    SMALL = "s", "Small"


class _Level(IntegerChoices):
    LOW = 1, "Low"


class _Color(enum.Enum):
    RED = "red"


ACCEPTED = [
    pytest.param(gettext_lazy("Yes"), "Yes", id="lazy-text"),
    pytest.param({"a": [gettext_lazy("Yes")]}, {"a": ["Yes"]}, id="nested-lazy-text"),
    pytest.param(lazy(lambda: {"a": 1}, dict)(), "{'a': 1}", id="lazy-dict"),
    pytest.param(dt.date(2026, 1, 2), "2026-01-02", id="date"),
    pytest.param(
        dt.datetime(2026, 1, 2, 3, 4, 5, 123456, tzinfo=dt.UTC),
        "2026-01-02T03:04:05.123Z",
        id="microseconds-cut",
    ),
    pytest.param(dt.timedelta(days=1, seconds=5), "P1DT00H00M05S", id="timedelta"),
    pytest.param(Decimal("1.50"), "1.50", id="decimal"),
    pytest.param(UUID, str(UUID), id="uuid"),
    pytest.param(_Size.SMALL, "s", id="text-choice"),
    pytest.param(_Level.LOW, 1, id="integer-choice"),
    pytest.param(
        {1: "a", 1.5: "b", False: "c", None: "d"},
        {"1": "a", "1.5": "b", "false": "c", "null": "d"},
        id="scalar-keys",
    ),
    pytest.param(2**60, 2**60, id="past-a-safe-integer"),
    pytest.param("\U0001f600", "\U0001f600", id="astral-character"),
    pytest.param("\\ud800", "\\ud800", id="literal-backslash"),
    pytest.param("NaN", "NaN", id="text-nan"),
]
"""Values the default serializer writes, each with the data a reader gets."""

# Builders, as pytest-lazy-fixtures recurses into a parametrized value at collection.
REFUSED = [
    pytest.param(lambda: math.nan, id="nan"),
    pytest.param(lambda: {"a": [math.inf]}, id="nested-infinity"),
    pytest.param(lambda: -math.inf, id="minus-infinity"),
    pytest.param(lambda: "a\ud800b", id="lone-surrogate"),
    pytest.param(lambda: {"\udfff": 1}, id="lone-surrogate-key"),
    pytest.param(lambda: {"a": 10**5000}, id="endless-int"),
    pytest.param(cycle, id="cycle"),
    pytest.param(lambda: nested(PAST_RECURSION), id="too-deep"),
    pytest.param(lambda: _Color.RED, id="enum"),
    pytest.param(lambda: {1, 2}, id="set"),
    pytest.param(lambda: b"x", id="bytes"),
    pytest.param(lambda: dt.time(1, tzinfo=dt.UTC), id="aware-time"),
    pytest.param(lambda: {gettext_lazy("Yes"): 1}, id="lazy-key"),
    pytest.param(lambda: {UUID: 1}, id="uuid-key"),
    pytest.param(lambda: {dt.date(2026, 1, 2): 1}, id="date-key"),
]
"""Values no text of strict JSON carries, whichever serializer writes them."""
