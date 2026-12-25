import functools
import importlib.util
import sys
import textwrap
from pathlib import Path

import pytest

from next.assets import AssetCollector
from next.caches import BoundedCache
from next.components import (
    ComponentContextCycleError,
    ComponentContextManager,
    ComponentContextRegistry,
    ComponentInfo,
    ContextFunction,
    component,
    render_component,
)
from next.deps import Depends
from next.errors import AsyncCallableError
from next.pages.loaders import load_page_module
from next.testing import NextClient, envelope_of
from tests.support import (
    assert_bounded_by_insert_age,
    attribution,
    bound_dependency,
    handler_declared_here,
    record_path_calls,
    routed,
    write_page,
)
from tests.support.access import COMPONENTS
from tests.support.components import (
    build_composite_component,
    render_with,
    write_component,
)


# The package name `context` is the decorator, so the module comes from `sys.modules`.
_CONTEXT_MODULE = sys.modules["next.components.context"]


class TestComponentContextManager:
    """Tests for ComponentContextManager."""

    def test_component_context_injected_on_render(self, tmp_path: Path) -> None:
        """A component with registered context gets it injected into its render."""
        (tmp_path / "comp").mkdir()
        (tmp_path / "comp" / "component.djx").write_text("<span>{{ injected }}</span>")
        (tmp_path / "comp" / "component.py").write_text("# empty\n")
        component._registry.register(
            tmp_path / "comp" / "component.py",
            None,
            lambda: {"injected": "from_context"},
        )
        info = ComponentInfo(
            name="comp",
            scope_root=tmp_path,
            scope_relative="",
            template_path=tmp_path / "comp" / "component.djx",
            module_path=tmp_path / "comp" / "component.py",
            is_simple=False,
        )
        html = render_component(info, {})
        assert "from_context" in html

    def test_component_context_keyed_injected_on_render(self, tmp_path: Path) -> None:
        """Keyed context is injected as context_data[key]."""
        (tmp_path / "k").mkdir()
        (tmp_path / "k" / "component.djx").write_text("<span>{{ count }}</span>")
        (tmp_path / "k" / "component.py").write_text("# empty\n")
        component._registry.register(
            tmp_path / "k" / "component.py", "count", lambda: 42
        )
        info = ComponentInfo(
            name="k",
            scope_root=tmp_path,
            scope_relative="",
            template_path=tmp_path / "k" / "component.djx",
            module_path=tmp_path / "k" / "component.py",
            is_simple=False,
        )
        html = render_component(info, {})
        assert "42" in html

    def test_register_and_get_registry(self) -> None:
        """Context can be registered for a path and retrieved."""
        path = Path("/fake/app/pages/_components/stats/component.py")

        def my_context(request: object) -> dict:
            return {"count": 1}

        component._registry.register(path, "data", my_context)
        funcs = component.get_functions(path)
        assert any(cf.key == "data" for cf in funcs)
        func = next(cf.func for cf in funcs if cf.key == "data")
        assert func(None) == {"count": 1}

    def test_register_reserved_di_key_raises(self) -> None:
        """Cannot use names reserved for resolve_dependencies."""
        path = Path("/fake/app/pages/_components/x/component.py")
        with pytest.raises(ValueError, match="reserved for dependency injection"):
            component._registry.register(path, "request", lambda: None)

    def test_register_duplicate_key_raises(self) -> None:
        """Same context key cannot be registered twice for one component.py."""
        path = Path("/fake/app/pages/_components/y/component.py")

        def f1() -> int:
            return 1

        def f2() -> int:
            return 2

        component._registry.register(path, "slot", f1)
        with pytest.raises(ValueError, match="Duplicate component context"):
            component._registry.register(path, "slot", f2)

    def test_register_same_callable_twice_ok(self) -> None:
        """Re-registering the same function does not raise."""
        path = Path("/fake/app/pages/_components/z/component.py")

        def stable() -> int:
            return 1

        component._registry.register(path, "x", stable)
        component._registry.register(path, "x", stable)


