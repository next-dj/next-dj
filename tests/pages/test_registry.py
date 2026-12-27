import contextlib
import functools
import sys
from collections.abc import Callable
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from django.core.exceptions import ImproperlyConfigured
from django.http import HttpRequest

import next.pages.registry as registry_module
from next.assets import AssetCollector
from next.deps import ContextReads, DependencyResolver, Depends, current_resolver
from next.errors import AsyncCallableError
from next.intercept import Intercept, intercepts
from next.introspect import loading
from next.pages import Context, Page, PageContextCycleError, PageContextShapeError, page
from next.pages.context import ContextByDefaultProvider
from next.pages.graph import blaming
from next.pages.loaders import load_page_module
from next.pages.registry import ContextBinding, PageContextEntry, PageContextRegistry
from next.serializers import DjangoJsonSerializer
from next.urls import DUrl
from tests.support import bound_dependency, inspect_parameter, record_path_calls
from tests.support.graphs import (
    CARRIER,
    HOST,
    LINE,
    MODAL,
    SECTION,
    TARGET,
    TOP,
    Declared,
    declare,
    failing,
    returning,
    serve_modal,
)


_ROOT = Path("/line/page.py")
_MIDDLE = Path("/line/mid/page.py")
_LEAF = Path("/line/mid/leaf/page.py")

_READS_ROWS = Context("rows")
_READS_THROUGH_FACTORY = Depends(lambda rows: rows and len(rows))
_READS_THROUGH_NAME = Depends("graph_total")

_OWN_SERIALIZER = DjangoJsonSerializer()
_SPREAD_SERIALIZER = DjangoJsonSerializer()


class TestPageContextRegistry:
    """``PageContextRegistry`` storing and collecting ``@context`` functions."""

    def test_init(self, context_manager) -> None:
        """A fresh registry holds no entries."""
        assert context_manager._context_registry == {}

    @pytest.mark.parametrize(
        ("key", "func_return", "expected_result"),
        [
            ("test_key", lambda: "test_value", {"test_key": "test_value"}),
            (
                None,
                lambda: {"key1": "value1", "key2": "value2"},
                {"key1": "value1", "key2": "value2"},
            ),
        ],
        ids=["keyed", "dict_merge"],
    )
    def test_register_and_collect_context(
        self, context_manager, test_file_path, key, func_return, expected_result
    ) -> None:
        """A keyed function fills its key, a keyless one merges its dict."""
        context_manager.register_context(test_file_path, key, func_return)

        assert test_file_path in context_manager._context_registry
        assert key in context_manager._context_registry[test_file_path]
        assert context_manager._context_registry[test_file_path][key] == (
            PageContextEntry(func=func_return, inherit_context=False, serialize=False)
        )

        result = context_manager.collect_context(test_file_path)
        assert result.context_data == expected_result
        assert result.js_context == {}

    def test_collect_context_multiple_functions(
        self, context_manager, test_file_path
    ) -> None:
        """Keyed and keyless functions on one file merge into a single mapping."""

        def func1() -> str:
            return "value1"

        def func2():
            return {"key2": "value2", "key3": "value3"}

        context_manager.register_context(test_file_path, "key1", func1)
        context_manager.register_context(test_file_path, None, func2)

        result = context_manager.collect_context(test_file_path)

        assert result.context_data == {
            "key1": "value1",
            "key2": "value2",
            "key3": "value3",
        }

    def test_collect_context_second_function_gets_first_via_param_name(
        self, context_manager, test_file_path
    ) -> None:
        """Second @context("key") can access first key via Context()."""
        context_manager.register_context(
            test_file_path, "custom_context_var", lambda: "12345"
        )

        def landing(custom_context_var: str = Context()) -> dict[str, str]:
            return {"title": "Landing", "custom_context_var": custom_context_var}

        context_manager.register_context(test_file_path, "landing", landing)

        result = context_manager.collect_context(test_file_path)

        assert result.context_data["custom_context_var"] == "12345"
        assert result.context_data["landing"] == {
            "title": "Landing",
            "custom_context_var": "12345",
        }

    def test_collect_context_second_function_gets_value_by_param_name(
        self, context_manager, test_file_path
    ) -> None:
        """ContextByNameProvider injects context_data value when param name matches key."""
        context_manager.register_context(
            test_file_path, "by_name_key", lambda: "injected-by-name"
        )

        def use_key(by_name_key: str) -> dict[str, str]:
            return {"got": by_name_key}

        context_manager.register_context(test_file_path, "use_key", use_key)

        result = context_manager.collect_context(test_file_path)

        assert result.context_data["by_name_key"] == "injected-by-name"
        assert result.context_data["use_key"] == {"got": "injected-by-name"}

    def test_collect_context_no_functions(
        self, context_manager, test_file_path
    ) -> None:
        """A file with no registrations collects an empty context."""
        result = context_manager.collect_context(test_file_path)

        assert result.context_data == {}
        assert result.js_context == {}

    def test_register_context_with_inherit_context(
        self, context_manager, test_file_path
    ) -> None:
        """``inherit_context`` is recorded on the entry at registration time."""

        def test_func() -> str:
            return "inherited_value"

        context_manager.register_context(
            test_file_path, "inherited_key", test_func, inherit_context=True
        )

        assert test_file_path in context_manager._context_registry
        assert "inherited_key" in context_manager._context_registry[test_file_path]
        entry = context_manager._context_registry[test_file_path]["inherited_key"]
        assert entry.func == test_func
        assert entry.inherit_context is True
        assert entry.serialize is False

    def test_collect_inherited_context(self, context_manager, tmp_path) -> None:
        """A child page picks up an inheritable value from the layout above."""
        layout_dir = tmp_path / "layout_dir"
        layout_dir.mkdir()
        layout_file = layout_dir / "layout.djx"
        layout_file.write_text("<html>{% template %}</html>")

        page_file = layout_dir / "page.py"
        page_file.write_text("")

        child_dir = layout_dir / "child"
        child_dir.mkdir()
        child_page_file = child_dir / "page.py"

        def layout_func() -> str:
            return "layout_value"

        context_manager.register_context(
            page_file, "layout_var", layout_func, inherit_context=True
        )

        result = context_manager.collect_context(child_page_file)

        assert "layout_var" in result.context_data
        assert result.context_data["layout_var"] == "layout_value"

    def test_collect_inherited_context_bounded_depth(
        self, context_manager, tmp_path
    ) -> None:
        """The ancestor walk is bounded by `MAX_ANCESTOR_WALK_DEPTH`."""
        deep = tmp_path
        for i in range(70):
            deep = deep / f"d{i}"
            deep.mkdir()
        leaf_page = deep / "page.py"

        result = context_manager.collect_context(leaf_page)
        assert result.context_data == {}

    def test_collect_inherited_context_multiple_levels(
        self, context_manager, tmp_path
    ) -> None:
        """Inheritable values accumulate down every layout level on the way to the page."""
        root_dir = tmp_path / "root"
        root_dir.mkdir()
        root_layout = root_dir / "layout.djx"
        root_layout.write_text("<html>{% template %}</html>")
        root_page = root_dir / "page.py"
        root_page.write_text("")

        sub_dir = root_dir / "sub"
        sub_dir.mkdir()
        sub_layout = sub_dir / "layout.djx"
        sub_layout.write_text("<div>{% template %}</div>")
        sub_page = sub_dir / "page.py"
        sub_page.write_text("")

        child_dir = sub_dir / "child"
        child_dir.mkdir()
        child_page = child_dir / "page.py"

        def root_func() -> str:
            return "root_value"

        def sub_func() -> str:
            return "sub_value"

        context_manager.register_context(
            root_page, "root_var", root_func, inherit_context=True
        )
        context_manager.register_context(
            sub_page, "sub_var", sub_func, inherit_context=True
        )

        result = context_manager.collect_context(child_page)

        assert "root_var" in result.context_data
        assert "sub_var" in result.context_data
        assert result.context_data["root_var"] == "root_value"
        assert result.context_data["sub_var"] == "sub_value"

    def test_collect_inherited_context_no_layout(
        self, context_manager, tmp_path
    ) -> None:
        """With no layout above it a page inherits nothing."""
        page_file = tmp_path / "page.py"
        result = context_manager.collect_context(page_file)
        assert result.context_data == {}

    def test_collect_inherited_context_no_page_py(
        self, context_manager, tmp_path
    ) -> None:
        """A layout directory without ``page.py`` contributes no inherited context."""
        layout_dir = tmp_path / "layout_dir"
        layout_dir.mkdir()
        layout_file = layout_dir / "layout.djx"
        layout_file.write_text("<html>{% template %}</html>")

        child_dir = layout_dir / "child"
        child_dir.mkdir()
        child_page_file = child_dir / "page.py"

        result = context_manager.collect_context(child_page_file)
        assert result.context_data == {}

    def test_collect_inherited_context_without_sibling_layout(
        self, context_manager, tmp_path
    ) -> None:
        """`inherit_context=True` works without a sibling ``layout.djx``."""
        section_dir = tmp_path / "section"
        section_dir.mkdir()
        section_page = section_dir / "page.py"
        section_page.write_text("")

        child_dir = section_dir / "child"
        child_dir.mkdir()
        child_page_file = child_dir / "page.py"

        def inheritable() -> str:
            return "section_value"

        context_manager.register_context(
            section_page, "section_var", inheritable, inherit_context=True
        )

        result = context_manager.collect_context(child_page_file)

        assert "section_var" in result.context_data
        assert result.context_data["section_var"] == "section_value"

    def test_collect_inherited_context_inherit_false(
        self, context_manager, tmp_path
    ) -> None:
        """A value registered without ``inherit_context`` stays in its own directory."""
        layout_dir = tmp_path / "layout_dir"
        layout_dir.mkdir()
        layout_file = layout_dir / "layout.djx"
        layout_file.write_text("<html>{% template %}</html>")

        page_file = layout_dir / "page.py"
        page_file.write_text("")

        child_dir = layout_dir / "child"
        child_dir.mkdir()
        child_page_file = child_dir / "page.py"

        def layout_func() -> str:
            return "layout_value"

        context_manager.register_context(
            page_file, "layout_var", layout_func, inherit_context=False
        )

        result = context_manager.collect_context(child_page_file)

        assert "layout_var" not in result.context_data

    def test_collect_inherited_context_dict_return(
        self, context_manager, tmp_path
    ) -> None:
        """A keyless inheritable function merges its whole dict into the child."""
        layout_dir = tmp_path / "layout_dir"
        layout_dir.mkdir()
        layout_file = layout_dir / "layout.djx"
        layout_file.write_text("<html>{% template %}</html>")

        page_file = layout_dir / "page.py"
        page_file.write_text("")

        child_dir = layout_dir / "child"
        child_dir.mkdir()
        child_page_file = child_dir / "page.py"

        def layout_dict_func():
            return {"inherited_key1": "value1", "inherited_key2": "value2"}

        context_manager.register_context(
            page_file, None, layout_dict_func, inherit_context=True
        )

        result = context_manager.collect_context(child_page_file)

        assert "inherited_key1" in result.context_data
        assert "inherited_key2" in result.context_data
        assert result.context_data["inherited_key1"] == "value1"
        assert result.context_data["inherited_key2"] == "value2"


