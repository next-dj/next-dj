from __future__ import annotations

import datetime as dt
import enum
import json
import math
import sys
import uuid
from decimal import Decimal

import pytest
from django.core.serializers.json import DjangoJSONEncoder
from django.db.models import IntegerChoices, TextChoices
from django.utils.functional import lazy
from django.utils.translation import gettext_lazy, override

from next.errors import (
    AbstractBackendError,
    SettingBuildError,
    SettingImportError,
    SettingNotSubclassError,
)
from next.serializers import (
    BUILTIN,
    MAX_DEPTH,
    DjangoJsonSerializer,
    JsonSerializer,
    PydanticJsonSerializer,
    dumps,
    encode,
    loads,
    plain,
    pydantic_library,
    resolve_serializer,
)
from next.testing import override_next_settings
from tests.support.imports import statements


class _Loose:
    """A project serializer that leaves NaN and every escape in its output."""

    def dumps(self, value: object) -> str:
        return json.dumps(value, cls=DjangoJSONEncoder)


class _Wrapping:
    """A project serializer that puts every value under a key of its own."""

    def dumps(self, value: object) -> str:
        return json.dumps({"data": value})


class _Size(TextChoices):
    SMALL = "s", "Small"


class _Level(IntegerChoices):
    LOW = 1, "Low"


class _Color(enum.Enum):
    RED = "red"


class _WithoutDumps:
    """A class `JSON_SERIALIZER` may name by mistake."""


class _Unbuildable:
    """A serializer whose constructor fails."""

    def __init__(self) -> None:
        msg = "no encoder"
        raise RuntimeError(msg)

    def dumps(self, value: object) -> str:
        return ""


class _Unfinished(JsonSerializer):
    """A serializer that inherits the protocol and writes nothing."""


def _cycle() -> list[object]:
    loop: list[object] = []
    loop.append(loop)
    return loop


def _nested(depth: int) -> list[object]:
    value: list[object] = []
    for _ in range(depth):
        value = [value]
    return value


_UUID = uuid.UUID("12345678-1234-5678-1234-567812345678")
_PAST_RECURSION = 200_000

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
    pytest.param(_UUID, str(_UUID), id="uuid"),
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
# Builders, as pytest-lazy-fixtures recurses into a parametrized value at collection.
REFUSED = [
    pytest.param(lambda: math.nan, id="nan"),
    pytest.param(lambda: {"a": [math.inf]}, id="nested-infinity"),
    pytest.param(lambda: -math.inf, id="minus-infinity"),
    pytest.param(lambda: "a\ud800b", id="lone-surrogate"),
    pytest.param(lambda: {"\udfff": 1}, id="lone-surrogate-key"),
    pytest.param(_cycle, id="cycle"),
    pytest.param(lambda: _nested(_PAST_RECURSION), id="too-deep"),
    pytest.param(lambda: _Color.RED, id="enum"),
    pytest.param(lambda: {1, 2}, id="set"),
    pytest.param(lambda: b"x", id="bytes"),
    pytest.param(lambda: dt.time(1, tzinfo=dt.UTC), id="aware-time"),
    pytest.param(lambda: {gettext_lazy("Yes"): 1}, id="lazy-key"),
    pytest.param(lambda: {_UUID: 1}, id="uuid-key"),
    pytest.param(lambda: {dt.date(2026, 1, 2): 1}, id="date-key"),
]


@pytest.fixture(params=[DjangoJsonSerializer, _Loose], ids=["strict", "loose"])
def serializer(request: pytest.FixtureRequest) -> JsonSerializer:
    """Return a serializer that refuses NaN itself, then one that writes it."""
    return request.param()


class TestPlain:
    """`plain` turns a value into data every later writer accepts."""

    @pytest.mark.parametrize(("value", "expected"), ACCEPTED)
    def test_an_accepted_value(self, serializer, value, expected) -> None:
        assert plain(value, serializer) == expected

    @pytest.mark.parametrize("build", REFUSED)
    def test_a_refused_value(self, serializer, build) -> None:
        with pytest.raises((TypeError, ValueError)):
            plain(build(), serializer)

    def test_a_lazy_text_takes_the_language_of_the_call(self) -> None:
        with override("de"):
            data = plain(gettext_lazy("Yes"))
        assert data == "Ja"

    def test_the_result_shares_nothing_with_the_value(self) -> None:
        rows = [1]
        data = plain({"rows": rows})
        rows.append(2)
        assert data == {"rows": [1]}

    def test_the_project_serializer_writes_without_an_explicit_one(self) -> None:
        with override_next_settings(JSON_SERIALIZER=f"{__name__}._Wrapping"):
            assert plain(1) == {"data": 1}
            assert plain(1, BUILTIN) == 1


