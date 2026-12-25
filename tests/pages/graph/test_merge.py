import asyncio
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest

from next.pages import PageContextShapeError
from next.pages.context import ContextResult
from next.pages.graph import blaming, merged
from next.pages.registry import PageContextRegistry
from tests.support.graphs import (
    CARRIER,
    HOST,
    LEAF,
    MID,
    MODAL,
    ROOT,
    SECTION,
    TARGET,
    TOP,
    Declared,
    collect,
    declare,
    returning,
    run_graph,
    serve_modal,
)


pytestmark = pytest.mark.usefixtures("framework_providers")


class TestMerge:
    """The results of a run merge in run order, an inherited key taken once."""

    @pytest.mark.parametrize(
        ("file_path", "inherit", "sibling"),
        [
            pytest.param(ROOT, True, False, id="inherited"),
            pytest.param(LEAF, False, False, id="own"),
            pytest.param(LEAF, False, True, id="beside-a-sibling"),
        ],
    )
    def test_a_keyless_async_callable_must_return_a_mapping(
        self, registry, inline, file_path: Path, *, inherit: bool, sibling: bool
    ) -> None:
        async def spread() -> list[int]:
            return [1]

        async def two() -> int:
            return 2

        registry.register_context(file_path, None, spread, inherit_context=inherit)
        if sibling:
            registry.register_context(LEAF, "two", two)

        with pytest.raises(
            PageContextShapeError,
            match=r"keyless `@context` spread returned a non-mapping",
        ):
            collect(registry)

    @pytest.mark.parametrize("colour", ["async", "sync"])
    def test_an_inherited_key_already_taken_skips_its_later_callable(
        self, registry, inline, colour: str
    ) -> None:
        called: list[str] = []

        async def again_async() -> str:
            called.append("again")
            return "mid"

        def again_sync() -> str:
            called.append("again")
            return "mid"

        async def first_async() -> str:
            return "root"

        def first_sync() -> str:
            return "root"

        first, again = (
            (first_sync, again_async)
            if colour == "async"
            else (first_async, again_sync)
        )
        registry.register_context(ROOT, "k", first, inherit_context=True)
        registry.register_context(MID, "k", again, inherit_context=True)

        assert collect(registry).context_data == {"k": "root"}
        assert called == []

    @pytest.mark.parametrize("colour", ["async", "sync"])
    @pytest.mark.parametrize(
        "outer",
        [("k", returning("root")), (None, returning({"k": "root"}))],
        ids=["keyed", "keyless"],
    )
    def test_a_guard_step_under_a_taken_key_runs_and_keeps_the_outer_value(
        self,
        registry,
        inline,
        outer: tuple[str | None, Callable[[], object]],
        colour: str,
    ) -> None:
        seen: list[str] = []

        async def guard_async(k: str) -> str:
            seen.append(k)
            return "mid"

        def guard_sync(k: str) -> str:
            seen.append(k)
            return "mid"

        async def beside() -> str:
            return "beside"

        guard = guard_async if colour == "async" else guard_sync
        registry.register_context(ROOT, *outer, inherit_context=True)
        registry.register_context(MID, "k", guard, inherit_context=True)
        registry.register_context(MID, "beside", beside, inherit_context=True)
        registry.declare_guard(MID, "k", guard=True)

        with blaming() as blamed:
            found = collect(registry)

        assert found.context_data == {"k": "root", "beside": "beside"}
        assert seen == ["root"]
        assert blamed.cut(frozenset({0, 1})) == found.context_data

    @pytest.mark.parametrize("first", ["keyed", "keyless"])
    def test_a_guard_step_keeps_its_key_over_the_keyless_one_of_its_file(
        self, registry, first: str
    ) -> None:
        declared = (
            (MID, "k", "keyed", True),
            (MID, None, {"k": "spread", "more": 1}, True),
        )
        declare(registry, declared if first == "keyed" else declared[::-1])
        registry.declare_guard(MID, "k", guard=True)

        with blaming() as blamed:
            found = registry.collect_context(LEAF)

        assert found.context_data == {"k": "keyed", "more": 1}
        assert blamed.cut(frozenset({0})) == found.context_data

    def test_the_merge_equals_the_sequential_run(self, registry, inline) -> None:
        async def one() -> dict[str, int]:
            await asyncio.sleep(0.002)
            return {"one": 1, "shared": 1}

        async def two() -> str:
            return "two"

        registry.register_context(LEAF, None, one, serialize=True)
        registry.register_context(LEAF, "shared", two, serialize=True)
        registry.register_context(LEAF, "three", lambda: 3)
        graph = registry.graph(LEAF)

        parallel = run_graph(graph)
        serial = run_graph(replace(graph, parallel=False))

        assert graph.parallel is True
        assert parallel == serial
        assert list(parallel.context_data) == list(serial.context_data)

    def test_the_results_merge_in_run_order(self, registry) -> None:
        registry.register_context(MID, "nav", lambda: "mid", inherit_context=True)
        registry.register_context(LEAF, "nav", lambda: "own")
        graph = registry.graph(LEAF)

        result = merged(graph, LEAF, {1: "own", 0: "mid"})

        assert result.context_data == {"nav": "own"}