class TestKeylessContextShape:
    """A keyless ``@context`` that returns no mapping names itself before failing."""

    def test_keyless_context_returning_a_list_names_the_callable(
        self, context_manager, test_file_path
    ) -> None:
        def rows() -> list:
            return ["a", "b"]

        context_manager.register_context(test_file_path, None, rows)

        with pytest.raises(PageContextShapeError) as caught:
            context_manager.collect_context(test_file_path)

        assert caught.value.context_name == "rows"
        assert caught.value.file_path == test_file_path
        assert "rows" in str(caught.value)
        assert str(test_file_path) in str(caught.value)

    def test_inherited_keyless_context_returning_a_string_names_the_child_page(
        self, context_manager, tmp_path
    ) -> None:
        """The child page is the one being built, so it is the path the error carries."""
        parent = tmp_path / "page.py"
        child = tmp_path / "child" / "page.py"

        def banner() -> str:
            return "not a mapping"

        context_manager.register_context(parent, None, banner, inherit_context=True)

        with pytest.raises(PageContextShapeError) as caught:
            context_manager.collect_context(child)

        assert caught.value.context_name == "banner"
        assert caught.value.file_path == child

    def test_the_error_reads_as_a_type_error(
        self, context_manager, test_file_path
    ) -> None:
        """Callers catching the plain `dict.update` failure keep working."""
        context_manager.register_context(test_file_path, None, lambda: 42)

        with pytest.raises(TypeError, match="non-mapping"):
            context_manager.collect_context(test_file_path)


class TestContextBindings:
    """`context_bindings` gives the checks the key and name of each registration."""

    def test_bindings_carry_key_name_and_callable(
        self, context_manager, test_file_path
    ) -> None:
        def rows() -> list:
            return []

        def merged() -> dict:
            return {}

        context_manager.register_context(test_file_path, "rows", rows)
        context_manager.register_context(test_file_path, None, merged)
        assert context_manager.context_bindings()[test_file_path] == (
            ContextBinding(key="rows", name="rows", func=rows),
            ContextBinding(key=None, name="merged", func=merged),
        )

    def test_an_empty_registry_binds_nothing(self, context_manager) -> None:
        assert context_manager.context_bindings() == {}


def _first() -> dict:
    return {}


def _second() -> dict:
    return {}


class TestRepeatedKey:
    """One execution of a file gives a key once, and a later one replaces it."""

    @pytest.mark.parametrize(
        ("key", "slot"),
        [
            pytest.param("gate", "under the key 'gate'", id="keyed"),
            pytest.param(None, "with no key", id="keyless"),
        ],
    )
    @pytest.mark.parametrize("wrap", [lambda func: func, functools.partial])
    def test_a_second_callable_of_one_load_is_refused(
        self, context_manager, test_file_path, key: str | None, slot: str, wrap
    ) -> None:
        with loading(test_file_path, __name__):
            context_manager.register_context(test_file_path, key, _first, guard=True)
            with pytest.raises(
                ImproperlyConfigured, match=rf"{slot}, '_first' and '_second'"
            ):
                context_manager.register_context(test_file_path, key, wrap(_second))

        held = context_manager._context_registry[test_file_path]
        assert (held[key].func, held[key].guard) == (_first, True)

    def test_two_callables_of_one_name_are_refused(
        self, context_manager, test_file_path
    ) -> None:
        first, second = returning("asks"), returning("opens")

        with loading(test_file_path, returning.__module__):
            context_manager.register_context(test_file_path, "gate", first, guard=True)
            with pytest.raises(ImproperlyConfigured, match="'produce' and 'produce'"):
                context_manager.register_context(test_file_path, "gate", second)

        assert context_manager._context_registry[test_file_path]["gate"].func is first

    def test_a_keyed_callable_beside_the_keyless_one_registers(
        self, context_manager, test_file_path
    ) -> None:
        with loading(test_file_path, __name__):
            context_manager.register_context(test_file_path, "k", _first)
            context_manager.register_context(test_file_path, None, _second)

        assert set(context_manager._context_registry[test_file_path]) == {"k", None}

    def test_a_later_load_replaces_the_callable(
        self, context_manager, test_file_path
    ) -> None:
        for func in (_first, _second):
            with loading(test_file_path, __name__):
                context_manager.register_context(test_file_path, "k", func)

        held = context_manager._context_registry[test_file_path]
        assert held["k"].func is _second

    @pytest.mark.parametrize("module", ["page_module", None], ids=["beside", "outside"])
    def test_a_callable_the_load_does_not_declare_is_replaced(
        self, context_manager, test_file_path, module: str | None
    ) -> None:
        with loading(test_file_path, module) if module else contextlib.nullcontext():
            context_manager.register_context(test_file_path, "k", _first)
            context_manager.register_context(test_file_path, "k", _second)

        held = context_manager._context_registry[test_file_path]
        assert held["k"].func is _second

    def test_a_file_its_own_helper_imports_back_loads(
        self, tmp_path, monkeypatch
    ) -> None:
        package = tmp_path / "loaded_twice"
        package.mkdir()
        (package / "__init__.py").touch()
        (package / "helper.py").write_text("from loaded_twice import page as other\n")
        page_file = package / "page.py"
        page_file.write_text(
            "from loaded_twice import helper\n"
            "from next.pages import context\n\n\n"
            '@context("title")\n'
            "def title() -> str:\n"
            "    return helper.other.__name__\n"
        )
        monkeypatch.syspath_prepend(tmp_path)

        try:
            module, error = load_page_module(page_file)
            [binding] = page.context_bindings()[page_file]
        finally:
            for name in ("", ".helper", ".page"):
                sys.modules.pop(f"loaded_twice{name}", None)

        assert error is None
        assert binding.func is module.title
        assert module.title() == "loaded_twice.page"

    def test_reset_drops_every_callable(self, context_manager, test_file_path) -> None:
        context_manager.register_context(test_file_path, None, _first)

        context_manager.reset()

        assert context_manager._context_registry == {}