class TestEncode:
    """`encode` hands the text of a serializer on once it is known to be sound."""

    @pytest.mark.parametrize(("value", "expected"), ACCEPTED)
    def test_the_text_is_what_the_serializer_wrote(
        self, serializer, value, expected
    ) -> None:
        text = encode(value, serializer)
        assert text == serializer.dumps(value)
        assert json.loads(text) == expected

    @pytest.mark.parametrize("build", REFUSED)
    def test_a_refused_value(self, serializer, build) -> None:
        with pytest.raises((TypeError, ValueError)):
            encode(build(), serializer)

    def test_a_subclass_of_a_shipped_class_is_read_back(self) -> None:
        class Relaxed(DjangoJsonSerializer):
            def dumps(self, value: object) -> str:
                return json.dumps(value)

        with pytest.raises(ValueError, match="NaN is not JSON"):
            encode(math.nan, Relaxed())


class TestDumps:
    """`dumps` writes plain data alone, compact and in UTF-8."""

    def test_the_form(self) -> None:
        assert dumps({"a": [1, None], "b": "я"}) == '{"a":[1,null],"b":"я"}'

    @pytest.mark.parametrize(
        "data",
        [math.nan, Decimal(1), gettext_lazy("Yes")],
        ids=["nan", "decimal", "lazy-text"],
    )
    def test_a_value_that_is_no_plain_data(self, data) -> None:
        with pytest.raises((TypeError, ValueError)):
            dumps(data)


class TestLoads:
    """`loads` reads JSON as a browser and UTF-8 both take it."""

    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            pytest.param('{"a":[1,1.5,null]}', {"a": [1, 1.5, None]}, id="data"),
            pytest.param('"\\ud83d\\ude00"', "\U0001f600", id="escaped-pair"),
            pytest.param('"\U0001f600"', "\U0001f600", id="raw-pair"),
            pytest.param('"\\\\ud800"', "\\ud800", id="literal-backslash"),
            pytest.param('"\\u044f"', "я", id="escaped-letter"),
            pytest.param('"NaN"', "NaN", id="text-nan"),
        ],
    )
    def test_sound_text(self, text, expected) -> None:
        assert loads(text) == expected

    @pytest.mark.parametrize(
        ("text", "problem"),
        [
            pytest.param("NaN", "NaN is not JSON", id="nan"),
            pytest.param('{"a":[Infinity]}', "Infinity is not JSON", id="infinity"),
            pytest.param("-Infinity", "-Infinity is not JSON", id="minus-infinity"),
            pytest.param("1e999", "past the range", id="overflow"),
            pytest.param("-1e999", "past the range", id="minus-overflow"),
            pytest.param('"\ud800"', "surrogates", id="raw-surrogate"),
            pytest.param('{"\ud800":1}', "surrogates", id="raw-surrogate-key"),
            pytest.param('"\\ud800"', "surrogates", id="escaped-surrogate"),
            pytest.param('"\\uDFFF"', "surrogates", id="escaped-upper-surrogate"),
            pytest.param('{"\\udfff":1}', "surrogates", id="escaped-surrogate-key"),
            pytest.param("", "Expecting value", id="empty"),
            pytest.param("{'a': 1}", "Expecting property name", id="python-repr"),
        ],
    )
    def test_unsound_text(self, text, problem) -> None:
        with pytest.raises(ValueError, match=problem):
            loads(text)


class TestDjangoJsonSerializer:
    """The default serializer writes compact UTF-8."""

    def test_the_form(self) -> None:
        text = DjangoJsonSerializer().dumps({"a": 1, "b": "я", "c": _UUID})
        assert text == f'{{"a":1,"b":"я","c":"{_UUID}"}}'

    def test_it_satisfies_the_protocol(self) -> None:
        assert isinstance(DjangoJsonSerializer(), JsonSerializer)


class TestPydanticJsonSerializer:
    """The pydantic serializer unwraps `BaseModel` instances via `model_dump`."""

    def test_a_model(self) -> None:
        pydantic = pytest.importorskip("pydantic")

        class Product(pydantic.BaseModel):
            name: str
            price: float

        text = PydanticJsonSerializer().dumps({"p": Product(name="Чай", price=9.99)})
        assert text == '{"p":{"name":"Чай","price":9.99}}'

    @pytest.mark.parametrize("build", REFUSED)
    def test_the_refusals_are_those_of_the_default_one(self, build) -> None:
        pytest.importorskip("pydantic")
        with pytest.raises((TypeError, ValueError)):
            encode(build(), PydanticJsonSerializer())

    def test_the_encoder_is_built_once(self) -> None:
        pytest.importorskip("pydantic")
        first, second = PydanticJsonSerializer(), PydanticJsonSerializer()
        assert first._encoder is second._encoder

    def test_a_missing_pydantic_is_reported(self, monkeypatch) -> None:
        monkeypatch.setitem(sys.modules, "pydantic", None)
        pydantic_library.cache_clear()
        try:
            assert pydantic_library() is None
            with pytest.raises(ImportError, match="JSON_SERIALIZER"):
                PydanticJsonSerializer()
        finally:
            pydantic_library.cache_clear()