def _sync(registry: PageContextRegistry, file_path: Path) -> ContextResult:
    return registry.collect_context(file_path)


def _async(registry: PageContextRegistry, file_path: Path) -> ContextResult:
    return collect(registry, file_path)


_RUNS = pytest.mark.parametrize(
    "run", [pytest.param(_sync, id="sync"), pytest.param(_async, id="async")]
)


@pytest.mark.usefixtures("inline")
class TestInterceptLine:
    """An intercept merges the context of its target, then of the pages below it."""

    @_RUNS
    @pytest.mark.parametrize(
        ("declared", "expected"),
        [
            pytest.param(
                ((TARGET, "title", "target", False),),
                {"title": "target"},
                id="key-of-the-target",
            ),
            pytest.param(
                ((SECTION, "nav", "section", True),),
                {"nav": "section"},
                id="inherited-key-above-the-target",
            ),
            pytest.param(
                ((TARGET, None, {"spread": "target"}, False),),
                {"spread": "target"},
                id="keyless-of-the-target",
            ),
            pytest.param(
                (
                    (SECTION, "title", "section", True),
                    (TARGET, "title", "target", False),
                ),
                {"title": "target"},
                id="target-over-its-ancestor",
            ),
            pytest.param(
                (
                    (TARGET, "title", "keyed", True),
                    (TARGET, None, {"title": "x"}, False),
                ),
                {"title": "keyed"},
                id="target-keyless-shielded",
            ),
            pytest.param(
                ((TARGET, "title", "target", False), (MODAL, "title", "modal", False)),
                {"title": "modal"},
                id="own-key-over-the-target",
            ),
            pytest.param(
                (
                    (TARGET, "title", "target", False),
                    (MODAL, None, {"title": "m"}, False),
                ),
                {"title": "m"},
                id="own-keyless-over-the-target",
            ),
            pytest.param(
                ((TARGET, "title", "target", False), (CARRIER, "title", "c", True)),
                {"title": "target"},
                id="target-over-a-carrier-key",
            ),
            pytest.param(
                (
                    (TARGET, "title", "target", False),
                    (CARRIER, None, {"title": "c", "more": "c"}, True),
                ),
                {"title": "target", "more": "c"},
                id="carrier-keyless-fills-the-free-names",
            ),
            pytest.param(
                ((HOST, "menu", "host", True),), {}, id="host-above-the-marker-left-out"
            ),
        ],
    )
    def test_the_context_of_the_modal(
        self,
        registry,
        run: Callable[[PageContextRegistry, Path], ContextResult],
        declared: tuple[Declared, ...],
        expected: dict[str, object],
    ) -> None:
        declare(registry, declared)
        serve_modal()

        assert run(registry, MODAL).context_data == expected

    @_RUNS
    def test_the_target_values_match_its_own_render(
        self, registry, run: Callable[[PageContextRegistry, Path], ContextResult]
    ) -> None:
        declare(
            registry,
            (
                (TOP, "site", "top", True),
                (SECTION, "site", "section", True),
                (TARGET, None, {"site": "spread", "body": "spread"}, False),
                (TARGET, "body", "target", False),
            ),
        )
        serve_modal()

        modal = run(registry, MODAL).context_data

        assert (
            modal
            == run(registry, TARGET).context_data
            == {"site": "spread", "body": "target"}
        )

    @pytest.mark.parametrize(
        ("file_path", "published"),
        [
            pytest.param(TARGET, {"payload": "payload"}, id="target"),
            pytest.param(MODAL, {"flag": "flag"}, id="modal"),
        ],
    )
    def test_only_the_own_serialized_values_publish(
        self, registry, file_path: Path, published: dict[str, object]
    ) -> None:
        registry.register_context(
            TARGET, "payload", returning("payload"), serialize=True
        )
        registry.register_context(MODAL, "flag", returning("flag"), serialize=True)
        serve_modal()

        assert registry.collect_context(file_path).js_context == published
