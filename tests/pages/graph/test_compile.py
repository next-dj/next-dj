import inspect
from pathlib import Path
from typing import Literal

import pytest
from django.contrib.auth.models import Permission

from next.deps import ContextReads, Depends, DObject
from next.deps.resolver import DependencyResolver, current_resolver
from next.pages import Context
from next.pages.graph import RunOrder, compile_graph
from next.testing import override_provider
from tests.support import bound_dependency
from tests.support.graphs import (
    CARRIER,
    LEAF,
    MID,
    MODAL,
    ROOT,
    TARGET,
    Declared,
    declare,
    returning,
    serve_modal,
)


_READS_A = Context("a")
_READS_OWN_NAME = Context()
_READS_THREE = Context(lambda: 3)
_READS_THROUGH_SOURCE = Context(lambda a: a)
_CONSTANT = Context(5)
_FACTORY = Depends(lambda: 1)
_READING_FACTORY = Depends(lambda a: a)
_CONSTANT_DEPENDS = Depends(5)

pytestmark = pytest.mark.usefixtures("framework_providers")


def _reads_title(title: str) -> str:
    return title


def _reads_post(post: str, title: str = Depends("graph_title")) -> str:
    return post + title


def _loops(value: object = None) -> object:
    return value


_loops.__defaults__ = (Depends(_loops),)


class _Everything:
    """A provider the graph cannot analyse, which may read any key."""

    def static_can_handle(self, param: inspect.Parameter) -> bool | None:
        return param.name == "custom"

    def can_handle(self, param: inspect.Parameter, context: object) -> bool:
        return param.name == "custom"

    def resolve(self, param: inspect.Parameter, context: object) -> object:
        return "custom"