class TestContextMarker:
    """Tests for Context(...) marker used via param.default."""

    def test_context_marker_reads_by_key(self) -> None:
        """Context("key") reads value from context_data by explicit key."""

        def fn(x: str = Context("key")) -> str:
            return x

        r = DependencyResolver()
        resolved = r.resolve_dependencies(fn, _context_data={"key": "value"})
        assert resolved["x"] == "value"

    def test_context_marker_reads_by_param_name(self) -> None:
        """Context() reads context_data by parameter name."""

        def fn(user_id: int = Context()) -> int:
            return user_id

        r = DependencyResolver()
        resolved = r.resolve_dependencies(fn, _context_data={"user_id": 123})
        assert resolved["user_id"] == 123

    def test_context_marker_returns_default_when_missing(self) -> None:
        """Context(..., default=...) returns default when key is missing."""

        def fn(x: str = Context("missing", default="fallback")) -> str:
            return x

        r = DependencyResolver()
        resolved = r.resolve_dependencies(fn, _context_data={})
        assert resolved["x"] == "fallback"

    def test_context_marker_constant_value_mode(self) -> None:
        """Context(value) injects constant value (non-callable, non-str)."""

        def fn(x: int = Context(123)) -> int:
            return x

        r = DependencyResolver()
        resolved = r.resolve_dependencies(fn, _context_data={"x": 999})
        assert resolved["x"] == 123

    def test_context_marker_callable_uses_di(self, mock_http_request) -> None:
        """Context(callable) is called with DI-resolved args."""

        def source(request: HttpRequest) -> str:
            return getattr(request, "path", "")

        def fn(path: str = Context(source)) -> str:
            return path

        r = DependencyResolver()
        request = mock_http_request(path="/from-context/")
        resolved = r.resolve_dependencies(fn, request=request)
        assert resolved["path"] == "/from-context/"

    def test_context_provider_resolve_returns_none_when_default_not_context(
        self,
    ) -> None:
        """``ContextByDefaultProvider.resolve`` returns ``None`` for another default."""
        provider = ContextByDefaultProvider(DependencyResolver())
        param = inspect_parameter("x", int, default=123)
        ctx = MagicMock()
        assert provider.resolve(param, ctx) is None


class TestPageContextRegistrySerialize:
    """PageContextRegistry propagates serialize=True through collect_context."""

    @pytest.fixture()
    def registry(self) -> PageContextRegistry:
        """Return a fresh PageContextRegistry for each test."""
        return PageContextRegistry()

    @pytest.mark.parametrize("serialize", [True, False], ids=["serialized", "plain"])
    def test_keyed_serialize_flag_controls_js_context(
        self, registry, tmp_path, serialize
    ) -> None:
        """A keyed context function with serialize controls js_context inclusion."""
        path = tmp_path / "page.py"
        registry.register_context(path, "my_key", lambda: "val", serialize=serialize)
        result = registry.collect_context(path)
        assert ("my_key" in result.js_context) == serialize

    @pytest.mark.parametrize("serialize", [True, False], ids=["serialized", "plain"])
    def test_dict_merge_serialize_flag_controls_js_context(
        self, registry, tmp_path, serialize
    ) -> None:
        """An unkeyed context function with serialize controls js_context inclusion."""
        path = tmp_path / "page.py"
        registry.register_context(path, None, lambda: {"k": "v"}, serialize=serialize)
        result = registry.collect_context(path)
        assert ("k" in result.js_context) == serialize

    def test_serialize_keyed_value_stored(self, registry, tmp_path) -> None:
        """The keyed return value is accessible in js_context under the same key."""
        path = tmp_path / "page.py"
        registry.register_context(path, "title", lambda: "Home", serialize=True)
        result = registry.collect_context(path)
        assert result.js_context["title"] == "Home"

    def test_serialize_dict_merge_values_stored(self, registry, tmp_path) -> None:
        """Dict-merge values are individually stored in js_context."""
        path = tmp_path / "page.py"
        registry.register_context(path, None, lambda: {"a": 1, "b": 2}, serialize=True)
        result = registry.collect_context(path)
        assert result.js_context == {"a": 1, "b": 2}

    def test_serialize_first_wins_keyed(self, registry, tmp_path) -> None:
        """First registration of a key in js_context takes priority."""
        path = tmp_path / "page.py"
        registry.register_context(path, "k", lambda: "first", serialize=True)
        registry.register_context(path, "k2", lambda: "second", serialize=True)
        result = registry.collect_context(path)
        assert result.js_context["k"] == "first"

    @pytest.mark.parametrize("first", ["keyed", "keyless"])
    @pytest.mark.parametrize(
        ("options", "published", "serializers"),
        [
            pytest.param(
                {"serialize": True, "serializer": _OWN_SERIALIZER},
                {"shared": "from_keyed", "more": 1},
                {"shared": _OWN_SERIALIZER, "more": _SPREAD_SERIALIZER},
                id="own-serializer",
            ),
            pytest.param(
                {"serialize": True},
                {"shared": "from_keyed", "more": 1},
                {"more": _SPREAD_SERIALIZER},
                id="default-serializer",
            ),
            pytest.param(
                {}, {"more": 1}, {"more": _SPREAD_SERIALIZER}, id="unpublished"
            ),
        ],
    )
    def test_a_keyed_callable_owns_its_client_key(
        self,
        registry,
        tmp_path,
        options: dict[str, object],
        published: dict[str, object],
        serializers: dict[str, object],
        first: str,
    ) -> None:
        """The client reads what the template reads, or nothing for an unpublished."""
        path = tmp_path / "page.py"
        spread = {"serialize": True, "serializer": _SPREAD_SERIALIZER}
        registrations = [
            ("shared", lambda: "from_keyed", options),
            (None, lambda: {"shared": "from_dict", "more": 1}, spread),
        ]
        for key, func, flags in (
            registrations if first == "keyed" else [*reversed(registrations)]
        ):
            registry.register_context(path, key, func, **flags)

        result = registry.collect_context(path)

        assert result.context_data == {"shared": "from_keyed", "more": 1}
        assert result.js_context == published
        assert result.js_context_serializers == serializers

    def test_a_zone_publishes_no_keyless_value_of_an_unread_key(
        self, registry, tmp_path
    ) -> None:
        path = tmp_path / "page.py"
        registry.register_context(
            path, None, lambda: {"shared": "from_dict", "more": 1}, serialize=True
        )
        registry.register_context(path, "shared", lambda: "from_keyed")

        result = registry.collect_context(
            path, reads=ContextReads(keys=frozenset({"other"}))
        )

        assert result.js_context == {"more": 1}

    def test_published_matches_the_full_run(self, registry, tmp_path) -> None:
        """The static answer names the keys and serializers a full run publishes."""
        path = tmp_path / "page.py"
        chosen = DjangoJsonSerializer()
        registry.register_context(path, "own", lambda: 1, serialize=True)
        registry.register_context(
            path, "shared", lambda: 2, serialize=True, serializer=chosen
        )
        registry.register_context(path, "plain", lambda: 3)
        registry.register_context(path, None, lambda: {"spread": 4})
        published = registry.published(path)
        result = registry.collect_context(path)
        assert published == {"own": None, "shared": chosen}
        assert published.keys() == result.js_context.keys()
        assert result.js_context_serializers == {"shared": chosen}

    def test_published_is_unknown_for_a_keyless_spread(
        self, registry, tmp_path
    ) -> None:
        """A keyless serialized callable leaves the names to a run."""
        path = tmp_path / "page.py"
        registry.register_context(path, "own", lambda: 1, serialize=True)
        registry.register_context(path, None, lambda: {"spread": 2}, serialize=True)
        assert registry.published(path) is None

    def test_an_unregistered_page_publishes_nothing(self, registry, tmp_path) -> None:
        """A page with no callable serializes nothing."""
        assert registry.published(tmp_path / "page.py") == {}

    def test_js_context_empty_when_no_serialize(self, registry, tmp_path) -> None:
        """js_context is empty when no context function uses serialize=True."""
        path = tmp_path / "page.py"
        registry.register_context(path, "k", lambda: "v")
        result = registry.collect_context(path)
        assert result.js_context == {}

    def test_js_context_seeded_into_collector_via_render_context(
        self, registry, tmp_path
    ) -> None:
        """collect_context returns js_context that can be fed to an AssetCollector."""
        path = tmp_path / "page.py"
        registry.register_context(path, "page", lambda: "home", serialize=True)
        result = registry.collect_context(path)
        collector = AssetCollector()
        for key, value in result.js_context.items():
            collector.add_js_context(key, value)
        assert collector.js_context()["page"] == "home"

    def test_render_with_serialize_populates_next_init(
        self, registry, tmp_path
    ) -> None:
        """Page.render merges js_context into the collector so Next._init gets it."""
        page_inst = Page()
        path = tmp_path / "page.py"
        page_inst.register_template(path, "{{ title }}<!-- next:scripts -->")
        page_inst.contexts.register_context(
            path, "title", lambda: "Hello", serialize=True
        )
        html = page_inst.render(path)
        assert '"title":"Hello"' in html