class TestComponentContextRegistryInternals:
    """Duplicate unkeyed, _is_same_function edge cases, __len__."""

    def test_duplicate_unkeyed_raises(self, tmp_path: Path) -> None:
        """Second different unkeyed registration raises with unkeyed message."""
        reg = ComponentContextRegistry()
        p = (tmp_path / "comp" / "component.py").resolve()
        p.parent.mkdir(parents=True)

        def first() -> dict[str, int]:
            return {"a": 1}

        def second() -> dict[str, int]:
            return {"b": 2}

        reg.register(p, None, first)
        with pytest.raises(ValueError, match="unkeyed"):
            reg.register(p, None, second)

    def test_len_counts_all_keys(self, tmp_path: Path) -> None:
        """__len__ sums registrations per component path."""
        reg = ComponentContextRegistry()
        p = (tmp_path / "c" / "component.py").resolve()
        p.parent.mkdir(parents=True)
        assert len(reg) == 0

        def fx() -> int:
            return 1

        def fy() -> int:
            return 2

        reg.register(p, "x", fx)
        reg.register(p, "y", fy)
        assert len(reg) == 2

    def test_same_name_from_another_file_is_a_duplicate(self, tmp_path: Path) -> None:
        """Two callables sharing a name but not a file are different functions."""
        reg = ComponentContextRegistry()
        p = (tmp_path / "d" / "component.py").resolve()
        p.parent.mkdir(parents=True)

        def local() -> int:
            return 1

        local.__name__ = handler_declared_here.__name__

        reg.register(p, "slot", local)
        with pytest.raises(ValueError, match="Duplicate"):
            reg.register(p, "slot", handler_declared_here)

    def test_unattributable_callable_is_a_duplicate(self, tmp_path: Path) -> None:
        """A callable with no declaring file can never match the registered one."""
        reg = ComponentContextRegistry()
        p = (tmp_path / "e" / "component.py").resolve()
        p.parent.mkdir(parents=True)

        def local() -> int:
            return 1

        local.__name__ = "len"

        reg.register(p, "slot", local)
        with pytest.raises(ValueError, match="Duplicate"):
            reg.register(p, "slot", len)

    def test_is_same_function_true_same_file_same_name(self, tmp_path: Path) -> None:
        """An identical name and source file counts as the same function."""

        def h() -> int:
            return 7

        reg = ComponentContextRegistry()
        p = (tmp_path / "f" / "component.py").resolve()
        p.parent.mkdir(parents=True)
        reg.register(p, "x", h)
        reg.register(p, "x", h)

    def test_equivalent_partial_reregisters_without_raising(
        self, tmp_path: Path
    ) -> None:
        """A re-executed module rebuilds its partial, which is not a duplicate."""
        reg = ComponentContextRegistry()
        p = (tmp_path / "g" / "component.py").resolve()
        p.parent.mkdir(parents=True)

        def bound(value: int) -> dict[str, int]:
            return {"value": value}

        reg.register(p, "slot", functools.partial(bound, 1))
        reg.register(p, "slot", functools.partial(bound, 1))

        assert len(reg) == 1