class TestCompile:
    """The graph links a callable to the earlier ones whose result it reads."""

    def test_a_parameter_named_after_an_earlier_key_is_an_edge(self, registry) -> None:
        registry.register_context(LEAF, "a", lambda: 1)
        registry.register_context(LEAF, "b", lambda a: a)

        graph = registry.graph(LEAF)

        assert graph.needs == (frozenset(), frozenset({0}))
        assert graph.layers == ((0,), (1,))

    def test_a_parameter_named_after_a_later_key_is_no_edge(self, registry) -> None:
        registry.register_context(LEAF, "a", lambda b=None: b, inherit_context=True)
        registry.register_context(LEAF, "b", lambda: 1)

        assert registry.graph(LEAF).layers == ((0, 1),)

    def test_a_context_marker_naming_a_key_is_an_edge(self, registry) -> None:
        registry.register_context(LEAF, "a", lambda: 1)
        registry.register_context(LEAF, "b", lambda value=_READS_A: value)
        registry.register_context(LEAF, "c", lambda a=_READS_OWN_NAME: a)

        graph = registry.graph(LEAF)

        assert graph.needs[1] == frozenset({0})
        assert graph.needs[2] == frozenset({0})

    def test_a_reserved_or_constant_marker_is_no_edge(self, registry) -> None:
        registry.register_context(LEAF, None, lambda: {"request": 1})
        registry.register_context(LEAF, "a", lambda request=_READS_OWN_NAME: request)
        registry.register_context(LEAF, "b", lambda value=_CONSTANT: value)

        assert registry.graph(LEAF).layers == ((0, 1, 2),)

    def test_a_marker_with_a_callable_source_reads_what_the_source_reads(
        self, registry
    ) -> None:
        registry.register_context(LEAF, "a", lambda: 1)
        registry.register_context(LEAF, "b", lambda: 2)
        registry.register_context(LEAF, "c", lambda value=_READS_THREE: value)
        registry.register_context(LEAF, "d", lambda value=_READS_THROUGH_SOURCE: value)

        graph = registry.graph(LEAF)

        assert graph.needs[2:] == (frozenset(), frozenset({0}))
        assert graph.reads[3] == frozenset()

    def test_parameters_no_context_read_fills_are_no_edge(self, registry) -> None:
        def reader(
            *args,
            request=None,
            a=_FACTORY,
            b=_CONSTANT_DEPENDS,
            row: DObject = None,
            **kwargs,
        ):
            return row

        registry.register_context(LEAF, None, lambda: {"a": 1})
        registry.register_context(LEAF, "b", reader)

        assert registry.graph(LEAF).layers == ((0, 1),)

    def test_a_named_dependency_reads_the_keys_its_parameters_name(
        self, registry
    ) -> None:
        registry.register_context(LEAF, "post", lambda: "p1")
        registry.register_context(LEAF, "title", lambda t=Depends("graph_post"): t)

        with (
            bound_dependency("graph_post", _reads_post),
            bound_dependency("graph_title", _reads_title),
        ):
            graph = registry.graph(LEAF)

        assert graph.needs[1] == frozenset({0})
        assert graph.reads[1] == frozenset()

    def test_a_factory_dependency_reads_the_keys_its_parameters_name(
        self, registry
    ) -> None:
        registry.register_context(LEAF, "a", lambda: 1)
        registry.register_context(LEAF, "b", lambda value=_READING_FACTORY: value)

        assert registry.graph(LEAF).needs[1] == frozenset({0})

    def test_a_dependency_cycle_reads_nothing_twice(self, registry) -> None:
        registry.register_context(LEAF, "a", lambda: 1)
        registry.register_context(LEAF, "b", lambda value=Depends("graph_loop"): value)
        registry.register_context(LEAF, "c", _loops)

        with bound_dependency("graph_loop", lambda graph_loop=Depends(): graph_loop):
            graph = registry.graph(LEAF)

        assert graph.layers == ((0, 1, 2),)

    def test_an_unbound_dependency_reads_nothing(self, registry) -> None:
        registry.register_context(LEAF, "a", lambda: 1)
        registry.register_context(LEAF, "b", lambda value=Depends("graph_none"): value)

        assert registry.graph(LEAF).layers == ((0, 1),)

    def test_an_object_reads_its_parent_key_and_what_its_scope_reads(
        self, registry
    ) -> None:
        def perm(permission: DObject[Permission, Literal["content_type"]]) -> object:
            return permission

        def row(row: DObject[Permission]) -> object:
            return row

        registry.register_context(LEAF, "actor", lambda: None)
        registry.register_context(LEAF, "content_type", lambda: None)
        registry.register_context(LEAF, "perm", perm)
        registry.register_context(LEAF, "row", row)

        with bound_dependency("scope", lambda actor: actor):
            graph = registry.graph(LEAF)

        assert graph.needs[2:] == (frozenset({0, 1}), frozenset({0}))

    def test_unresolved_hints_read_the_raw_annotations(self, registry) -> None:
        def reader(a=None) -> object:
            return a

        reader.__annotations__ = {"a": "Missing"}
        registry.register_context(LEAF, "a", lambda: 1)
        registry.register_context(LEAF, "b", reader)

        assert registry.graph(LEAF).needs[1] == frozenset({0})

    def test_a_provider_the_graph_cannot_analyse_reads_every_earlier_key(
        self, registry
    ) -> None:
        registry.register_context(LEAF, "a", lambda: 1)
        registry.register_context(LEAF, "b", lambda: 2)
        registry.register_context(LEAF, "c", lambda custom=None: custom)

        with override_provider(_Everything()):
            graph = registry.graph(LEAF)

        assert graph.needs[2] == frozenset({0, 1})
        assert registry.graph(LEAF).needs[2] == frozenset()

    def test_a_rebound_dependency_rebuilds_the_graph(self, registry) -> None:
        registry.register_context(LEAF, "a", lambda: 1)
        registry.register_context(LEAF, "b", lambda value=Depends("graph_swap"): value)

        with bound_dependency("graph_swap", lambda: 0):
            first = registry.graph(LEAF)
            assert registry.graph(LEAF) is first
            with bound_dependency("graph_swap", lambda a: a):
                second = registry.graph(LEAF)

        assert first.needs[1] == frozenset()
        assert second.needs[1] == frozenset({0})

    def test_a_callable_after_a_keyless_one_reading_by_name_waits_for_it(
        self, registry
    ) -> None:
        registry.register_context(LEAF, None, lambda: {"spread": 1})
        registry.register_context(LEAF, "free", lambda: 2)
        registry.register_context(LEAF, "reader", lambda anything=None: anything)

        graph = registry.graph(LEAF)

        assert graph.needs == (frozenset(), frozenset(), frozenset({0}))

    def test_a_callable_without_a_signature_reads_nothing(self, registry) -> None:
        registry.register_context(LEAF, None, lambda: {"spread": 1})
        registry.register_context(LEAF, "empty", dict)

        assert registry.graph(LEAF).layers == ((0, 1),)

    def test_an_inherited_key_waits_for_the_keys_before_it(self, registry) -> None:
        registry.register_context(ROOT, "k", lambda: 1, inherit_context=True)
        registry.register_context(MID, None, lambda: {"x": 1}, inherit_context=True)
        registry.register_context(MID, "k", lambda: 2, inherit_context=True)

        graph = registry.graph(LEAF)

        assert [step.group for step in graph.steps] == [0, 1, 1]
        assert graph.needs[2] == frozenset({0, 1})

    def test_two_independent_async_callables_make_the_graph_parallel(
        self, registry
    ) -> None:
        async def one() -> int:
            return 1

        async def two() -> int:
            return 2

        registry.register_context(LEAF, "one", one)
        assert registry.graph(LEAF).parallel is False

        registry.register_context(LEAF, "two", two)
        assert registry.graph(LEAF).parallel is True

    def test_an_async_chain_stays_serial(self, registry) -> None:
        async def one() -> int:
            return 1

        async def two(one: int) -> int:
            return one + 1

        registry.register_context(LEAF, "one", one)
        registry.register_context(LEAF, "two", two)

        assert registry.graph(LEAF).parallel is False

    def test_an_empty_run_order_has_no_layer(self) -> None:
        graph = compile_graph(RunOrder((), guarded=False), current_resolver())

        assert graph.layers == ()
        assert graph.parallel is False

    def test_a_graph_is_current_for_the_resolver_it_read_alone(self) -> None:
        held = DependencyResolver()
        graph = compile_graph(RunOrder((), guarded=False), held)

        assert graph.current(held) is True
        assert graph.current(DependencyResolver()) is False
        held.register_dependency("graph_moved", lambda: 1)
        assert graph.current(held) is False

    def test_the_graph_is_built_once_per_registry_version(self, registry) -> None:
        registry.register_context(LEAF, "a", lambda: 1)
        first = registry.graph(LEAF)

        assert registry.graph(LEAF) is first

        registry.register_context(LEAF, "b", lambda: 2)
        assert registry.graph(LEAF) is not first