class TestPageContextRegistrySerializerOverride:
    """`@page.context(serializer=...)` routes one key through a custom serializer."""

    class _MarkerSerializer:
        """Tracks which values were dumped through the override."""

        def __init__(self) -> None:
            self.calls: list[object] = []

        def dumps(self, value: object) -> str:
            self.calls.append(value)
            return f'"marker:{value}"'

    @pytest.fixture()
    def registry(self) -> PageContextRegistry:
        """Return a fresh PageContextRegistry for each test."""
        return PageContextRegistry()

    def test_keyed_override_recorded(self, registry, tmp_path) -> None:
        """A keyed context with `serializer=` records the override under the key."""
        path = tmp_path / "page.py"
        marker = self._MarkerSerializer()
        registry.register_context(
            path, "feed", lambda: {"x": 1}, serialize=True, serializer=marker
        )
        result = registry.collect_context(path)
        assert result.js_context_serializers == {"feed": marker}

    def test_dict_merge_override_applies_to_each_key(self, registry, tmp_path) -> None:
        """An unkeyed context with `serializer=` records the override per merged key."""
        path = tmp_path / "page.py"
        marker = self._MarkerSerializer()
        registry.register_context(
            path, None, lambda: {"a": 1, "b": 2}, serialize=True, serializer=marker
        )
        result = registry.collect_context(path)
        assert result.js_context_serializers == {"a": marker, "b": marker}

    def test_no_serializer_keeps_map_empty(self, registry, tmp_path) -> None:
        """Without `serializer=` the override map stays empty."""
        path = tmp_path / "page.py"
        registry.register_context(path, "k", lambda: "v", serialize=True)
        result = registry.collect_context(path)
        assert result.js_context_serializers == {}

    def test_render_routes_override_key_through_marker(self, tmp_path) -> None:
        """A render carries the override serializer's key through to the init script."""
        marker = self._MarkerSerializer()
        page_inst = Page()
        path = tmp_path / "page.py"
        page_inst.register_template(path, "{{ k }}<!-- next:scripts -->")
        page_inst.contexts.register_context(
            path, "k", lambda: "v", serialize=True, serializer=marker
        )
        page_inst.contexts.register_context(
            path, "other", lambda: "plain", serialize=True
        )
        html = page_inst.render(path)
        assert '"k":"marker:v"' in html
        assert '"other":"plain"' in html
        assert marker.calls.count("v") >= 1
        assert all(call == "v" for call in marker.calls)


def _count_chain_builds(monkeypatch) -> list[Path]:
    """Collect every ancestor-chain build the registry performs, one line read each."""
    builds: list[Path] = []
    original = registry_module.lineage

    def counting(file_path: Path):
        builds.append(file_path)
        return original(file_path)

    monkeypatch.setattr(registry_module, "lineage", counting)
    return builds


def _build_ancestor_page(tmp_path: Path) -> tuple[Path, Path]:
    """Write an ancestor ``page.py`` above a child page and return both."""
    ancestor = tmp_path / "page.py"
    ancestor.write_text("x = 1")
    child_dir = tmp_path / "child"
    child_dir.mkdir()
    child = child_dir / "page.py"
    child.write_text("x = 1")
    return ancestor, child


class TestContextRegistryVersion:
    """The version every per-path memo keys off."""

    def test_a_fresh_registry_starts_at_a_version_of_its_own(
        self, context_manager
    ) -> None:
        """No other registry shares it, so a memo never matches another one."""
        assert context_manager.version != PageContextRegistry().version

    def test_every_registration_bumps_the_version(
        self, context_manager, test_file_path
    ) -> None:
        """Each write moves the version, including a rewrite of the same key."""
        seen = [context_manager.version]
        context_manager.register_context(test_file_path, "k", lambda: "v")
        seen.append(context_manager.version)
        context_manager.register_context(test_file_path, "k", lambda: "w")
        seen.append(context_manager.version)
        assert seen == sorted(set(seen))

    def test_reset_bumps_the_version(self, context_manager, test_file_path) -> None:
        """Clearing the registry invalidates the memos with it."""
        context_manager.register_context(test_file_path, "k", lambda: "v")
        before = context_manager.version

        context_manager.reset()

        assert context_manager.version > before

    def test_every_write_reports_to_the_change_callback(self, test_file_path) -> None:
        writes: list[int] = []
        registry = PageContextRegistry(on_change=lambda: writes.append(1))

        registry.register_context(test_file_path, "k", lambda: "v")
        registry.reset()

        assert writes == [1, 1]

    def test_reset_drops_the_inherited_chain(self, context_manager, tmp_path) -> None:
        """A collected chain does not survive the registry it came from."""
        ancestor, child = _build_ancestor_page(tmp_path)
        context_manager.register_context(
            ancestor, "shared", lambda: "v", inherit_context=True
        )
        assert context_manager.collect_context(child).context_data == {"shared": "v"}

        context_manager.reset()

        assert context_manager.collect_context(child).context_data == {}

    def test_a_new_ancestor_provider_reaches_the_next_collect(
        self, context_manager, tmp_path
    ) -> None:
        """Registering upstream invalidates the memoised chain of the child."""
        ancestor, child = _build_ancestor_page(tmp_path)
        context_manager.register_context(
            ancestor, "first", lambda: "1", inherit_context=True
        )
        assert context_manager.collect_context(child).context_data == {"first": "1"}

        context_manager.register_context(
            ancestor, "second", lambda: "2", inherit_context=True
        )

        assert context_manager.collect_context(child).context_data == {
            "first": "1",
            "second": "2",
        }


class TestOvertakenBuild:
    """A run order a write overtakes serves its own read and is never kept."""

    def test_a_write_during_the_build_is_seen_by_the_next_read(
        self, context_manager, test_file_path, monkeypatch
    ) -> None:
        context_manager.register_context(test_file_path, "old", lambda: "v")
        built = context_manager._page_order

        def overtaken(file_path):
            order = built(file_path)
            context_manager.register_context(test_file_path, "new", lambda: "w")
            return order

        monkeypatch.setattr(context_manager, "_page_order", overtaken)
        stale = context_manager.run_steps(test_file_path)
        monkeypatch.undo()

        fresh = context_manager.run_steps(test_file_path)

        assert [step.key for step in stale.steps] == ["old"]
        assert [step.key for step in fresh.steps] == ["old", "new"]
        assert context_manager.run_steps(test_file_path) is fresh

    def test_a_graph_follows_the_run_order_it_was_compiled_from(
        self, context_manager, test_file_path
    ) -> None:
        context_manager.register_context(test_file_path, "a", lambda: "v")
        first = context_manager.graph(test_file_path)
        assert context_manager.graph(test_file_path) is first

        context_manager.register_context(test_file_path, "b", lambda: "w")

        assert context_manager.graph(test_file_path) is not first

    def test_a_later_registration_swaps_the_bucket_a_reader_holds(
        self, context_manager, test_file_path
    ) -> None:
        context_manager.register_context(test_file_path, "k", lambda: "v")
        held = context_manager._context_registry[test_file_path]

        context_manager.register_context(test_file_path, "k", lambda: "v", guard=True)

        assert held["k"].guard is False
        assert context_manager._context_registry[test_file_path]["k"].guard is True


