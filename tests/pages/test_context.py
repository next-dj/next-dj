from collections.abc import Callable
from pathlib import Path

import pytest
from django.test import override_settings

from next.deps import READS_EVERY, ContextReads, DependencyResolver
from next.pages.context import Context, ContextByDefaultProvider, ContextByNameProvider
from next.pages.registry import PageContextRegistry
from tests.support import counting_provider, inspect_parameter, routed, write_page


def _noting(calls: list[str], name: str, value: object) -> Callable[[], object]:
    def provide() -> object:
        calls.append(name)
        return value

    return provide


def _pages(tmp_path: Path) -> tuple[Path, Path]:
    ancestor = tmp_path / "page.py"
    child = tmp_path / "child" / "page.py"
    child.parent.mkdir()
    for path in (ancestor, child):
        path.write_text("x = 1\n")
    return ancestor, child


def _inherited_under_keyless(registry, tmp_path: Path, calls: list[str]) -> Path:
    ancestor, child = _pages(tmp_path)
    registry.register_context(
        ancestor, "title", _noting(calls, "site", "Site"), inherit_context=True
    )
    registry.register_context(child, None, _noting(calls, "docs", {"title": "Docs"}))
    return child


def _kwarg_under_keyless(registry, tmp_path: Path, calls: list[str]) -> Path:
    _ancestor, child = _pages(tmp_path)
    registry.register_context(child, None, _noting(calls, "docs", {"pk": 2}))
    return child


def _keyed_after_keyless(registry, tmp_path: Path, calls: list[str]) -> Path:
    _ancestor, child = _pages(tmp_path)
    registry.register_context(child, None, _noting(calls, "docs", {"title": "x"}))
    registry.register_context(child, "title", _noting(calls, "title", "Title"))
    return child


def _shielded_from_keyless(registry, tmp_path: Path, calls: list[str]) -> Path:
    _ancestor, child = _pages(tmp_path)
    registry.register_context(
        child, "title", _noting(calls, "title", "Title"), inherit_context=True
    )
    registry.register_context(
        child, None, _noting(calls, "docs", {"title": "x"}), inherit_context=True
    )
    return child


