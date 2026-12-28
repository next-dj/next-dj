import pytest

from tests.benchmarks.simulation.costs import benches
from tests.benchmarks.simulation.gate import Change, changes


DUMP = """\
part: 1
desc: Trigger: Program termination
events: Ir Dr Dw I1mr D1mr D1mw ILmr DLmr DLmw
totals: 7 0 0 0 0 0 0 0 0
part: 2
desc: Trigger: Client Request: /work/tests/benchmarks/test_bench_a.py::TestA::test_one[x y]
events: Ir Dr Dw I1mr D1mr D1mw ILmr DLmr DLmw
fn=run
0 60 20 20 6 3 1 2 1 1
cfn=malloc
calls=1 0
0 900 900 900
fn=_int_malloc'2
0 500 500
fn=tupledealloc
0 40 10
totals: 1500 1430 920 6 3 1 2 1 1
part: 3
desc: Trigger: Client Request: Metadata: pytest-codspeed
events: Ir Dr Dw I1mr D1mr D1mw ILmr DLmr DLmw
totals: 9 0 0 0 0 0 0 0 0
"""


def test_a_bench_is_weighed_by_its_own_lines_without_the_allocator() -> None:
    found = dict(benches(DUMP.splitlines(keepends=True)))

    assert found == {
        "tests/benchmarks/test_bench_a.py::TestA::test_one[x y]": 140 + 5 * 6 + 35 * 4
    }


@pytest.mark.parametrize(
    ("base", "head", "moved"),
    [
        pytest.param({"a": 89}, {"a": 100}, ["a"], id="slower-past-the-threshold"),
        pytest.param({"a": 91}, {"a": 100}, [], id="slower-below-it"),
        pytest.param({"a": 111}, {"a": 100}, ["a"], id="faster-past-the-threshold"),
        pytest.param({"a": 100}, {"b": 900}, [], id="on-one-side-only"),
        pytest.param(
            {"up": 200, "worst": 10, "bad": 50},
            {"up": 100, "worst": 100, "bad": 100},
            ["worst", "bad", "up"],
            id="worst-first",
        ),
    ],
)
def test_a_change_past_the_threshold_is_reported(
    base: dict[str, int], head: dict[str, int], moved: list[str]
) -> None:
    assert [change.bench for change in changes(base, head)] == moved


def test_a_slower_bench_has_a_negative_gain() -> None:
    assert Change("a", 50, 100).gain == -0.5