class TestResolveSerializer:
    """`JSON_SERIALIZER` names one class, built once per settings reload."""

    def test_the_default(self) -> None:
        assert type(resolve_serializer()) is DjangoJsonSerializer

    def test_a_named_class(self) -> None:
        with override_next_settings(JSON_SERIALIZER=f"{__name__}._Wrapping"):
            assert type(resolve_serializer()) is _Wrapping

    def test_one_instance_serves_until_a_reload(self) -> None:
        with override_next_settings(JSON_SERIALIZER=f"{__name__}._Loose"):
            first = resolve_serializer()
            assert resolve_serializer() is first
        with override_next_settings(JSON_SERIALIZER=f"{__name__}._Loose"):
            assert resolve_serializer() is not first

    @pytest.mark.parametrize("debug", [True, False], ids=["debug", "production"])
    @pytest.mark.parametrize(
        ("dotted", "error"),
        [
            ("nowhere.Missing", SettingImportError),
            ("next.serializers.dumps", SettingNotSubclassError),
            (f"{__name__}._WithoutDumps", SettingNotSubclassError),
            (f"{__name__}._Unbuildable", SettingBuildError),
            (f"{__name__}._Unfinished", AbstractBackendError),
        ],
        ids=["missing", "function", "no-dumps", "unbuildable", "unfinished"],
    )
    def test_a_broken_path_raises_on_every_read(
        self, settings, debug, dotted, error
    ) -> None:
        settings.DEBUG = debug
        with override_next_settings(JSON_SERIALIZER=dotted):
            for _ in range(2):
                with pytest.raises(error, match=dotted):
                    resolve_serializer()

    def test_a_class_without_the_method_is_told_which_one(self) -> None:
        with (
            override_next_settings(JSON_SERIALIZER=f"{__name__}._WithoutDumps"),
            pytest.raises(SettingNotSubclassError, match="no class that defines dumps"),
        ):
            resolve_serializer()


def _objects(depth: int) -> dict[str, object]:
    value: dict[str, object] = {}
    for _ in range(depth - 1):
        value = {"v": value}
    return value


class TestDepth:
    """A value nests up to one limit, and the message around it fits under another."""

    @pytest.mark.parametrize("serializer", [BUILTIN, _Loose()], ids=["shipped", "own"])
    @pytest.mark.parametrize("write", [plain, encode])
    @pytest.mark.parametrize(
        "nest", [lambda depth: _nested(depth - 1), _objects], ids=["lists", "objects"]
    )
    def test_a_value_stops_at_the_limit(self, serializer, write, nest) -> None:
        write(nest(MAX_DEPTH), serializer)
        with pytest.raises(ValueError, match="nests too deep"):
            write(nest(MAX_DEPTH + 1), serializer)

    @pytest.mark.parametrize("serializer", [BUILTIN, _Loose()], ids=["shipped", "own"])
    def test_a_long_flat_value_is_no_deep_one(self, serializer) -> None:
        rows = [{"id": number, "tags": ["{["]} for number in range(MAX_DEPTH)]
        assert plain(rows, serializer) == rows
        assert loads(encode(rows, serializer)) == rows

    def test_text_full_of_brackets_is_no_deep_value(self) -> None:
        assert plain("[" * (MAX_DEPTH + 1)) == "[" * (MAX_DEPTH + 1)

    def test_a_message_nests_deeper_than_a_value(self) -> None:
        text = dumps(_nested(2 * MAX_DEPTH - 1))
        assert dumps(loads(text)) == text
        with pytest.raises(ValueError, match="nests too deep"):
            loads(f"[{text}]")

    def test_data_past_the_recursion_of_the_interpreter(self) -> None:
        with pytest.raises(ValueError, match="nests too deep"):
            dumps(_nested(_PAST_RECURSION))
        with pytest.raises(ValueError, match="nests too deep"):
            loads("[" * _PAST_RECURSION + "]" * _PAST_RECURSION)


# Modules that import `json` for a form of their own, each with why. It only shrinks.
_OWN_JSON: dict[str, str] = {
    "next.partial.manager": "the digest of the manifest, which stays on the server",
    "next.partial.paging": "the token of a position, which the server reads back",
    "next.partial.release": "the version in the init script, whose text stays ASCII",
}
_WRITERS = ("next.partial", "next.defer.response")
_JSON = ("json", "django.core.serializers.json")


def _within(name: str, roots: tuple[str, ...]) -> bool:
    return any(name == root or name.startswith(f"{root}.") for root in roots)


def test_partial_and_stream_responses_reach_json_through_one_module() -> None:
    found = {
        module
        for module, name, _line, _kind in statements()
        if _within(module, _WRITERS) and _within(name, _JSON)
    }
    assert found == _OWN_JSON.keys()