class TestInheritedChainMemo:
    """The ancestor chain is read out of the registry, not off the disk."""

    def test_a_second_collect_reuses_the_memoised_chain(
        self, context_manager, tmp_path, monkeypatch
    ) -> None:
        """The chain is assembled once for a run of collects."""
        ancestor, child = _build_ancestor_page(tmp_path)
        context_manager.register_context(
            ancestor, "shared", lambda: "v", inherit_context=True
        )
        builds = _count_chain_builds(monkeypatch)

        context_manager.collect_context(child)
        context_manager.collect_context(child)

        assert builds == [child]

    def test_a_warm_collect_probes_no_directory(
        self, context_manager, tmp_path, monkeypatch
    ) -> None:
        """A repeat collect performs no ``exists`` call of its own."""
        ancestor, child = _build_ancestor_page(tmp_path)
        context_manager.register_context(
            ancestor, "shared", lambda: "v", inherit_context=True
        )
        context_manager.collect_context(child)
        probes = record_path_calls(monkeypatch, "exists")

        context_manager.collect_context(child)

        assert probes == []

    def test_a_page_py_deleted_from_disk_keeps_its_live_registration(
        self, context_manager, tmp_path
    ) -> None:
        """A registration outliving its file still reaches descendants."""
        ancestor, child = _build_ancestor_page(tmp_path)
        context_manager.register_context(
            ancestor, "shared", lambda: "v", inherit_context=True
        )

        ancestor.unlink()

        assert context_manager.collect_context(child).context_data == {"shared": "v"}


class TestMergeOrder:
    """The order the merge consumes this file's callables."""

    def test_keyless_runs_first_then_keyed_as_declared(
        self, context_manager, test_file_path
    ) -> None:
        """Callables reading none of each other keep the order of the file."""
        calls: list[str] = []

        def record(name: str, value):
            def run():
                calls.append(name)
                return value

            return run

        context_manager.register_context(test_file_path, "b", record("b", "vb"))
        context_manager.register_context(test_file_path, "10", record("10", "v10"))
        context_manager.register_context(
            test_file_path, None, record("keyless", {"merged": "m"})
        )
        context_manager.register_context(test_file_path, "a", record("a", "va"))
        context_manager.register_context(test_file_path, "2", record("2", "v2"))

        result = context_manager.collect_context(test_file_path)

        assert calls == ["keyless", "b", "10", "a", "2"]
        assert result.context_data == {
            "merged": "m",
            "10": "v10",
            "2": "v2",
            "a": "va",
            "b": "vb",
        }

    def test_a_keyed_value_overwrites_the_dict_merge_that_shares_its_name(
        self, context_manager, test_file_path
    ) -> None:
        """Keyless first means a keyed callable owns the final value."""
        context_manager.register_context(
            test_file_path, None, lambda: {"shared": "from_merge"}
        )
        context_manager.register_context(test_file_path, "shared", lambda: "from_key")

        result = context_manager.collect_context(test_file_path)

        assert result.context_data["shared"] == "from_key"

    def test_the_order_survives_a_memo_rebuild(
        self, context_manager, test_file_path
    ) -> None:
        """A registration in between does not reshuffle the callables around it."""
        calls: list[str] = []

        def record(name: str):
            def run() -> str:
                calls.append(name)
                return name

            return run

        context_manager.register_context(test_file_path, "b", record("b"))
        context_manager.register_context(test_file_path, "a", record("a"))
        context_manager.collect_context(test_file_path)

        context_manager.register_context(test_file_path, "c", record("c"))
        calls.clear()
        context_manager.collect_context(test_file_path)

        assert calls == ["b", "a", "c"]


def _total(rows) -> int:
    return len(rows)


def _marked_total(value=_READS_ROWS) -> int:
    return len(value)


def _factory_total(value=_READS_THROUGH_FACTORY) -> int:
    return value


def _named_total(value=_READS_THROUGH_NAME) -> int:
    return value


def _summary(total, rows) -> str:
    return f"{total} of {rows}"


def _spreading_total(rows) -> dict[str, int]:
    return {"total": len(rows)}


def _registered(
    registry: PageContextRegistry,
    file_path: Path,
    *callables: tuple[str | None, Callable[..., object]],
    inherit: bool = False,
) -> None:
    for key, func in callables:
        registry.register_context(file_path, key, func, inherit_context=inherit)


def _run_keys(registry: PageContextRegistry, file_path: Path) -> list[str | None]:
    return [step.key for step in registry.run_steps(file_path).steps]


_ROWS = ("rows", lambda: [1, 2])


@pytest.mark.usefixtures("framework_providers")
class TestDependencyOrder:
    """A callable runs after the ones of its file it reads."""

    @pytest.mark.parametrize("inherit", [False, True], ids=["own", "inheritable"])
    @pytest.mark.parametrize(
        ("callables", "order", "expected"),
        [
            pytest.param(
                (("count", _total), _ROWS), ["rows", "count"], {"count": 2}, id="name"
            ),
            pytest.param(
                (("count", _marked_total), _ROWS),
                ["rows", "count"],
                {"count": 2},
                id="marker",
            ),
            pytest.param(
                (("count", _factory_total), _ROWS),
                ["rows", "count"],
                {"count": 2},
                id="factory",
            ),
            pytest.param(
                (("count", _named_total), _ROWS),
                ["rows", "count"],
                {"count": 2},
                id="dependency",
            ),
            pytest.param(
                (("summary", _summary), ("total", _total), _ROWS),
                ["rows", "total", "summary"],
                {"summary": "2 of [1, 2]"},
                id="chain",
            ),
            pytest.param(
                (("early", lambda: 0), ("spread", _spreading_total), _ROWS),
                ["early", "rows", "spread"],
                {"early": 0},
                id="independent-before",
            ),
            pytest.param(
                (_ROWS, (None, _spreading_total)),
                ["rows", None],
                {"total": 2},
                id="keyless-after-what-it-reads",
            ),
            pytest.param(
                (("half", lambda total: total / 2), _ROWS, (None, _spreading_total)),
                ["rows", None, "half"],
                {"half": 1},
                id="reader-of-a-keyless-name",
            ),
        ],
    )
    def test_the_page_runs_what_a_callable_reads_first(
        self, callables, order, expected: dict[str, object], *, inherit: bool
    ) -> None:
        registry = PageContextRegistry()
        _registered(registry, _MIDDLE, *callables, inherit=inherit)

        with bound_dependency("graph_total", _total):
            assert _run_keys(registry, _MIDDLE) == order
            found = registry.collect_context(_MIDDLE).context_data

        assert found.items() >= expected.items()

    def test_a_descendant_runs_the_group_in_the_order_of_the_page(self) -> None:
        registry = PageContextRegistry()
        callables = (("summary", _summary), ("total", _total), _ROWS)
        _registered(registry, _MIDDLE, *callables, inherit=True)
        _registered(registry, _MIDDLE, ("own", lambda summary: summary))

        own = registry.collect_context(_MIDDLE).context_data
        below = registry.collect_context(_LEAF).context_data

        assert _run_keys(registry, _LEAF) == ["rows", "total", "summary"]
        assert _run_keys(registry, _MIDDLE)[:3] == _run_keys(registry, _LEAF)
        assert own == {**below, "own": "2 of [1, 2]"}

    def test_a_read_of_its_own_key_takes_the_inherited_value(self) -> None:
        registry = PageContextRegistry()
        _registered(registry, _ROOT, ("rows", lambda: [0]), inherit=True)
        _registered(registry, _LEAF, ("rows", lambda rows: [*rows, 1]))

        assert registry.collect_context(_LEAF).context_data == {"rows": [0, 1]}

    def test_a_read_of_its_own_key_takes_the_keyless_value(self) -> None:
        registry = PageContextRegistry()
        _registered(
            registry,
            _LEAF,
            ("rows", lambda rows: [*rows, 1]),
            (None, lambda: {"rows": [0]}),
        )

        assert registry.collect_context(_LEAF).context_data == {"rows": [0, 1]}

    def test_a_key_named_like_a_url_kwarg_wins_over_it(self) -> None:
        registry = PageContextRegistry()
        _registered(
            registry, _LEAF, ("label", lambda slug: slug), ("slug", lambda: "key")
        )

        found = registry.collect_context(_LEAF, url_kwargs={"slug": "segment"})

        assert found.context_data["label"] == "key"

    def test_the_order_follows_the_binding_of_a_dependency(self) -> None:
        registry = PageContextRegistry()
        _registered(registry, _MIDDLE, ("total", _named_total), _ROWS, inherit=True)

        with bound_dependency("graph_total", lambda: 0):
            loose = [_run_keys(registry, path) for path in (_MIDDLE, _LEAF)]
            assert registry.run_steps(_LEAF) is registry.run_steps(_LEAF)
            with bound_dependency("graph_total", _total):
                bound = [_run_keys(registry, path) for path in (_MIDDLE, _LEAF)]

        assert loose == [["total", "rows"]] * 2
        assert bound == [["rows", "total"]] * 2

    async def test_an_async_page_equals_the_sequential_one(self) -> None:
        def registered(*, colour: bool) -> PageContextRegistry:
            async def arows() -> list[int]:
                return [1, 2]

            async def asize() -> int:
                return 5

            registry = PageContextRegistry()
            _registered(
                registry,
                _LEAF,
                ("count", _total),
                ("rows", arows if colour else lambda: [1, 2]),
                ("size", asize if colour else lambda: 5),
            )
            return registry

        overlapping = registered(colour=True)
        found = await overlapping.acollect_context(_LEAF)

        assert overlapping.graph(_LEAF).parallel is True
        assert found == registered(colour=False).collect_context(_LEAF)


