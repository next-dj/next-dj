from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from next.deps import ContextReads
from next.pages import Page
from next.pages.registry import PageContextRegistry


if TYPE_CHECKING:
    from pathlib import Path


def _context_func() -> dict[str, str]:
    return {"title": "hello", "count": "42"}  # type: ignore[dict-item]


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
