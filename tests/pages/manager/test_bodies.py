import asyncio
from unittest import mock

import pytest

from next import djx
from next.pages import page
from next.pages.loaders import load_page_module, load_python_module_memo
from next.pages.manager import Built, render as manager_render
from tests.support import build_page_request
from tests.support.pages import loaded_page


_BROKEN_SYNTAX = "def render( invalid syntax {\n"


_ASYNC_CONTEXT = (
    "from next.pages import context\n\n"
    "@context('rows')\n"
    "async def rows():\n"
    "    return [1, 2]\n\n"
    "@context('total')\n"
    "def total(rows):\n"
    "    return len(rows)\n\n"
    "template = '{{ total }}'\n"
)


class TestResolvePageBodyWithoutRender:
    """`resolve_page_body` falls to the static body for a module with no render."""

    def test_module_without_render_resolves_its_static_body(
        self, page_instance, tmp_path
    ) -> None:
        """A page.py carrying only a template attribute has no per-request body."""
        page_file = tmp_path / "page.py"
        page_file.write_text('template = "<p>static</p>"')

        module = load_python_module_memo(page_file)
        resolution = page_instance.resolve_page_body(page_file, module, dep_cache={})

        assert isinstance(resolution.body, djx.Template)
        assert resolution.body.source == "<p>static</p>"
        assert resolution.http_response is None
        assert resolution.dynamic is False

    def test_a_page_without_a_module_resolves_its_loader_body(
        self, page_instance, tmp_path
    ) -> None:
        """A `template.djx`-only page has no module to carry a `render()`."""
        (tmp_path / "template.djx").write_text("<p>virtual</p>")

        resolution = page_instance.resolve_page_body(
            tmp_path / "page.py", None, dep_cache={}
        )

        assert isinstance(resolution.body, djx.Template)
        assert resolution.body.source == "<p>virtual</p>"
        assert resolution.dynamic is False


class TestLoadStaticBodyEdgeCases:
    """`Page._load_static_body` edge cases."""

    def test_unreadable_template_djx_returns_empty(
        self, page_instance, tmp_path
    ) -> None:
        """UnicodeDecodeError on `template.djx` yields an empty body, not a crash."""
        template_djx = tmp_path / "template.djx"
        template_djx.write_bytes(b"\xff\xfe invalid utf-8")
        page_file = tmp_path / "page.py"
        page_file.write_text("")
        assert page_instance._load_static_body(page_file, None) == ""


class TestAsyncBody:
    """An `async def render` is awaited, any other body resolves in one segment."""

    def test_an_async_render_body_is_dynamic(self, tmp_path) -> None:
        page_file = loaded_page(
            tmp_path, "async def render(request):\n    return '<b>async</b>'\n"
        )
        module, _error = load_page_module(page_file)

        resolution = asyncio.run(
            page.aresolve_page_body(
                page_file, module, build_page_request(), dep_cache={}
            )
        )

        assert resolution.body == "<b>async</b>"
        assert resolution.dynamic is True

    def test_an_async_render_returning_no_body_is_refused(self, tmp_path) -> None:
        page_file = loaded_page(tmp_path, "async def render():\n    return 1\n")
        module, _error = load_page_module(page_file)

        with pytest.raises(TypeError, match="must return a str, a compiled Template"):
            asyncio.run(page.aresolve_page_body(page_file, module, dep_cache={}))

    def test_a_static_body_resolves_in_one_segment(self, tmp_path) -> None:
        page_file = loaded_page(tmp_path, "template = '<p>static</p>'\n")
        module, _error = load_page_module(page_file)

        resolution = asyncio.run(
            page.aresolve_page_body(page_file, module, dep_cache={})
        )

        assert isinstance(resolution.body, djx.Template)
        assert resolution.body.source == "<p>static</p>"
        assert resolution.dynamic is False

    def test_a_prepared_context_skips_the_collection(self, tmp_path) -> None:
        page_file = loaded_page(tmp_path, "template = '{{ value }}'\n")

        with mock.patch.object(page.contexts, "collect_context") as collect:
            html = page.render_composed(
                page_file,
                djx.Template("{{ value }}"),
                dep_cache={},
                built=Built({"value": "ready"}, 0.0),
            )

        assert html == "ready"
        assert collect.call_count == 0

    def test_a_render_builds_an_async_context_through_the_bridge(
        self, tmp_path
    ) -> None:
        page_file = loaded_page(tmp_path, _ASYNC_CONTEXT)

        with mock.patch.object(
            manager_render, "bridged_scope", wraps=manager_render.bridged_scope
        ) as bridged:
            html = page.render(page_file, build_page_request())

        assert html == "2"
        assert bridged.call_count == 1


class TestRenders:
    """`renders` reads whether a `render()` builds the body, without running it."""

    def test_a_page_with_a_render_is_read_unrun(self, tmp_path) -> None:
        page_file = loaded_page(tmp_path, "def render():\n    raise LookupError\n")

        assert page.renders(page_file) is True

    def test_a_templated_page_has_a_source(self, tmp_path) -> None:
        assert page.renders(loaded_page(tmp_path, "template = 'x'\n")) is False

    def test_a_page_without_a_module_has_a_source(self, tmp_path) -> None:
        (tmp_path / "template.djx").write_text("x")

        assert page.renders(tmp_path / "page.py") is False


class TestStaticTemplate:
    """A static body resolved per request compiles once while its source holds."""

    def test_an_unchanged_source_reuses_its_compile(self, tmp_path) -> None:
        page_file = loaded_page(tmp_path, "template = '<p>static</p>'\n")
        module = load_python_module_memo(page_file)

        first = page._static_template(page_file, module)

        assert page._static_template(page_file, module) is first

    def test_a_changed_source_compiles_again(self, tmp_path) -> None:
        page_file = loaded_page(tmp_path, "template = '<p>static</p>'\n")
        module = load_python_module_memo(page_file)
        first = page._static_template(page_file, module)
        module.template = "<p>moved</p>"

        moved = page._static_template(page_file, module)

        assert moved is not first
        assert moved.source == "<p>moved</p>"
