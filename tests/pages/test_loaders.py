import logging
import os
import threading
import time
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Never
from unittest.mock import MagicMock, patch
from urllib.parse import quote

import pytest
from django.http import HttpRequest
from django.test import override_settings

import next.pages.loaders as loaders_module
from next.caches import BoundedCache
from next.conf import next_framework_settings
from next.errors import AsyncCallableError, SettingError
from next.introspect import current_load
from next.pages.loaders import (
    NO_BOUNDARIES,
    AncestorStamps,
    DjxTemplateLoader,
    ErrorBoundary,
    LayoutTemplateLoader,
    PageBoundary,
    PageModuleImportError,
    PythonTemplateLoader,
    TemplateLoader,
    _climb,
    _dirs_inside,
    _is_root_layout,
    _page_roots,
    _routed_root,
    _split_ancestry,
    _wrapper_of,
    build_registered_loaders,
    forget_layout_texts,
    forget_page_roots,
    has_body,
    has_load_errors,
    last_load_error,
    layout_chain,
    layout_ids,
    layout_root_scan,
    layout_stamps,
    load_page_module,
    load_python_module_memo,
    module_generation,
    module_stamps,
    module_string_lists,
    module_version,
    page_boundaries,
    page_tree_depth,
    reset_module_memo,
    serves,
    shared_layouts,
    template_source,
)
from next.pages.placeholder import BODY_TAG, ROOT_MARKER
from next.pages.processors import _get_context_processors, _import_context_processor
from next.stamps import RACY_MTIME_WINDOW_NS, stat_mtime_ns, trusted
from next.utils import MAX_ANCESTOR_WALK_DEPTH
from next.views import page_view
from tests.support import (
    LAYOUT_CONFIG_CASES,
    PAGES_DIRS_CONFIG_CASES,
    TEMPLATE_PRIORITY_CASES,
    TICK_NS,
    LayoutConfigCase,
    PagesDirsConfigCase,
    TemplatePriorityCase,
    default_page_router_config,
    file_router_config_entry,
    rewrite_in_tick,
    touch_later,
)


class TestPythonTemplateLoader:
    """``PythonTemplateLoader`` reading a ``template`` attribute out of ``page.py``."""

    @pytest.mark.parametrize(
        ("file_content", "expected_can_load", "expected_load_result"),
        [
            ('template = "Hello {{ name }}!"', True, "Hello {{ name }}!"),
            ('print("test")', False, None),
            ("invalid python syntax !!!", False, None),
        ],
        ids=["template_attr", "no_template_attr", "invalid_syntax"],
    )
    def test_can_load_and_load_template(
        self,
        python_template_loader,
        tmp_path,
        file_content,
        expected_can_load,
        expected_load_result,
    ) -> None:
        """Only a ``page.py`` defining ``template`` loads, never a bare one."""
        page_file = tmp_path / "page.py"
        page_file.write_text(file_content)

        can_load_result = python_template_loader.can_load(page_file)
        load_result = python_template_loader.load_template(page_file)

        assert can_load_result is expected_can_load
        assert load_result == expected_load_result


class TestDjxTemplateLoader:
    """``DjxTemplateLoader`` reading a sibling ``template.djx``."""

    @pytest.mark.parametrize(
        ("create_djx_file", "djx_content", "expected_result"),
        [
            (
                True,
                "<h1>{{ title }}</h1><p>{{ content }}</p>",
                "<h1>{{ title }}</h1><p>{{ content }}</p>",
            ),
            (False, None, None),
        ],
        ids=["with_djx", "without_djx"],
    )
    def test_load_djx_template(
        self,
        djx_template_loader,
        tmp_path,
        create_djx_file,
        djx_content,
        expected_result,
    ) -> None:
        """A sibling ``template.djx`` loads verbatim, its absence yields ``None``."""
        page_file = tmp_path / "page.py"
        page_file.write_text('print("test")')

        if create_djx_file:
            djx_file = tmp_path / "template.djx"
            djx_file.write_text(djx_content)

        result = djx_template_loader.load_template(page_file)

        assert result == expected_result

    def test_a_bom_never_reaches_the_page_body(self, djx_template_loader, tmp_path):
        """The BOM a Windows editor writes would land mid-document inside a layout."""
        (tmp_path / "template.djx").write_bytes("\ufeff<h1>x</h1>".encode())

        assert djx_template_loader.load_template(tmp_path / "page.py") == "<h1>x</h1>"

    @pytest.mark.parametrize("case", TEMPLATE_PRIORITY_CASES, ids=lambda case: case.id)
    def test_create_url_pattern_template_scenarios(
        self, page_instance, tmp_path, url_parser, case: TemplatePriorityCase
    ) -> None:
        """A ``template`` attribute wins over a sibling ``template.djx`` at render time."""
        page_file = tmp_path / "page.py"
        page_file.write_text(case.page_content)
        (tmp_path / "template.djx").write_text(case.template_djx)

        assert page_instance.create_url_pattern(
            "test", page_file, url_parser, page_view
        )

        # The template is read at the first render, not at pattern creation.
        rendered = page_instance.render(
            page_file, url_kwargs={"title": "Title", "name": "World"}
        )

        expected = case.template.replace("{{ title }}", "Title").replace(
            "{{ name }}", "World"
        )
        assert expected in rendered

    def test_render_djx_template_with_context(self, page_instance, tmp_path) -> None:
        """A ``template.djx`` body interpolates the keyword arguments passed to render."""
        page_file = tmp_path / "page.py"
        page_file.write_text('print("test")')

        djx_file = tmp_path / "template.djx"
        djx_content = "<h1>{{ title }}</h1><p>Hello {{ name }}!</p>"
        djx_file.write_text(djx_content)

        loader = DjxTemplateLoader()
        if loader.can_load(page_file):
            template_content = loader.load_template(page_file)
            if template_content:
                page_instance.register_template(page_file, template_content)

        result = page_instance.render(
            page_file, url_kwargs={"title": "Welcome", "name": "World"}
        )

        assert result == "<h1>Welcome</h1><p>Hello World!</p>"

    def test_render_djx_template_with_django_tags(
        self, page_instance, tmp_path
    ) -> None:
        """Django ``if`` and ``for`` tags inside ``template.djx`` execute normally."""
        page_file = tmp_path / "page.py"
        page_file.write_text('print("test")')

        djx_file = tmp_path / "template.djx"
        djx_content = """
        <h1>{{ title }}</h1>
        {% if items %}
            <ul>
            {% for item in items %}
                <li>{{ item }}</li>
            {% endfor %}
            </ul>
        {% else %}
            <p>No items</p>
        {% endif %}
        """
        djx_file.write_text(djx_content)

        loader = DjxTemplateLoader()
        if loader.can_load(page_file):
            template_content = loader.load_template(page_file)
            if template_content:
                page_instance.register_template(page_file, template_content)

        result = page_instance.render(
            page_file, url_kwargs={"title": "Items", "items": ["Apple", "Banana"]}
        )

        assert "Items" in result
        assert "Apple" in result
        assert "Banana" in result
        assert "<li>" in result

    def test_djx_template_with_context_functions(self, page_instance, tmp_path) -> None:
        """A registered ``@context`` key resolves inside a ``template.djx`` body."""
        page_file = tmp_path / "page.py"
        page_file.write_text("""
from next.pages import context

@context("landing")
def get_landing_data(*args, **kwargs):
    return {
        "title": "Test Title",
        "description": "Test Description"
    }
        """)

        djx_file = tmp_path / "template.djx"
        djx_content = "<h1>{{ landing.title }}</h1><p>{{ landing.description }}</p>"
        djx_file.write_text(djx_content)

        loader = DjxTemplateLoader()
        if loader.can_load(page_file):
            template_content = loader.load_template(page_file)
            if template_content:
                page_instance.register_template(page_file, template_content)

        page_instance.contexts.register_context(
            page_file,
            "landing",
            lambda *args, **kwargs: {
                "title": "Test Title",
                "description": "Test Description",
            },
        )

        result = page_instance.render(page_file)

        assert "<h1>Test Title</h1>" in result
        assert "<p>Test Description</p>" in result


class TestHasBody:
    """`has_body` reads `render`, a `template` string and the loaders, never a layout."""

    @pytest.mark.parametrize(
        ("source", "djx", "expected"),
        [
            ('template = "Hello"', False, True),
            ("def render(request):\n    return 'x'\n", False, True),
            ("x = 1", True, True),
            ("x = 1", False, False),
            ("render = 'not callable'", False, False),
            ("template = 42", False, False),
        ],
        ids=[
            "template_attr",
            "render",
            "template_djx",
            "nothing",
            "render_not_callable",
            "template_not_a_string",
        ],
    )
    def test_reads_the_own_sources(
        self, tmp_path: Path, source: str, *, djx: bool, expected: bool
    ) -> None:
        page_file = tmp_path / "page.py"
        page_file.write_text(source)
        if djx:
            (tmp_path / "template.djx").write_text("<p>x</p>")
        assert has_body(page_file, load_python_module_memo(page_file)) is expected

    @pytest.mark.parametrize("where", ["sibling", "ancestor"])
    def test_a_layout_is_no_body(self, tmp_path: Path, where: str) -> None:
        page_dir = tmp_path / "a"
        page_dir.mkdir()
        layout_dir = page_dir if where == "sibling" else tmp_path
        (layout_dir / "layout.djx").write_text("<main>{% template %}</main>")
        page_file = page_dir / "page.py"
        page_file.write_text("x = 1")
        assert has_body(page_file, load_python_module_memo(page_file)) is False

    def test_a_virtual_page_has_its_template_for_a_body(self, tmp_path: Path) -> None:
        (tmp_path / "template.djx").write_text("<p>x</p>")
        assert has_body(tmp_path / "page.py", None) is True


class TestServes:
    """`serves` routes a page with a body, a broken file, and a virtual page."""

    def test_a_page_without_a_body_serves_nothing(self, tmp_path: Path) -> None:
        (tmp_path / "layout.djx").write_text("<main>{% template %}</main>")
        page_file = tmp_path / "page.py"
        page_file.write_text("x = 1")
        assert serves(page_file, *load_page_module(page_file)) is False

    def test_a_broken_page_serves_its_error(self, tmp_path: Path) -> None:
        page_file = tmp_path / "page.py"
        page_file.write_text("raise RuntimeError('boom')")
        assert serves(page_file, *load_page_module(page_file)) is True

    def test_a_file_that_loads_no_module_serves_nothing(self, tmp_path: Path) -> None:
        page_file = tmp_path / "page.py"
        page_file.write_text("x = 1")
        (tmp_path / "template.djx").write_text("<p>x</p>")
        assert serves(page_file, None, None) is False

    def test_a_virtual_page_serves_its_template(self, tmp_path: Path) -> None:
        (tmp_path / "template.djx").write_text("<p>x</p>")
        assert serves(tmp_path / "page.py", None, None) is True