def _selected_steps(
    registry, reads: frozenset[str], file_path: Path
) -> list[tuple[int, str | None]]:
    steps = registry.graph(file_path).steps
    chosen = registry.selected(file_path, ContextReads(keys=reads))
    indices = range(len(steps)) if chosen is None else sorted(chosen)
    return [(steps[index].group, steps[index].key) for index in indices]


def _selected_keys(registry, reads: frozenset[str]) -> set[str | None]:
    return {key for _group, key in _selected_steps(registry, reads, MODAL)}


class TestSelection:
    """A zone of a routed page runs the writers of the names it reads."""

    @pytest.mark.parametrize(
        ("declared", "expected"),
        [
            pytest.param(
                ((ROOT, "title", "r", True), (LEAF, "title", "l", False)),
                [(0, "title"), (-1, "title")],
                id="every-keyed-writer",
            ),
            pytest.param(
                ((ROOT, "title", "r", True), (MID, None, {"title": "m"}, True)),
                [(0, "title")],
                id="ancestor-keyless-left-out-of-a-taken-key",
            ),
            pytest.param(
                ((ROOT, None, {"title": "r"}, True), (LEAF, "other", "l", False)),
                [(0, None)],
                id="ancestor-keyless-for-a-free-name",
            ),
            pytest.param(
                ((LEAF, "title", "l", True), (LEAF, None, {"title": "x"}, False)),
                [(-1, "title")],
                id="own-keyless-shielded-by-an-inheritable-key",
            ),
            pytest.param(
                ((LEAF, None, {"title": "x"}, False), (LEAF, "title", "l", False)),
                [(-1, "title")],
                id="own-keyless-before-the-key",
            ),
            pytest.param(
                ((ROOT, "title", "r", True), (LEAF, None, {"title": "x"}, False)),
                [(0, "title"), (-1, None)],
                id="own-keyless-over-an-ancestor-key",
            ),
        ],
    )
    def test_the_writers_of_a_read_key(
        self,
        registry,
        declared: tuple[Declared, ...],
        expected: list[tuple[int, str | None]],
    ) -> None:
        declare(registry, (*declared, (LEAF, "unread", "u", False)))

        assert _selected_steps(registry, frozenset({"title"}), LEAF) == expected

    def test_a_key_read_by_its_own_callable_pulls_the_outer_one(self, registry) -> None:
        registry.register_context(ROOT, "rows", lambda: [1], inherit_context=True)
        registry.register_context(LEAF, "rows", lambda rows: [*rows, 2])
        registry.register_context(LEAF, "unread", lambda: 0)

        assert _selected_steps(registry, frozenset({"rows"}), LEAF) == [
            (0, "rows"),
            (-1, "rows"),
        ]

    def test_a_serialized_value_an_outer_file_took_is_not_selected(
        self, registry
    ) -> None:
        registry.register_context(ROOT, "brand", returning("r"), inherit_context=True)
        registry.register_context(
            MID, "brand", returning("m"), inherit_context=True, serialize=True
        )
        registry.register_context(LEAF, "unread", returning("u"))

        assert _selected_steps(registry, frozenset(), LEAF) == []