class TestComponentContextManagerAttribution:
    """How ComponentContextManager attributes a decorated callable to a file."""

    def test_context_decorator_registers_declaring_test_module(self) -> None:
        """A callable declared here registers under this test module."""
        mgr = ComponentContextManager()

        @mgr.context("here")
        def get_here() -> int:
            return 1

        funcs = mgr.get_functions(Path(__file__))
        assert len(funcs) == 1
        assert funcs[0].func is get_here
        assert mgr._registry.misattributed() == ()

    def test_helper_from_another_module_is_recorded_once(self) -> None:
        """Decorating an imported helper records the pair of files it spans."""
        mgr = ComponentContextManager()

        mgr.context("greeting")(handler_declared_here)
        mgr.context("greeting_again")(handler_declared_here)

        records = mgr._registry.misattributed()
        assert [(r.registered_from, r.declared_in, r.name) for r in records] == [
            (
                Path(__file__),
                Path(attribution.__file__).resolve(),
                "handler_declared_here",
            )
        ]

    def test_context_decorator_without_key_registers_caller(
        self, tmp_path: Path
    ) -> None:
        """@mgr.context on a function registers unkeyed context at its own file."""
        script = tmp_path / "comp" / "component.py"
        script.parent.mkdir(parents=True)
        script.write_text(
            textwrap.dedent(
                """
                from next.components import ComponentContextManager
                mgr = ComponentContextManager()

                @mgr.context
                def ctx():
                    return {"v": 1}
                """
            ).lstrip()
        )
        spec = importlib.util.spec_from_file_location("dyn_comp_ctx", script)
        assert spec is not None
        assert spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        mgr = mod.mgr
        funcs = mgr.get_functions(script.resolve())
        assert len(funcs) == 1
        assert funcs[0].key is None

    def test_context_decorator_with_string_key_registers(self, tmp_path: Path) -> None:
        """@mgr.context('key') registers a keyed context for the component module."""
        script = tmp_path / "keyed" / "component.py"
        script.parent.mkdir(parents=True)
        script.write_text(
            textwrap.dedent(
                """
                from next.components import ComponentContextManager
                mgr = ComponentContextManager()

                @mgr.context("slot")
                def get_slot():
                    return 99
                """
            ).lstrip()
        )
        spec = importlib.util.spec_from_file_location("dyn_keyed_ctx", script)
        assert spec is not None
        assert spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        mgr = mod.mgr
        funcs = mgr.get_functions(script.resolve())
        assert len(funcs) == 1
        assert funcs[0].key == "slot"


class TestContextFunctionSerialize:
    """ContextFunction.serialize controls JavaScript context exposure."""

    def test_serialize_true_field_stored(self) -> None:
        """The serialize flag is preserved when set true."""
        fn = ContextFunction(func=dict, key=None, serialize=True)
        assert fn.serialize is True

    def test_serialize_false_field_stored(self) -> None:
        """The serialize flag is preserved when set false."""
        fn = ContextFunction(func=dict, key=None, serialize=False)
        assert fn.serialize is False

    def test_serialize_defaults_to_false(self) -> None:
        """When omitted, serialize defaults to False."""
        fn = ContextFunction(func=dict, key=None)
        assert fn.serialize is False


class TestComponentContextRegistrySerialize:
    """ComponentContextRegistry propagates serialize through register."""

    def test_register_stores_serialize_true(self, tmp_path: Path) -> None:
        """A function registered with serialize=True has the flag set."""
        reg = ComponentContextRegistry()
        path = (tmp_path / "component.py").resolve()
        path.parent.mkdir(parents=True, exist_ok=True)

        def get_val() -> str:
            return "v"

        reg.register(path, "key", get_val, serialize=True)
        (fn,) = reg.get_functions(path)
        assert fn.serialize is True

    def test_register_default_serialize_false(self, tmp_path: Path) -> None:
        """When serialize is not passed it defaults to False on the stored function."""
        reg = ComponentContextRegistry()
        path = (tmp_path / "component.py").resolve()
        path.parent.mkdir(parents=True, exist_ok=True)

        def get_val() -> str:
            return "v"

        reg.register(path, "key", get_val)
        (fn,) = reg.get_functions(path)
        assert fn.serialize is False