class TestLayoutTemplateLoader:
    """``LayoutTemplateLoader`` discovering and composing the ``layout.djx`` chain."""

    @pytest.mark.parametrize(
        ("create_layout", "create_template", "expected_can_load"),
        [
            (True, True, True),
            (False, True, False),
            (True, False, True),
            (False, False, False),
        ],
        ids=["layout_and_template", "template_only", "layout_only", "neither"],
    )
    def test_can_load_with_layout_files(
        self, tmp_path, create_layout, create_template, expected_can_load
    ) -> None:
        """An ancestor ``layout.djx`` alone makes the page loadable."""
        loader = LayoutTemplateLoader()

        sub_dir = tmp_path / "sub" / "nested"
        sub_dir.mkdir(parents=True)

        if create_layout:
            layout_file = tmp_path / "layout.djx"
            layout_file.write_text("<html><body>{% template %}</body></html>")

        if create_template:
            template_file = sub_dir / "template.djx"
            template_file.write_text("<h1>Test Content</h1>")

        page_file = sub_dir / "page.py"

        result = loader.can_load(page_file)
        assert result is expected_can_load

    def test_shared_layouts_with_next_pages_config(self, tmp_path) -> None:
        """Layout roots configured on a page backend contribute their ``layout.djx``."""
        layout_file = tmp_path / "layout.djx"
        layout_file.write_text("layout content")

        with override_settings(
            NEXT_FRAMEWORK={"PAGE_BACKENDS": default_page_router_config(tmp_path)}
        ):
            result = shared_layouts()

        assert len(result) == 1
        assert layout_file in result

    def test_shared_layouts_when_routers_not_list(self) -> None:
        """When ``ROUTERS`` is not a list, skip scanning (defensive)."""
        mock_nf = SimpleNamespace(
            PAGE_BACKENDS="not-a-list", URL_NAME_TEMPLATE="page_{name}"
        )
        with patch("next.pages.loaders.next_framework_settings", mock_nf):
            assert shared_layouts() == ()

    @pytest.mark.parametrize("case", LAYOUT_CONFIG_CASES, ids=lambda case: case.id)
    def test_shared_layouts_scenarios(self, case: LayoutConfigCase) -> None:
        """A malformed entry or a missing directory contributes no layout files."""
        with override_settings(NEXT_FRAMEWORK={"PAGE_BACKENDS": list(case.config)}):
            assert shared_layouts() == ()

    @pytest.mark.parametrize("case", PAGES_DIRS_CONFIG_CASES, ids=lambda case: case.id)
    def test_get_pages_dirs_for_config_scenarios(
        self, tmp_path, case: PagesDirsConfigCase
    ) -> None:
        """Only existing ``DIRS`` become page roots, ``APP_DIRS`` alone gives none."""
        config = file_router_config_entry(
            app_dirs=case.app_dirs,
            dirs=[str(tmp_path)] if case.roots_the_tree else None,
        )
        expected = [tmp_path.resolve()] if case.roots_the_tree else []

        assert LayoutTemplateLoader()._get_pages_dirs_for_config(config) == expected

    def test_get_pages_dirs_for_config_empty_when_dirs_missing(self) -> None:
        """Missing ``DIRS`` behaves like an empty list."""
        loader = LayoutTemplateLoader()
        result = loader._get_pages_dirs_for_config({})
        assert result == []

    def test_get_pages_dirs_for_config_string_base_dir(self, tmp_path) -> None:
        """String ``BASE_DIR`` is normalized like in the file router."""
        loader = LayoutTemplateLoader()
        with patch("next.utils.settings") as mock_settings:
            mock_settings.BASE_DIR = str(tmp_path)
            out = loader._get_pages_dirs_for_config({"DIRS": []})
        assert out == []

    def test_get_pages_dirs_for_config_dirs_list(self, tmp_path) -> None:
        """Existing directory paths in ``DIRS`` are resolved."""
        loader = LayoutTemplateLoader()
        config = {"DIRS": [str(tmp_path)]}
        result = loader._get_pages_dirs_for_config(config)
        assert len(result) == 1
        assert result[0] == Path(tmp_path).resolve()

    @pytest.mark.parametrize(
        ("sibling_layout", "expected"),
        [
            (True, "<ancestor><h1>Body</h1></ancestor>"),
            (False, "<ancestor>{% #template %}<h1>Body</h1>{% /template %}</ancestor>"),
        ],
        ids=["with_local_layout", "without_local_layout"],
    )
    def test_compose_body_pairs_a_body_no_local_layout_owns(
        self, tmp_path, sibling_layout, expected
    ) -> None:
        """A body becomes a paired placeholder only when no local layout owns it."""
        loader = LayoutTemplateLoader()
        (tmp_path / "layout.djx").write_text("<ancestor>{% template %}</ancestor>")
        page_dir = tmp_path / "sub"
        page_dir.mkdir()
        if sibling_layout:
            (page_dir / "layout.djx").write_text("{% template %}")

        result = loader.compose_body("<h1>Body</h1>", page_dir / "page.py")

        assert result == expected

    def test_find_layout_files_with_duplicate_additional_layouts(
        self, tmp_path
    ) -> None:
        """A configured root that repeats the local layout is not counted twice."""
        loader = LayoutTemplateLoader()

        layout_file = tmp_path / "layout.djx"
        layout_file.write_text("layout content")

        template_file = tmp_path / "template.djx"
        template_file.write_text("template content")

        page_file = tmp_path / "page.py"

        with override_settings(
            NEXT_FRAMEWORK={"PAGE_BACKENDS": default_page_router_config(tmp_path)}
        ):
            result = loader._find_layout_files(page_file)

        assert len(result) == 1
        assert layout_file in result

    def test_shared_layouts_with_duplicate_layouts(self, tmp_path) -> None:
        """Two backends pointing at one root yield that root's layout once."""
        layout_file = tmp_path / "layout.djx"
        layout_file.write_text("layout content")

        config = default_page_router_config(tmp_path) + default_page_router_config(
            tmp_path
        )

        with override_settings(NEXT_FRAMEWORK={"PAGE_BACKENDS": config}):
            result = shared_layouts()

        assert len(result) == 1
        assert layout_file in result

    def test_shared_layouts_hands_back_an_immutable_memo(self, tmp_path) -> None:
        """Every walk reads the one memo, so no caller may reorder it."""
        (tmp_path / "layout.djx").write_text("layout content")

        with override_settings(
            NEXT_FRAMEWORK={"PAGE_BACKENDS": default_page_router_config(tmp_path)}
        ):
            first = shared_layouts()

            assert first is shared_layouts()
            with pytest.raises(AttributeError, match="no attribute 'append'"):
                first.append(tmp_path / "late.djx")

    def test_find_layout_files_with_additional_layouts_already_present(
        self, tmp_path
    ) -> None:
        """A configured root above the page adds nothing the local walk already found."""
        loader = LayoutTemplateLoader()

        parent_dir = tmp_path / "parent"
        parent_dir.mkdir()
        local_layout = parent_dir / "layout.djx"
        local_layout.write_text("local layout")

        child_dir = parent_dir / "child"
        child_dir.mkdir()
        template_file = child_dir / "template.djx"
        template_file.write_text("template content")

        page_file = child_dir / "page.py"

        with override_settings(
            NEXT_FRAMEWORK={"PAGE_BACKENDS": default_page_router_config(parent_dir)}
        ):
            result = loader._find_layout_files(page_file)

        assert len(result) == 1
        assert local_layout in result

    def test_find_layout_files_with_different_additional_layouts(
        self, tmp_path
    ) -> None:
        """A configured root outside the page tree adds its own layout to the chain."""
        loader = LayoutTemplateLoader()

        local_layout = tmp_path / "layout.djx"
        local_layout.write_text("local layout")

        template_file = tmp_path / "template.djx"
        template_file.write_text("template content")

        page_file = tmp_path / "page.py"

        additional_dir = tmp_path / "additional"
        additional_dir.mkdir()
        additional_layout = additional_dir / "layout.djx"
        additional_layout.write_text("additional layout")

        with override_settings(
            NEXT_FRAMEWORK={"PAGE_BACKENDS": default_page_router_config(additional_dir)}
        ):
            result = loader._find_layout_files(page_file)

        assert len(result) == 2
        assert local_layout in result
        assert additional_layout in result

    def test_compose_body_with_single_layout(self, tmp_path) -> None:
        """One ancestor layout wraps the body it composes into its placeholder."""
        loader = LayoutTemplateLoader()
        (tmp_path / "layout.djx").write_text("<html><body>{% template %}</body></html>")
        sub_dir = tmp_path / "sub"
        sub_dir.mkdir()

        result = loader.compose_body("<h1>Test Content</h1>", sub_dir / "page.py")

        assert result == (
            "<html><body>{% #template %}<h1>Test Content</h1>"
            "{% /template %}</body></html>"
        )

    def test_compose_body_with_multiple_layouts(self, tmp_path) -> None:
        """Nested layouts compose outermost first, with the body innermost."""
        loader = LayoutTemplateLoader()
        (tmp_path / "layout.djx").write_text(
            "<html><head><title>Root</title></head><body>{% template %}</body></html>"
        )

        sub_dir = tmp_path / "sub"
        sub_dir.mkdir()
        sub_layout = sub_dir / "layout.djx"
        sub_layout.write_text("<div class='sub-layout'>{% template %}</div>")

        nested_dir = sub_dir / "nested"
        nested_dir.mkdir()

        result = loader.compose_body("<h1>Test Content</h1>", nested_dir / "page.py")

        assert result == (
            "<html><head><title>Root</title></head><body>"
            "<div class='sub-layout'>{% #template %}<h1>Test Content</h1>"
            "{% /template %}</div></body></html>"
        )

    def test_compose_body_leaves_an_empty_slot_for_an_empty_body(
        self, tmp_path
    ) -> None:
        """A layout with no body behind it composes to an empty slot."""
        loader = LayoutTemplateLoader()
        (tmp_path / "layout.djx").write_text("<html><body>{% template %}</body></html>")

        result = loader.compose_body("", tmp_path / "page.py")

        assert result == "<html><body></body></html>"

    @pytest.mark.parametrize(
        "placeholder",
        ["{% template %}", "{%  template  %}", "{%\n  template\n%}"],
        ids=["tight", "padded", "multiline"],
    )
    def test_compose_body_accepts_whitespace_inside_the_tag(
        self, tmp_path, placeholder
    ) -> None:
        """Whitespace inside the placeholder tag composes the same as the tight form."""
        loader = LayoutTemplateLoader()
        (tmp_path / "layout.djx").write_text(f"<html>{placeholder}</html>")

        result = loader.compose_body("<h1>Body</h1>", tmp_path / "page.py")

        assert result == "<html><h1>Body</h1></html>"

    def test_compose_body_replaces_the_paired_placeholder_and_its_fallback(
        self, tmp_path
    ) -> None:
        """A composed page takes the place of the whole paired construct."""
        loader = LayoutTemplateLoader()
        (tmp_path / "layout.djx").write_text(
            "<html>{% #template %}<p>no page here</p>{% /template %}</html>"
        )

        result = loader.compose_body("<h1>Body</h1>", tmp_path / "page.py")

        assert result == "<html><h1>Body</h1></html>"

    def test_compose_body_fills_only_the_first_placeholder(self, tmp_path) -> None:
        """A layout with two placeholders composes the page into the first one."""
        loader = LayoutTemplateLoader()
        (tmp_path / "layout.djx").write_text(
            "<html>{% template %}<hr>{% #template %}<p>spare</p>{% /template %}</html>"
        )

        result = loader.compose_body("<h1>Body</h1>", tmp_path / "page.py")

        assert result == (
            "<html><h1>Body</h1><hr>{% #template %}<p>spare</p>{% /template %}</html>"
        )

    def test_compose_body_passes_over_a_layout_with_no_placeholder(
        self, tmp_path
    ) -> None:
        """A layout naming no placeholder cannot host the page, so the chain goes on."""
        loader = LayoutTemplateLoader()
        (tmp_path / "layout.djx").write_text("<html>{% template %}</html>")
        sub_dir = tmp_path / "sub"
        sub_dir.mkdir()
        (sub_dir / "layout.djx").write_text("<div>no hole here</div>")
        nested_dir = sub_dir / "nested"
        nested_dir.mkdir()

        result = loader.compose_body("<h1>Body</h1>", nested_dir / "page.py")

        assert result == "<html>{% #template %}<h1>Body</h1>{% /template %}</html>"

    def test_the_ancestor_walk_stops_at_the_depth_cap(self, tmp_path) -> None:
        """A layout further up than the cap is out of reach, so the walk ends there."""
        loader = LayoutTemplateLoader()
        deepest = tmp_path.joinpath(*["d"] * MAX_ANCESTOR_WALK_DEPTH)
        deepest.mkdir(parents=True)
        near_layout = deepest.parent / "layout.djx"
        near_layout.write_text("near layout")
        (tmp_path / "layout.djx").write_text("layout above the cap")

        layout_files = loader._find_layout_files(deepest / "page.py")

        assert layout_files == [near_layout]

    def test_find_layout_files(self, tmp_path) -> None:
        """The walk collects every ``layout.djx`` from the page up to the tree root."""
        loader = LayoutTemplateLoader()

        sub_dir = tmp_path / "sub" / "nested"
        sub_dir.mkdir(parents=True)

        root_layout = tmp_path / "layout.djx"
        root_layout.write_text("root layout")

        sub_layout = tmp_path / "sub" / "layout.djx"
        sub_layout.write_text("sub layout")

        page_file = sub_dir / "page.py"
        layout_files = loader._find_layout_files(page_file)

        assert len(layout_files) == 2
        assert sub_layout in layout_files
        assert root_layout in layout_files

    def test_layout_sources_reports_every_walked_directory(self, tmp_path) -> None:
        """A page under no routed tree hands back every directory it visited."""
        loader = LayoutTemplateLoader()

        sub_dir = tmp_path / "sub" / "nested"
        sub_dir.mkdir(parents=True)
        layout = tmp_path / "sub" / "layout.djx"
        layout.write_text("sub layout")

        layout_files, watched_dirs = loader.layout_sources(sub_dir / "page.py")

        assert layout_files == [layout]
        assert watched_dirs[:3] == [sub_dir, tmp_path / "sub", tmp_path]
        assert watched_dirs[-1].parent == watched_dirs[-1].parent.parent

    def test_the_watched_directories_stop_at_the_page_root(self, tmp_path) -> None:
        """A page inside a routed tree watches no directory above that tree.

        The layout above still joins the chain, only the mtime watch stops.
        """
        loader = LayoutTemplateLoader()

        root = tmp_path / "site"
        page_dir = root / "sub"
        page_dir.mkdir(parents=True)
        outer_layout = tmp_path / "layout.djx"
        outer_layout.write_text("layout above the tree")
        root_layout = root / "layout.djx"
        root_layout.write_text("root layout")

        with override_settings(
            NEXT_FRAMEWORK={"PAGE_BACKENDS": default_page_router_config(root)}
        ):
            layout_files, watched_dirs = loader.layout_sources(page_dir / "page.py")

        assert layout_files == [root_layout, outer_layout]
        assert watched_dirs == [page_dir, root]

    def test_the_outermost_page_root_bounds_the_watched_directories(
        self, tmp_path
    ) -> None:
        """Two routed trees on one path watch up to the outer one, where layouts wrap."""
        loader = LayoutTemplateLoader()

        outer = tmp_path / "site"
        inner = outer / "admin"
        inner.mkdir(parents=True)
        config = default_page_router_config(outer) + default_page_router_config(inner)

        with override_settings(NEXT_FRAMEWORK={"PAGE_BACKENDS": config}):
            _, watched_dirs = loader.layout_sources(inner / "page.py")

        assert watched_dirs == [inner, outer]

    def test_the_memoised_page_roots_survive_a_second_walk(self, tmp_path) -> None:
        """The routers are built once, so the second walk reads the memo."""
        root = tmp_path / "site"
        root.mkdir()

        with override_settings(
            NEXT_FRAMEWORK={"PAGE_BACKENDS": default_page_router_config(root)}
        ):
            first = _page_roots()
            second = _page_roots()

        assert first == second == (root,)

    def test_an_app_list_change_drops_the_memoised_page_roots(self) -> None:
        """An `APP_DIRS` router routes new trees when the app list moves."""
        _page_roots()

        with override_settings(INSTALLED_APPS=["django.contrib.contenttypes"]):
            assert loaders_module._page_roots.cache_info().currsize == 0

    def test_forgetting_the_page_roots_asks_the_routers_again(self, tmp_path) -> None:
        """A reload from code moves what the routers report, memo and all."""
        first = tmp_path / "one"
        second = tmp_path / "two"
        forget_page_roots()
        try:
            with patch.object(
                loaders_module, "get_pages_directories_for_watch", return_value=[first]
            ):
                assert _page_roots() == (first,)
            with patch.object(
                loaders_module,
                "get_pages_directories_for_watch",
                return_value=[first, second],
            ):
                assert _page_roots() == (first,)
                forget_page_roots()

                assert _page_roots() == (first, second)
        finally:
            forget_page_roots()

    def test_the_tree_depth_is_measured_once_per_set_of_roots(self, tmp_path) -> None:
        """A second ask resolves nothing, and new page trees measure the depth again."""
        (tmp_path / "a" / "b").mkdir(parents=True)
        # Repointed after the first ask, the link would measure 2 if resolved again.
        page_dir = tmp_path / "link"
        page_dir.symlink_to(tmp_path / "a" / "b")
        forget_page_roots()
        try:
            with patch.object(
                loaders_module,
                "get_pages_directories_for_watch",
                return_value=[tmp_path.resolve()],
            ):
                assert page_tree_depth(page_dir) == 3
                page_dir.unlink()
                page_dir.symlink_to(tmp_path / "a")
                assert page_tree_depth(page_dir) == 3
            forget_page_roots()
            with patch.object(
                loaders_module,
                "get_pages_directories_for_watch",
                return_value=[tmp_path.resolve()],
            ):
                assert page_tree_depth(page_dir) == 2
        finally:
            forget_page_roots()

    @pytest.mark.parametrize(
        "layouts",
        [[], ["."], [".."], [".", "..", "../.."]],
        ids=["none", "sibling", "ancestor", "chain"],
    )
    def test_the_skeleton_holds_one_body_tag_where_a_body_composes(
        self, tmp_path, layouts
    ) -> None:
        """The skeleton is the chain composed around the body tag, which it holds once."""
        loader = LayoutTemplateLoader()

        page_dir = tmp_path / "a" / "b"
        page_dir.mkdir(parents=True)
        page_file = page_dir / "page.py"
        page_file.write_text("x = 1")
        for index, relative in enumerate(layouts):
            target = (page_dir / relative).resolve() / "layout.djx"
            target.write_text(f'<div class="l{index}">{{% template %}}</div>')

        skeleton = loader.compose_skeleton(page_file)
        tag = f"{{% {BODY_TAG} %}}"

        assert skeleton == loader.compose_body(tag, page_file)
        assert skeleton.count(tag) == 1

    def test_compose_layout_hierarchy_skips_a_verbatim_placeholder(
        self, tmp_path
    ) -> None:
        """A placeholder under ``{% verbatim %}`` is text, so the real hole is filled."""
        loader = LayoutTemplateLoader()
        layout_file = tmp_path / "layout.djx"
        layout_file.write_text(
            "{% verbatim %}{% template %}{% endverbatim %}<main>{% template %}</main>"
        )

        result = loader._compose_layout_hierarchy("<p>body</p>", [layout_file])

        assert result == (
            "{% verbatim %}{% template %}{% endverbatim %}<main><p>body</p></main>"
        )

    def test_compose_layout_hierarchy_skips_a_commented_placeholder(
        self, tmp_path
    ) -> None:
        """A placeholder inside ``{% comment %}`` fills nothing either."""
        loader = LayoutTemplateLoader()
        layout_file = tmp_path / "layout.djx"
        layout_file.write_text(
            "{% comment %}{% template %}{% endcomment %}<main>{% template %}</main>"
        )

        result = loader._compose_layout_hierarchy("<p>body</p>", [layout_file])

        assert result.endswith("<main><p>body</p></main>")

    def test_compose_layout_hierarchy_fills_a_paired_placeholder_whole(
        self, tmp_path
    ) -> None:
        """A placeholder inside the fallback belongs to it, so the pair fills as one."""
        loader = LayoutTemplateLoader()
        layout_file = tmp_path / "layout.djx"
        layout_file.write_text(
            "<main>{% #template %}<i>{% template %}</i>{% /template %}</main>"
        )

        result = loader._compose_layout_hierarchy("<p>body</p>", [layout_file])

        assert result == "<main><p>body</p></main>"

    def test_compose_layout_hierarchy_exception_handling(self, tmp_path) -> None:
        """A layout that cannot be read leaves the body unwrapped instead of raising."""
        loader = LayoutTemplateLoader()

        layout_file = tmp_path / "layout.djx"
        layout_file.write_text("test")

        template_file = tmp_path / "template.djx"
        template_file.write_text("test")

        with patch("pathlib.Path.read_text", side_effect=OSError("Mocked error")):
            result = loader._compose_layout_hierarchy("test content", [layout_file])
            assert result == "test content"

    def test_compose_body_without_layouts_keeps_the_body_verbatim(
        self, tmp_path
    ) -> None:
        """A page with no layout above it composes to its own body."""
        loader = LayoutTemplateLoader()
        page_file = tmp_path / "page.py"
        page_file.write_text("template = 'test'")

        assert loader.can_load(page_file) is False
        assert loader.compose_body("<h1>Body</h1>", page_file) == "<h1>Body</h1>"