class TestReadScopedContext:
    """`reads=` keeps a page callable whose key no read names out of the render."""

    @pytest.mark.parametrize(
        ("reads", "called"),
        [
            pytest.param(None, ["a", "b", "c"], id="full-render"),
            pytest.param(READS_EVERY, ["a", "b", "c"], id="every"),
            pytest.param(ContextReads(keys=frozenset()), [], id="nothing"),
            pytest.param(ContextReads(keys=frozenset({"a"})), ["a"], id="one"),
            pytest.param(
                ContextReads(keys=frozenset({"a", "b"})), ["a", "b"], id="two"
            ),
        ],
    )
    def test_only_the_read_providers_run(
        self, tmp_path, reads: ContextReads | None, called: list[str]
    ) -> None:
        registry = PageContextRegistry()
        page_path = tmp_path / "page.py"
        calls: list[str] = []
        for name in ("a", "b", "c"):
            registry.register_context(page_path, name, counting_provider(calls, name))

        result = registry.collect_context(page_path, reads=reads)

        assert sorted(calls) == called
        assert sorted(result.context_data) == called

    @pytest.mark.parametrize(
        ("register", "key", "called"),
        [
            pytest.param(
                _inherited_under_keyless, "title", ["docs", "site"], id="inherited"
            ),
            pytest.param(_kwarg_under_keyless, "pk", ["docs"], id="url-kwarg"),
            pytest.param(_keyed_after_keyless, "title", ["title"], id="own-keyed"),
            pytest.param(_shielded_from_keyless, "title", ["title"], id="shielded"),
        ],
    )
    def test_a_read_key_holds_what_a_full_render_holds(
        self, page_instance, tmp_path, register, key: str, called: list[str]
    ) -> None:
        calls: list[str] = []
        page_path = register(page_instance.contexts, tmp_path, calls)
        full = page_instance.build_render_context(page_path, url_kwargs={"pk": 1})
        calls.clear()

        narrowed = page_instance.build_render_context(
            page_path, url_kwargs={"pk": 1}, reads=ContextReads(keys=frozenset({key}))
        )

        assert narrowed[key] == full[key]
        assert sorted(calls) == called

    @pytest.mark.parametrize(
        ("key", "processors", "called"),
        [
            pytest.param(
                "MEDIA_URL",
                ("django.template.context_processors.media",),
                [],
                id="processor",
            ),
            pytest.param("MEDIA_URL", (), ["spread"], id="no-processor"),
            pytest.param("csrf_token", (), [], id="csrf-token"),
        ],
    )
    def test_a_name_every_render_holds_runs_no_keyless_step(
        self, tmp_path, key: str, processors: tuple[str, ...], called: list[str]
    ) -> None:
        registry = PageContextRegistry()
        page_path = tmp_path / "page.py"
        calls: list[str] = []
        registry.register_context(page_path, None, _noting(calls, "spread", {}))
        engine = {
            "BACKEND": "next.templates.NextTemplates",
            "OPTIONS": {"context_processors": list(processors)},
        }

        with override_settings(TEMPLATES=[engine], NEXT_FRAMEWORK={}):
            registry.collect_context(
                page_path, reads=ContextReads(keys=frozenset({key}))
            )

        assert calls == called

    def test_a_read_token_runs_the_step_keyed_by_it(self, tmp_path) -> None:
        registry = PageContextRegistry()
        page_path = tmp_path / "page.py"
        calls: list[str] = []
        registry.register_context(page_path, None, _noting(calls, "spread", {}))
        registry.register_context(
            page_path, "csrf_token", _noting(calls, "own", "token")
        )

        registry.collect_context(
            page_path, reads=ContextReads(keys=frozenset({"csrf_token"}))
        )

        assert calls == ["own"]

    def test_a_url_kwarg_named_like_the_argument_is_data(
        self, page_instance, tmp_path
    ) -> None:
        page_path = tmp_path / "page.py"
        page_instance.contexts.register_context(page_path, "a", lambda: "a-value")
        page_instance.contexts.register_context(page_path, "b", lambda: "b-value")

        context_data = page_instance.build_render_context(
            page_path,
            url_kwargs={"reads": "abc"},
            reads=ContextReads(keys=frozenset({"a"})),
        )

        assert context_data["reads"] == "abc"
        assert context_data["a"] == "a-value"
        assert "b" not in context_data


class TestInheritedContextThroughGroups:
    """A group `page.py` hands its inherited context to the pages inside the group."""

    def test_the_pages_in_a_group_read_the_group_context(self, root, client) -> None:
        write_page(
            root,
            "(app)",
            "from next.pages import context\n\n\n"
            '@context("section", inherit_context=True)\n'
            "def section():\n"
            '    return "from-group"\n',
        )
        write_page(root, "(app)/dash", "template = 'dash={{ section }}'\n")
        write_page(root, "other", "template = \"other={{ section|default:'none' }}\"\n")

        with routed(root):
            inside = client.get("/dash/").content.decode().strip()
            outside = client.get("/other/").content.decode().strip()

        assert (inside, outside) == ("dash=from-group", "other=none")


class TestContextProviderBlocking:
    """Only a callable `Context` source sends its parameter to a thread."""

    @pytest.mark.parametrize(
        ("source", "blocks"),
        [
            pytest.param(None, False, id="own-name"),
            pytest.param("title", False, id="named-key"),
            pytest.param(42, False, id="constant"),
            pytest.param(lambda: "x", True, id="callable"),
        ],
    )
    def test_by_default_blocks_for_a_callable_source(self, source, blocks) -> None:
        """A key or a constant reads memory, a factory runs user code."""
        provider = ContextByDefaultProvider(DependencyResolver())
        param = inspect_parameter("value", default=Context(source))
        assert provider.static_blocking(param) is blocks

    def test_by_name_never_blocks(self) -> None:
        """A value already in `context_data` is filled on the loop."""
        assert ContextByNameProvider().static_blocking(inspect_parameter("x")) is False