@pytest.mark.usefixtures("framework_providers")
def test_a_binding_that_moves_no_order_keeps_the_steps() -> None:
    registry = PageContextRegistry()
    _registered(registry, _LEAF, ("total", _total), ("rows", lambda: [1, 2]))
    steps = registry.run_steps(_LEAF).steps
    version = current_resolver().version

    with bound_dependency("graph_other", lambda: 1):
        assert current_resolver().version != version
        assert registry.run_steps(_LEAF).steps is steps


_CIRCLE = (("rows", lambda total: total), ("total", lambda rows=(): len(rows)))


@pytest.mark.usefixtures("framework_providers")
class TestCircle:
    """Callables reading each other are refused where they run, never at a build."""

    @pytest.mark.parametrize(
        "file_path",
        [pytest.param(_MIDDLE, id="declaring"), pytest.param(_LEAF, id="descendant")],
    )
    def test_a_run_names_the_chain_and_the_file(self, file_path: Path) -> None:
        registry = PageContextRegistry()
        _registered(registry, _MIDDLE, *_CIRCLE, inherit=True)

        with pytest.raises(PageContextCycleError, match="rows -> total -> rows") as met:
            registry.collect_context(file_path)

        assert met.value.cycle == ["rows", "total", "rows"]
        assert met.value.file_path == _MIDDLE
        assert "DUrl" in str(met.value)

    def test_the_circle_of_the_target_reaches_its_intercept(self) -> None:
        registry = PageContextRegistry()
        _registered(registry, TARGET, *_CIRCLE)
        assert registry.collect_context(MODAL).context_data == {}

        serve_modal()

        with pytest.raises(PageContextCycleError, match="rows -> total") as met:
            registry.collect_context(MODAL)
        assert met.value.file_path == TARGET

    async def test_an_async_run_names_it_too(self) -> None:
        async def rows(total) -> list[int]:
            return [total]

        registry = PageContextRegistry()
        _registered(registry, _LEAF, ("rows", rows), _CIRCLE[1])

        with pytest.raises(PageContextCycleError, match="rows -> total -> rows"):
            await registry.acollect_context(_LEAF)

    def test_the_circle_of_an_ancestor_page_stays_its_own(self) -> None:
        registry = PageContextRegistry()
        _registered(registry, _MIDDLE, *_CIRCLE)
        _registered(registry, _MIDDLE, ("nav", lambda: "n"), inherit=True)

        assert registry.collect_context(_LEAF).context_data == {"nav": "n"}

    def test_a_segment_marker_opens_the_circle(self) -> None:
        def rows(total: DUrl[int]) -> list[int]:
            return [total]

        registry = PageContextRegistry()
        _registered(registry, _LEAF, ("rows", rows), ("total", _total))

        found = registry.collect_context(_LEAF, url_kwargs={"total": "3"})

        assert found.context_data == {"rows": [3], "total": 1}

    @pytest.mark.parametrize(
        ("file_path", "found"),
        [
            pytest.param(_MIDDLE, True, id="cyclic"),
            pytest.param(_LEAF, False, id="unregistered"),
        ],
    )
    def test_the_circle_of_one_file(self, file_path: Path, *, found: bool) -> None:
        registry = PageContextRegistry()
        _registered(registry, _MIDDLE, *_CIRCLE)

        circle = registry.cycle(file_path)

        assert (circle is not None) is found


class TestReadsWithInheritedChain:
    """A read narrows the inherited callables and the page's own alike."""

    @pytest.mark.parametrize(
        ("keys", "context_data"),
        [
            pytest.param({"shared"}, {"shared": "inherited"}, id="inherited"),
            pytest.param({"table"}, {"table": "rows"}, id="own"),
            pytest.param(
                {"shared", "table"}, {"shared": "inherited", "table": "rows"}, id="both"
            ),
        ],
    )
    def test_only_the_read_keys_run(
        self, context_manager, tmp_path, keys: set[str], context_data: dict
    ) -> None:
        ancestor, child = _build_ancestor_page(tmp_path)
        context_manager.register_context(
            ancestor, "shared", lambda: "inherited", inherit_context=True
        )
        context_manager.register_context(child, "table", lambda: "rows")
        context_manager.register_context(child, "other", lambda: "unread")

        result = context_manager.collect_context(
            child, reads=ContextReads(keys=frozenset(keys))
        )

        assert result.context_data == context_data

    def test_the_memoised_chain_serves_every_read(
        self, context_manager, tmp_path, monkeypatch
    ) -> None:
        """Reads differ per request, the chain behind them does not."""
        ancestor, child = _build_ancestor_page(tmp_path)
        context_manager.register_context(
            ancestor, "shared", lambda: "inherited", inherit_context=True
        )
        context_manager.register_context(child, "table", lambda: "rows")
        builds = _count_chain_builds(monkeypatch)

        first = context_manager.collect_context(
            child, reads=ContextReads(keys=frozenset({"table"}))
        )
        second = context_manager.collect_context(
            child, reads=ContextReads(keys=frozenset({"other"}))
        )

        assert builds == [child]
        assert first.context_data == {"table": "rows"}
        assert second.context_data == {}


class _Category:
    """A resolved row standing in for a model instance."""

    def __init__(self, slug: str) -> None:
        self.slug = slug


def _write_tree(tmp_path: Path, *dirs: str) -> list[Path]:
    """Return a `page.py` path per directory, each one nested in the one before."""
    paths: list[Path] = []
    directory = tmp_path
    for name in dirs:
        directory = directory / name
        paths.append(directory / "page.py")
    return paths