class TestContextProcessors:
    """Resolving context processors from page backends and from ``TEMPLATES``."""

    def test_get_context_processors_empty_config(self, page_instance) -> None:
        """No backends and no ``TEMPLATES`` resolve to no processors."""
        with override_settings(NEXT_FRAMEWORK={"PAGE_BACKENDS": []}, TEMPLATES=[]):
            processors = _get_context_processors()
            assert processors == []

    def test_get_context_processors_no_context_processors(self, page_instance) -> None:
        """A backend that declares no processors contributes none."""
        config = [file_router_config_entry(app_dirs=True)]
        with override_settings(NEXT_FRAMEWORK={"PAGE_BACKENDS": config}, TEMPLATES=[]):
            processors = _get_context_processors()
            assert processors == []

    def test_get_context_processors_inherits_from_templates(
        self, page_instance
    ) -> None:
        """A backend silent on processors falls back to the ``TEMPLATES`` list."""

        def test_processor(request):
            return {"test_var": "test_value"}

        def auth_processor(request):
            return {"user": MagicMock()}

        templates_config = [
            {
                "BACKEND": "next.templates.NextTemplates",
                "OPTIONS": {
                    "context_processors": [
                        "test_app.context_processors.test_processor",
                        "test_app.context_processors.auth_processor",
                    ]
                },
            }
        ]

        next_pages_config = [file_router_config_entry(app_dirs=True)]

        with patch("next.pages.processors.import_callable") as mock_import:
            mock_import.side_effect = [test_processor, auth_processor]

            with override_settings(
                TEMPLATES=templates_config,
                NEXT_FRAMEWORK={"PAGE_BACKENDS": next_pages_config},
            ):
                processors = _get_context_processors()
                assert len(processors) == 2
                assert processors[0] == test_processor
                assert processors[1] == auth_processor

    def test_get_context_processors_merges_next_pages_and_templates(
        self, page_instance
    ) -> None:
        """Router and TEMPLATES context_processors merge, the router ones first."""

        def template_processor(request):
            return {"template_var": "template_value"}

        def next_pages_processor(request):
            return {"next_var": "next_value"}

        templates_config = [
            {
                "BACKEND": "next.templates.NextTemplates",
                "OPTIONS": {
                    "context_processors": [
                        "test_app.context_processors.template_processor"
                    ]
                },
            }
        ]
        next_pages_config = [
            file_router_config_entry(
                app_dirs=True,
                options={
                    "context_processors": [
                        "test_app.context_processors.next_pages_processor"
                    ]
                },
            )
        ]

        with patch("next.pages.processors.import_callable") as mock_import:
            mock_import.side_effect = [next_pages_processor, template_processor]
            with override_settings(
                TEMPLATES=templates_config,
                NEXT_FRAMEWORK={"PAGE_BACKENDS": next_pages_config},
            ):
                processors = _get_context_processors()
                assert len(processors) == 2
                assert processors[0] == next_pages_processor
                assert processors[1] == template_processor

    def test_get_context_processors_deduplicates_by_path(self, page_instance) -> None:
        """Same path in routers and TEMPLATES appears once (first occurrence wins)."""
        shared_path = "test_app.context_processors.shared_processor"

        def shared_processor(request):
            return {"shared": True}

        templates_config = [
            {
                "BACKEND": "next.templates.NextTemplates",
                "OPTIONS": {"context_processors": [shared_path]},
            }
        ]
        next_pages_config = [
            file_router_config_entry(
                app_dirs=True, options={"context_processors": [shared_path]}
            )
        ]
        with (
            patch(
                "next.pages.processors.import_callable", return_value=shared_processor
            ),
            override_settings(
                TEMPLATES=templates_config,
                NEXT_FRAMEWORK={"PAGE_BACKENDS": next_pages_config},
            ),
        ):
            processors = _get_context_processors()
            assert len(processors) == 1
            assert processors[0] == shared_processor

    def test_get_context_processors_fallback_empty_templates(
        self, page_instance
    ) -> None:
        """With empty TEMPLATES and no router processors, result is empty."""
        with override_settings(TEMPLATES=[], NEXT_FRAMEWORK={"PAGE_BACKENDS": []}):
            result = _get_context_processors()
            assert result == []

    def test_get_context_processors_fallback_non_list(self, page_instance) -> None:
        """When TEMPLATES context_processors is not a list, fallback yields empty."""
        templates_config = [
            {
                "BACKEND": "next.templates.NextTemplates",
                "OPTIONS": {"context_processors": "not_a_list"},
            }
        ]
        with override_settings(
            TEMPLATES=templates_config, NEXT_FRAMEWORK={"PAGE_BACKENDS": []}
        ):
            result = _get_context_processors()
            assert result == []

    def test_get_context_processors_with_valid_processors(self, page_instance) -> None:
        """Declared processors are imported and kept in declaration order."""

        def test_processor(request):
            return {"test_var": "test_value"}

        def another_processor(request):
            return {"another_var": "another_value"}

        with patch("next.pages.processors.import_callable") as mock_import:
            mock_import.side_effect = [test_processor, another_processor]

            config = [
                file_router_config_entry(
                    app_dirs=True,
                    options={
                        "context_processors": [
                            "test_app.context_processors.test_processor",
                            "test_app.context_processors.another_processor",
                        ]
                    },
                )
            ]

            with override_settings(
                NEXT_FRAMEWORK={"PAGE_BACKENDS": config}, TEMPLATES=[]
            ):
                processors = _get_context_processors()
                assert len(processors) == 2
                assert processors[0] == test_processor
                assert processors[1] == another_processor

    def test_get_context_processors_with_invalid_processor(self, page_instance) -> None:
        """An unimportable path is warned about and dropped, the rest still load."""
        config = [
            file_router_config_entry(
                app_dirs=True,
                options={
                    "context_processors": [
                        "invalid.module.path",
                        "django.template.context_processors.request",
                    ]
                },
            )
        ]

        with (
            override_settings(NEXT_FRAMEWORK={"PAGE_BACKENDS": config}),
            patch("next.pages.processors.import_callable") as mock_import,
            patch("next.pages.processors.logger.warning") as mock_warning,
        ):
            mock_import.side_effect = [None, lambda request: {"request": request}]
            processors = _get_context_processors()
            real_processors = [
                p for p in processors if callable(p) and not hasattr(p, "_mock_name")
            ]
            assert len(real_processors) == 1
            mock_warning.assert_called_once()

    def test_import_context_processor_non_callable(self, page_instance) -> None:
        """A dotted path naming no callable yields ``None``."""
        assert _import_context_processor("os.path.sep") is None

    def test_render_with_context_processors(self, page_instance, tmp_path) -> None:
        """Processor output reaches the template alongside the render keyword arguments."""
        page_file = tmp_path / "page.py"
        template_str = "<h1>{{ title }}</h1><p>{{ request_var }}</p>"
        page_instance.register_template(page_file, template_str)

        mock_request = HttpRequest()
        mock_request.META = {}

        def test_processor(request):
            return {"request_var": "from_processor"}

        with patch(
            "next.pages.manager.render._get_context_processors",
            return_value=[test_processor],
        ):
            result = page_instance.render(
                page_file, mock_request, url_kwargs={"title": "Test Title"}
            )

            assert "Test Title" in result
            assert "from_processor" in result

    def test_render_without_request_object(self, page_instance, tmp_path) -> None:
        """Without a request the processors never run."""
        page_file = tmp_path / "page.py"
        template_str = "<h1>{{ title }}</h1>"
        page_instance.register_template(page_file, template_str)

        def test_processor(request):
            return {"request_var": "from_processor"}

        with patch(
            "next.pages.manager.render._get_context_processors",
            return_value=[test_processor],
        ):
            result = page_instance.render(page_file, url_kwargs={"title": "Test Title"})

            assert result == "<h1>Test Title</h1>"
            assert "from_processor" not in result

    def test_render_without_context_processors(self, page_instance, tmp_path) -> None:
        """An empty processor list renders through a plain context."""
        page_file = tmp_path / "page.py"
        template_str = "<h1>{{ title }}</h1>"
        page_instance.register_template(page_file, template_str)

        mock_request = HttpRequest()
        mock_request.META = {}

        with patch(
            "next.pages.manager.render._get_context_processors", return_value=[]
        ):
            result = page_instance.render(
                page_file, mock_request, url_kwargs={"title": "Test Title"}
            )

            assert result == "<h1>Test Title</h1>"

    def test_render_with_context_processor_error(self, page_instance, tmp_path) -> None:
        """A raising processor is warned about and skipped, later ones still apply."""
        page_file = tmp_path / "page.py"
        template_str = "<h1>{{ title }}</h1><p>{{ good_var }}</p>"
        page_instance.register_template(page_file, template_str)

        mock_request = HttpRequest()
        mock_request.META = {}

        def error_processor(request) -> Never:
            msg = "Test error"
            raise ValueError(msg)

        def good_processor(request):
            return {"good_var": "good_value"}

        with (
            patch(
                "next.pages.manager.render._get_context_processors",
                return_value=[error_processor, good_processor],
            ),
            patch("next.pages.manager.render.logger") as mock_logger,
        ):
            result = page_instance.render(
                page_file, mock_request, url_kwargs={"title": "Test Title"}
            )

            assert "Test Title" in result
            assert "good_value" in result
            mock_logger.warning.assert_called_once()

    def test_strict_context_reraises_processor_error(
        self, page_instance, tmp_path
    ) -> None:
        """`STRICT_CONTEXT=True` turns processor errors into hard failures."""
        page_file = tmp_path / "page.py"
        page_instance.register_template(page_file, "<h1>{{ title }}</h1>")

        mock_request = HttpRequest()
        mock_request.META = {}

        def error_processor(request) -> Never:
            msg = "boom"
            raise ValueError(msg)

        with (
            override_settings(NEXT_FRAMEWORK={"STRICT_CONTEXT": True}),
            patch(
                "next.pages.manager.render._get_context_processors",
                return_value=[error_processor],
            ),
            pytest.raises(ValueError, match="boom"),
        ):
            page_instance.render(
                page_file, mock_request, url_kwargs={"title": "Test Title"}
            )

    def test_render_with_context_processor_non_dict_return(
        self, page_instance, tmp_path
    ) -> None:
        """A processor returning a non-mapping is ignored, later ones still apply."""
        page_file = tmp_path / "page.py"
        template_str = "<h1>{{ title }}</h1><p>{{ good_var }}</p>"
        page_instance.register_template(page_file, template_str)

        mock_request = HttpRequest()
        mock_request.META = {}

        def non_dict_processor(request) -> str:
            return "not a dict"

        def good_processor(request):
            return {"good_var": "good_value"}

        with patch(
            "next.pages.manager.render._get_context_processors",
            return_value=[non_dict_processor, good_processor],
        ):
            result = page_instance.render(
                page_file, mock_request, url_kwargs={"title": "Test Title"}
            )

            assert "Test Title" in result
            assert "good_value" in result


class TestTemplateLoaderContract:
    """`TemplateLoader` exposes `source_name` and a default `source_path`."""

    def test_built_in_source_names(self) -> None:
        assert DjxTemplateLoader.source_name == "template.djx"
        assert PythonTemplateLoader.source_name == "template"

    def test_the_layout_loader_is_no_chain_loader(self) -> None:
        assert not issubclass(LayoutTemplateLoader, TemplateLoader)

    def test_djx_source_path_returns_sibling_when_exists(self, tmp_path: Path) -> None:
        page_file = tmp_path / "page.py"
        djx = tmp_path / "template.djx"
        djx.write_text("<h1>hi</h1>")
        assert DjxTemplateLoader().source_path(page_file) == djx

    def test_djx_source_path_returns_none_when_missing(self, tmp_path: Path) -> None:
        assert DjxTemplateLoader().source_path(tmp_path / "page.py") is None

    def test_default_source_path_is_none(self, tmp_path: Path) -> None:
        """Custom loaders that do not back a file return None by default."""

        class Stub(TemplateLoader):
            source_name = "stub"

            def can_load(self, _: Path) -> bool:
                return False

            def load_template(self, _: Path) -> str | None:
                return None

        assert Stub().source_path(tmp_path / "page.py") is None


def _module(**attrs: object) -> ModuleType:
    module = ModuleType("page_module")
    vars(module).update(attrs)
    return module


class TestModuleStringLists:
    """`module_string_lists` is the narrow read the assets area needs."""

    def test_returns_one_list_per_requested_name(self) -> None:
        module = _module(styles=["a.css"], scripts=["b.js", "c.js"])
        assert module_string_lists(module, ["styles", "scripts"]) == {
            "styles": ["a.css"],
            "scripts": ["b.js", "c.js"],
        }

    def test_an_unknown_name_reads_as_an_empty_list(self) -> None:
        assert module_string_lists(_module(x=1), ["styles"]) == {"styles": []}

    def test_a_non_sequence_and_its_junk_entries_are_dropped(self) -> None:
        module = _module(styles="a.css", scripts=["b.js", 3, ""])
        assert module_string_lists(module, ["styles", "scripts"]) == {
            "styles": [],
            "scripts": ["b.js"],
        }

    def test_no_names_asked_for_reads_nothing(self) -> None:
        assert module_string_lists(_module(x=1), []) == {}


