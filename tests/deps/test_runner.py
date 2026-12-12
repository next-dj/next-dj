import contextvars
import logging
import threading

import pytest

from next.caches import BoundedCache
from next.deps.cache import (
    _CACHE_MISS,
    _IN_PROGRESS,
    DependencyCache,
    RequestMemo,
    request_memo,
)
from next.deps.runner import (
    _note_adapted,
    batch_scope,
    bridge,
    run_isolated,
    run_on_request_thread,
    run_segment,
    segment_runner,
)
from next.deps.scope import RequestScope
from next.testing import make_resolution_context


class TestSegmentRunner:
    """Blocking segments go through one runner, read from a context variable."""

    def test_the_default_runner_is_the_request_thread_runner(self) -> None:
        assert segment_runner.get() is run_on_request_thread

    async def test_the_request_thread_runner_leaves_the_loop_thread(self) -> None:
        ran_on = await run_on_request_thread(threading.get_ident)
        assert ran_on != threading.get_ident()

    async def test_run_segment_uses_the_runner_set_for_the_context(self) -> None:
        segments: list[object] = []

        async def finish(segment):
            segments.append(segment)
            return segment()

        def runner(segment):
            return finish(segment)

        def segment() -> int:
            return 5

        context = contextvars.copy_context()
        context.run(segment_runner.set, runner)
        assert await context.run(run_segment, segment) == 5
        assert segments == [segment]
        assert segment_runner.get() is run_on_request_thread


async def _inline(segment):
    return segment()


class TestRunIsolated:
    """A segment fills a private cache copy that merges back once it returns."""

    async def test_the_copy_is_seeded_marked_privately_and_merged_for_misses(
        self,
    ) -> None:
        cache = DependencyCache({"seed": 1, "kept": "loop"})
        cache.mark_in_progress("pending")
        context = make_resolution_context(cache=cache, stack=["outer"])
        seen: dict[str, object] = {}

        def fill(branch):
            seen["seed"] = branch.cache.get("seed")
            seen["pending"] = branch.cache.get("pending")
            seen["memo"] = request_memo.get()
            seen["batched"] = batch_scope.get()
            seen["stack"] = branch.stack
            branch.cache.mark_in_progress("inner")
            branch.cache.set("kept", "segment")
            branch.cache.set("pending", "segment")
            branch.cache.set("fresh", 2)
            branch.stack.append("inner")
            return "done"

        scope = RequestScope()
        segment_runner.set(_inline)
        request_memo.set(RequestMemo(scope))
        assert await run_isolated(fill, context) == "done"
        assert request_memo.get() is not None
        assert batch_scope.get() is None
        assert seen["seed"] == 1
        assert seen["pending"] is _CACHE_MISS
        assert seen["memo"] is None
        assert seen["batched"] is scope
        assert seen["stack"] == ["outer", "inner"]
        assert context.stack == ["outer"]
        assert cache.get("kept") == "loop"
        assert cache.get("pending") is _IN_PROGRESS
        assert cache.get("fresh") == 2
        assert cache.get("inner") is _CACHE_MISS

    async def test_the_merge_reads_back_only_the_keys_the_segment_added(self) -> None:
        reads: list[str] = []

        class Counted(DependencyCache):
            def get(self, key: str) -> object:
                reads.append(key)
                return super().get(key)

        cache = Counted({f"seed{index}": index for index in range(5)})
        context = make_resolution_context(cache=cache)

        def fill(branch):
            branch.cache.set("seed0", "segment")
            branch.cache.set("fresh", 2)

        segment_runner.set(_inline)
        await run_isolated(fill, context)
        assert reads == ["fresh"]
        assert (cache.get("seed0"), cache.get("fresh")) == (0, 2)

    async def test_a_failing_segment_merges_nothing(self) -> None:
        cache = DependencyCache()
        context = make_resolution_context(cache=cache)

        def fill(branch):
            branch.cache.set("partial", 1)
            assert batch_scope.get() is None
            msg = "segment failed"
            raise RuntimeError(msg)

        segment_runner.set(_inline)
        with pytest.raises(RuntimeError, match="segment failed"):
            await run_isolated(fill, context)
        assert "partial" not in cache


class _Unnamed:
    def __str__(self) -> str:
        raise AssertionError


class TestAdaptedLog:
    """DEBUG names each bridged site once, in a memo of bounded size."""

    def test_a_site_is_named_only_under_debug(self, settings) -> None:
        settings.DEBUG = False

        async def work() -> str:
            return "done"

        assert bridge(_Unnamed(), work) == "done"

    def test_a_site_another_thread_logged_is_not_logged_again(
        self, caplog, monkeypatch
    ) -> None:
        adapted: BoundedCache[str, None] = BoundedCache()
        monkeypatch.setattr("next.deps.runner._adapted", adapted)
        with caplog.at_level(logging.DEBUG, logger="next.deps.runner"):
            _note_adapted("dependency 'feed'", 0.0005)
            _note_adapted("dependency 'feed'", 0.0005)
        assert [
            r.getMessage() for r in caplog.records if r.name == "next.deps.runner"
        ] == [
            (
                "Asynchronous dependency 'feed' bridged for a sync caller at a cost "
                "of 0.500 ms beyond its own work."
            )
        ]
        assert list(adapted) == ["dependency 'feed'"]

    def test_the_memo_drops_its_oldest_site_past_its_bound(self, monkeypatch) -> None:
        adapted: BoundedCache[str, None] = BoundedCache(2)
        monkeypatch.setattr("next.deps.runner._adapted", adapted)
        for site in ("a", "b", "c"):
            _note_adapted(site, 0.0)
        assert list(adapted) == ["b", "c"]

    def test_debug_logs_each_site_once_with_its_cost(
        self, caplog, monkeypatch, settings
    ) -> None:
        settings.DEBUG = True
        monkeypatch.setattr("next.deps.runner._adapted", BoundedCache())

        async def work() -> str:
            return "done"

        with caplog.at_level(logging.DEBUG, logger="next.deps.runner"):
            for site in ("component 'card'", "component 'card'", "component 'badge'"):
                assert bridge(site, work) == "done"
        messages = [
            r.getMessage() for r in caplog.records if r.name == "next.deps.runner"
        ]
        assert len(messages) == 2
        assert messages[0].startswith(
            "Asynchronous component 'card' bridged for a sync caller at a cost of "
        )
        assert messages[0].endswith(" ms beyond its own work.")
        assert messages[1].startswith("Asynchronous component 'badge'")