class TestInheritedResolution:
    """What an inherited callable resolves against and how often it runs."""

    def test_an_inherited_callable_reads_the_value_its_sibling_published(
        self, context_manager, tmp_path
    ) -> None:
        """`offers` gets the row `category` resolved, not the URL slug of that name."""
        shop, offer = _write_tree(tmp_path, "shop", "offer")
        seen: list[object] = []

        def category(category: str) -> _Category:
            return _Category(category)

        def offers(category: _Category) -> list[str]:
            seen.append(category)
            return [f"{category.slug}-1"]

        context_manager.register_context(
            shop, "category", category, inherit_context=True
        )
        context_manager.register_context(shop, "offers", offers, inherit_context=True)

        result = context_manager.collect_context(
            offer, url_kwargs={"category": "shoes"}
        )

        assert [type(value) for value in seen] == [_Category]
        assert result.context_data["offers"] == ["shoes-1"]

    def test_a_nearer_file_reads_what_an_outer_file_published(
        self, context_manager, tmp_path
    ) -> None:
        """The outer file runs first, so the tree above feeds the tree below."""
        root, workspace, note = _write_tree(tmp_path, "root", "ws", "note")
        context_manager.register_context(
            root, "tenant", lambda: "acme", inherit_context=True
        )

        def label(tenant: str) -> str:
            return f"{tenant}/ws"

        context_manager.register_context(
            workspace, "label", label, inherit_context=True
        )

        result = context_manager.collect_context(note)

        assert result.context_data == {"tenant": "acme", "label": "acme/ws"}

    def test_the_declaring_page_runs_its_inherited_callable_once(
        self, context_manager, tmp_path
    ) -> None:
        """Its own merge runs the callable, so the inherited pass leaves it out."""
        (shop,) = _write_tree(tmp_path, "shop")
        received: list[object] = []

        def category(category: str) -> _Category:
            received.append(category)
            return _Category(category)

        context_manager.register_context(
            shop, "category", category, inherit_context=True
        )

        result = context_manager.collect_context(shop, url_kwargs={"category": "shoes"})

        assert received == ["shoes"]
        assert result.context_data["category"].slug == "shoes"

    def test_a_descendant_runs_the_inherited_callable_once(
        self, context_manager, tmp_path
    ) -> None:
        """One render of a child calls the ancestor callable exactly once."""
        shop, offer = _write_tree(tmp_path, "shop", "offer")
        calls: list[str] = []

        def category(category: str) -> _Category:
            calls.append(category)
            return _Category(category)

        context_manager.register_context(
            shop, "category", category, inherit_context=True
        )

        context_manager.collect_context(offer, url_kwargs={"category": "shoes"})

        assert calls == ["shoes"]

    def test_the_outermost_file_keeps_a_shared_key(
        self, context_manager, tmp_path
    ) -> None:
        """A nearer callable under the same key is shadowed and never called."""
        root, section, leaf = _write_tree(tmp_path, "root", "section", "leaf")
        calls: list[str] = []

        def nearer() -> str:
            calls.append("nearer")
            return "section"

        context_manager.register_context(
            root, "brand", lambda: "root", inherit_context=True
        )
        context_manager.register_context(section, "brand", nearer, inherit_context=True)

        result = context_manager.collect_context(leaf)

        assert result.context_data == {"brand": "root"}
        assert calls == []

    def test_a_nearer_dict_merge_keeps_the_keys_an_outer_file_owns(
        self, context_manager, tmp_path
    ) -> None:
        """Only the keys no outer file published join the inherited context."""
        root, section, leaf = _write_tree(tmp_path, "root", "section", "leaf")
        context_manager.register_context(
            root, "brand", lambda: "root", inherit_context=True
        )
        context_manager.register_context(
            section,
            None,
            lambda: {"brand": "section", "tagline": "t"},
            inherit_context=True,
        )

        result = context_manager.collect_context(leaf)

        assert result.context_data == {"brand": "root", "tagline": "t"}

    @pytest.mark.parametrize("first", ["keyed", "keyless"])
    def test_a_keyed_callable_wins_over_the_merge_of_its_own_file(
        self, context_manager, tmp_path, first: str
    ) -> None:
        """Within one file a dict merge never overwrites a keyed value."""
        section, leaf = _write_tree(tmp_path, "section", "leaf")
        registrations = [
            ("brand", lambda: "keyed"),
            (None, lambda: {"brand": "merged", "tagline": "t"}),
        ]
        for key, func in registrations if first == "keyed" else registrations[::-1]:
            context_manager.register_context(section, key, func, inherit_context=True)

        result = context_manager.collect_context(leaf)

        assert result.context_data["brand"] == "keyed"
        assert result.context_data["tagline"] == "t"

    @pytest.mark.parametrize("page", ["declaring", "descendant"])
    def test_inheritable_callables_run_as_the_file_declares_them(
        self, context_manager, tmp_path, page: str
    ) -> None:
        """`live_stats` sorts ahead of `window` yet reads the window declared above."""
        stats, detail = _write_tree(tmp_path, "stats", "detail")

        def live_stats(window: str = "5m") -> str:
            return f"stats over {window}"

        context_manager.register_context(
            stats, "window", lambda: "1m", inherit_context=True
        )
        context_manager.register_context(
            stats, "live_stats", live_stats, inherit_context=True
        )

        target = stats if page == "declaring" else detail
        result = context_manager.collect_context(target)

        assert result.context_data["live_stats"] == "stats over 1m"

    def test_the_page_shadows_an_outer_value_only_for_itself(
        self, context_manager, tmp_path
    ) -> None:
        """The declaring page wins on its own render, descendants get the outer one."""
        root, section, leaf = _write_tree(tmp_path, "root", "section", "leaf")
        context_manager.register_context(
            root, "brand", lambda: "root", inherit_context=True
        )
        context_manager.register_context(
            section, "brand", lambda: "section", inherit_context=True
        )

        own = context_manager.collect_context(section)
        below = context_manager.collect_context(leaf)

        assert own.context_data == {"brand": "section"}
        assert below.context_data == {"brand": "root"}

    def test_the_declaring_page_reads_its_inherited_value_first(
        self, context_manager, tmp_path
    ) -> None:
        """A page callable sorting ahead of an inheritable one still reads its value."""
        (polls,) = _write_tree(tmp_path, "polls")
        calls: list[str] = []

        def poll(pk: str) -> _Category:
            calls.append(pk)
            return _Category(pk)

        def live_results(poll: _Category) -> str:
            return f"results of {poll.slug}"

        context_manager.register_context(polls, "poll", poll, inherit_context=True)
        context_manager.register_context(polls, "live_results", live_results)

        result = context_manager.collect_context(polls, url_kwargs={"pk": "7"})

        assert calls == ["7"]
        assert result.context_data["live_results"] == "results of 7"

    def test_a_page_dict_merge_spares_its_inherited_keyed_value(
        self, context_manager, tmp_path
    ) -> None:
        """The page keeps the rule that a dict merge never overwrites a keyed value."""
        (section,) = _write_tree(tmp_path, "section")
        context_manager.register_context(
            section, "brand", lambda: "keyed", inherit_context=True, serialize=True
        )
        context_manager.register_context(
            section, None, lambda: {"brand": "merged", "tagline": "t"}, serialize=True
        )

        result = context_manager.collect_context(section)

        assert result.context_data == {"brand": "keyed", "tagline": "t"}
        assert result.js_context == {"brand": "keyed", "tagline": "t"}

    def test_a_shared_dependency_keeps_what_its_first_reader_saw(
        self, context_manager
    ) -> None:
        def reads(stamp: object = Depends("stamp")) -> object:
            return stamp

        declare(
            context_manager,
            ((_ROOT, "org", "outer", True), (_MIDDLE, "org", "near", True)),
        )
        context_manager.register_context(_MIDDLE, "mid", reads, inherit_context=True)
        context_manager.register_context(_LEAF, "leaf", reads)

        with bound_dependency("stamp", lambda org: org):
            found = context_manager.collect_context(_LEAF).context_data

        assert (found["mid"], found["leaf"]) == ("near", "near")


class TestAsyncContext:
    """An `async def` `@context` registers with its colour, an async generator not."""

    def test_register_context_records_a_coroutine_function(
        self, context_manager, test_file_path
    ) -> None:
        async def rows() -> list[int]:
            return [1]

        context_manager.register_context(test_file_path, "rows", rows)

        assert context_manager._context_registry[test_file_path]["rows"].is_async
        assert context_manager.awaits(test_file_path) is True

    def test_a_sync_page_does_not_await(self, context_manager, test_file_path) -> None:
        context_manager.register_context(test_file_path, "rows", lambda: [1])

        assert context_manager.awaits(test_file_path) is False

    def test_register_context_refuses_an_async_generator(
        self, context_manager, test_file_path
    ) -> None:
        async def rows():
            yield 1

        with pytest.raises(AsyncCallableError, match='@context callable "rows"'):
            context_manager.register_context(test_file_path, "rows", rows)
        assert context_manager._context_registry == {}

    async def test_acollect_context_reads_the_request_cache_by_default(
        self, context_manager, test_file_path
    ) -> None:
        async def rows() -> list[int]:
            return [1]

        context_manager.register_context(test_file_path, "rows", rows)

        result = await context_manager.acollect_context(test_file_path)

        assert result.context_data == {"rows": [1]}