class TestBuildRegisteredLoaders:
    """`build_registered_loaders` reads `TEMPLATE_LOADERS` and caches."""

    def _reset_cache(self) -> None:
        build_registered_loaders.cache_clear()

    def setup_method(self) -> None:
        self._reset_cache()

    def teardown_method(self) -> None:
        self._reset_cache()

    def test_default_list_loads_djx(self) -> None:
        loaders = build_registered_loaders()
        assert [type(loader) for loader in loaders] == [DjxTemplateLoader]

    @override_settings(
        NEXT_FRAMEWORK={
            "TEMPLATE_LOADERS": [
                "next.pages.loaders.DjxTemplateLoader",
                "next.pages.loaders.PythonTemplateLoader",
            ]
        }
    )
    def test_user_list_replaces_default(self) -> None:
        self._reset_cache()
        loaders = build_registered_loaders()
        assert [type(loader) for loader in loaders] == [
            DjxTemplateLoader,
            PythonTemplateLoader,
        ]

    @override_settings(
        NEXT_FRAMEWORK={
            "TEMPLATE_LOADERS": [
                123,
                "does.not.exist.Loader",
                "next.pages.registry.PageContextRegistry",
                "next.pages.loaders.DjxTemplateLoader",
            ]
        }
    )
    def test_invalid_entries_are_skipped(self) -> None:
        self._reset_cache()
        loaders = build_registered_loaders()
        assert [type(loader) for loader in loaders] == [DjxTemplateLoader]

    def test_settings_reload_resets_cache(self) -> None:
        build_registered_loaders()

        assert build_registered_loaders.cache_info().currsize == 1
        next_framework_settings.reload()
        assert build_registered_loaders.cache_info().currsize == 0

    @override_settings(
        NEXT_FRAMEWORK={
            "TEMPLATE_LOADERS": [
                "next.pages.loaders.DjxTemplateLoader",
                "next.pages.loaders.DjxTemplateLoader",
            ]
        }
    )
    def test_duplicate_entries_registered_once(self) -> None:
        """A loader class appears at most once even when listed multiple times."""
        self._reset_cache()
        loaders = build_registered_loaders()
        assert [type(loader) for loader in loaders] == [DjxTemplateLoader]

    def test_the_memoised_chain_is_immutable(self) -> None:
        """Every render reads the one chain, so no caller may reorder it."""
        loaders = build_registered_loaders()

        assert loaders is build_registered_loaders()
        with pytest.raises(AttributeError, match="no attribute 'append'"):
            loaders.append(PythonTemplateLoader())


def _loader_records(caplog, level: int) -> list[logging.LogRecord]:
    return [
        r
        for r in caplog.records
        if r.name == "next.pages.loaders" and r.levelno == level
    ]


class TestThePageLoadIsNamed:
    """The loader marks the `page.py` it executes as the owner of what it creates."""

    def test_the_module_body_runs_inside_the_load_of_its_file(self, tmp_path) -> None:
        page_file = tmp_path / "page.py"
        page_file.write_text(
            "from next.introspect import current_load\n\nLOAD = current_load()\n"
        )

        module = load_python_module_memo(page_file)

        assert (module.LOAD.file, module.LOAD.module_name) == (page_file, "page_module")
        assert module.__name__ == module.LOAD.module_name
        assert current_load() is None


class TestPageModuleImportErrors:
    """The module memo records broken imports for `last_load_error`."""

    def test_syntax_error_records_error_and_logs_exception(
        self, tmp_path, caplog
    ) -> None:
        page_file = tmp_path / "page.py"
        page_file.write_text("def render( invalid syntax {\n")

        with caplog.at_level(logging.DEBUG, logger="next.pages.loaders"):
            result = load_python_module_memo(page_file)

        assert result is None
        assert len(_loader_records(caplog, logging.ERROR)) == 1
        error = last_load_error(page_file)
        assert isinstance(error, PageModuleImportError)
        assert error.file_path == page_file
        assert isinstance(error.__cause__, SyntaxError)
        assert str(error) == f"{page_file} failed to import"

    def test_missing_dependency_records_module_not_found_cause(self, tmp_path) -> None:
        page_file = tmp_path / "page.py"
        page_file.write_text("import missing_dep_xyz\n")

        assert load_python_module_memo(page_file) is None
        error = last_load_error(page_file)
        assert isinstance(error, PageModuleImportError)
        assert type(error.__cause__) is ModuleNotFoundError
        assert "missing_dep_xyz" in str(error.__cause__)

    def test_attribute_error_in_module_body_is_recorded(self, tmp_path) -> None:
        page_file = tmp_path / "page.py"
        page_file.write_text("import os\nos.definitely_missing_attribute\n")

        assert load_python_module_memo(page_file) is None
        error = last_load_error(page_file)
        assert isinstance(error, PageModuleImportError)
        assert isinstance(error.__cause__, AttributeError)

    @pytest.mark.parametrize(
        ("source", "cause_type"),
        [
            ("1 / 0\n", ZeroDivisionError),
            ("undefined_name_xyz\n", NameError),
            ('raise OSError("body io failure")\n', OSError),
        ],
        ids=["zero_division", "name_error", "os_error"],
    )
    def test_any_body_exception_is_recorded(
        self, tmp_path, source: str, cause_type: type[Exception]
    ) -> None:
        # The exec boundary is no closed exception list, so exotic failures record.
        page_file = tmp_path / "page.py"
        page_file.write_text(source)

        assert load_python_module_memo(page_file) is None
        error = last_load_error(page_file)
        assert isinstance(error, PageModuleImportError)
        assert isinstance(error.__cause__, cause_type)

    def test_a_setting_error_in_the_body_propagates_unrecorded(
        self, tmp_path, caplog
    ) -> None:
        reset_module_memo()
        page_file = tmp_path / "page.py"
        page_file.write_text(
            "from next.errors import SettingError\nraise SettingError('misshapen')\n"
        )

        with (
            caplog.at_level(logging.DEBUG, logger="next.pages.loaders"),
            pytest.raises(SettingError, match="misshapen"),
        ):
            load_python_module_memo(page_file)

        assert has_load_errors() is False
        assert _loader_records(caplog, logging.ERROR) == []

    def test_an_absent_file_is_never_executed(self, tmp_path, monkeypatch) -> None:
        """A file that does not stat returns `None` without reaching the loader."""
        missing = tmp_path / "page.py"
        executed: list[Path] = []
        monkeypatch.setattr(loaders_module, "_load_python_module", executed.append)

        assert load_python_module_memo(missing) is None
        assert last_load_error(missing) is None
        assert executed == []

    def test_an_absent_file_logs_nothing(self, tmp_path, caplog) -> None:
        missing = tmp_path / "page.py"

        with caplog.at_level(logging.DEBUG, logger="next.pages.loaders"):
            assert load_python_module_memo(missing) is None

        assert _loader_records(caplog, logging.ERROR) == []
        assert _loader_records(caplog, logging.DEBUG) == []

    def test_a_file_removed_before_exec_reads_as_absent(
        self, tmp_path, monkeypatch, caplog
    ) -> None:
        reset_module_memo()
        page_file = tmp_path / "page.py"
        page_file.write_text("x = 1\n")

        def vanish(path: Path) -> Never:
            path.unlink()
            raise FileNotFoundError(path)

        monkeypatch.setattr(loaders_module, "_load_python_module", vanish)
        with caplog.at_level(logging.DEBUG, logger="next.pages.loaders"):
            assert load_page_module(page_file) == (None, None)

        assert has_load_errors() is False
        assert _loader_records(caplog, logging.ERROR) == []

    def test_a_body_raising_file_not_found_stays_broken(self, tmp_path) -> None:
        reset_module_memo()
        page_file = tmp_path / "page.py"
        page_file.write_text("open('/nonexistent-next-dj-probe/page.txt')\n")

        error = last_load_error(page_file)

        assert error is not None
        assert isinstance(error.__cause__, FileNotFoundError)

    def test_successful_reload_after_fix_clears_error(self, tmp_path) -> None:
        page_file = tmp_path / "page.py"
        page_file.write_text("def render( invalid syntax {\n")
        assert load_python_module_memo(page_file) is None
        assert last_load_error(page_file) is not None

        stamp = page_file.stat().st_mtime + 10
        page_file.write_text('template = "fixed"\n')
        os.utime(page_file, (stamp, stamp))

        module = load_python_module_memo(page_file)
        assert module is not None
        assert module.template == "fixed"
        assert last_load_error(page_file) is None
        assert page_file not in loaders_module._FAILED_PATHS

    def test_memo_does_not_reexec_broken_module(
        self, tmp_path, monkeypatch, caplog
    ) -> None:
        page_file = tmp_path / "page.py"
        page_file.write_text("def render( invalid syntax {\n")

        real_load = loaders_module._load_python_module
        calls: list[Path] = []

        def counting(file_path: Path) -> object:
            calls.append(file_path)
            return real_load(file_path)

        monkeypatch.setattr(loaders_module, "_load_python_module", counting)

        with caplog.at_level(logging.ERROR, logger="next.pages.loaders"):
            assert load_python_module_memo(page_file) is None
            assert load_python_module_memo(page_file) is None
            assert last_load_error(page_file) is not None

        assert calls == [page_file]
        assert len(_loader_records(caplog, logging.ERROR)) == 1

    def test_threads_missing_one_stamp_execute_the_file_once(
        self, tmp_path, monkeypatch
    ) -> None:
        page_file = tmp_path / "page.py"
        page_file.write_text("x = 1\n")
        real_load = loaders_module._load_python_module
        calls: list[Path] = []
        entered = threading.Event()

        def waiting(file_path: Path) -> object:
            calls.append(file_path)
            entered.set()
            holders = loaders_module._LOADING._held[file_path]
            deadline = time.monotonic() + 5
            while holders.count < 2 and time.monotonic() < deadline:
                time.sleep(0.001)
            return real_load(file_path)

        monkeypatch.setattr(loaders_module, "_load_python_module", waiting)
        modules: list[object] = []
        leader = threading.Thread(
            target=lambda: modules.append(load_python_module_memo(page_file))
        )
        leader.start()
        entered.wait(5)
        modules.append(load_python_module_memo(page_file))
        leader.join(5)

        assert calls == [page_file]
        assert modules[0] is modules[1]
        assert len(loaders_module._LOADING) == 0

    def test_memo_reexecutes_on_mtime_change_and_updates_error(self, tmp_path) -> None:
        page_file = tmp_path / "page.py"
        page_file.write_text("def render( invalid syntax {\n")
        assert load_python_module_memo(page_file) is None
        first = last_load_error(page_file)
        assert isinstance(first.__cause__, SyntaxError)

        stamp = page_file.stat().st_mtime + 10
        page_file.write_text("import missing_dep_xyz\n")
        os.utime(page_file, (stamp, stamp))

        assert load_python_module_memo(page_file) is None
        second = last_load_error(page_file)
        assert type(second.__cause__) is ModuleNotFoundError

    def test_last_load_error_answers_for_the_file_now_on_disk(self, tmp_path) -> None:
        """A rewrite the memo has not seen is loaded, not judged by the old entry."""
        page_file = tmp_path / "page.py"
        page_file.write_text("def render( invalid syntax {\n")
        assert load_python_module_memo(page_file) is None
        assert last_load_error(page_file) is not None

        stamp = page_file.stat().st_mtime + 10
        page_file.write_text('template = "fixed"\n')
        os.utime(page_file, (stamp, stamp))

        assert last_load_error(page_file) is None
        assert has_load_errors() is False

    def test_an_edit_inside_one_float_tick_is_seen(self, tmp_path) -> None:
        """A nanosecond key sees a rewrite that a float mtime would round away."""
        page_file = tmp_path / "page.py"
        page_file.write_text("def render( invalid syntax {\n")
        assert load_python_module_memo(page_file) is None
        stamp_ns = page_file.stat().st_mtime_ns

        page_file.write_text('template = "fixed"\n')
        os.utime(page_file, ns=(stamp_ns + 1, stamp_ns + 1))

        assert last_load_error(page_file) is None

    def test_last_load_error_missing_file_returns_none(self, tmp_path) -> None:
        page_file = tmp_path / "page.py"
        page_file.write_text("def render( invalid syntax {\n")
        assert load_python_module_memo(page_file) is None
        assert last_load_error(page_file) is not None

        page_file.unlink()
        assert last_load_error(page_file) is None

    def test_a_record_the_file_outlived_stops_arming_the_probe(self, tmp_path) -> None:
        """A dead record is dropped, so the per-request gate goes quiet again."""
        # The gate reads a process-wide store, so the assertion covers this file alone.
        reset_module_memo()
        page_file = tmp_path / "page.py"
        page_file.write_text("def render( invalid syntax {\n")
        assert load_python_module_memo(page_file) is None
        assert has_load_errors() is True

        page_file.unlink()
        assert last_load_error(page_file) is None
        assert has_load_errors() is False

    def test_an_unlinked_broken_page_disarms_the_probe_through_the_memo(
        self, tmp_path
    ) -> None:
        """The memo meeting the vanished file drops its failure along with its entry."""
        reset_module_memo()
        page_file = tmp_path / "page.py"
        page_file.write_text("def render( invalid syntax {\n")
        assert load_python_module_memo(page_file) is None
        assert has_load_errors() is True

        page_file.unlink()
        assert load_python_module_memo(page_file) is None
        assert has_load_errors() is False
        assert module_stamps((page_file,)) == (None,)

    def test_an_evicted_failure_still_answers_for_its_file(
        self, tmp_path, monkeypatch
    ) -> None:
        """A path the bound evicted is loaded again rather than read as loadable."""
        monkeypatch.setattr(loaders_module, "_MODULE_MEMO", BoundedCache(1))
        reset_module_memo()
        broken = tmp_path / "broken.py"
        broken.write_text("def render( invalid syntax {\n")
        healthy = tmp_path / "healthy.py"
        healthy.write_text("x = 1\n")
        assert load_python_module_memo(broken) is None
        assert load_python_module_memo(healthy) is not None
        assert broken not in loaders_module._MODULE_MEMO

        assert has_load_errors() is True
        assert last_load_error(broken) is not None
        assert load_python_module_memo(healthy) is not None

        broken.unlink()
        assert load_python_module_memo(broken) is None
        assert has_load_errors() is False

    def test_a_stale_absent_stat_cannot_split_a_failure_from_its_module(
        self, tmp_path, monkeypatch
    ) -> None:
        """A load completed between a stale absent stat and its drop stays reported.

        The broken load runs inside the patched stat, the way two threads interleave.
        """
        reset_module_memo()
        page_file = tmp_path / "page.py"
        page_file.write_text("def render( invalid syntax {\n")
        real_stat = loaders_module.stat_mtime_ns

        def stale_absent(path: Path) -> None:
            monkeypatch.setattr(loaders_module, "stat_mtime_ns", real_stat)
            assert load_python_module_memo(path) is None
            assert has_load_errors() is True

        monkeypatch.setattr(loaders_module, "stat_mtime_ns", stale_absent)
        assert load_python_module_memo(page_file) is None

        error = last_load_error(page_file)
        assert isinstance(error, PageModuleImportError)
        assert isinstance(error.__cause__, SyntaxError)
        assert has_load_errors() is True

    def test_load_page_module_pairs_module_and_error_from_one_load(
        self, tmp_path, monkeypatch
    ) -> None:
        """A rewrite between two reads cannot pair a failure with a later module."""
        reset_module_memo()
        page_file = tmp_path / "page.py"
        page_file.write_text("def render( invalid syntax {\n")
        calls: list[Path] = []
        real_page_load = loaders_module._page_load

        def counting(path: Path) -> object:
            calls.append(path)
            return real_page_load(path)

        monkeypatch.setattr(loaders_module, "_page_load", counting)
        module, error = load_page_module(page_file)

        assert module is None
        assert isinstance(error, PageModuleImportError)
        assert calls == [page_file]

    def test_load_page_module_returns_a_healthy_module(self, tmp_path) -> None:
        page_file = tmp_path / "page.py"
        page_file.write_text("template = 'body'\n")

        module, error = load_page_module(page_file)

        assert module is not None
        assert module.template == "body"
        assert error is None

    def test_load_page_module_answers_nothing_for_an_absent_file(
        self, tmp_path
    ) -> None:
        assert load_page_module(tmp_path / "page.py") == (None, None)

    def test_reset_module_memo_clears_recorded_errors(self, tmp_path) -> None:
        page_file = tmp_path / "page.py"
        page_file.write_text("def render( invalid syntax {\n")
        assert load_python_module_memo(page_file) is None
        assert has_load_errors() is True

        reset_module_memo()

        assert module_stamps((page_file,)) == (None,)
        assert has_load_errors() is False

    def test_last_load_error_returns_fresh_instance_per_call(self, tmp_path) -> None:
        # A shared instance would grow its traceback per re-raise, so wrap the cause.
        page_file = tmp_path / "page.py"
        page_file.write_text("def render( invalid syntax {\n")
        assert load_python_module_memo(page_file) is None

        first = last_load_error(page_file)
        second = last_load_error(page_file)

        assert isinstance(first, PageModuleImportError)
        assert isinstance(second, PageModuleImportError)
        assert first is not second
        assert first.__cause__ is second.__cause__