class TestInterceptSelection:
    """A zone of an intercept runs what it reads of the target line, never more."""

    @pytest.mark.parametrize(
        ("reads", "expected"),
        [
            pytest.param(frozenset(), {"gate", "flag"}, id="nothing-read"),
            pytest.param(frozenset({"title"}), {"gate", "flag", "title"}, id="target"),
            pytest.param(
                frozenset({"payload"}),
                {"gate", "flag", "payload"},
                id="serialized-target-key-read",
            ),
            pytest.param(frozenset({"lane"}), {"gate", "flag", "lane"}, id="carrier"),
            pytest.param(frozenset({"lanes"}), {"gate", "flag", "lanes"}, id="own"),
        ],
    )
    def test_the_start_holds_the_guards_and_the_own_serialized_steps(
        self, registry, reads: frozenset[str], expected: set[str]
    ) -> None:
        registry.register_context(TARGET, "title", returning("t"))
        registry.register_context(TARGET, "payload", returning("p"), serialize=True)
        registry.register_context(TARGET, "gate", returning("g"), guard=True)
        registry.register_context(CARRIER, "lane", returning("c"), inherit_context=True)
        registry.register_context(MODAL, "flag", returning("f"), serialize=True)
        registry.register_context(MODAL, "lanes", returning("l"))
        serve_modal()

        assert _selected_keys(registry, reads) == expected

    @pytest.mark.parametrize(
        ("declared", "expected"),
        [
            pytest.param(
                ((TARGET, None, {"title": "t"}, False),),
                {None},
                id="target-keyless-for-a-free-name",
            ),
            pytest.param(
                ((TARGET, None, {"title": "t"}, False), (CARRIER, "title", "c", True)),
                {None, "title"},
                id="carrier-key-decided-by-the-target-keyless",
            ),
            pytest.param(
                ((TARGET, "title", "t", False), (MODAL, None, {"title": "m"}, False)),
                {"title", None},
                id="own-keyless-over-a-target-key",
            ),
            pytest.param(
                ((TARGET, "title", "t", True), (TARGET, None, {"title": "x"}, False)),
                {"title"},
                id="shielded-target-keyless-left-out",
            ),
        ],
    )
    def test_the_writers_of_a_read_key(
        self, registry, declared: tuple[Declared, ...], expected: set[str | None]
    ) -> None:
        declare(registry, declared)
        serve_modal()

        assert _selected_keys(registry, frozenset({"title"})) == expected