class TestComponentContextSerialize:
    """A render hands a `serialize=True` context to the `AssetCollector` it carries."""

    def test_keyed_serialize_populates_collector(self, tmp_path: Path) -> None:
        """A keyed context function with serialize=True writes to the collector."""
        mgr, info, module_path = build_composite_component(tmp_path)

        def get_theme() -> str:
            return "dark"

        mgr._registry.register(module_path, "theme", get_theme, serialize=True)

        collector = AssetCollector()
        context_data: dict = {"_asset_collector": collector}
        render_with(mgr, info, context_data)

        assert collector.js_context()["theme"] == "dark"

    def test_dict_merge_serialize_populates_collector(self, tmp_path: Path) -> None:
        """An unkeyed context function with serialize=True writes all keys to collector."""
        mgr, info, module_path = build_composite_component(tmp_path)

        def get_meta() -> dict:
            return {"env": "prod", "version": "1"}

        mgr._registry.register(module_path, None, get_meta, serialize=True)

        collector = AssetCollector()
        context_data: dict = {"_asset_collector": collector}
        render_with(mgr, info, context_data)

        assert collector.js_context()["env"] == "prod"
        assert collector.js_context()["version"] == "1"

    def test_serialize_false_does_not_populate_collector(self, tmp_path: Path) -> None:
        """A context function without serialize=True does not touch the collector."""
        mgr, info, module_path = build_composite_component(tmp_path)

        def get_val() -> str:
            return "value"

        mgr._registry.register(module_path, "key", get_val, serialize=False)

        collector = AssetCollector()
        context_data: dict = {"_asset_collector": collector}
        render_with(mgr, info, context_data)

        assert collector.js_context() == {}

    def test_serialize_without_collector_still_renders_the_value(
        self, tmp_path: Path
    ) -> None:
        """With no `_asset_collector` in the context the key still renders."""
        mgr, info, module_path = build_composite_component(
            tmp_path, template="<i>{{ key }}</i>"
        )

        def get_val() -> str:
            return "value"

        mgr._registry.register(module_path, "key", get_val, serialize=True)

        assert render_with(mgr, info, {}) == "<i>value</i>"


class TestComponentContextSerializerOverride:
    """`@component.context(serializer=...)` routes one key through a custom encoder."""

    class _MarkerSerializer:
        """Tracks which values were dumped through the override."""

        def __init__(self) -> None:
            self.calls: list[object] = []

        def dumps(self, value: object) -> str:
            self.calls.append(value)
            return f'"marker:{value}"'

    def test_keyed_override_recorded_on_collector(self, tmp_path: Path) -> None:
        """A keyed context with `serializer=` records the override on the collector."""
        mgr, info, module_path = build_composite_component(tmp_path)
        marker = self._MarkerSerializer()
        mgr._registry.register(
            module_path, "feed", lambda: "payload", serialize=True, serializer=marker
        )

        collector = AssetCollector()
        context_data: dict = {"_asset_collector": collector}
        render_with(mgr, info, context_data)

        assert collector.js_context_serializers() == {"feed": marker}
        assert marker.calls == ["payload"]

    def test_dict_merge_override_applies_to_each_key(self, tmp_path: Path) -> None:
        """An unkeyed context with `serializer=` records the override per merged key."""
        mgr, info, module_path = build_composite_component(tmp_path)
        marker = self._MarkerSerializer()
        mgr._registry.register(
            module_path,
            None,
            lambda: {"a": 1, "b": 2},
            serialize=True,
            serializer=marker,
        )

        collector = AssetCollector()
        context_data: dict = {"_asset_collector": collector}
        render_with(mgr, info, context_data)

        assert collector.js_context_serializers() == {"a": marker, "b": marker}

    def test_no_serializer_keeps_collector_map_empty(self, tmp_path: Path) -> None:
        """Without `serializer=` the override map on the collector stays empty."""
        mgr, info, module_path = build_composite_component(tmp_path)
        mgr._registry.register(module_path, "k", lambda: "v", serialize=True)

        collector = AssetCollector()
        context_data: dict = {"_asset_collector": collector}
        render_with(mgr, info, context_data)

        assert collector.js_context_serializers() == {}