class TestAsyncRenderRefusal:
    """An async generator `render` stops the `page.py` from loading at load time."""

    def test_async_render_loads(self, tmp_path) -> None:
        page_file = tmp_path / "page.py"
        page_file.write_text("async def render():\n    return 'hi'\n")

        module = load_python_module_memo(page_file)

        assert module is not None
        assert last_load_error(page_file) is None

    def test_async_generator_render_records_the_refusal(self, tmp_path) -> None:
        page_file = tmp_path / "page.py"
        page_file.write_text("async def render():\n    yield 'hi'\n")

        assert load_python_module_memo(page_file) is None
        error = last_load_error(page_file)
        assert isinstance(error, PageModuleImportError)
        assert isinstance(error.__cause__, AsyncCallableError)
        assert f'page.py render "render" ({page_file})' in str(error.__cause__)

    def test_sync_render_loads(self, tmp_path) -> None:
        page_file = tmp_path / "page.py"
        page_file.write_text("def render():\n    return 'hi'\n")

        module = load_python_module_memo(page_file)
        assert module is not None
        assert module.render() == "hi"


class TestTheModuleMemoIsBounded:
    """Every entry holds a whole executed module alive, so the memo has a bound."""

    def _write_pages(self, tmp_path: Path, names: tuple[str, ...]) -> list[Path]:
        """Write one importable `page.py` per name and return their paths."""
        pages: list[Path] = []
        for name in names:
            page_dir = tmp_path / name
            page_dir.mkdir()
            page_file = page_dir / "page.py"
            page_file.write_text(f'template = "{name}"\n')
            pages.append(page_file)
        return pages

    def test_a_new_page_past_the_bound_drops_the_stalest(
        self, tmp_path, monkeypatch
    ) -> None:
        """A project with more pages than the bound holds the ones it read last."""
        monkeypatch.setattr(loaders_module, "_MODULE_MEMO", BoundedCache(2))
        reset_module_memo()
        pages = self._write_pages(tmp_path, ("first", "second", "third"))

        for page_file in pages:
            assert load_python_module_memo(page_file) is not None

        assert list(loaders_module._MODULE_MEMO) == pages[1:]

    def test_a_warm_read_neither_executes_nor_writes(
        self, tmp_path, monkeypatch
    ) -> None:
        """A hit reads the memo, so the entries keep the order they were stored in."""
        monkeypatch.setattr(loaders_module, "_MODULE_MEMO", BoundedCache(2))
        reset_module_memo()
        first, second = self._write_pages(tmp_path, ("first", "second"))
        load_python_module_memo(first)
        load_python_module_memo(second)
        executed: list[Path] = []
        loaded = loaders_module._load_python_module

        def counting(file_path: Path):
            executed.append(file_path)
            return loaded(file_path)

        monkeypatch.setattr(loaders_module, "_load_python_module", counting)

        assert load_python_module_memo(first) is not None
        assert executed == []
        assert list(loaders_module._MODULE_MEMO) == [first, second]

    def test_a_file_that_does_not_stat_leaves_no_entry(self, tmp_path) -> None:
        """A deleted page returns `None` and drops the entry it left behind."""
        reset_module_memo()
        page_file = tmp_path / "page.py"
        page_file.write_text('template = "gone soon"\n')
        assert load_python_module_memo(page_file) is not None
        page_file.unlink()

        assert load_python_module_memo(page_file) is None
        assert module_stamps((page_file,)) == (None,)


class TestModuleVersion:
    """The version moves on a memo reset and a page tree reload, not on a load."""

    def test_a_load_leaves_it_alone(self, tmp_path) -> None:
        page_file = tmp_path / "page.py"
        page_file.write_text("x = 1\n")
        before = module_version()
        load_python_module_memo(page_file)
        assert module_version() == before

    def test_reset_module_memo_moves_it(self) -> None:
        before = module_version()
        reset_module_memo()
        assert module_version() == before + 1

    def test_forgetting_the_page_trees_moves_it(self) -> None:
        before = module_version()
        forget_page_roots()
        assert module_version() == before + 1


class TestModuleGeneration:
    """The generation moves with every stamp, so an unmoved one vouches for them all."""

    def test_a_load_moves_it(self, tmp_path) -> None:
        page_file = tmp_path / "page.py"
        page_file.write_text("x = 1\n")
        before = module_generation()
        load_python_module_memo(page_file)
        assert module_generation() > before

    def test_a_memoised_read_leaves_it_alone(self, tmp_path) -> None:
        page_file = tmp_path / "page.py"
        page_file.write_text("x = 1\n")
        load_python_module_memo(page_file)
        before = module_generation()
        load_python_module_memo(page_file)
        assert module_generation() == before

    def test_a_removed_file_moves_it(self, tmp_path) -> None:
        page_file = tmp_path / "page.py"
        page_file.write_text("x = 1\n")
        load_python_module_memo(page_file)
        page_file.unlink()
        before = module_generation()
        load_python_module_memo(page_file)
        assert module_generation() > before

    def test_reset_module_memo_moves_it(self) -> None:
        before = module_generation()
        reset_module_memo()
        assert module_generation() > before


class TestModuleStamps:
    """Each path keeps the mtime of its live load, success or failure."""

    def test_a_path_never_loaded_has_no_stamp(self, tmp_path) -> None:
        assert module_stamps((tmp_path / "page.py",)) == (None,)

    def test_a_load_stamps_its_mtime(self, tmp_path) -> None:
        page_file = tmp_path / "page.py"
        page_file.write_text("x = 1\n")
        load_python_module_memo(page_file)
        assert module_stamps((page_file,)) == (page_file.stat().st_mtime_ns,)

    def test_a_failed_load_stamps_its_mtime_too(self, tmp_path) -> None:
        page_file = tmp_path / "page.py"
        page_file.write_text("def render( invalid syntax {\n")
        load_python_module_memo(page_file)
        assert module_stamps((page_file,)) == (page_file.stat().st_mtime_ns,)

    def test_an_edit_moves_the_stamp_once_it_loads(self, tmp_path) -> None:
        page_file = tmp_path / "page.py"
        page_file.write_text("x = 1\n")
        load_python_module_memo(page_file)
        before = module_stamps((page_file,))
        touch_later(page_file, "x = 2\n")
        assert module_stamps((page_file,)) == before
        load_python_module_memo(page_file)
        assert module_stamps((page_file,)) != before

    def test_a_load_the_file_moved_past_is_not_remembered(self, tmp_path) -> None:
        page_file = tmp_path / "page.py"
        page_file.write_text("x = 1\n")
        run = loaders_module._load_python_module

        def edited_while_running(path: Path) -> object:
            module = run(path)
            touch_later(path, "x = 2\n")
            return module

        before = module_generation()
        with patch.object(loaders_module, "_load_python_module", edited_while_running):
            module, _error = load_page_module(page_file)
        assert module is not None
        assert module.x == 1
        assert module_stamps((page_file,)) == (None,)
        assert module_generation() == before
        module, _error = load_page_module(page_file)
        assert module is not None
        assert module.x == 2
        assert module_stamps((page_file,)) == (page_file.stat().st_mtime_ns,)

    def test_an_eviction_keeps_the_stamp(self, tmp_path, monkeypatch) -> None:
        monkeypatch.setattr(loaders_module, "_MODULE_MEMO", BoundedCache(maxsize=1))
        first = tmp_path / "a.py"
        second = tmp_path / "b.py"
        first.write_text("x = 1\n")
        second.write_text("x = 2\n")
        load_python_module_memo(first)
        load_python_module_memo(second)
        assert first not in loaders_module._MODULE_MEMO
        assert module_stamps((first,)) == (first.stat().st_mtime_ns,)

    def test_a_removed_file_drops_its_stamp_even_after_an_eviction(
        self, tmp_path, monkeypatch
    ) -> None:
        monkeypatch.setattr(loaders_module, "_MODULE_MEMO", BoundedCache(maxsize=1))
        first = tmp_path / "a.py"
        second = tmp_path / "b.py"
        first.write_text("x = 1\n")
        second.write_text("x = 2\n")
        load_python_module_memo(first)
        load_python_module_memo(second)
        first.unlink()
        load_python_module_memo(first)
        assert module_stamps((first,)) == (None,)

    def test_reset_module_memo_drops_every_stamp(self, tmp_path) -> None:
        page_file = tmp_path / "page.py"
        page_file.write_text("x = 1\n")
        load_python_module_memo(page_file)
        reset_module_memo()
        assert module_stamps((page_file,)) == (None,)


def _ancestor_tree(tmp_path: Path) -> tuple[Path, Path]:
    root = tmp_path / "site"
    leaf = root / "shop"
    leaf.mkdir(parents=True)
    (root / "page.py").write_text("x = 1\n")
    (leaf / "page.py").write_text("x = 2\n")
    return root / "page.py", leaf / "page.py"


class TestAncestorStamps:
    """The ancestors of a page vouch for a memo until one of them loads again."""

    def test_the_walk_runs_root_first_inside_the_page_tree(self, tmp_path) -> None:
        top, leaf = _ancestor_tree(tmp_path)
        config = default_page_router_config(top.parent)
        with override_settings(NEXT_FRAMEWORK={"PAGE_BACKENDS": config}):
            ancestors = AncestorStamps.begin(leaf)
        assert ancestors.paths == (top, leaf)
        assert ancestors.stamps == ()

    def test_loaded_hands_back_each_load_with_its_stamp(self, tmp_path) -> None:
        top, leaf = _ancestor_tree(tmp_path)
        top.unlink()
        config = default_page_router_config(top.parent)
        with override_settings(NEXT_FRAMEWORK={"PAGE_BACKENDS": config}):
            taken, modules = AncestorStamps.begin(leaf).loaded()
        assert taken.stamps == (None, leaf.stat().st_mtime_ns)
        assert taken.generation == module_generation()
        assert modules[0] is None
        assert modules[1] is not None
        assert modules[1].x == 2

    def test_nothing_moved_keeps_the_same_stamps(self, tmp_path) -> None:
        _top, leaf = _ancestor_tree(tmp_path)
        taken, _modules = AncestorStamps.begin(leaf).loaded()
        assert taken.revalidated() is taken

    def test_a_load_elsewhere_moves_only_the_generation(self, tmp_path) -> None:
        _top, leaf = _ancestor_tree(tmp_path)
        taken, _modules = AncestorStamps.begin(leaf).loaded()
        other = tmp_path / "other.py"
        other.write_text("x = 3\n")
        load_page_module(other)
        kept = taken.revalidated()
        assert kept is not None
        assert kept.stamps == taken.stamps
        assert kept.generation == module_generation()

    def test_an_ancestor_loaded_again_invalidates(self, tmp_path) -> None:
        top, leaf = _ancestor_tree(tmp_path)
        taken, _modules = AncestorStamps.begin(leaf).loaded()
        touch_later(top)
        load_page_module(top)
        assert taken.revalidated() is None

    def test_a_load_landing_during_the_walk_is_not_vouched_for(self, tmp_path) -> None:
        top, leaf = _ancestor_tree(tmp_path)
        config = default_page_router_config(top.parent)
        page_load = loaders_module._page_load

        def edited_before_the_leaf(path: Path) -> object:
            if path == leaf:
                touch_later(top, "x = 10\n")
                load_page_module(top)
            return page_load(path)

        with override_settings(NEXT_FRAMEWORK={"PAGE_BACKENDS": config}):
            ancestors = AncestorStamps.begin(leaf)
            with patch.object(loaders_module, "_page_load", edited_before_the_leaf):
                taken, modules = ancestors.loaded()
        assert modules[0] is not None
        assert modules[0].x == 1
        assert taken.generation != module_generation()
        assert taken.revalidated() is None

    def test_a_memo_reset_invalidates(self, tmp_path) -> None:
        _top, leaf = _ancestor_tree(tmp_path)
        taken, _modules = AncestorStamps.begin(leaf).loaded()
        reset_module_memo()
        assert taken.revalidated() is None

    def test_turning_the_watch_on_or_off_invalidates(self, tmp_path) -> None:
        _top, leaf = _ancestor_tree(tmp_path)
        taken, _modules = AncestorStamps.begin(leaf).loaded()
        with override_settings(DEBUG=True):
            assert taken.revalidated() is None
            watched, _modules = AncestorStamps.begin(leaf).loaded()
        assert watched.watched
        assert watched.revalidated() is None

    def test_a_watch_loads_an_edited_ancestor_at_once(self, tmp_path) -> None:
        top, leaf = _ancestor_tree(tmp_path)
        with override_settings(DEBUG=True):
            taken, _modules = AncestorStamps.begin(leaf).loaded()
            touch_later(top)
            assert taken.revalidated() is None


_SHELL = "<{tag}>{{% template %}}</{tag}>"


def _write_layout(directory: Path, tag: str, *, root: bool = False) -> Path:
    """Write a `layout.djx` wrapping its slot in `tag`, opened by the root marker."""
    directory.mkdir(parents=True, exist_ok=True)
    layout = directory / "layout.djx"
    layout.write_text(f"{ROOT_MARKER if root else ''}{_SHELL.format(tag=tag)}")
    return layout


def _dirs_config(*roots: Path) -> list[dict[str, object]]:
    """Return one router whose `DIRS` name every root, in order."""
    return [file_router_config_entry(dirs=list(roots))]


def _root_check(layout: Path) -> bool:
    """Return `_is_root_layout` for `layout` at the mtime it now has."""
    mtime_ns = stat_mtime_ns(layout)
    assert mtime_ns is not None
    return _is_root_layout(layout, mtime_ns)


class TestIsRootLayout:
    """`_is_root_layout` reads a layout file and never raises on a bad one."""

    def test_a_marked_layout_is_a_root(self, tmp_path) -> None:
        assert _root_check(_write_layout(tmp_path, "html", root=True)) is True

    def test_an_unmarked_layout_is_no_root(self, tmp_path) -> None:
        assert _root_check(_write_layout(tmp_path, "html")) is False

    def test_a_layout_that_is_a_directory_is_no_root(self, tmp_path) -> None:
        (tmp_path / "layout.djx").mkdir()

        assert _root_check(tmp_path / "layout.djx") is False

    def test_an_undecodable_layout_is_no_root(self, tmp_path) -> None:
        layout = tmp_path / "layout.djx"
        layout.write_bytes(b"\xff\xfe" + ROOT_MARKER.encode())

        assert _root_check(layout) is False

    def test_the_answer_is_held_for_an_unchanged_mtime(self, tmp_path) -> None:
        layout = _write_layout(tmp_path, "html", root=True)
        mtime_ns = stat_mtime_ns(layout)
        assert mtime_ns is not None
        assert _is_root_layout(layout, mtime_ns) is True
        layout.unlink()

        assert _is_root_layout(layout, mtime_ns) is True


