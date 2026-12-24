import datetime as dt
import json
import uuid

import pytest

from next.serializers import (
    BUILTIN,
    DjangoJsonSerializer,
    PydanticJsonSerializer,
    dumps,
    encode,
    loads,
    plain,
    resolve_serializer,
)


_EVENT = {"id": 42, "name": "order", "total": "9.90", "paid": True, "tags": ["a"]}
_TYPED = {
    "id": uuid.UUID("12345678-1234-5678-1234-567812345678"),
    "at": dt.datetime(2026, 1, 2, tzinfo=dt.UTC),
}
_WIDE = {f"k_{i}": i for i in range(20)}
_ROWS = [{"id": i, "name": f"Чай {i}", "price": i + 0.5} for i in range(100)]
# More lists and dicts than one value may nest, so the depth is counted.
_TABLE = [{"id": i, "name": f"Чай {i}", "price": i + 0.5} for i in range(1000)]
_DATA = [
    pytest.param(_EVENT, id="event"),
    pytest.param(_WIDE, id="wide"),
    pytest.param(_ROWS, id="rows"),
    pytest.param(_TABLE, id="table"),
]


class _Project:
    """A project serializer whose output the framework reads back."""

    def dumps(self, value: object) -> str:
        return json.dumps(value)


class TestBenchSerializers:
    @pytest.mark.benchmark(group="serializers.resolve")
    def test_resolve(self, benchmark) -> None:
        assert benchmark(resolve_serializer) is resolve_serializer()

    @pytest.mark.parametrize("value", [_EVENT, _TYPED], ids=["event", "typed"])
    @pytest.mark.benchmark(group="serializers.shipped")
    def test_django(self, benchmark, value) -> None:
        text = benchmark(DjangoJsonSerializer().dumps, value)
        assert json.loads(text).keys() == value.keys()

    @pytest.mark.benchmark(group="serializers.shipped")
    def test_pydantic(self, benchmark) -> None:
        pydantic = pytest.importorskip("pydantic")

        class Payload(pydantic.BaseModel):
            slug: str
            hits: int

        text = benchmark(PydanticJsonSerializer().dumps, Payload(slug="tea", hits=42))
        assert text == '{"slug":"tea","hits":42}'


class TestBenchPlainData:
    @pytest.mark.parametrize("data", _DATA)
    @pytest.mark.benchmark(group="serializers.dumps")
    def test_dumps(self, benchmark, data) -> None:
        assert json.loads(benchmark(dumps, data)) == data

    @pytest.mark.parametrize("data", _DATA)
    @pytest.mark.benchmark(group="serializers.loads")
    def test_loads(self, benchmark, data) -> None:
        assert benchmark(loads, dumps(data)) == data


class TestBenchProjectValues:
    @pytest.mark.parametrize("data", _DATA)
    @pytest.mark.benchmark(group="serializers.plain")
    def test_plain(self, benchmark, data) -> None:
        assert benchmark(plain, data) == data

    @pytest.mark.benchmark(group="serializers.plain")
    def test_plain_of_typed_values(self, benchmark) -> None:
        assert benchmark(plain, _TYPED)["id"] == str(_TYPED["id"])

    @pytest.mark.parametrize("data", _DATA)
    @pytest.mark.parametrize(
        "serializer", [BUILTIN, _Project()], ids=["shipped", "project"]
    )
    @pytest.mark.benchmark(group="serializers.encode")
    def test_encode(self, benchmark, serializer, data) -> None:
        assert json.loads(benchmark(encode, data, serializer)) == data
