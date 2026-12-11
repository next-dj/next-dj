from pathlib import Path
from unittest.mock import patch

import pytest

from next.components import ComponentInfo, FileComponentsBackend
from next.components.checks import check_component_module_imports
from next.components.modules import load_component_module
from next.pages.checks import check_page_module_imports
from tests.support import patch_checks_components_manager, patch_checks_route_manager


_ASYNC_PAGES = [
    pytest.param(
        "async def render():\n    yield 'hi'\n", 'page.py render "render"', id="render"
    ),
    pytest.param(
        "from next.pages import context\n\n"
        "@context('rows')\n"
        "async def rows():\n    yield 1\n\n"
        "template = 'ok'\n",
        '@context callable "rows"',
        id="context",
    ),
    pytest.param(
        "from next.forms import action\n\n"
        "@action('archive')\n"
        "async def archive(request):\n    return None\n\n"
        "template = 'ok'\n",
        '@action handler "archive"',
        id="action",
    ),
    pytest.param(
        "from next.forms import Form, action\n\n"
        "class ContactForm(Form):\n"
        "    class Meta:\n        abstract = True\n\n"
        "    async def on_valid(self, request):\n        return None\n\n"
        "@action('contact', form_class=ContactForm)\n"
        "def contact(request):\n    return None\n\n"
        "template = 'ok'\n",
        'ContactForm hook "on_valid"',
        id="form-hook",
    ),
]


class TestAsyncPageCallables:
    """`next.pages.E049` names the async callable that stopped a `page.py` loading."""

    @pytest.mark.parametrize(("source", "named"), _ASYNC_PAGES)
    def test_async_callable_reports_the_async_callable_error(
        self, tmp_path: Path, source: str, named: str
    ) -> None:
        page_file = tmp_path / "page.py"
        page_file.write_text(source)

        with patch_checks_route_manager(pages_directory=tmp_path):
            messages = check_page_module_imports()

        assert [(m.id, m.obj) for m in messages] == [
            ("next.pages.E049", str(page_file))
        ]
        assert named in messages[0].msg
        assert messages[0].hint is None

    def test_sync_page_reports_nothing(self, tmp_path: Path) -> None:
        (tmp_path / "page.py").write_text("def render():\n    return 'hi'\n")

        with patch_checks_route_manager(pages_directory=tmp_path):
            assert check_page_module_imports() == []

    def test_other_import_failure_reports_the_generic_import_error(
        self, tmp_path: Path
    ) -> None:
        (tmp_path / "page.py").write_text("raise RuntimeError('boom')\n")

        with patch_checks_route_manager(pages_directory=tmp_path):
            assert [m.id for m in check_page_module_imports()] == ["next.pages.E007"]

    def test_vanished_page_reports_the_generic_import_error(
        self, tmp_path: Path
    ) -> None:
        page_file = tmp_path / "page.py"
        page_file.write_text("template = 'ok'\n")

        with (
            patch_checks_route_manager(pages_directory=tmp_path),
            patch(
                "next.pages.checks.modules.load_page_module", return_value=(None, None)
            ),
        ):
            [message] = check_page_module_imports()

        assert message.id == "next.pages.E007"
        assert "could not be imported" in message.msg


class TestAsyncComponentCallables:
    """`next.components.E015` names the async generator that stopped a component."""

    @pytest.mark.parametrize(
        ("source", "named"),
        [
            pytest.param(
                "async def render():\n    yield 'hi'\n", '"render"', id="render"
            ),
            pytest.param(
                "from next.components import context\n\n"
                "@context('greeting')\n"
                "async def greeting():\n    yield 'hi'\n",
                '"greeting"',
                id="context",
            ),
        ],
    )
    def test_async_callable_reports_the_async_callable_error(
        self, tmp_path: Path, source: str, named: str
    ) -> None:
        module_path = tmp_path / "component.py"
        module_path.write_text(source)
        load_component_module(module_path)
        backend = FileComponentsBackend({"DIRS": [], "COMPONENTS_DIR": "_components"})
        backend._registry.register(
            ComponentInfo("card", tmp_path, "", None, module_path, False)
        )
        backend._loaded = True

        with patch_checks_components_manager(backend):
            messages = check_component_module_imports()

        assert [(m.id, m.obj) for m in messages] == [
            ("next.components.E015", str(module_path))
        ]
        assert named in messages[0].msg