class TestComponentContextRegistryLookupCache:
    """Tests for the version-keyed `get_functions` memo."""

    def test_repeated_lookup_does_not_resolve_again(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A warm lookup returns the same tuple without touching the filesystem."""
        reg = ComponentContextRegistry()
        module_path = tmp_path / "component.py"

        def provide() -> int:
            return 1

        reg.register(module_path, "n", provide)
        first = reg.get_functions(module_path)
        seen = record_path_calls(monkeypatch, "resolve")
        second = reg.get_functions(module_path)
        assert [entry.func for entry in first] == [provide]
        assert second == first
        assert seen == []

    def test_empty_result_is_cached_and_invalidated_by_registration(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """An empty result is cached too, until a registration moves the version."""
        reg = ComponentContextRegistry()
        module_path = tmp_path / "component.py"
        assert reg.get_functions(module_path) == ()
        seen = record_path_calls(monkeypatch, "resolve")
        assert reg.get_functions(module_path) == ()
        assert seen == []
        monkeypatch.undo()

        def provide() -> int:
            return 1

        reg.register(module_path, "n", provide)
        assert [entry.func for entry in reg.get_functions(module_path)] == [provide]

    def test_registration_during_warm_cache_is_visible(self, tmp_path: Path) -> None:
        """A second function registered after a warm lookup joins the next result."""
        reg = ComponentContextRegistry()
        module_path = tmp_path / "component.py"

        def first() -> int:
            return 1

        def second() -> int:
            return 2

        reg.register(module_path, "a", first)
        assert [entry.func for entry in reg.get_functions(module_path)] == [first]
        reg.register(module_path, "b", second)
        assert [entry.func for entry in reg.get_functions(module_path)] == [
            first,
            second,
        ]

    def test_manager_passes_lookups_through(self, tmp_path: Path) -> None:
        """The manager façade returns the registry tuple unchanged."""
        mgr = ComponentContextManager()
        module_path = tmp_path / "component.py"

        def provide() -> int:
            return 1

        mgr._registry.register(module_path, "n", provide)
        assert mgr.get_functions(module_path) == mgr._registry.get_functions(
            module_path
        )

    def test_unregister_drops_the_path_and_invalidates_the_memo(
        self, tmp_path: Path
    ) -> None:
        """Removing a path bumps the version so the warm memo cannot serve it."""
        reg = ComponentContextRegistry()
        module_path = tmp_path / "component.py"

        def provide() -> int:
            return 1

        reg.register(module_path, "n", provide)
        assert [entry.func for entry in reg.get_functions(module_path)] == [provide]
        reg.unregister(module_path)
        assert reg.get_functions(module_path) == ()
        assert len(reg) == 0

    def test_unregister_of_an_unknown_path_leaves_the_version_alone(
        self, tmp_path: Path
    ) -> None:
        """Nothing moved, so the memo of every other path survives."""
        reg = ComponentContextRegistry()
        module_path = tmp_path / "component.py"

        def provide() -> int:
            return 1

        reg.register(module_path, "n", provide)
        warm = reg.get_functions(module_path)
        version = reg.version
        reg.unregister(tmp_path / "other" / "component.py")
        assert reg.version == version
        assert reg.get_functions(module_path) is warm

    def test_identical_reregistration_keeps_the_memo(self, tmp_path: Path) -> None:
        """Re-registering the same callable moves nothing, so the memo stands."""
        reg = ComponentContextRegistry()
        module_path = tmp_path / "component.py"

        def provide() -> int:
            return 1

        reg.register(module_path, "n", provide)
        warm = reg.get_functions(module_path)
        version = reg.version
        reg.register(module_path, "n", provide)
        assert reg.version == version
        assert reg.get_functions(module_path) is warm

    def test_reregistration_with_new_flags_invalidates_the_memo(
        self, tmp_path: Path
    ) -> None:
        """A changed `serialize` flag is a different entry, so the memo rebuilds."""
        reg = ComponentContextRegistry()
        module_path = tmp_path / "component.py"

        def provide() -> int:
            return 1

        reg.register(module_path, "n", provide)
        warm = reg.get_functions(module_path)
        reg.register(module_path, "n", provide, serialize=True)
        rebuilt = reg.get_functions(module_path)
        assert rebuilt is not warm
        assert [entry.serialize for entry in rebuilt] == [True]


class TestComponentContextRegistryLookupBound:
    """The lookup memo is bounded and keyed on the resolved path."""

    def test_the_memo_holds_the_paths_looked_up_last(self, tmp_path: Path) -> None:
        """A full memo drops its oldest insert and a warm lookup reorders nothing."""
        reg = ComponentContextRegistry()

        def install(bound: int) -> tuple[BoundedCache, ...]:
            reg._lookup_cache = BoundedCache(bound)
            return (reg._lookup_cache,)

        assert_bounded_by_insert_age(
            install,
            reg.get_functions,
            [tmp_path / name / "component.py" for name in ("a", "b", "c")],
        )

    def test_two_spellings_of_one_file_answer_the_same_functions(
        self, tmp_path: Path
    ) -> None:
        """A relative-looking spelling reads the entry the resolved path registered."""
        reg = ComponentContextRegistry()
        module_path = tmp_path / "component.py"
        (tmp_path / "sub").mkdir()
        spelled = tmp_path / "sub" / ".." / "component.py"

        def provide() -> int:
            return 1

        reg.register(module_path, "n", provide)

        assert reg.get_functions(spelled) == reg.get_functions(module_path)
        assert list(reg._lookup_cache) == [spelled, module_path]

    def test_a_symlinked_spelling_answers_what_the_real_file_answers(
        self, tmp_path: Path
    ) -> None:
        """A symlink to a component folder reads through to the registered file."""
        reg = ComponentContextRegistry()
        real_dir = tmp_path / "real"
        real_dir.mkdir()
        module_path = real_dir / "component.py"
        module_path.write_text("# empty\n")
        link_dir = tmp_path / "link"
        link_dir.symlink_to(real_dir, target_is_directory=True)

        def provide() -> int:
            return 1

        reg.register(module_path, "n", provide)

        assert [
            entry.func for entry in reg.get_functions(link_dir / "component.py")
        ] == [provide]
        assert list(reg._lookup_cache) == [link_dir / "component.py"]


class TestComponentContextColour:
    """An async `@component.context` registers with its colour, a generator never."""

    def test_a_coroutine_function_registers_as_async(self) -> None:
        manager = ComponentContextManager()

        async def greeting() -> str:
            return "hi"

        manager.context("greeting")(greeting)
        ((entry,),) = manager.registry.registered().values()
        assert entry.is_async is True

    def test_a_sync_function_registers_as_sync(self) -> None:
        manager = ComponentContextManager()

        def greeting() -> str:
            return "hi"

        manager.context("greeting")(greeting)
        ((entry,),) = manager.registry.registered().values()
        assert entry.is_async is False

    def test_an_async_generator_is_refused(self) -> None:
        manager = ComponentContextManager()

        async def greeting():
            yield "hi"

        with pytest.raises(AsyncCallableError, match="is an async generator"):
            manager.context("greeting")(greeting)
        assert len(manager.registry) == 0

    def test_the_lookup_says_whether_any_function_is_async(
        self, tmp_path: Path
    ) -> None:
        manager = ComponentContextManager()
        module_path = tmp_path / "component.py"

        async def later() -> str:
            return "later"

        manager.registry.register(module_path, "first", lambda: "first")
        found = manager.lookup(module_path)
        assert (len(found.functions), found.awaiting) == (1, False)
        manager.registry.register(module_path, "later", later)
        found = manager.lookup(module_path)
        assert (len(found.functions), found.awaiting) == (2, True)
        assert manager.get_functions(module_path) is found.functions


def _total(rows) -> int:
    return len(rows)


def _spreading_total(rows) -> dict[str, object]:
    return {"total": len(rows), "rows": "spread"}


_NAMED_TOTAL = Depends("component_total")
_ROWS = ("rows", lambda: [1, 2])


@pytest.mark.usefixtures("framework_providers")
class TestDependencyOrder:
    """A component runs its functions by the rule a page runs its callables by."""

    @pytest.mark.parametrize(
        ("functions", "order", "html"),
        [
            pytest.param((("total", _total), _ROWS), ["rows", "total"], "2", id="name"),
            pytest.param(
                (("total", _total), (None, lambda: {"rows": [1]})),
                [None, "total"],
                "1",
                id="keyless-first",
            ),
            pytest.param(
                (_ROWS, (None, _spreading_total)), ["rows", None], "2", id="keyless"
            ),
            pytest.param(
                (("total", lambda: "b"), ("other", lambda: "a")),
                ["total", "other"],
                "b",
                id="as-declared",
            ),
        ],
    )
    def test_a_function_runs_after_what_it_reads(
        self, tmp_path: Path, functions, order: list[str | None], html: str
    ) -> None:
        mgr, info, module_path = build_composite_component(
            tmp_path, template="{{ total }}"
        )
        for key, func in functions:
            mgr.registry.register(module_path, key, func)

        assert [entry.key for entry in mgr.get_functions(module_path)] == order
        assert render_with(mgr, info, {}) == html

    def test_the_order_follows_the_binding_of_a_dependency(
        self, tmp_path: Path
    ) -> None:
        def total(value=_NAMED_TOTAL) -> int:
            return value

        mgr, _info, module_path = build_composite_component(tmp_path)
        mgr.registry.register(module_path, "total", total)
        mgr.registry.register(module_path, *_ROWS)

        with bound_dependency("component_total", lambda: 0):
            loose = [entry.key for entry in mgr.get_functions(module_path)]
            with bound_dependency("component_total", _total):
                bound = [entry.key for entry in mgr.get_functions(module_path)]

        assert (loose, bound) == (["total", "rows"], ["rows", "total"])

    def test_a_circle_is_refused_where_it_runs(self, tmp_path: Path) -> None:
        mgr, info, module_path = build_composite_component(tmp_path)
        mgr.registry.register(module_path, "rows", lambda total=0: total)
        mgr.registry.register(module_path, "total", lambda rows=(): len(rows))

        assert mgr.lookup(module_path).cycle == ("rows", "total", "rows")
        with pytest.raises(
            ComponentContextCycleError, match="rows -> total -> rows"
        ) as met:
            render_with(mgr, info, {})
        assert met.value.cycle == ["rows", "total", "rows"]
        assert met.value.file_path == module_path


@pytest.mark.usefixtures("framework_providers")
class TestKeyedOverKeyless:
    """A keyed function owns its name in the template and on the client."""

    @pytest.mark.parametrize("first", ["keyed", "keyless"])
    @pytest.mark.parametrize(
        ("serialize", "published"),
        [(True, {"title": "keyed", "more": 1}), (False, {"more": 1})],
        ids=["serialized", "plain"],
    )
    @pytest.mark.parametrize("reads", [False, True], ids=["apart", "reading"])
    def test_a_keyless_function_never_takes_the_name(
        self,
        tmp_path: Path,
        published: dict[str, object],
        first: str,
        *,
        serialize: bool,
        reads: bool,
    ) -> None:
        def spread(title="") -> dict[str, object]:
            return {"title": "keyless", "more": 1}

        keyless = spread if reads else (lambda: {"title": "keyless", "more": 1})
        mgr, info, module_path = build_composite_component(tmp_path)
        declared = [("title", lambda: "keyed", serialize), (None, keyless, True)]
        for key, func, flag in declared if first == "keyed" else declared[::-1]:
            mgr.registry.register(module_path, key, func, serialize=flag)
        collector = AssetCollector()

        html = render_with(mgr, info, {"_asset_collector": collector})

        assert html == "<div>keyed</div>"
        assert collector.js_context() == published


_OWN_KEY_PAGE = """
from next.pages import context, page

page.public()


@context("rows")
def rows() -> list[int]:
    return [1]


@context("unread")
def unread() -> int:
    raise LookupError
"""
_OWN_KEY_COMPONENT = """
from next.components import component


@component.context
def spread(rows) -> dict[str, int]:
    return {"first": rows[0]}


@component.context("total")
def total(rows, first) -> int:
    return len(rows) * first


@component.context("rows")
def rows(rows) -> list[int]:
    return [*rows, 2]
"""


class TestPageValueOfAnOwnKey:
    """A function reading its own key takes the page value of that key."""

    def test_a_zone_runs_the_page_callable_it_reads(self, tmp_path: Path) -> None:
        root = tmp_path / "pages"
        body = '{% zone "list" %}{% component "card" %}{% endzone %}'
        load_page_module(write_page(root, "own", _OWN_KEY_PAGE, body=body))
        write_component(
            root, "card", module=_OWN_KEY_COMPONENT, body="{{ total }}", loading=None
        )

        with routed(root, COMPONENT_BACKENDS=COMPONENTS):
            response = NextClient().get_zones("/own/", "list")

        (morph,) = [op for op in envelope_of(response).ops if op["op"] == "morph"]
        assert ">2<" in morph["html"]
