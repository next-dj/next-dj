from __future__ import annotations

from pathlib import Path

import pytest

from next.intercept import Intercept, intercepts
from next.pages.lineage import lineage


_ROOT = Path("/bench")
_TARGET = _ROOT / "feed" / "photo" / "[int:pk]" / "page.py"
_INTERCEPT = _ROOT / "feed" / "(.)photo" / "[int:pk]" / "page.py"
_RULES = (Intercept(_TARGET, _INTERCEPT, "(.)"),)


def _republish() -> tuple[tuple[Path], dict[str, object]]:
    intercepts.publish(_ROOT, ())
    intercepts.publish(_ROOT, _RULES)
    return (_INTERCEPT,), {}


class TestBenchLineage:
    @pytest.fixture(autouse=True)
    def _filled(self) -> None:
        intercepts.of(_TARGET)

    @pytest.mark.benchmark(group="pages.lineage")
    def test_lineage_cold(self, benchmark) -> None:
        """A changed table version builds the line of the intercept again."""
        line = benchmark.pedantic(
            lineage, setup=_republish, rounds=200, warmup_rounds=5
        )
        assert line.target == _TARGET

    @pytest.mark.benchmark(group="pages.lineage")
    def test_lineage_warm(self, benchmark) -> None:
        """An unchanged table version serves the held line."""
        intercepts.publish(_ROOT, _RULES)
        held = lineage(_INTERCEPT)
        assert held.target == _TARGET
        assert benchmark(lineage, _INTERCEPT) is held