class TestFailureBlame:
    """A failed sync collection names the inherited group the failure came from."""

    def test_the_level_of_each_inherited_group_is_its_distance_up(self) -> None:
        registry = PageContextRegistry()
        registry.register_context(_ROOT, "nav", lambda: 1, inherit_context=True)
        registry.register_context(_MIDDLE, "x", lambda: 2)

        assert registry.inherited_levels(_LEAF) == (2,)

    def test_an_inherited_failure_names_its_group(self) -> None:
        registry = PageContextRegistry()

        def nav() -> str:
            msg = "nav"
            raise ValueError(msg)

        registry.register_context(_ROOT, "nav", nav, inherit_context=True)

        with blaming() as blamed, pytest.raises(ValueError, match="nav"):
            registry.collect_context(_LEAF)

        assert blamed.group == 0

    def test_an_inherited_keyless_shape_error_names_its_group(self) -> None:
        registry = PageContextRegistry()
        registry.register_context(_ROOT, None, lambda: ["a"], inherit_context=True)

        with (
            blaming() as blamed,
            pytest.raises(PageContextShapeError, match="non-mapping"),
        ):
            registry.collect_context(_LEAF)

        assert blamed.group == 0

    def test_a_failure_of_the_page_leaves_the_page_blamed(self) -> None:
        registry = PageContextRegistry()

        def own() -> str:
            msg = "own"
            raise ValueError(msg)

        registry.register_context(_ROOT, "nav", lambda: 1, inherit_context=True)
        registry.register_context(_LEAF, "own", own)

        with blaming() as blamed, pytest.raises(ValueError, match="own"):
            registry.collect_context(_LEAF)

        assert blamed.group == -1


_LINE_DECLARED: tuple[Declared, ...] = (
    (TOP, "site", "top", True),
    (SECTION, "nav", "section", True),
    (TARGET, "title", "target", False),
    (HOST, "menu", "host", True),
    (CARRIER, "lane", "carrier", True),
)


class TestInterceptLine:
    """An intercept runs the line of its target, rebuilt once the table moves."""

    @pytest.mark.parametrize(
        ("served", "levels"),
        [
            pytest.param(False, (3, 2, 1), id="routed"),
            pytest.param(True, (-1, -1, -1, 1), id="intercept"),
        ],
    )
    def test_the_level_of_each_group(
        self, *, served: bool, levels: tuple[int, ...]
    ) -> None:
        registry = PageContextRegistry()
        declare(registry, _LINE_DECLARED)
        if served:
            serve_modal()

        assert registry.inherited_levels(MODAL) == levels

    def test_a_modal_reading_one_key_gets_it_from_the_target(self) -> None:
        registry = PageContextRegistry()
        declare(
            registry,
            (
                (TOP, "site", "top", True),
                (TARGET, "site", "target", False),
                (MODAL, "own", "own", False),
            ),
        )
        serve_modal()
        reads = ContextReads(keys=frozenset({"site"}))

        whole = registry.collect_context(MODAL).context_data["site"]
        narrowed = registry.collect_context(MODAL, reads=reads).context_data["site"]

        assert (whole, narrowed) == ("target", "target")

    def test_the_section_runs_past_the_steps_the_line_holds_too(self) -> None:
        registry = PageContextRegistry()
        declare(registry, _LINE_DECLARED)
        serve_modal()

        section = registry.run_steps(MODAL).section

        assert section is not None
        assert [step.key for step in section.order.steps] == ["site", "menu"]
        assert section.shared == 1

    @pytest.mark.parametrize(
        ("modal", "host"),
        [
            pytest.param(MODAL, False, id="nothing-past-the-shared-files"),
            pytest.param(LINE / "wide" / "page.py", True, id="no-marked-directory"),
            pytest.param(TARGET, True, id="routed-page"),
        ],
    )
    def test_no_section_is_carried(self, modal: Path, *, host: bool) -> None:
        registry = PageContextRegistry()
        registry.register_context(TOP, "site", returning("top"), inherit_context=True)
        registry.register_context(HOST, "menu", returning("m"), inherit_context=host)
        intercepts.publish(LINE, [Intercept(TARGET, MODAL, "(...)")])
        intercepts.publish(LINE / "wide", [Intercept(SECTION, modal, "(.)")])

        assert registry.run_steps(modal).section is None

    def test_a_write_to_the_section_builds_the_graph_again(self) -> None:
        registry = PageContextRegistry()
        declare(registry, _LINE_DECLARED)
        serve_modal()
        before = registry.graph(MODAL)

        registry.register_context(
            HOST, "menu", returning("host"), inherit_context=True, guard=True
        )

        after = registry.admission_graph(MODAL)
        assert registry.graph(MODAL) is after is not before
        assert after.section is not None
        assert after.section.graph.guarded is True

    def test_a_check_the_section_gains_reaches_a_modal_with_no_context(self) -> None:
        registry = PageContextRegistry()
        serve_modal()
        assert registry.admission_graph(MODAL) is None

        registry.register_context(
            HOST, "gate", returning("in"), inherit_context=True, guard=True
        )

        assert registry.graph(MODAL).section is not None
        assert registry.admission_graph(MODAL) is registry.graph(MODAL)

    @pytest.mark.parametrize(
        ("before", "after", "expected"),
        [
            pytest.param(
                False,
                True,
                {"site": "top", "nav": "section", "title": "target", "lane": "carrier"},
                id="published",
            ),
            pytest.param(
                True,
                False,
                {"site": "top", "menu": "host", "lane": "carrier"},
                id="cleared",
            ),
        ],
    )
    def test_a_table_change_rebuilds_the_run(
        self, *, before: bool, after: bool, expected: dict[str, object]
    ) -> None:
        registry = PageContextRegistry()
        declare(registry, _LINE_DECLARED)
        if before:
            serve_modal()
        registry.collect_context(MODAL)

        if after:
            serve_modal()
        else:
            intercepts.clear()

        assert registry.collect_context(MODAL).context_data == expected

    @pytest.mark.parametrize(
        ("guarded", "served"),
        [
            pytest.param(True, False, id="table-publish"),
            pytest.param(False, True, id="registry-write"),
        ],
    )
    def test_the_admission_graph_follows_its_stamps(
        self, *, guarded: bool, served: bool
    ) -> None:
        registry = PageContextRegistry()
        declare(registry, _LINE_DECLARED)
        registry.register_context(TARGET, "title", returning("t"), guard=guarded)
        if served:
            serve_modal()
        before = registry.admission_graph(MODAL)

        registry.register_context(TARGET, "title", returning("t"), guard=True)
        serve_modal()

        assert before is None
        assert registry.admission_graph(MODAL) is registry.graph(MODAL)

    @pytest.mark.parametrize(
        ("source", "level"),
        [
            pytest.param(SECTION, -1, id="above-the-target"),
            pytest.param(TARGET, -1, id="target"),
            pytest.param(CARRIER, 1, id="carrier"),
        ],
    )
    def test_a_failure_is_blamed_on_its_level(self, source: Path, level: int) -> None:
        registry = PageContextRegistry()
        declare(registry, _LINE_DECLARED)
        registry.register_context(
            source, "broken", failing("broken"), inherit_context=True
        )
        serve_modal()

        with blaming() as blamed, pytest.raises(ValueError, match="broken"):
            registry.collect_context(MODAL)

        assert blamed.level(registry.inherited_levels(MODAL)) == level


class TestDeclaredGuard:
    """`@context(guard=...)` records whether a gated callable runs before the shell."""

    @pytest.mark.parametrize("guard", [True, False])
    def test_a_declaration_reaches_the_entry_and_the_graph(
        self, *, guard: bool
    ) -> None:
        registry = PageContextRegistry()
        path = Path("/guard/page.py")

        registry.register_context(path, "product", lambda: 1, guard=guard)

        assert registry._context_registry[path]["product"].guard is guard
        assert registry.graph(path).steps[0].guard is guard
        assert registry.run_steps(path).guarded is guard
        assert registry.graph(path).guarded is guard

    def test_the_decorator_declares_the_guard(self) -> None:
        manager = Page()

        @manager.context("product", guard=True)
        def product() -> int:
            return 1

        registry = manager.contexts._context_registry
        assert registry[Path(__file__)]["product"].guard is True
        assert registry[Path(__file__)]["product"].func is product
