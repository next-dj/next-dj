from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from next.deps import ContextReads
from next.pages import Page
from next.pages.registry import PageContextRegistry


if TYPE_CHECKING:
    from pathlib import Path


_ANCESTORS = 3


def _context_func() -> dict[str, str]:
    return {"title": "hello", "count": "42"}  # type: ignore[dict-item]


def _give() -> str:
    return "org"


def _reads(org: str) -> str:
    return org


def _nested(root: Path, registry: PageContextRegistry, *, taken: bool) -> Path:
    """Register three ancestors and a page, each reading the `org` of its own file."""
    directory = root
    for depth in range(4):
        page_path = directory / "page.py"
        page_path.touch()
        inherits = depth < _ANCESTORS
        for key, func in (
            ("org" if taken or depth == 0 else f"org_{depth}", _give),
            (f"count_{depth}", _reads),
            (f"total_{depth}", _reads),
        ):
            registry.register_context(page_path, key, func, inherit_context=inherits)
        directory = directory / "below"
        directory.mkdir()
    return page_path


class TestBenchPageContextRegistry:
    @pytest.mark.benchmark(group="pages.registry")
    def test_register_context_copy_on_write(self, tmp_path: Path, benchmark) -> None:
        page_path = tmp_path / "page.py"

        def run() -> None:
            registry = PageContextRegistry()
            for i in range(20):
                registry.register_context(page_path, f"k_{i}", _context_func)

        benchmark(run)

    @pytest.mark.benchmark(group="pages.registry")
    def test_context_decorator(self, benchmark) -> None:
        """Import-time cost of `@context`, which attributes each callable to a file.

        A new page joins the process-wide `PageCache` set, so setup builds it.
        """

        def fresh() -> tuple[tuple[Page], dict[str, object]]:
            return (Page(),), {}

        def run(page: Page) -> None:
            for i in range(20):
                page.context(f"k_{i}")(_context_func)

        benchmark.pedantic(run, setup=fresh, rounds=200, warmup_rounds=5)

    @pytest.mark.benchmark(group="pages.registry")
    def test_collect_context_single(self, tmp_path: Path, benchmark) -> None:
        page_path = tmp_path / "page.py"
        page_path.touch()
        registry = PageContextRegistry()
        registry.register_context(page_path, None, _context_func)
        benchmark(registry.collect_context, page_path)

    @pytest.mark.benchmark(group="pages.registry")
    def test_collect_context_keyed_many(self, tmp_path: Path, benchmark) -> None:
        page_path = tmp_path / "page.py"
        page_path.touch()
        registry = PageContextRegistry()
        for i in range(20):
            registry.register_context(page_path, f"k_{i}", _context_func)
        benchmark(registry.collect_context, page_path)

    @pytest.mark.parametrize("taken", [False, True], ids=["free", "taken"])
    @pytest.mark.benchmark(group="pages.registry")
    def test_collect_context_inherited(
        self, tmp_path: Path, *, taken: bool, benchmark
    ) -> None:
        """Three ancestors above a page, their keys free or taken by the outermost."""
        registry = PageContextRegistry()
        leaf = _nested(tmp_path, registry, taken=taken)
        assert registry.collect_context(leaf).context_data["total_3"] == "org"
        benchmark(registry.collect_context, leaf)

    @pytest.mark.benchmark(group="pages.registry")
    def test_collect_context_reading_one_key_of_many(
        self, tmp_path: Path, benchmark
    ) -> None:
        """A narrowed collect, the kept selection read before one callable runs."""
        page_path = tmp_path / "page.py"
        page_path.touch()
        registry = PageContextRegistry()
        for i in range(20):
            registry.register_context(page_path, f"k_{i}", _context_func)
        reads = ContextReads(keys=frozenset({"k_0"}))
        benchmark(registry.collect_context, page_path, reads=reads)