class TestLayoutRootScan:
    """`layout_root_scan` answers the markers of a layout, `None` for a missing one."""

    def test_a_vanished_layout_has_no_scan(self, tmp_path) -> None:
        assert layout_root_scan(tmp_path / "layout.djx") is None

    def test_a_marked_layout_scans_as_a_root(self, tmp_path) -> None:
        scan = layout_root_scan(_write_layout(tmp_path, "html", root=True))

        assert scan is not None
        assert scan.is_root is True


class TestLayoutText:
    """`template_source` answers a layout source and `None` for one that is gone."""

    def test_a_vanished_layout_has_no_text(self, tmp_path) -> None:
        assert template_source(tmp_path / "layout.djx") is None

    def test_a_bom_is_dropped_so_the_marker_opens_the_root(self, tmp_path) -> None:
        layout = tmp_path / "layout.djx"
        layout.write_bytes(f"\ufeff{ROOT_MARKER}<html>{{% template %}}</html>".encode())

        assert template_source(layout) == f"{ROOT_MARKER}<html>{{% template %}}</html>"
        assert _root_check(layout) is True

    def test_a_present_layout_reads_back(self, tmp_path) -> None:
        layout = _write_layout(tmp_path, "html")

        assert template_source(layout) == layout.read_text()


class TestRewritesWithinOneTick:
    """A file rewritten in the mtime tick of its last read is read again."""

    def test_a_layout_turned_root_in_the_same_tick_cuts_the_chain(
        self, tmp_path, tick
    ) -> None:
        site = tmp_path / "site"
        outer = _write_layout(site, "outer")
        inner = _write_layout(site / "inner", "inner")
        rewrite_in_tick(inner, _SHELL.format(tag="inner"))
        page = site / "inner" / "page.py"

        with override_settings(
            DEBUG=True,
            NEXT_FRAMEWORK={"PAGE_BACKENDS": default_page_router_config(site)},
        ):
            assert layout_chain(page) == (inner, outer)
            rewrite_in_tick(inner, ROOT_MARKER + _SHELL.format(tag="inner"))

            assert layout_chain(page) == (inner,)

    def test_a_root_scan_is_held_once_its_mtime_settles(
        self, tmp_path, tick, monkeypatch
    ) -> None:
        layout = _write_layout(tmp_path, "html", root=True)
        rewrite_in_tick(layout)
        scans: list[str] = []
        scan_root = loaders_module.scan_root
        monkeypatch.setattr(
            loaders_module,
            "scan_root",
            lambda text: scans.append(text) or scan_root(text),
        )

        assert _root_check(layout) is True
        assert _root_check(layout) is True
        assert len(scans) == 2
        tick[0] = TICK_NS + RACY_MTIME_WINDOW_NS
        assert _root_check(layout) is True
        assert _root_check(layout) is True

        assert len(scans) == 3

    def test_a_shared_layout_rewritten_in_the_same_tick_shows(
        self, tmp_path, tick
    ) -> None:
        first = _write_layout(tmp_path / "first", "first")
        second = _write_layout(tmp_path / "second", "second")
        rewrite_in_tick(first, _SHELL.format(tag="first"))
        page = tmp_path / "elsewhere" / "page.py"
        loader = LayoutTemplateLoader()
        config = _dirs_config(tmp_path / "first", tmp_path / "second")

        with override_settings(NEXT_FRAMEWORK={"PAGE_BACKENDS": config}):
            assert layout_chain(page) == (first, second)
            assert "<first>" in loader.compose_body("body", page)
            rewrite_in_tick(first, ROOT_MARKER + _SHELL.format(tag="fresh"))
            chain = layout_chain(page)
            composed = loader.compose_body("body", page)
            racy = layout_stamps(page)
            tick[0] = TICK_NS + RACY_MTIME_WINDOW_NS
            settled = layout_stamps(page)

        assert chain == (first,)
        assert "<fresh>" in composed
        ((racy_path, racy_stamp),) = racy
        assert racy_path == first
        assert not trusted(racy_stamp)
        assert settled == ((first, TICK_NS),)

    def test_a_layout_above_the_tree_is_held_once_its_mtime_settles(
        self, tmp_path, tick, monkeypatch
    ) -> None:
        site = tmp_path / "mid" / "site"
        (site / "sub").mkdir(parents=True)
        mid = _write_layout(site.parent, "mid")
        rewrite_in_tick(mid)
        page = site / "sub" / "page.py"
        probed: list[Path] = []
        layout_at = loaders_module._layout_at

        def probing(directory: Path, *, linked: bool) -> tuple[Path, int] | None:
            probed.append(directory)
            return layout_at(directory, linked=linked)

        monkeypatch.setattr(loaders_module, "_layout_at", probing)
        with override_settings(
            NEXT_FRAMEWORK={"PAGE_BACKENDS": default_page_router_config(site)}
        ):
            assert layout_chain(page) == (mid,)
            assert layout_chain(page) == (mid,)
            racy = probed.count(site.parent)
            tick[0] = TICK_NS + RACY_MTIME_WINDOW_NS
            assert layout_chain(page) == (mid,)
            assert layout_chain(page) == (mid,)

        assert racy == 2
        assert probed.count(site.parent) == 3

    def test_a_page_module_rewritten_in_the_same_tick_loads_again(
        self, tmp_path, tick
    ) -> None:
        page = tmp_path / "page.py"
        rewrite_in_tick(page, "x = 1\n")
        first, _error = load_page_module(page)
        rewrite_in_tick(page, "x = 22\n")
        second, _error = load_page_module(page)

        assert first is not None
        assert second is not None
        assert (first.x, second.x) == (1, 22)

    def test_an_ancestor_loaded_in_its_tick_vouches_for_no_memo(
        self, tmp_path, tick
    ) -> None:
        _top, leaf = _ancestor_tree(tmp_path)
        rewrite_in_tick(leaf)
        taken, _modules = AncestorStamps.begin(leaf).loaded()

        assert not trusted(taken.stamps[-1])
        assert taken.revalidated() is None


class TestLayoutChainCut:
    """A root layout ends the chain, so no layout beyond it wraps the page."""

    def test_the_chain_ends_after_the_first_root(self, tmp_path) -> None:
        outer = _write_layout(tmp_path, "outer")
        site = _write_layout(tmp_path / "site", "site")
        embed = _write_layout(tmp_path / "site" / "embed", "embed", root=True)
        near = _write_layout(tmp_path / "site" / "embed" / "x", "near")
        page_file = tmp_path / "site" / "embed" / "x" / "page.py"

        assert layout_chain(page_file) == (near, embed)
        assert outer not in layout_chain(page_file)
        assert site not in layout_chain(page_file)

    def test_cut_off_keeps_every_layout_up_to_the_top(self, tmp_path) -> None:
        outer = _write_layout(tmp_path, "outer")
        embed = _write_layout(tmp_path / "site" / "embed", "embed", root=True)
        page_file = tmp_path / "site" / "embed" / "page.py"

        assert layout_chain(page_file, cut=False) == (embed, outer)

    def test_a_resolved_path_is_taken_as_it_is(self, tmp_path) -> None:
        layout = _write_layout(tmp_path / "real", "html")
        link = tmp_path / "link"
        link.symlink_to(tmp_path / "real", target_is_directory=True)

        assert layout_chain(link / "page.py", resolved=True) == (link / "layout.djx",)
        assert layout_chain(link / "page.py") == (layout.resolve(),)

    def test_a_symlinked_layout_file_is_named_by_its_target(self, tmp_path) -> None:
        target = tmp_path / "shells" / "site.djx"
        target.parent.mkdir()
        target.write_text(_SHELL.format(tag="site"))
        (tmp_path / "site").mkdir()
        (tmp_path / "site" / "layout.djx").symlink_to(target)

        assert layout_chain(tmp_path / "site" / "page.py") == (target.resolve(),)

    def test_an_unmarked_chain_runs_to_the_top(self, tmp_path) -> None:
        outer = _write_layout(tmp_path, "outer")
        near = _write_layout(tmp_path / "site", "near")

        assert layout_chain(tmp_path / "site" / "page.py") == (near, outer)

    def test_the_nearest_root_wins_over_a_farther_one(self, tmp_path) -> None:
        _write_layout(tmp_path, "outer", root=True)
        inner = _write_layout(tmp_path / "inner", "inner", root=True)

        assert layout_chain(tmp_path / "inner" / "page.py") == (inner,)

    def test_a_root_beside_the_page_is_the_whole_chain(self, tmp_path) -> None:
        _write_layout(tmp_path, "outer")
        own = _write_layout(tmp_path / "leaf", "own", root=True)

        assert layout_chain(tmp_path / "leaf" / "page.py") == (own,)

    def test_a_misplaced_marker_does_not_cut(self, tmp_path) -> None:
        outer = _write_layout(tmp_path, "outer")
        mid = tmp_path / "mid" / "layout.djx"
        mid.parent.mkdir()
        mid.write_text(f"<p>x</p>{ROOT_MARKER}{{% template %}}")

        assert layout_chain(mid.parent / "page.py") == (mid, outer)

    def test_the_chain_comes_back_resolved(self, tmp_path) -> None:
        layout = _write_layout(tmp_path / "real", "html")
        link = tmp_path / "link"
        link.symlink_to(tmp_path / "real", target_is_directory=True)

        assert layout_chain(link / "page.py") == (layout.resolve(),)

    def test_the_composed_output_drops_the_outer_markup(self, tmp_path) -> None:
        _write_layout(tmp_path, "outer")
        _write_layout(tmp_path / "embed", "embed", root=True)
        page_file = tmp_path / "embed" / "x" / "page.py"
        page_file.parent.mkdir()

        composed = LayoutTemplateLoader().compose_body("<h1>b</h1>", page_file)

        assert "<outer>" not in composed
        assert composed.count("<embed>") == 1
        assert "<h1>b</h1>" in composed

    def test_the_skeleton_drops_the_outer_markup(self, tmp_path) -> None:
        _write_layout(tmp_path, "outer")
        _write_layout(tmp_path / "embed", "embed", root=True)
        page_file = tmp_path / "embed" / "page.py"

        skeleton = LayoutTemplateLoader().compose_skeleton(page_file)

        assert "<outer>" not in skeleton
        assert "<embed>" in skeleton

    def test_a_layout_above_the_page_tree_root_is_cut_too(self, tmp_path) -> None:
        _write_layout(tmp_path, "outer")
        site = tmp_path / "site"
        root_layout = _write_layout(site, "site", root=True)

        with override_settings(
            NEXT_FRAMEWORK={"PAGE_BACKENDS": default_page_router_config(site)}
        ):
            chain = layout_chain(site / "sub" / "page.py")

        assert chain == (root_layout,)


class TestLayoutChainThroughGroups:
    """A group folder is a real directory, so its layout wraps what it holds."""

    def test_a_group_layout_wraps_the_pages_inside_the_group(self, tmp_path) -> None:
        outer = _write_layout(tmp_path, "outer")
        group = _write_layout(tmp_path / "(app)", "group")
        near = _write_layout(tmp_path / "(app)" / "dash", "near")

        assert layout_chain(tmp_path / "(app)" / "dash" / "page.py") == (
            near,
            group,
            outer,
        )

    def test_a_sibling_outside_the_group_is_not_wrapped_by_it(self, tmp_path) -> None:
        outer = _write_layout(tmp_path, "outer")
        group = _write_layout(tmp_path / "(app)", "group")
        (tmp_path / "other").mkdir()

        assert layout_chain(tmp_path / "other" / "page.py") == (outer,)
        assert group not in layout_chain(tmp_path / "other" / "page.py")

    def test_a_root_layout_in_a_group_ends_the_chain(self, tmp_path) -> None:
        _write_layout(tmp_path, "outer")
        group = _write_layout(tmp_path / "(app)", "group", root=True)

        assert layout_chain(tmp_path / "(app)" / "dash" / "page.py") == (group,)


class TestRootLayoutWatchedDirectories:
    """The watched directories end at the root layout's own directory."""

    def test_a_page_outside_every_tree_watches_up_to_the_root(self, tmp_path) -> None:
        _write_layout(tmp_path, "outer")
        embed = tmp_path / "embed"
        root_layout = _write_layout(embed, "embed", root=True)
        page_dir = embed / "x" / "y"
        page_dir.mkdir(parents=True)

        layout_files, watched_dirs = LayoutTemplateLoader().layout_sources(
            page_dir / "page.py"
        )

        assert layout_files == [root_layout]
        assert watched_dirs == [page_dir, embed / "x", embed]

    def test_a_page_in_a_tree_watches_up_to_the_root(self, tmp_path) -> None:
        site = tmp_path / "site"
        embed = site / "embed"
        root_layout = _write_layout(embed, "embed", root=True)
        page_dir = embed / "x"
        page_dir.mkdir()

        with override_settings(
            NEXT_FRAMEWORK={"PAGE_BACKENDS": default_page_router_config(site)}
        ):
            layout_files, watched_dirs = LayoutTemplateLoader().layout_sources(
                page_dir / "page.py"
            )

        assert layout_files == [root_layout]
        assert watched_dirs == [page_dir, embed]

    def test_a_root_at_the_tree_root_watches_that_directory_only(
        self, tmp_path
    ) -> None:
        site = tmp_path / "site"
        root_layout = _write_layout(site, "site", root=True)
        _write_layout(tmp_path, "outer")

        with override_settings(
            NEXT_FRAMEWORK={"PAGE_BACKENDS": default_page_router_config(site)}
        ):
            layout_files, watched_dirs = LayoutTemplateLoader().layout_sources(
                site / "page.py"
            )

        assert layout_files == [root_layout]
        assert watched_dirs == [site]

    def test_a_cut_page_reads_none_of_the_shared_layouts(self, tmp_path) -> None:
        shared = tmp_path / "shared"
        _write_layout(shared, "shared")
        embed = tmp_path / "embed"
        root_layout = _write_layout(embed, "embed", root=True)

        with override_settings(
            NEXT_FRAMEWORK={"PAGE_BACKENDS": default_page_router_config(shared)}
        ):
            layout_files, _ = LayoutTemplateLoader().layout_sources(embed / "page.py")

        assert layout_files == [root_layout]


class TestSharedLayoutCut:
    """The tail of `DIRS` layouts obeys the cut the same way the walk does."""

    def test_a_root_among_the_shared_layouts_drops_the_following_ones(
        self, tmp_path
    ) -> None:
        near = _write_layout(tmp_path / "page_tree", "near")
        first = _write_layout(tmp_path / "first", "first", root=True)
        second = _write_layout(tmp_path / "second", "second")
        config = _dirs_config(tmp_path / "first", tmp_path / "second")

        with override_settings(NEXT_FRAMEWORK={"PAGE_BACKENDS": config}):
            chain = layout_chain(tmp_path / "page_tree" / "page.py")

        assert chain == (near, first)
        assert second not in chain

    def test_a_plain_shared_layout_keeps_the_ones_after_it(self, tmp_path) -> None:
        first = _write_layout(tmp_path / "first", "first")
        second = _write_layout(tmp_path / "second", "second", root=True)
        third = _write_layout(tmp_path / "third", "third")
        config = _dirs_config(
            tmp_path / "first", tmp_path / "second", tmp_path / "third"
        )

        with override_settings(NEXT_FRAMEWORK={"PAGE_BACKENDS": config}):
            chain = layout_chain(tmp_path / "elsewhere" / "page.py")

        assert chain == (first, second)
        assert third not in chain

    def test_two_shared_roots_keep_only_the_first(self, tmp_path) -> None:
        first = _write_layout(tmp_path / "first", "first", root=True)
        second = _write_layout(tmp_path / "second", "second", root=True)
        config = _dirs_config(tmp_path / "first", tmp_path / "second")

        with override_settings(NEXT_FRAMEWORK={"PAGE_BACKENDS": config}):
            chain = layout_chain(tmp_path / "elsewhere" / "page.py")

        assert chain == (first,)
        assert second not in chain

    def test_a_root_in_the_walk_skips_the_whole_shared_tail(self, tmp_path) -> None:
        shared = _write_layout(tmp_path / "shared", "shared")
        embed = tmp_path / "site" / "embed"
        root_layout = _write_layout(embed, "embed", root=True)
        config = _dirs_config(tmp_path / "shared")

        with override_settings(NEXT_FRAMEWORK={"PAGE_BACKENDS": config}):
            chain = layout_chain(embed / "page.py")

        assert chain == (root_layout,)
        assert shared not in chain

    def test_a_plain_walk_still_gets_the_shared_tail(self, tmp_path) -> None:
        shared = _write_layout(tmp_path / "shared", "shared")
        near = _write_layout(tmp_path / "site", "near")
        config = _dirs_config(tmp_path / "shared")

        with override_settings(NEXT_FRAMEWORK={"PAGE_BACKENDS": config}):
            chain = layout_chain(tmp_path / "site" / "page.py")

        assert chain == (near, shared)


class TestSymlinkedLayouts:
    """A layout reached through a link is the layout it points at, once."""

    def test_a_symlinked_page_tree_wraps_the_shared_layout_once(self, tmp_path) -> None:
        real = tmp_path / "real"
        layout = _write_layout(real, "html")
        link = tmp_path / "link"
        link.symlink_to(real, target_is_directory=True)
        (link / "sub").mkdir()
        config = _dirs_config(real)

        with override_settings(NEXT_FRAMEWORK={"PAGE_BACKENDS": config}):
            chain = layout_chain(link / "sub" / "page.py")
            composed = LayoutTemplateLoader().compose_body(
                "<h1>b</h1>", link / "sub" / "page.py"
            )

        assert chain == (layout.resolve(),)
        assert composed.count("<html>") == 1

    def test_a_symlinked_dirs_layout_wraps_the_walked_layout_once(
        self, tmp_path
    ) -> None:
        real = tmp_path / "real"
        layout = _write_layout(real, "html")
        shared = tmp_path / "shared"
        shared.mkdir()
        (shared / "layout.djx").symlink_to(layout)
        (real / "sub").mkdir()
        config = _dirs_config(shared)

        with override_settings(NEXT_FRAMEWORK={"PAGE_BACKENDS": config}):
            assert shared_layouts() == (layout.resolve(),)
            chain = layout_chain(real / "sub" / "page.py")
            composed = LayoutTemplateLoader().compose_body(
                "<h1>b</h1>", real / "sub" / "page.py"
            )

        assert chain == (layout.resolve(),)
        assert composed.count("<html>") == 1

    def test_a_symlinked_shared_root_still_cuts(self, tmp_path) -> None:
        layout = _write_layout(tmp_path / "real", "first", root=True)
        first = tmp_path / "first"
        first.mkdir()
        (first / "layout.djx").symlink_to(layout)
        later = _write_layout(tmp_path / "later", "later")
        config = _dirs_config(first, tmp_path / "later")

        with override_settings(NEXT_FRAMEWORK={"PAGE_BACKENDS": config}):
            chain = layout_chain(tmp_path / "elsewhere" / "page.py")

        assert chain == (layout.resolve(),)
        assert later not in chain


class TestClimbLimits:
    """The climb stops at the filesystem root and at the walk cap."""

    def test_a_page_at_the_filesystem_root_climbs_nowhere(self) -> None:
        assert _climb(Path(Path.cwd().anchor) / "page.py", 3) == ([], [])

    def test_a_walk_cap_shorter_than_the_path_ends_the_loop(self, tmp_path) -> None:
        deep = tmp_path
        for index in range(MAX_ANCESTOR_WALK_DEPTH + 2):
            deep = deep / f"d{index}"
        deep.mkdir(parents=True)
        far = _write_layout(tmp_path, "far")
        near = _write_layout(deep, "near")

        layout_files, watched_dirs = _climb(deep / "page.py", 2)

        assert layout_files == [near]
        assert far not in layout_files
        assert watched_dirs == [deep, deep.parent]


class TestLayoutsAboveTheTree:
    """The layouts above a page tree root are held between walks."""

    @pytest.fixture()
    def tree(self, tmp_path) -> Path:
        site = tmp_path / "mid" / "site"
        (site / "sub").mkdir(parents=True)
        return site

    def test_an_edit_above_the_tree_shows(self, tree) -> None:
        mid = _write_layout(tree.parent, "mid")
        top = _write_layout(tree.parent.parent, "top")
        page = tree / "sub" / "page.py"

        with override_settings(
            NEXT_FRAMEWORK={"PAGE_BACKENDS": default_page_router_config(tree)}
        ):
            assert layout_chain(page) == (mid, top)
            touch_later(mid, ROOT_MARKER + _SHELL.format(tag="mid"))

            assert layout_chain(page) == (mid,)

    def test_a_layout_removed_above_the_tree_leaves_the_chain(self, tree) -> None:
        mid = _write_layout(tree.parent, "mid")
        page = tree / "sub" / "page.py"

        with override_settings(
            NEXT_FRAMEWORK={"PAGE_BACKENDS": default_page_router_config(tree)}
        ):
            assert layout_chain(page) == (mid,)
            mid.unlink()

            assert layout_chain(page) == ()

    @pytest.mark.parametrize(
        "forget", [forget_layout_texts, forget_page_roots, reset_module_memo]
    )
    def test_a_layout_added_above_the_tree_joins_once_the_hold_drops(
        self, tree, forget
    ) -> None:
        page = tree / "sub" / "page.py"

        with override_settings(
            NEXT_FRAMEWORK={"PAGE_BACKENDS": default_page_router_config(tree)}
        ):
            assert layout_chain(page) == ()
            mid = _write_layout(tree.parent, "mid")

            assert layout_chain(page) == ()
            forget()

            assert layout_chain(page) == (mid,)

    def test_a_watching_process_sees_a_layout_added_above_the_tree_at_once(
        self, tree
    ) -> None:
        page = tree / "sub" / "page.py"

        with override_settings(
            DEBUG=True,
            NEXT_FRAMEWORK={"PAGE_BACKENDS": default_page_router_config(tree)},
        ):
            assert layout_chain(page) == ()
            mid = _write_layout(tree.parent, "mid")

            assert layout_chain(page) == (mid,)

    def test_a_layout_added_between_nested_roots_shows_while_watching(
        self, tmp_path
    ) -> None:
        outer = tmp_path / "site"
        inner = outer / "section" / "admin"
        inner.mkdir(parents=True)
        page = inner / "page.py"
        config = default_page_router_config(outer) + default_page_router_config(inner)

        with override_settings(DEBUG=True, NEXT_FRAMEWORK={"PAGE_BACKENDS": config}):
            assert layout_chain(page) == ()
            middle = _write_layout(outer / "section", "mid")

            assert layout_chain(page) == (middle.resolve(),)

    def test_the_stamps_hold_the_layouts_above_the_tree(self, tree) -> None:
        mid = _write_layout(tree.parent, "mid")
        page = (tree / "sub" / "page.py").resolve()

        with override_settings(
            NEXT_FRAMEWORK={"PAGE_BACKENDS": default_page_router_config(tree)}
        ):
            stamps = layout_stamps(page)

        assert stamps == ((mid, stat_mtime_ns(mid)),)

    def test_the_stamps_cut_at_a_root_layout(self, tree) -> None:
        mid = _write_layout(tree.parent, "mid", root=True)
        _write_layout(tree.parent.parent, "top")
        page = (tree / "sub" / "page.py").resolve()

        with override_settings(
            NEXT_FRAMEWORK={"PAGE_BACKENDS": default_page_router_config(tree)}
        ):
            assert layout_stamps(page) == ((mid, stat_mtime_ns(mid)),)


class TestAncestrySplit:
    """The ancestry splits at the tree root only when that holds something apart."""

    def test_a_routed_tree_root_is_found_from_any_depth_inside(self, tmp_path) -> None:
        site = tmp_path / "site"
        (site / "a" / "b").mkdir(parents=True)

        with override_settings(
            NEXT_FRAMEWORK={"PAGE_BACKENDS": default_page_router_config(site)}
        ):
            assert _routed_root(site) == site
            assert _routed_root(site / "a" / "b") == site
            assert _routed_root(tmp_path) is None

    def test_a_directory_outside_the_tree_is_not_inside_it(self, tmp_path) -> None:
        assert _dirs_inside(tmp_path / "a", tmp_path / "b") is None
        assert _dirs_inside(tmp_path / "a", None) is None

    def test_a_tree_at_the_filesystem_root_holds_nothing_apart(self) -> None:
        anchor = Path(Path.cwd().anchor)

        assert _dirs_inside(anchor / "a", anchor) is None

    def test_the_directories_down_to_the_root_are_probed_and_the_rest_held(
        self, tmp_path
    ) -> None:
        start = tmp_path / "a" / "b"

        dirs, above, room = _split_ancestry(start, 0, tmp_path)

        assert dirs == [start, tmp_path / "a", tmp_path]
        assert above == tmp_path
        assert room == MAX_ANCESTOR_WALK_DEPTH - 3

    def test_a_watched_depth_past_the_tree_takes_the_whole_ancestry(
        self, tmp_path
    ) -> None:
        start = tmp_path / "a"

        dirs, above, room = _split_ancestry(start, 5, tmp_path)

        assert dirs[:2] == [start, tmp_path]
        assert len(dirs) > 2
        assert above is None
        assert room == 0

    def test_a_tree_deeper_than_the_walk_cap_holds_nothing_apart(
        self, tmp_path
    ) -> None:
        start = tmp_path
        for index in range(MAX_ANCESTOR_WALK_DEPTH):
            start = start / f"d{index}"

        _, above, room = _split_ancestry(start, 0, tmp_path)

        assert above is None
        assert room == 0


class TestCanLoadWalk:
    """`can_load` asks only whether a layout exists, never reading one."""

    def test_a_layout_in_a_parent_directory_loads(self, tmp_path) -> None:
        _write_layout(tmp_path, "html")
        (tmp_path / "a" / "b").mkdir(parents=True)

        assert LayoutTemplateLoader().can_load(tmp_path / "a" / "b" / "page.py")

    def test_a_walk_that_finds_nothing_falls_to_the_shared_layouts(
        self, tmp_path
    ) -> None:
        with override_settings(NEXT_FRAMEWORK={"PAGE_BACKENDS": _dirs_config()}):
            assert shared_layouts() == ()
            assert LayoutTemplateLoader().can_load(tmp_path / "page.py") is False

    def test_a_shared_layout_alone_makes_the_page_loadable(self, tmp_path) -> None:
        _write_layout(tmp_path / "shared", "html")
        config = _dirs_config(tmp_path / "shared")

        with override_settings(NEXT_FRAMEWORK={"PAGE_BACKENDS": config}):
            assert LayoutTemplateLoader().can_load(tmp_path / "other" / "page.py")

    def test_a_layout_beyond_the_walk_cap_is_not_found(self, tmp_path) -> None:
        _write_layout(tmp_path, "far")
        deep = tmp_path.joinpath(
            *(f"d{index}" for index in range(MAX_ANCESTOR_WALK_DEPTH))
        )

        with override_settings(NEXT_FRAMEWORK={"PAGE_BACKENDS": _dirs_config()}):
            assert LayoutTemplateLoader().can_load(deep / "page.py") is False

    def test_it_never_reads_a_layout(self, tmp_path) -> None:
        layout = _write_layout(tmp_path, "html", root=True)
        with patch.object(Path, "read_text") as read:
            assert LayoutTemplateLoader().can_load(layout.parent / "page.py")

        read.assert_not_called()


class TestComposeBodyRoutedSibling:
    """The layouts and the sibling rule read the folder a page is routed from."""

    def test_a_symlinked_page_file_composes_in_its_routed_folder(
        self, tmp_path
    ) -> None:
        real = tmp_path / "real"
        _write_layout(real, "own")
        real_page = real / "page.py"
        real_page.write_text("x = 1")
        leaf = tmp_path / "tree" / "leaf"
        _write_layout(leaf, "leaf")
        (leaf / "page.py").symlink_to(real_page)

        composed = LayoutTemplateLoader().compose_body("<h1>b</h1>", leaf / "page.py")

        assert composed == "<leaf><h1>b</h1></leaf>"

    def test_a_symlinked_folder_keeps_the_layouts_of_its_tree(self, tmp_path) -> None:
        site = _write_layout(tmp_path / "site", "site")
        outside = tmp_path / "ext" / "shared"
        outside.mkdir(parents=True)
        (tmp_path / "site" / "shared").symlink_to(outside, target_is_directory=True)
        page = tmp_path / "site" / "shared" / "page.py"

        with override_settings(
            NEXT_FRAMEWORK={
                "PAGE_BACKENDS": default_page_router_config(tmp_path / "site")
            }
        ):
            assert layout_chain(page) == (site,)
            _, watched = LayoutTemplateLoader().layout_sources(page)

        assert tmp_path / "site" in watched

    def test_a_directory_named_like_a_layout_is_no_layout(self, tmp_path) -> None:
        outer = _write_layout(tmp_path, "outer")
        (tmp_path / "leaf" / "layout.djx").mkdir(parents=True)
        page = tmp_path / "leaf" / "page.py"

        composed = LayoutTemplateLoader().compose_body("<h1>b</h1>", page)

        assert layout_chain(page) == (outer,)
        assert composed == "<outer>{% #template %}<h1>b</h1>{% /template %}</outer>"

    def test_a_body_only_page_under_a_root_pairs_its_fallback(self, tmp_path) -> None:
        _write_layout(tmp_path, "outer")
        _write_layout(tmp_path / "embed", "embed", root=True)
        page_dir = tmp_path / "embed" / "x"
        page_dir.mkdir()

        composed = LayoutTemplateLoader().compose_body(
            "<h1>b</h1>", page_dir / "page.py"
        )

        assert composed == (
            f"{ROOT_MARKER}<embed>{{% #template %}}<h1>b</h1>{{% /template %}}</embed>"
        )


_CLOSE = "{% /next:boundary %}"
_FAILED = "{% next:failed %}"


def _open(error: Path, wrapper: str = "div") -> str:
    """Return the internal tag composition opens at the slot of `error`."""
    source = quote(str(error), safe="/")
    return f'{{% next:boundary "{source}" {wrapper} %}}'


def _deferred(loading: Path, error: Path | None = None, wrapper: str = "div") -> str:
    """Return the internal tag composition opens at the slot of a `loading.djx`."""
    shown = "" if error is None else quote(str(error), safe="/")
    source = quote(str(loading), safe="/")
    return f'{{% next:boundary "{shown}" {wrapper} "{source}" %}}'


def _boundary_tree(root: Path) -> tuple[Path, Path, Path]:
    """Write `<html>` over `sec/<section>` over `sec/leaf`, an `error.djx` at both.

    Return the page path, the `error.djx` of `sec` and the one of the root.
    """
    _write_layout(root, "html")
    _write_layout(root / "sec", "section")
    (root / "error.djx").write_text("root error")
    (root / "sec" / "error.djx").write_text("sec error")
    (root / "sec" / "leaf").mkdir()
    return (
        root / "sec" / "leaf" / "page.py",
        root / "sec" / "error.djx",
        root / "error.djx",
    )


class TestPageBoundaryDiscovery:
    """The chain walk records the `error.djx` and `loading.djx` of every directory."""

    def test_a_file_in_the_page_directory_is_its_own(self, tmp_path) -> None:
        (tmp_path / "error.djx").write_text("e")

        chain = page_boundaries(tmp_path / "page.py")

        assert chain.errors == (ErrorBoundary(0, 0, tmp_path / "error.djx"),)
        assert chain.error == tmp_path / "error.djx"
        assert chain.loading is None

    def test_an_ancestor_file_wraps_the_page_below_it(self, tmp_path) -> None:
        page, sec_error, root_error = _boundary_tree(tmp_path)

        chain = page_boundaries(page)

        assert chain.errors == (
            ErrorBoundary(1, 0, sec_error),
            ErrorBoundary(2, 1, root_error),
        )
        assert chain.error == sec_error

    def test_the_nearest_file_wins_and_each_stays_a_boundary(self, tmp_path) -> None:
        page, sec_error, root_error = _boundary_tree(tmp_path)
        own = page.parent / "error.djx"
        own.write_text("own")

        chain = page_boundaries(page)

        assert chain.error == own
        assert [guard.source for guard in chain.errors] == [own, sec_error, root_error]

    def test_a_route_group_holds_files_like_any_directory(self, tmp_path) -> None:
        group = tmp_path / "(shop)"
        (group / "cart").mkdir(parents=True)
        (group / "error.djx").write_text("e")
        (group / "loading.djx").write_text("l")

        chain = page_boundaries(group / "cart" / "page.py")

        assert chain.error == group / "error.djx"
        assert chain.loading == group / "loading.djx"
        assert chain.errors[0].level == 1

    def test_a_loading_file_alone_is_recorded_as_a_deferred_boundary(
        self, tmp_path
    ) -> None:
        _write_layout(tmp_path, "html")
        loading = tmp_path / "loading.djx"
        loading.write_text("l")
        page = tmp_path / "leaf" / "page.py"
        page.parent.mkdir()

        chain = page_boundaries(page)
        composed = LayoutTemplateLoader().compose_body("<h1>b</h1>", page)

        assert chain.loading == loading
        assert chain.errors == ()
        assert chain.deferred == (PageBoundary(1, 0, None, loading),)
        assert composed == (
            f"<html>{{% #template %}}{_deferred(loading)}<h1>b</h1>{_CLOSE}"
            "{% /template %}</html>"
        )

    def test_a_file_above_a_root_layout_is_not_in_the_chain(self, tmp_path) -> None:
        (tmp_path / "error.djx").write_text("e")
        _write_layout(tmp_path / "embed", "embed", root=True)
        page = tmp_path / "embed" / "x" / "page.py"
        page.parent.mkdir()

        assert page_boundaries(page) is NO_BOUNDARIES

    def test_a_page_without_files_shares_the_empty_chain(self, tmp_path) -> None:
        assert page_boundaries(tmp_path / "page.py") is NO_BOUNDARIES

    def test_the_chain_is_held_until_the_memo_version_moves(self, tmp_path) -> None:
        page = tmp_path / "page.py"
        assert page_boundaries(page).error is None
        (tmp_path / "error.djx").write_text("e")

        assert page_boundaries(page).error is None
        reset_module_memo()
        assert page_boundaries(page).error == tmp_path / "error.djx"

    def test_forgetting_the_layout_texts_drops_the_held_chain(self, tmp_path) -> None:
        page = tmp_path / "page.py"
        page_boundaries(page)
        (tmp_path / "error.djx").write_text("e")

        forget_layout_texts()

        assert page_boundaries(page).error == tmp_path / "error.djx"

    def test_a_watched_process_sees_a_file_appear(
        self, tmp_path, watched_template_edits
    ) -> None:
        page = tmp_path / "page.py"
        assert page_boundaries(page).error is None

        (tmp_path / "error.djx").write_text("e")

        assert page_boundaries(page).error == tmp_path / "error.djx"


class TestBoundaryComposition:
    """Composition wraps the slot of each `error.djx` before its own layout does."""

    def test_a_page_without_files_composes_byte_identically(self, tmp_path) -> None:
        loader = LayoutTemplateLoader()
        _write_layout(tmp_path, "html")
        _write_layout(tmp_path / "sec", "section")
        page = tmp_path / "sec" / "leaf" / "page.py"
        page.parent.mkdir()

        composed = loader.compose_body("<h1>b</h1>", page)

        assert composed == loader._compose_layout_hierarchy(
            "{% #template %}<h1>b</h1>{% /template %}", loader._find_layout_files(page)
        )
        assert composed == (
            "<html><section>{% #template %}<h1>b</h1>{% /template %}</section></html>"
        )

    def test_the_own_directory_layout_sits_outside_its_boundary(self, tmp_path) -> None:
        page, sec_error, root_error = _boundary_tree(tmp_path)

        composed = LayoutTemplateLoader().compose_body("<h1>b</h1>", page)

        assert composed == (
            f"<html>{_open(root_error)}<section>{{% #template %}}"
            f"{_open(sec_error)}<h1>b</h1>{_CLOSE}{{% /template %}}</section>"
            f"{_CLOSE}</html>"
        )

    def test_the_composition_comes_with_the_chain_it_walked(self, tmp_path) -> None:
        page, _sec_error, _root_error = _boundary_tree(tmp_path)
        loader = LayoutTemplateLoader()

        composed, chain = loader.compose_chained("<h1>b</h1>", page)
        skeleton, slotted = loader.compose_slotted(page)

        assert composed == loader.compose_body("<h1>b</h1>", page)
        assert skeleton == loader.compose_skeleton(page)
        assert chain == slotted == page_boundaries(page)
        assert "{% load" not in composed

    def test_a_composition_reuses_the_walk_of_the_chain(self, tmp_path) -> None:
        page, _sec_error, _root_error = _boundary_tree(tmp_path)
        loader = LayoutTemplateLoader()

        with patch.object(loaders_module, "_walk", wraps=loaders_module._walk) as walk:
            chain = page_boundaries(page)
            composed, walked = loader.compose_chained("<h1>b</h1>", page)

        assert walk.call_count == 1
        assert walked is chain
        assert composed == loader.compose_body("<h1>b</h1>", page)

    def test_a_watched_composition_walks_again(self, tmp_path, settings) -> None:
        settings.DEBUG = True
        page, _sec_error, _root_error = _boundary_tree(tmp_path)

        with patch.object(loaders_module, "_walk", wraps=loaders_module._walk) as walk:
            chain = page_boundaries(page)
            _composed, walked = LayoutTemplateLoader().compose_chained("b", page)

        assert walk.call_count == 2
        assert walked == chain

    def test_a_held_walk_is_dropped_with_the_layout_texts(self, tmp_path) -> None:
        page = tmp_path / "page.py"
        assert page_boundaries(page) is NO_BOUNDARIES
        (tmp_path / "error.djx").write_text("e")
        assert page_boundaries(page) is NO_BOUNDARIES

        forget_layout_texts()

        assert page_boundaries(page).error == tmp_path / "error.djx"

    def test_a_directory_without_the_file_builds_no_path(self, tmp_path) -> None:
        with patch.object(Path, "__truediv__") as joined:
            assert loaders_module._layout_at(tmp_path, linked=False) is None
        joined.assert_not_called()

    def test_a_page_without_layouts_composes_with_the_empty_chain(
        self, tmp_path
    ) -> None:
        composed, chain = LayoutTemplateLoader().compose_chained(
            "<h1>b</h1>", tmp_path / "page.py"
        )

        assert composed == "<h1>b</h1>"
        assert chain is NO_BOUNDARIES

    def test_a_page_with_its_own_layout_takes_no_fallback(self, tmp_path) -> None:
        _write_layout(tmp_path, "main")
        (tmp_path / "error.djx").write_text("e")

        composed = LayoutTemplateLoader().compose_body(
            "<h1>b</h1>", tmp_path / "page.py"
        )

        assert (
            composed
            == f"<main>{_open(tmp_path / 'error.djx')}<h1>b</h1>{_CLOSE}</main>"
        )

    def test_a_chain_without_layouts_wraps_the_body_alone(self, tmp_path) -> None:
        (tmp_path / "error.djx").write_text("e")

        composed = LayoutTemplateLoader().compose_body(
            "<h1>b</h1>", tmp_path / "page.py"
        )

        assert composed == f"{_open(tmp_path / 'error.djx')}<h1>b</h1>{_CLOSE}"

    def test_a_slot_inside_a_list_leaves_no_wrapper(self, tmp_path) -> None:
        (tmp_path / "layout.djx").write_text("<ul>{% template %}</ul>")
        (tmp_path / "error.djx").write_text("e")

        composed = LayoutTemplateLoader().compose_body(
            "<li>b</li>", tmp_path / "page.py"
        )

        assert (
            composed
            == f"<ul>{_open(tmp_path / 'error.djx', '-')}<li>b</li>{_CLOSE}</ul>"
        )

    def test_an_unreadable_or_slotless_layout_keeps_the_div(self, tmp_path) -> None:
        unreadable = tmp_path / "bad.djx"
        unreadable.write_bytes(b"<ul>\xff{% template %}")
        slotless = tmp_path / "plain.djx"
        slotless.write_text("<ul></ul>")

        assert _wrapper_of([unreadable], 0) == "div"
        assert _wrapper_of([slotless], 0) == "div"
        assert _wrapper_of([], 0) == "div"

    def test_a_failure_composes_from_the_boundary_that_caught(self, tmp_path) -> None:
        page, sec_error, root_error = _boundary_tree(tmp_path)
        loader = LayoutTemplateLoader()

        from_root = loader.compose_failure(page, ErrorBoundary(2, 1, root_error))
        from_sec = loader.compose_failure(page, ErrorBoundary(1, 0, sec_error))

        assert from_root == f"<html>{_open(root_error)}{_FAILED}{_CLOSE}</html>"
        assert from_sec == (
            f"<html>{_open(root_error)}<section>{{% #template %}}"
            f"{_open(sec_error)}{_FAILED}{_CLOSE}{{% /template %}}</section>"
            f"{_CLOSE}</html>"
        )


class TestDeferredComposition:
    """A `loading.djx` composes its slot as a deferred boundary, nested ones apart."""

    def test_a_directory_with_both_files_composes_one_tag(self, tmp_path) -> None:
        page, sec_error, root_error = _boundary_tree(tmp_path)
        loading = tmp_path / "sec" / "loading.djx"
        loading.write_text("l")

        composed = LayoutTemplateLoader().compose_body("<h1>b</h1>", page)

        assert composed == (
            f"<html>{_open(root_error)}<section>{{% #template %}}"
            f"{_deferred(loading, sec_error)}<h1>b</h1>{_CLOSE}{{% /template %}}"
            f"</section>{_CLOSE}</html>"
        )

    def test_each_loading_file_of_the_chain_is_its_own_boundary(self, tmp_path) -> None:
        _write_layout(tmp_path, "html")
        _write_layout(tmp_path / "sec", "section")
        outer = tmp_path / "loading.djx"
        inner = tmp_path / "sec" / "loading.djx"
        outer.write_text("outer")
        inner.write_text("inner")
        page = tmp_path / "sec" / "leaf" / "page.py"
        page.parent.mkdir()

        composed, chain = LayoutTemplateLoader().compose_chained("<h1>b</h1>", page)

        assert [found.loading for found in chain.deferred] == [inner, outer]
        assert composed == (
            f"<html>{_deferred(outer)}<section>{{% #template %}}{_deferred(inner)}"
            f"<h1>b</h1>{_CLOSE}{{% /template %}}</section>{_CLOSE}</html>"
        )

    def test_a_failure_composes_without_the_loading_files(self, tmp_path) -> None:
        page, sec_error, root_error = _boundary_tree(tmp_path)
        (tmp_path / "sec" / "loading.djx").write_text("l")
        (tmp_path / "loading.djx").write_text("l")

        composed = LayoutTemplateLoader().compose_failure(
            page, ErrorBoundary(1, 0, sec_error)
        )

        assert composed == (
            f"<html>{_open(root_error)}<section>{{% #template %}}"
            f"{_open(sec_error)}{_FAILED}{_CLOSE}{{% /template %}}</section>"
            f"{_CLOSE}</html>"
        )

    def test_the_guard_of_a_level_is_the_nearest_error_at_or_above(
        self, tmp_path
    ) -> None:
        page, sec_error, root_error = _boundary_tree(tmp_path)
        chain = page_boundaries(page)

        assert chain.guard_of(0) == ErrorBoundary(1, 0, sec_error)
        assert chain.guard_of(2) == ErrorBoundary(2, 1, root_error)
        assert chain.guard_of(3) is None


def _two_roots(base: Path) -> tuple[Path, Path, Path]:
    """Write a project tree owning the outer layout and an app tree without one.

    Return the page of the app tree, the project `layout.djx` and the `DIRS` config.
    """
    project = base / "project" / "pages"
    shell = _write_layout(project, "html")
    page = base / "shop" / "pages" / "cart" / "page.py"
    page.parent.mkdir(parents=True)
    return page, shell, _dirs_config(project, base / "shop" / "pages")


class TestBoundariesAcrossRoots:
    """The boundary files beside an outer root's layout guard the pages it wraps."""

    def test_the_project_files_guard_an_app_page(self, tmp_path) -> None:
        page, shell, config = _two_roots(tmp_path.resolve())
        error = shell.parent / "error.djx"
        loading = shell.parent / "loading.djx"
        error.write_text("e")
        loading.write_text("l")

        with override_settings(NEXT_FRAMEWORK={"PAGE_BACKENDS": config}):
            assert layout_chain(page) == (shell,)
            composed, chain = LayoutTemplateLoader().compose_chained("<h1>b</h1>", page)

        assert chain.boundaries == (PageBoundary(2, 0, error, loading),)
        assert chain.error == error
        assert chain.loading == loading
        assert composed.startswith("<html>")
        assert (
            f"{{% #template %}}{_deferred(loading, error)}<h1>b</h1>{_CLOSE}"
            "{% /template %}"
        ) in composed

    def test_an_app_file_stays_nearer_than_the_project_one(self, tmp_path) -> None:
        page, shell, config = _two_roots(tmp_path.resolve())
        outer = shell.parent / "error.djx"
        outer.write_text("project")
        own = page.parent.parent / "error.djx"
        own.write_text("app")

        with override_settings(NEXT_FRAMEWORK={"PAGE_BACKENDS": config}):
            chain = page_boundaries(page)

        assert chain.errors == (ErrorBoundary(1, 0, own), ErrorBoundary(2, 0, outer))
        assert chain.guard_of(2) == ErrorBoundary(2, 0, outer)

    def test_a_file_beside_a_layout_above_the_tree_guards_it(self, tmp_path) -> None:
        base = tmp_path.resolve()
        shell = _write_layout(base / "site", "html")
        (base / "error.djx").write_text("no layout here")
        error = base / "site" / "error.djx"
        error.write_text("e")
        tree = base / "site" / "pages"
        page = tree / "cart" / "page.py"
        page.parent.mkdir(parents=True)

        with override_settings(NEXT_FRAMEWORK={"PAGE_BACKENDS": _dirs_config(tree)}):
            assert layout_chain(page) == (shell,)
            chain = page_boundaries(page)

        assert chain.errors == (ErrorBoundary(2, 0, error),)

    def test_a_project_file_leaves_the_layout_ids_alone(self, tmp_path) -> None:
        page, shell, config = _two_roots(tmp_path.resolve())

        with override_settings(NEXT_FRAMEWORK={"PAGE_BACKENDS": config}):
            before = layout_ids(page)
            (shell.parent / "error.djx").write_text("e")
            reset_module_memo()
            assert layout_ids(page) == before
            assert page_boundaries(page).error == shell.parent / "error.djx"
