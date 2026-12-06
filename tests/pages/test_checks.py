from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

import pytest
from django.core.checks import ERROR, WARNING
from django.test import override_settings
from django.urls.converters import get_converters

import next.pages.loaders as loaders_module
from next.conf import next_framework_settings as s
from next.deps import RegisteredParameterProvider
from next.pages.checks import (
    check_context_functions,
    check_context_processor_signature,
    check_context_reads_foreign_zone,
    check_context_registration_files,
    check_layout_templates,
    check_page_functions,
    check_page_module_imports,
    check_pages_structure,
    check_request_in_context,
    check_single_keyless_context,
    check_template_loaders,
    check_unrouted_working_directory_pages,
)
from next.pages.manager import page
from next.pages.registry import PageContextRegistry
from next.testing import reset_check_caches
from next.urls import PageBackend, PageRoot
from tests.support import (
    PAGE_BODY_SOURCE_CASES,
    PAGE_CONTENT_CASES,
    AppRootRouter,
    MalformedRootsRouter,
    PageBodySourceCase,
    PageContentCase,
    RaisingRootsRouter,
    RootPagesRouter,
    SkippingRouter,
    file_router,
    importable_dir,
    next_framework_settings_stand_in,
    patch_checks_route_manager,
    patch_checks_route_manager_with_routers,
    restored_provider_registry,
)
from tests.support.access import PAGE_HEAD
from tests.support.checks import written


class TestRequestInContextCheck:
    """`next.pages.E009` follows the framework app under either app spelling."""

    def _templates_without_request(self) -> list[dict]:
        """Return a TEMPLATES list whose only engine omits the request processor."""
        return [
            {
                "BACKEND": "django.template.backends.django.DjangoTemplates",
                "DIRS": [],
                "APP_DIRS": True,
                "OPTIONS": {"context_processors": []},
            }
        ]

    def _without_framework(self, installed) -> list[str]:
        """Drop every spelling of the framework app from an INSTALLED_APPS list."""
        return [app for app in installed if not app.startswith("next")]

    def test_plain_entry_reports_the_missing_request_processor(self, settings) -> None:
        """The long-standing spelling keeps the report."""
        settings.TEMPLATES = self._templates_without_request()

        assert [m.id for m in check_request_in_context()] == ["next.pages.E009"]

    def test_app_config_entry_reports_the_missing_request_processor(
        self, settings
    ) -> None:
        """The `AppConfig` spelling installs the same app, so the check still fires."""
        settings.INSTALLED_APPS = [
            *self._without_framework(settings.INSTALLED_APPS),
            "next.apps.NextFrameworkConfig",
        ]
        settings.TEMPLATES = self._templates_without_request()

        assert [m.id for m in check_request_in_context()] == ["next.pages.E009"]

    def test_a_non_dict_engine_entry_is_skipped(self) -> None:
        # Assigning TEMPLATES fires the engine rebuild, which a non-dict entry breaks.
        stand_in = SimpleNamespace(TEMPLATES=["not a dict"])
        with patch("next.pages.checks.processors.settings", stand_in):
            assert check_request_in_context() == []

    def test_framework_not_installed_is_silent(self, settings) -> None:
        """A project without the framework app is none of this check's business."""
        settings.INSTALLED_APPS = self._without_framework(settings.INSTALLED_APPS)
        settings.TEMPLATES = self._templates_without_request()

        assert check_request_in_context() == []


class TestLayoutChecks:
    """Checks over ``layout.djx`` files found in the page trees."""

    @pytest.mark.parametrize(
        ("layout_body", "expected_id", "msg_substring"),
        [
            ("<html>{% template %}</html>", None, None),
            ("<html>{%  template  %}</html>", None, None),
            ("<html>{% #template %}<p>none</p>{% /template %}</html>", None, None),
            (
                "<html><body>No placeholder</body></html>",
                "next.pages.W001",
                "carries no {% template %} placeholder",
            ),
            (
                "<html>{% template %}<hr>{% template %}</html>",
                "next.pages.W005",
                "carries 2 {% template %} placeholders",
            ),
            (
                "<html>{% template %}{% #template %}<p>x</p>{% /template %}</html>",
                "next.pages.W005",
                "Composition fills the first one",
            ),
            (
                "<html>{% verbatim %}{% template %}{% endverbatim %}</html>",
                "next.pages.W001",
                "carries no {% template %} placeholder",
            ),
            (
                "<html>{% comment %}{% template %}{% endcomment %}</html>",
                "next.pages.W001",
                "carries no {% template %} placeholder",
            ),
            (
                (
                    "<html>{% verbatim %}{% template %}{% endverbatim %}"
                    "{% template %}</html>"
                ),
                None,
                None,
            ),
        ],
        ids=[
            "single",
            "padded",
            "paired",
            "missing",
            "repeated",
            "mixed_forms",
            "verbatim",
            "commented",
            "verbatim_beside_real",
        ],
    )
    def test_check_layout_templates_scenarios(
        self, tmp_path, layout_body, expected_id, msg_substring
    ) -> None:
        """A ``layout.djx`` carrying anything but one placeholder is reported."""
        (tmp_path / "layout.djx").write_text(layout_body)
        page_file = tmp_path / "page.py"
        page_file.write_text("")

        with patch_checks_route_manager(pages_directory=tmp_path):
            warnings = check_layout_templates(None)

        assert [w.id for w in warnings] == (
            [] if expected_id is None else [expected_id]
        )
        if msg_substring is not None:
            assert msg_substring in warnings[0].msg

    def test_nested_roots_report_one_layout_once(self, tmp_path) -> None:
        # A root nested in another reaches the page twice, yet the layout warns once.
        outer = tmp_path / "pages"
        inner = outer / "blog"
        inner.mkdir(parents=True)
        (inner / "layout.djx").write_text("<html><body>No template block</body></html>")
        (inner / "page.py").write_text('template = "ok"\n')

        router = _MultiRootRouter([outer, inner])
        with patch_checks_route_manager_with_routers(routers=[router]):
            warnings = check_layout_templates(None)

        assert [w.id for w in warnings] == ["next.pages.W001"]


class TestMissingPageContentChecks:
    """`check_page_functions` raises next.pages.E005 and next.pages.E006."""

    @pytest.mark.parametrize("case", PAGE_CONTENT_CASES, ids=lambda case: case.id)
    def test_check_page_functions_content_scenarios(
        self, tmp_path, case: PageContentCase
    ) -> None:
        """``check_page_functions`` fires the expected error and warning counts."""
        (tmp_path / "page.py").write_text(case.page_content)
        if case.template_djx is not None:
            (tmp_path / "template.djx").write_text(case.template_djx)
        if case.layout_djx is not None:
            (tmp_path / "layout.djx").write_text(case.layout_djx)

        with patch_checks_route_manager_with_routers(routers=[AppRootRouter(tmp_path)]):
            messages = check_page_functions(None)

        assert len([m for m in messages if m.level == ERROR]) == case.errors
        assert len([m for m in messages if m.level == WARNING]) == case.warnings


class TestMemoAndBrokenPages:
    """Memo reuse and the next.pages.E007-only reporting of broken `page.py` files."""

    def test_a_tree_that_fails_to_walk_reports_the_walk_failure(self, tmp_path) -> None:
        with (
            patch_checks_route_manager_with_routers(routers=[AppRootRouter(tmp_path)]),
            patch(
                "next.pages.checks.modules.walk_page_tree",
                side_effect=OSError("denied"),
            ),
        ):
            messages = check_page_functions(None)
        assert [m.id for m in messages] == ["next.pages.E004"]
        assert "denied" in messages[0].msg

    def test_a_missing_tree_is_skipped(self, tmp_path) -> None:
        with patch_checks_route_manager_with_routers(
            routers=[AppRootRouter(tmp_path / "missing")]
        ):
            assert check_page_functions(None) == []

    def test_broken_page_reports_no_body_error(self, tmp_path) -> None:
        """A broken page.py surfaces as next.pages.E007 only, never next.pages.E005."""
        page_file = tmp_path / "page.py"
        page_file.write_text("def render( invalid syntax {\n")

        with patch_checks_route_manager_with_routers(routers=[AppRootRouter(tmp_path)]):
            messages = check_page_functions(None)
        bodiless = [m for m in messages if m.id == "next.pages.E005"]
        assert bodiless == []

    def test_valid_body_page_has_no_body_error(self, tmp_path) -> None:
        """A page.py with a real render body raises no next.pages.E005."""
        page_file = tmp_path / "page.py"
        page_file.write_text('def render(request, **kwargs):\n    return "x"\n')

        with patch_checks_route_manager_with_routers(routers=[AppRootRouter(tmp_path)]):
            messages = check_page_functions(None)
        bodiless = [m for m in messages if m.id == "next.pages.E005"]
        assert bodiless == []

    def test_empty_page_still_reports_the_missing_body_source_error(
        self, tmp_path
    ) -> None:
        """A valid but bodyless page.py keeps the genuine next.pages.E005."""
        page_file = tmp_path / "page.py"
        page_file.write_text("")

        with patch_checks_route_manager_with_routers(routers=[AppRootRouter(tmp_path)]):
            messages = check_page_functions(None)
        bodiless = [m for m in messages if m.id == "next.pages.E005"]
        assert len(bodiless) == 1

    @pytest.mark.parametrize(
        ("declarations", "expected"),
        [
            pytest.param("page.login_required(inherit=True)\n", [], id="inherit"),
            pytest.param("page.public(inherit=True)\n", [], id="public-inherit"),
            pytest.param(
                'page.permission_required("auth.view_group", inherit=True)\n',
                [],
                id="permission-inherit",
            ),
            pytest.param("page.login_required()\n", [], id="own"),
            pytest.param("page.public()\n", [], id="public-own"),
        ],
    )
    def test_a_page_module_declaring_access_is_left_to_the_access_checks(
        self, tmp_path, declarations, expected
    ) -> None:
        """A bodyless access page answers to next.forms.E022, not next.pages.E005."""
        (tmp_path / "page.py").write_text(f"{PAGE_HEAD}{declarations}")

        with patch_checks_route_manager_with_routers(routers=[AppRootRouter(tmp_path)]):
            messages = check_page_functions(None)

        assert [m.id for m in messages] == expected

    @pytest.mark.parametrize(
        ("inherit", "expected"),
        [(True, []), (False, ["next.pages.E005"])],
        ids=["inherit-context", "own-context"],
    )
    def test_a_page_module_passing_context_below_needs_no_body(
        self, tmp_path, inherit, expected
    ) -> None:
        """A bodyless page.py that passes context below it is no next.pages.E005."""
        (tmp_path / "page.py").write_text(
            "from next.pages import context\n\n"
            f'@context("sidebar", inherit_context={inherit})\n'
            "def sidebar():\n"
            '    return "menu"\n'
        )

        with patch_checks_route_manager_with_routers(routers=[AppRootRouter(tmp_path)]):
            messages = check_page_functions(None)

        assert [m.id for m in messages] == expected

    def test_page_module_execed_once_across_checks(self, tmp_path, monkeypatch) -> None:
        """Two check passes over one page.py exec the module at most once per mtime."""
        page_file = tmp_path / "page.py"
        page_file.write_text('template = "hi"\n')

        real_load = loaders_module._load_python_module
        calls: list[Path] = []

        def counting(file_path: Path) -> object:
            calls.append(file_path)
            return real_load(file_path)

        monkeypatch.setattr(loaders_module, "_load_python_module", counting)

        router = AppRootRouter(tmp_path)
        with (
            patch_checks_route_manager_with_routers(routers=[router]),
            patch("next.discovery.get_pages_directories", return_value=[tmp_path]),
        ):
            check_page_functions(None)
            check_context_functions(None)

        assert calls.count(page_file) == 1


class TestCheckTemplateLoaders:
    """`check_template_loaders` validates `NEXT_FRAMEWORK['TEMPLATE_LOADERS']`."""

    def _run(self) -> list:

        return list(check_template_loaders())

    def _reset_loader_cache(self) -> None:
        loaders_module.build_registered_loaders.cache_clear()

    @override_settings(
        NEXT_FRAMEWORK={"TEMPLATE_LOADERS": ["next.pages.loaders.DjxTemplateLoader"]}
    )
    def test_valid_default_is_clean(self) -> None:

        self._reset_loader_cache()
        assert self._run() == []

    @override_settings(NEXT_FRAMEWORK={"TEMPLATE_LOADERS": [123]})
    def test_non_string_entry_is_an_error(self) -> None:

        self._reset_loader_cache()
        msgs = self._run()
        assert len(msgs) == 1
        assert msgs[0].id == "next.pages.E013"
        assert "dotted path string" in msgs[0].msg

    @override_settings(NEXT_FRAMEWORK={"TEMPLATE_LOADERS": ["does.not.exist.Loader"]})
    def test_unimportable_entry_is_an_error(self) -> None:

        self._reset_loader_cache()
        msgs = self._run()
        assert len(msgs) == 1
        assert msgs[0].id == "next.pages.E014"
        assert "cannot be imported" in msgs[0].msg

    @override_settings(
        NEXT_FRAMEWORK={"TEMPLATE_LOADERS": ["next.pages.registry.PageContextRegistry"]}
    )
    def test_non_subclass_entry_is_an_error(self) -> None:

        self._reset_loader_cache()
        msgs = self._run()
        assert len(msgs) == 1
        assert msgs[0].id == "next.pages.E018"
        assert "not a TemplateLoader subclass" in msgs[0].msg


class TestBodySourceConflicts:
    """`check_page_functions` emits `next.pages.W003` when body sources coexist."""

    @pytest.mark.parametrize("case", PAGE_BODY_SOURCE_CASES, ids=lambda case: case.id)
    def test_conflict_warning_triggers_when_multiple_sources(
        self, tmp_path, case: PageBodySourceCase
    ) -> None:
        """Exercise the priority ordering and next.pages.W003 payload."""
        (tmp_path / "page.py").write_text(case.page_content)
        if case.template_djx:
            (tmp_path / "template.djx").write_text("<h1>body</h1>")

        with patch_checks_route_manager_with_routers(routers=[AppRootRouter(tmp_path)]):
            messages = check_page_functions(None)

        conflicting = [m for m in messages if m.id == "next.pages.W003"]
        assert len(conflicting) == case.warnings
        if case.winner is not None:
            assert f"{case.winner} takes priority" in conflicting[0].msg
            assert case.shadowed in conflicting[0].msg


class TestContextFunctionsChecks:
    """Checks over the return shape of registered ``@context`` functions."""

    def test_check_context_functions_valid_dict_return(self, tmp_path) -> None:
        """A keyless ``@context`` returning a dict raises nothing."""
        page_file = tmp_path / "page.py"
        page_file.write_text("""
from next.pages import context

@context
def get_context_data():
    return {"key": "value"}
        """)

        with patch_checks_route_manager(pages_directory=tmp_path) as (
            _mock_mgr,
            mock_router,
            _,
        ):
            mock_context_manager = MagicMock()
            mock_context_manager._context_registry = {
                page_file: {None: (lambda: {"key": "value"}, False)}
            }
            mock_router._context_manager = mock_context_manager

            errors = check_context_functions(None)
            assert len(errors) == 0

    def test_check_context_functions_invalid_return_type(self, tmp_path) -> None:
        """Flag a keyless @context function annotated with a non-dict return."""
        page_file = tmp_path / "page.py"
        page_file.write_text("""
from next.pages import context

@context
def get_context_data() -> str:
    return "not a dict"
        """)

        with patch_checks_route_manager(pages_directory=tmp_path):
            errors = check_context_functions(None)
            assert [e.id for e in errors] == ["next.pages.E010"]
            assert "must return a dictionary" in errors[0].msg
            assert "str" in errors[0].msg

    def test_check_context_functions_unannotated_skipped(self, tmp_path) -> None:
        """Skip keyless @context functions with no return annotation."""
        page_file = tmp_path / "page.py"
        page_file.write_text("""
from next.pages import context

@context
def get_context_data():
    return "not a dict"
        """)

        with patch_checks_route_manager(pages_directory=tmp_path):
            errors = check_context_functions(None)
            assert errors == []

    def test_string_annotation_reads_as_the_type_it_names(self, tmp_path) -> None:
        """A quoted `dict` annotation resolves, so a correct page draws no error."""
        page_file = tmp_path / "page.py"
        page_file.write_text(
            "from next.pages import context\n\n"
            "@context\n"
            'def data() -> "dict":\n'
            "    return {}\n"
        )

        with patch_checks_route_manager(pages_directory=tmp_path):
            assert check_context_functions(None) == []

    def test_deferred_annotations_read_as_the_type_they_name(self, tmp_path) -> None:
        """A page.py deferring its annotations keeps a working DI and a clean check."""
        page_file = tmp_path / "page.py"
        page_file.write_text(
            "from __future__ import annotations\n\n"
            "from next.pages import context\n\n"
            "@context\n"
            "def data() -> dict:\n"
            "    return {}\n"
        )

        with patch_checks_route_manager(pages_directory=tmp_path):
            assert check_context_functions(None) == []

    def test_string_annotation_naming_no_type_is_left_alone(self, tmp_path) -> None:
        """An annotation nothing resolves is no ground to block the page."""
        page_file = tmp_path / "page.py"
        page_file.write_text(
            "from next.pages import context\n\n"
            "@context\n"
            'def data() -> "Nowhere":\n'
            "    return {}\n"
        )

        with patch_checks_route_manager(pages_directory=tmp_path):
            assert check_context_functions(None) == []

    def test_string_annotation_naming_a_non_mapping_still_errors(
        self, tmp_path
    ) -> None:
        """The quoted spelling of a wrong return type reports as the bare one does."""
        page_file = tmp_path / "page.py"
        page_file.write_text(
            "from next.pages import context\n\n"
            "@context\n"
            'def data() -> "str":\n'
            "    return {}\n"
        )

        with patch_checks_route_manager(pages_directory=tmp_path):
            errors = check_context_functions(None)
        assert [error.id for error in errors] == ["next.pages.E010"]

    def test_keyless_context_error_on_page_context_attribute_form(
        self, tmp_path
    ) -> None:
        """next.pages.E010 fires on the canonical `@page.context` keyless form."""
        page_file = tmp_path / "page.py"
        page_file.write_text("""
from next.pages import page

@page.context
def get_context_data() -> str:
    return {}
        """)

        with patch_checks_route_manager(pages_directory=tmp_path):
            errors = check_context_functions(None)
        assert len(errors) == 1
        assert errors[0].id == "next.pages.E010"

    def test_async_keyless_context_reads_its_awaited_annotation(self, tmp_path) -> None:
        """An `async def` keyless `@context` loads, and its result type must be a dict."""
        (tmp_path / "page.py").write_text("""
from next.pages import context

@context
async def get_context_data() -> str:
    return {}
        """)

        with patch_checks_route_manager(pages_directory=tmp_path):
            assert [m.id for m in check_context_functions(None)] == ["next.pages.E010"]

    def test_async_generator_keyless_context_is_an_import_error_not_a_keyless_one(
        self, tmp_path
    ) -> None:
        """An async generator keyless `@context` stops the import as next.pages.E049."""
        page_file = tmp_path / "page.py"
        page_file.write_text("""
from next.pages import context

@context
async def get_context_data() -> str:
    yield {}
        """)

        with patch_checks_route_manager(pages_directory=tmp_path):
            assert check_context_functions(None) == []
            refused = [
                m for m in check_page_module_imports(None) if m.obj == str(page_file)
            ]
        assert [m.id for m in refused] == ["next.pages.E049"]

    def test_keyless_context_error_on_aliased_context_decorator(self, tmp_path) -> None:
        """next.pages.E010 fires when the decorator is imported under an alias."""
        page_file = tmp_path / "page.py"
        page_file.write_text("""
from next.pages import context as ctx

@ctx
def get_context_data() -> str:
    return {}
        """)

        with patch_checks_route_manager(pages_directory=tmp_path):
            errors = check_context_functions(None)
        assert len(errors) == 1
        assert errors[0].id == "next.pages.E010"

    def test_keyless_context_error_clears_after_context_decorator_removed(
        self, tmp_path
    ) -> None:
        """Removing the keyless `@context` ends next.pages.E010 once caches reset."""
        page_file = tmp_path / "page.py"
        page_file.write_text("""
from next.pages import page

@page.context
def get_context_data() -> str:
    return {}
        """)

        with patch_checks_route_manager(pages_directory=tmp_path):
            first = check_context_functions(None)
            assert [error.id for error in first] == ["next.pages.E010"]

            page_file.write_text("""
def get_context_data():
    return {}
            """)
            reset_check_caches()
            second = check_context_functions(None)
        assert second == []

    def test_check_context_functions_with_key_not_checked(self, tmp_path) -> None:
        """A keyed ``@context`` may return any type and is left alone."""
        page_file = tmp_path / "page.py"
        page_file.write_text("""
from next.pages import context

@context("my_key")
def get_context_data():
    return "not a dict but with key"
        """)

        with patch_checks_route_manager(pages_directory=tmp_path) as (
            _mock_mgr,
            mock_router,
            _,
        ):
            mock_context_manager = MagicMock()
            mock_context_manager._context_registry = {
                page_file: {"my_key": (lambda: "not a dict but with key", False)}
            }
            mock_router._context_manager = mock_context_manager

            errors = check_context_functions(None)
            assert len(errors) == 0


def _processor_with_request(request):
    return {}


def _processor_without_request():
    return {}


def _processor_with_any_name(_request):
    return {"tagline": "x"}


def _processor_with_varargs(*args):
    return {}


def _processor_with_an_optional_extra(request, extra=None):
    return {}


def _processor_keyword_only(*, request):
    return {}


def _processor_with_two_required(request, extra):
    return {}


def _processor_without_signature(request):
    return {}


_processor_without_signature.__signature__ = "unreadable"  # type: ignore[attr-defined]

_NOT_A_PROCESSOR = {}


class TestContextProcessorSignature:
    """check_context_processor_signature warns when `request` is absent."""

    def test_empty_settings_produces_no_errors(self) -> None:
        errors = check_context_processor_signature()
        assert errors == []

    @override_settings(
        NEXT_FRAMEWORK={
            "PAGE_BACKENDS": [
                {
                    "BACKEND": "next.urls.FilePageBackend",
                    "APP_DIRS": True,
                    "DIRS": [],
                    "PAGES_DIR": "pages",
                    "OPTIONS": {
                        "context_processors": [
                            "tests.pages.test_checks._processor_with_request"
                        ]
                    },
                }
            ]
        }
    )
    def test_processor_with_request_is_accepted(self) -> None:
        errors = check_context_processor_signature()
        assert errors == []

    @override_settings(
        NEXT_FRAMEWORK={
            "PAGE_BACKENDS": [
                {
                    "BACKEND": "next.urls.FilePageBackend",
                    "APP_DIRS": True,
                    "DIRS": [],
                    "PAGES_DIR": "pages",
                    "OPTIONS": {
                        "context_processors": [
                            "tests.pages.test_checks._processor_without_request"
                        ]
                    },
                }
            ]
        }
    )
    def test_processor_without_request_triggers_error(self) -> None:
        errors = check_context_processor_signature()
        assert len(errors) == 1
        assert errors[0].id == "next.pages.E012"
        assert "request" in errors[0].msg

    @override_settings(
        NEXT_FRAMEWORK={
            "PAGE_BACKENDS": [
                {
                    "BACKEND": "next.urls.FilePageBackend",
                    "APP_DIRS": True,
                    "DIRS": [],
                    "PAGES_DIR": "pages",
                    "OPTIONS": {
                        "context_processors": [
                            "tests.pages.nonexistent.missing_processor"
                        ]
                    },
                }
            ]
        }
    )
    def test_unresolvable_processor_is_silently_skipped(self) -> None:
        errors = check_context_processor_signature()
        assert errors == []

    @override_settings(
        NEXT_FRAMEWORK={
            "PAGE_BACKENDS": [
                {
                    "BACKEND": "next.urls.FilePageBackend",
                    "APP_DIRS": True,
                    "DIRS": [],
                    "PAGES_DIR": "pages",
                    "OPTIONS": {
                        "context_processors": [
                            123  # non-string entry
                        ]
                    },
                }
            ]
        }
    )
    def test_non_string_processor_entries_are_skipped(self) -> None:
        errors = check_context_processor_signature()
        assert errors == []

    @pytest.mark.parametrize(
        "options",
        [5, {"context_processors": 5}, {"context_processors": ["a."]}],
        ids=["options_not_dict", "processors_not_list", "empty_module_name"],
    )
    def test_a_malformed_shape_reports_nothing_instead_of_crashing(
        self, options
    ) -> None:
        backend = {
            "BACKEND": "next.urls.FilePageBackend",
            "APP_DIRS": True,
            "DIRS": [],
            "PAGES_DIR": "pages",
            "OPTIONS": options,
        }
        with override_settings(NEXT_FRAMEWORK={"PAGE_BACKENDS": [backend]}):
            assert check_context_processor_signature() == []

    def test_malformed_template_processors_read_as_no_request(self) -> None:
        options = {"context_processors": 5}
        templates = [
            {
                "BACKEND": "django.template.backends.django.DjangoTemplates",
                "OPTIONS": options,
            }
        ]
        with override_settings(TEMPLATES=templates):
            assert [e.id for e in check_request_in_context()] == ["next.pages.E009"]

    def test_bad_settings_shape_is_tolerated(self) -> None:
        with written({"PAGE_BACKENDS": "not a list"}):
            errors = check_context_processor_signature()
        assert errors == []

    @override_settings(
        NEXT_FRAMEWORK={
            "PAGE_BACKENDS": [
                "not a dict",
                {
                    "BACKEND": "next.urls.FilePageBackend",
                    "APP_DIRS": True,
                    "DIRS": [],
                    "PAGES_DIR": "pages",
                    "OPTIONS": {},
                },
            ]
        }
    )
    def test_non_dict_backend_entries_are_skipped(self) -> None:
        errors = check_context_processor_signature()
        assert errors == []

    @pytest.mark.parametrize(
        "path",
        [
            "tests.pages.test_checks._NOT_A_PROCESSOR",
            "tests.pages.test_checks._processor_without_signature",
        ],
        ids=["not_callable", "unreadable_signature"],
    )
    def test_an_uninspectable_processor_is_skipped(self, path: str) -> None:
        backend = {
            "BACKEND": "next.urls.FilePageBackend",
            "APP_DIRS": True,
            "DIRS": [],
            "PAGES_DIR": "pages",
            "OPTIONS": {"context_processors": [path]},
        }
        with override_settings(NEXT_FRAMEWORK={"PAGE_BACKENDS": [backend]}):
            assert check_context_processor_signature() == []

    @pytest.mark.parametrize(
        ("name", "errors"),
        [
            ("_processor_with_any_name", []),
            ("_processor_with_varargs", []),
            ("_processor_with_an_optional_extra", []),
            ("_processor_keyword_only", ["next.pages.E012"]),
            ("_processor_with_two_required", ["next.pages.E012"]),
        ],
    )
    def test_django_calls_the_processor_positionally(
        self, name: str, errors: list[str]
    ) -> None:
        backend = {
            "BACKEND": "next.urls.FilePageBackend",
            "APP_DIRS": True,
            "DIRS": [],
            "PAGES_DIR": "pages",
            "OPTIONS": {"context_processors": [f"tests.pages.test_checks.{name}"]},
        }
        with override_settings(NEXT_FRAMEWORK={"PAGE_BACKENDS": [backend]}):
            assert [e.id for e in check_context_processor_signature()] == errors

    def test_a_non_list_backend_setting_reports_nothing(self) -> None:
        stand_in = next_framework_settings_stand_in(PAGE_BACKENDS="not a list")
        with patch("next.pages.checks.processors.next_framework_settings", stand_in):
            assert check_context_processor_signature() == []


class _MultiRootRouter(PageBackend):
    """Backend reporting several root trees, labelled the way the file router does."""

    def __init__(self, roots: list[Path]) -> None:
        self._roots = list(roots)

    def generate_urls(self) -> list:
        return []

    def page_roots(self) -> list[PageRoot]:
        return [
            PageRoot(path=root, label="Root" if index == 0 else f"Root ({root})")
            for index, root in enumerate(self._roots)
        ]


class TestPageModuleImports:
    """next.pages.E007 flags a page.py that raises while importing."""

    def test_broken_page_reports_the_module_import_error(self, tmp_path) -> None:
        page_file = tmp_path / "page.py"
        page_file.write_text("def render( invalid syntax {\n")
        with patch_checks_route_manager(pages_directory=tmp_path):
            messages = check_page_module_imports(None)
        assert [m.id for m in messages] == ["next.pages.E007"]

    def test_valid_page_reports_no_import_error(self, tmp_path) -> None:
        page_file = tmp_path / "page.py"
        page_file.write_text('template = "ok"\n')
        with patch_checks_route_manager(pages_directory=tmp_path):
            messages = check_page_module_imports(None)
        assert messages == []

    def test_broken_page_in_a_later_root_reports_the_module_import_error(
        self, tmp_path
    ) -> None:
        # The body checks stay silent on a broken import, leaving only next.pages.E007.
        first_root = tmp_path / "first"
        second_root = tmp_path / "second"
        healthy = first_root / "ok" / "page.py"
        healthy.parent.mkdir(parents=True)
        healthy.write_text('template = "ok"\n')
        broken = second_root / "bad" / "page.py"
        broken.parent.mkdir(parents=True)
        broken.write_text("def render( invalid syntax {\n")

        router = _MultiRootRouter([first_root, second_root])
        with patch_checks_route_manager_with_routers(routers=[router]):
            messages = check_page_module_imports(None)

        assert [(m.id, m.obj) for m in messages] == [("next.pages.E007", str(broken))]

    def test_symlinked_root_does_not_double_report_one_page(self, tmp_path) -> None:
        # Only the resolved spelling shows a second walk would report the file twice.
        real_root = tmp_path / "real"
        broken = real_root / "bad" / "page.py"
        broken.parent.mkdir(parents=True)
        broken.write_text("def render( invalid syntax {\n")
        linked_root = tmp_path / "linked"
        linked_root.symlink_to(real_root, target_is_directory=True)

        router = _MultiRootRouter([real_root, linked_root])
        with patch_checks_route_manager_with_routers(routers=[router]):
            messages = check_page_module_imports(None)

        assert [(m.id, m.obj) for m in messages] == [("next.pages.E007", str(broken))]

    def test_symlink_inside_one_tree_does_not_double_report(self, tmp_path) -> None:
        # One walk reaches a file under two spellings, so identity is the resolved path.
        real = tmp_path / "real"
        real.mkdir()
        (real / "page.py").write_text("def render( invalid syntax {\n")
        (tmp_path / "link").symlink_to(real, target_is_directory=True)
        router = file_router(app_dirs=False, dirs=[tmp_path])

        with patch_checks_route_manager_with_routers(routers=[router]):
            messages = check_page_module_imports(None)

        assert [m.id for m in messages] == ["next.pages.E007"]

    def test_virtual_page_without_file_is_skipped(self, tmp_path) -> None:
        # A `template.djx` with no `page.py` routes as a virtual page with no real path.
        (tmp_path / "virtual").mkdir()
        (tmp_path / "virtual" / "template.djx").write_text("<p>ok</p>\n")

        with patch_checks_route_manager(pages_directory=tmp_path):
            messages = check_page_module_imports(None)
        assert messages == []

    def test_broken_page_beside_template_djx_is_caught_as_an_import_error_not_a_body_error(
        self, tmp_path
    ) -> None:
        page_file = tmp_path / "page.py"
        page_file.write_text("def render( invalid syntax {\n")
        (tmp_path / "template.djx").write_text("<p>ok</p>\n")

        with patch_checks_route_manager_with_routers(routers=[AppRootRouter(tmp_path)]):
            body = check_page_functions(None)
        assert [m for m in body if m.id == "next.pages.E005"] == []

        with patch_checks_route_manager(pages_directory=tmp_path):
            imports = check_page_module_imports(None)
        assert [m.id for m in imports] == ["next.pages.E007"]

    @override_settings(DEBUG=False)
    def test_broken_page_reports_the_import_error_with_cause_in_ci_mode(
        self, tmp_path
    ) -> None:
        """Both flags off (typical CI) still yields the enriched next.pages.E007."""
        s.reload()
        assert s.STRICT_LOADING is False
        page_file = tmp_path / "page.py"
        page_file.write_text("def render( invalid syntax {\n")

        with patch_checks_route_manager(pages_directory=tmp_path):
            messages = check_page_module_imports(None)

        assert [m.id for m in messages] == ["next.pages.E007"]
        error = loaders_module.last_load_error(page_file)
        assert error is not None
        expected = (
            f"page.py at {page_file} failed to import "
            f"({type(error.__cause__).__name__}: {error.__cause__}). "
            "A raising import in the module body counts the same as a "
            "syntax error. Fix it so the framework stops skipping the "
            "module silently."
        )
        assert messages[0].msg == expected

    def test_import_error_page_reports_the_import_error_not_a_body_error(
        self, tmp_path
    ) -> None:
        """A failing import in the page body is an ImportError, not next.pages.E005."""
        page_file = tmp_path / "page.py"
        page_file.write_text("import missing_dep_xyz\n")

        with patch_checks_route_manager_with_routers(routers=[AppRootRouter(tmp_path)]):
            body = check_page_functions(None)
        assert [m for m in body if m.id == "next.pages.E005"] == []

        with patch_checks_route_manager(pages_directory=tmp_path):
            imports = check_page_module_imports(None)
        assert [m.id for m in imports] == ["next.pages.E007"]
        assert "ModuleNotFoundError" in imports[0].msg
        assert "missing_dep_xyz" in imports[0].msg

    @pytest.mark.parametrize(
        ("page_body", "cause_marker"),
        [
            ("def render( invalid syntax {\n", "SyntaxError"),
            (
                "import missing_dep_xyz\n",
                "ModuleNotFoundError: No module named 'missing_dep_xyz'",
            ),
        ],
        ids=["syntax_error", "module_not_found"],
    )
    def test_the_import_error_message_distinguishes_causes(
        self, tmp_path, page_body, cause_marker
    ) -> None:
        page_file = tmp_path / "page.py"
        page_file.write_text(page_body)
        with patch_checks_route_manager(pages_directory=tmp_path):
            messages = check_page_module_imports(None)
        assert [m.id for m in messages] == ["next.pages.E007"]
        assert cause_marker in messages[0].msg

    @pytest.mark.parametrize(
        "page_body",
        [
            'template = "x"\nimport missing_dep_xyz\n',
            "render = 42\nimport missing_dep_xyz\n",
        ],
        ids=["would_be_a_source_conflict", "would_be_a_bad_render"],
    )
    def test_broken_import_skips_body_source_checks(self, tmp_path, page_body) -> None:
        """A failed import silences the body-source checks."""
        page_file = tmp_path / "page.py"
        page_file.write_text(page_body)
        (tmp_path / "template.djx").write_text("<p>ok</p>\n")

        with patch_checks_route_manager_with_routers(routers=[AppRootRouter(tmp_path)]):
            messages = check_page_functions(None)
        assert [
            m
            for m in messages
            if m.id in {"next.pages.E005", "next.pages.E006", "next.pages.W003"}
        ] == []


class TestContextReadsForeignZone:
    """next.pages.W004 warns when a @context reads a key bound to a zone it misses."""

    def _write_page(
        self,
        page_file: Path,
        reader: str,
        *,
        imports: str = "",
        zone: str | None = "table",
    ) -> None:
        binding = "" if zone is None else f", zone={zone!r}"
        page_file.parent.mkdir(parents=True, exist_ok=True)
        page_file.write_text(
            "from next.pages import page\n"
            f"{imports}"
            f"\n@page.context('entries'{binding})\n"
            "def entries():\n"
            "    return ['a', 'b']\n\n"
            f"{reader}"
        )

    def test_zone_less_reader_reports_a_warning(self, tmp_path) -> None:
        page_file = tmp_path / "page.py"
        self._write_page(
            page_file,
            "@page.context('count')\ndef count(entries):\n    return len(entries)\n",
        )
        with patch_checks_route_manager(pages_directory=tmp_path):
            messages = check_context_reads_foreign_zone(None)
        assert [m.id for m in messages] == ["next.pages.W004"]
        assert "count" in messages[0].msg
        assert "entries" in messages[0].msg
        assert "'table'" in messages[0].msg
        assert messages[0].obj == str(page_file)

    def test_reader_bound_to_another_zone_reports_a_warning(self, tmp_path) -> None:
        page_file = tmp_path / "page.py"
        self._write_page(
            page_file,
            "@page.context('count', zone='side')\n"
            "def count(entries):\n"
            "    return len(entries)\n",
        )
        with patch_checks_route_manager(pages_directory=tmp_path):
            messages = check_context_reads_foreign_zone(None)
        assert [m.id for m in messages] == ["next.pages.W004"]

    def test_reader_bound_to_the_same_zone_is_silent(self, tmp_path) -> None:
        page_file = tmp_path / "page.py"
        self._write_page(
            page_file,
            "@page.context('count', zone='table')\n"
            "def count(entries):\n"
            "    return len(entries)\n",
        )
        with patch_checks_route_manager(pages_directory=tmp_path):
            assert check_context_reads_foreign_zone(None) == []

    def test_reader_with_a_default_is_silent(self, tmp_path) -> None:
        page_file = tmp_path / "page.py"
        self._write_page(
            page_file,
            "@page.context('count')\n"
            "def count(entries=None):\n"
            "    return len(entries or [])\n",
        )
        with patch_checks_route_manager(pages_directory=tmp_path):
            assert check_context_reads_foreign_zone(None) == []

    def test_query_parameter_of_the_same_name_is_silent(self, tmp_path) -> None:
        page_file = tmp_path / "page.py"
        self._write_page(
            page_file,
            "@page.context('count')\n"
            "def count(entries: DQuery[int]):\n"
            "    return entries\n",
            imports="from next.urls import DQuery\n",
        )
        with patch_checks_route_manager(pages_directory=tmp_path):
            assert check_context_reads_foreign_zone(None) == []

    def test_url_parameter_of_the_same_name_is_silent(self, tmp_path) -> None:
        page_file = tmp_path / "[entries]" / "page.py"
        self._write_page(
            page_file,
            "@page.context('count')\ndef count(entries):\n    return entries\n",
        )
        with patch_checks_route_manager(pages_directory=tmp_path):
            assert check_context_reads_foreign_zone(None) == []

    def test_a_registered_provider_silences_the_warning(self, tmp_path) -> None:
        page_file = tmp_path / "page.py"
        self._write_page(
            page_file,
            "@page.context('count')\ndef count(entries):\n    return len(entries)\n",
        )
        with restored_provider_registry():

            class EntriesProvider(RegisteredParameterProvider):
                priority = 5

                def can_handle(self, param, context) -> bool:
                    return param.name == "entries"

                def resolve(self, param, context) -> object:
                    return []

            with patch_checks_route_manager(pages_directory=tmp_path):
                assert check_context_reads_foreign_zone(None) == []

    def test_page_without_a_zone_bound_context_is_silent(self, tmp_path) -> None:
        self._write_page(
            tmp_path / "page.py",
            "@page.context('count')\ndef count(entries):\n    return len(entries)\n",
            zone=None,
        )
        with patch_checks_route_manager(pages_directory=tmp_path):
            assert check_context_reads_foreign_zone(None) == []

    def test_a_parameter_no_zone_binds_is_silent(self, tmp_path) -> None:
        self._write_page(
            tmp_path / "page.py",
            "@page.context('count')\ndef count(title):\n    return title\n",
        )
        with patch_checks_route_manager(pages_directory=tmp_path):
            assert check_context_reads_foreign_zone(None) == []

    def test_an_unreadable_signature_reads_no_parameter(self, tmp_path) -> None:
        self._write_page(
            tmp_path / "page.py",
            "@page.context('count')\n"
            "def count(entries):\n"
            "    return len(entries)\n\n"
            "count.__signature__ = 'unreadable'\n",
        )
        with patch_checks_route_manager(pages_directory=tmp_path):
            assert check_context_reads_foreign_zone(None) == []

    def test_a_route_the_parser_refuses_captures_nothing(self, tmp_path) -> None:
        page_file = tmp_path / "[int:a:b]" / "page.py"
        self._write_page(
            page_file,
            "@page.context('count')\ndef count(entries):\n    return len(entries)\n",
        )
        with patch_checks_route_manager(pages_directory=tmp_path):
            messages = check_context_reads_foreign_zone(None)
        assert [m.id for m in messages] == ["next.pages.W004"]


class TestSingleKeylessContext:
    """next.pages.E008 flags a page.py with more than one keyless @context."""

    def test_two_keyless_contexts_report_an_error(self, tmp_path) -> None:
        page_file = tmp_path / "page.py"
        page_file.write_text(
            "from next.pages import page\n\n"
            "@page.context\n"
            "def first() -> dict:\n"
            "    return {}\n\n"
            "@page.context\n"
            "def second() -> dict:\n"
            "    return {}\n"
        )
        with patch_checks_route_manager(pages_directory=tmp_path):
            messages = check_single_keyless_context(None)
        assert [m.id for m in messages] == ["next.pages.E008"]
        assert "first" in messages[0].msg
        assert "second" in messages[0].msg

    def test_single_keyless_context_reports_nothing(self, tmp_path) -> None:
        page_file = tmp_path / "page.py"
        page_file.write_text(
            "from next.pages import page\n\n"
            "@page.context\n"
            "def only() -> dict:\n"
            "    return {}\n"
        )
        with patch_checks_route_manager(pages_directory=tmp_path):
            messages = check_single_keyless_context(None)
        assert messages == []


class TestContextChecksDeduplicate:
    """Checks report a page surfaced by several routers once, not per router."""

    def test_keyless_context_error_reported_once_across_routers(self, tmp_path) -> None:
        page_file = tmp_path / "page.py"
        page_file.write_text(
            "from next.pages import page\n\n"
            "@page.context\n"
            "def bad() -> str:\n"
            "    return {}\n"
        )
        routers = [_MultiRootRouter([tmp_path]), _MultiRootRouter([tmp_path])]
        with patch_checks_route_manager_with_routers(routers=routers):
            messages = check_context_functions(None)
        assert [m.id for m in messages] == ["next.pages.E010"]

    def test_keyless_context_error_reported_once_for_a_symlinked_spelling(
        self, tmp_path
    ) -> None:
        # The registry keys on the loaded spelling, so dedupe resolved, look up walked.
        real = tmp_path / "real"
        real.mkdir()
        page_file = real / "page.py"
        page_file.write_text(
            "from next.pages import page\n\n"
            "@page.context\n"
            "def bad() -> str:\n"
            "    return {}\n"
        )
        (tmp_path / "link").symlink_to(real, target_is_directory=True)
        router = file_router(app_dirs=False, dirs=[tmp_path])

        with patch_checks_route_manager_with_routers(routers=[router]):
            messages = check_context_functions(None)

        root = tmp_path.resolve()
        assert [m.id for m in messages] == ["next.pages.E010"]
        assert messages[0].obj in {
            str(root / "real" / "page.py"),
            str(root / "link" / "page.py"),
        }


class TestContextRegistrationFileCheck:
    """`check_context_registration_files` catches a context bound to another file."""

    def test_context_on_imported_helper_is_an_error(self, tmp_path) -> None:
        page_file = tmp_path / "page.py"
        page_file.write_text(
            "from next.pages import context\n"
            "from tests.support.attribution import handler_declared_here\n\n"
            "context('greeting')(handler_declared_here)\n"
        )
        with (
            patch.object(page, "_context_manager", PageContextRegistry()),
            patch_checks_route_manager(pages_directory=tmp_path),
        ):
            messages = check_context_registration_files(None)
        assert [m.id for m in messages] == ["next.pages.E015"]
        assert "attribution.py" in messages[0].msg
        assert "handler_declared_here" in messages[0].msg
        assert str(page_file) in messages[0].msg

    def test_context_from_another_page_py_is_an_error(self, tmp_path) -> None:
        donor_dir = tmp_path / "donor"
        donor_dir.mkdir()
        (donor_dir / "__init__.py").write_text("")
        (donor_dir / "page.py").write_text("def donated() -> str:\n    return 'hi'\n")
        page_file = tmp_path / "page.py"
        page_file.write_text(
            "from next.pages import context\n"
            "from donor.page import donated\n\n"
            "context('greeting')(donated)\n"
        )
        with (
            patch.object(page, "_context_manager", PageContextRegistry()),
            patch_checks_route_manager(pages_directory=tmp_path),
            importable_dir(tmp_path),
        ):
            messages = check_context_registration_files(None)
        assert [m.id for m in messages] == ["next.pages.E015"]
        assert "donated" in messages[0].msg
        assert str(donor_dir / "page.py") in messages[0].msg

    def test_helper_context_error_names_the_function_behind_a_partial(
        self, tmp_path
    ) -> None:
        page_file = tmp_path / "page.py"
        page_file.write_text(
            "import functools\n\n"
            "from next.pages import context\n"
            "from tests.support.attribution import handler_declared_here\n\n"
            "context('greeting')(functools.partial(handler_declared_here))\n"
        )
        with (
            patch.object(page, "_context_manager", PageContextRegistry()),
            patch_checks_route_manager(pages_directory=tmp_path),
        ):
            messages = check_context_registration_files(None)
        assert [m.id for m in messages] == ["next.pages.E015"]
        assert "handler_declared_here" in messages[0].msg

    def test_context_declared_in_the_page_file_reports_nothing(self, tmp_path) -> None:
        page_file = tmp_path / "page.py"
        page_file.write_text(
            "from next.pages import context\n\n"
            "@context('greeting')\n"
            "def greeting() -> str:\n"
            "    return 'hi'\n"
        )
        with (
            patch.object(page, "_context_manager", PageContextRegistry()),
            patch_checks_route_manager(pages_directory=tmp_path),
        ):
            messages = check_context_registration_files(None)
        assert messages == []


class TestRouterFailureIsReportedNotRaised:
    """A third-party router that cannot list its trees is a message, not a crash."""

    def test_a_raising_tree_listing_is_one_error(self) -> None:
        with patch_checks_route_manager_with_routers(routers=[RaisingRootsRouter()]):
            messages = check_pages_structure(None)

        assert [m.id for m in messages] == ["next.pages.E011"]
        assert "database is down" in messages[0].msg
        assert "RaisingRootsRouter" in messages[0].msg

    def test_every_other_page_check_stays_quiet(self) -> None:
        # The finding belongs to one check, so the rest of the run reports no tree.
        with patch_checks_route_manager_with_routers(routers=[RaisingRootsRouter()]):
            assert check_page_functions(None) == []
            assert check_page_module_imports(None) == []
            assert check_layout_templates(None) == []
            assert check_context_functions(None) == []

    def test_a_healthy_router_beside_it_keeps_its_reports(self, tmp_path) -> None:
        (tmp_path / "bare").mkdir()
        (tmp_path / "bare" / "page.py").write_text("")
        routers = [RaisingRootsRouter(), RootPagesRouter([tmp_path])]

        with patch_checks_route_manager_with_routers(routers=routers):
            structure = check_pages_structure(None)
            functions = check_page_functions(None)

        assert [m.id for m in structure] == ["next.pages.E011"]
        assert [m.id for m in functions] == ["next.pages.E005"]

    def test_a_wrong_tree_shape_is_one_error_without_a_cause(self, tmp_path) -> None:
        with patch_checks_route_manager_with_routers(
            routers=[MalformedRootsRouter([tmp_path])]
        ):
            messages = check_pages_structure(None)

        assert [m.id for m in messages] == ["next.pages.E011"]
        assert "MalformedRootsRouter" in messages[0].msg
        assert "None" not in messages[0].msg

    def test_the_checks_that_walk_survive_a_wrong_tree_shape(self, tmp_path) -> None:
        # These read trees through the swallowing seam, so a bare path costs reports.
        with patch_checks_route_manager_with_routers(
            routers=[MalformedRootsRouter([tmp_path])]
        ):
            assert check_layout_templates(None) == []
            assert check_unrouted_working_directory_pages(None) == []


class TestRealFilePageBackend:
    """The real file router drives the page checks over both kinds of root."""

    def _build_project(self, tmp_path: Path) -> Path:
        app_pages = tmp_path / "shop_app" / "pages"
        (tmp_path / "shop_app" / "__init__.py").parent.mkdir(parents=True)
        (tmp_path / "shop_app" / "__init__.py").write_text("")
        (app_pages / "hollow").mkdir(parents=True)
        (app_pages / "hollow" / "page.py").write_text("")
        (app_pages / "broken").mkdir()
        (app_pages / "broken" / "page.py").write_text("def render( invalid syntax {\n")
        dirs_root = tmp_path / "shell"
        (dirs_root / "bare").mkdir(parents=True)
        (dirs_root / "bare" / "page.py").write_text("")
        return dirs_root

    def test_app_tree_and_dirs_root_both_report(self, tmp_path, settings) -> None:
        """An APP_DIRS router reports its app trees and its DIRS roots alike."""
        dirs_root = self._build_project(tmp_path)
        router = file_router(app_dirs=True, dirs=[dirs_root])

        with importable_dir(tmp_path):
            settings.INSTALLED_APPS = [*settings.INSTALLED_APPS, "shop_app"]
            with patch_checks_route_manager_with_routers(routers=[router]):
                messages = check_page_functions(None)

        bodiless = [m for m in messages if m.id == "next.pages.E005"]
        assert [m.msg.split(" has no body source")[0] for m in bodiless] == [
            "App 'shop_app' pages: hollow/page.py",
            "Root pages: bare/page.py",
        ]

    def test_tree_reachable_as_app_and_root_reports_once(
        self, tmp_path, settings
    ) -> None:
        """A DIRS entry pointing at an app tree does not double every report."""
        self._build_project(tmp_path)
        app_pages = tmp_path / "shop_app" / "pages"
        router = file_router(app_dirs=True, dirs=[app_pages])

        with importable_dir(tmp_path):
            settings.INSTALLED_APPS = [*settings.INSTALLED_APPS, "shop_app"]
            with patch_checks_route_manager_with_routers(routers=[router]):
                messages = check_page_functions(None)

        bodiless = [m for m in messages if m.id == "next.pages.E005"]
        assert [m.msg.split(" has no body source")[0] for m in bodiless] == [
            "App 'shop_app' pages: hollow/page.py"
        ]

    def test_nested_dirs_root_reports_each_page_once(self, tmp_path, settings) -> None:
        """A DIRS root inside an app tree reaches one page twice, reported once."""
        self._build_project(tmp_path)
        nested = tmp_path / "shop_app" / "pages" / "hollow"
        router = file_router(app_dirs=True, dirs=[nested])

        with importable_dir(tmp_path):
            settings.INSTALLED_APPS = [*settings.INSTALLED_APPS, "shop_app"]
            with patch_checks_route_manager_with_routers(routers=[router]):
                messages = check_page_functions(None)

        bodiless = [m for m in messages if m.id == "next.pages.E005"]
        assert [m.msg.split(" has no body source")[0] for m in bodiless] == [
            "App 'shop_app' pages: hollow/page.py"
        ]

    def test_nested_dirs_root_reports_each_directory_once(
        self, tmp_path, settings
    ) -> None:
        """The structure check names a parameter directory once per directory."""
        app_pages = tmp_path / "shop_app" / "pages"
        (app_pages / "items" / "[id]").mkdir(parents=True)
        (tmp_path / "shop_app" / "__init__.py").write_text("")
        router = file_router(app_dirs=True, dirs=[app_pages / "items"])

        with importable_dir(tmp_path):
            settings.INSTALLED_APPS = [*settings.INSTALLED_APPS, "shop_app"]
            with patch_checks_route_manager_with_routers(routers=[router]):
                messages = check_pages_structure(None)

        unserved = [m for m in messages if m.id == "next.pages.E003"]
        assert [m.msg for m in unserved] == [
            (
                "App 'shop_app' pages: Parameter directory \"items/[id]\" "
                "serves no page. Add a page.py with a body or a template.djx in it "
                "or below it."
            )
        ]

    def test_third_party_backend_reports_the_pages_of_its_trees(self, tmp_path) -> None:
        """A backend that names its trees through `page_roots` is checked like any."""
        (tmp_path / "bare").mkdir()
        (tmp_path / "bare" / "page.py").write_text("")

        with patch_checks_route_manager_with_routers(
            routers=[RootPagesRouter([tmp_path])]
        ):
            messages = check_page_functions(None)

        bodiless = [m for m in messages if m.id == "next.pages.E005"]
        assert [m.msg.split(" has no body source")[0] for m in bodiless] == [
            "Root pages: bare/page.py"
        ]

    def test_broken_page_in_the_app_tree_reports_an_error(
        self, tmp_path, settings
    ) -> None:
        """The real discovery of an app tree still surfaces a raising import."""
        dirs_root = self._build_project(tmp_path)
        broken = tmp_path / "shop_app" / "pages" / "broken" / "page.py"
        router = file_router(app_dirs=True, dirs=[dirs_root])

        with importable_dir(tmp_path):
            settings.INSTALLED_APPS = [*settings.INSTALLED_APPS, "shop_app"]
            with patch_checks_route_manager_with_routers(routers=[router]):
                messages = check_page_module_imports(None)

        assert [(m.id, m.obj) for m in messages] == [("next.pages.E007", str(broken))]


class TestSkippedDirectoriesLeaveThePageChecks:
    """A directory the router skips serves no URL, so no page check names it."""

    def _write_bodyless_page(self, tree: Path, route: str) -> Path:
        directory = tree / route
        directory.mkdir(parents=True, exist_ok=True)
        page_file = directory / "page.py"
        page_file.write_text("")
        return page_file

    def test_the_components_folder_a_backend_names_is_skipped(self, tmp_path) -> None:
        """A page.py inside the components folder is no route and no report."""
        self._write_bodyless_page(tmp_path, "_components/card")
        router = file_router(app_dirs=False, dirs=[tmp_path])

        with patch_checks_route_manager_with_routers(routers=[router]):
            assert check_page_functions(None) == []
            assert check_pages_structure(None) == []

    def test_a_dirs_segment_the_file_router_refuses_is_skipped(self, tmp_path) -> None:
        """The skip set the file router builds from DIRS holds for the checks too."""
        self._write_bodyless_page(tmp_path, "drafts/wip")
        router = file_router(app_dirs=False, dirs=[tmp_path, Path("drafts")])

        with patch_checks_route_manager_with_routers(routers=[router]):
            assert check_page_functions(None) == []

    def test_a_skip_name_the_router_declares_leaves_the_body_check(
        self, tmp_path
    ) -> None:
        """A directory the backend's own walk refuses keeps its pages unchecked."""
        self._write_bodyless_page(tmp_path, "drafts/wip")

        with patch_checks_route_manager_with_routers(
            routers=[SkippingRouter([tmp_path], frozenset({"drafts"}))]
        ):
            assert check_page_functions(None) == []

        reset_check_caches()
        with patch_checks_route_manager_with_routers(
            routers=[RootPagesRouter([tmp_path])]
        ):
            assert [m.id for m in check_page_functions(None)] == ["next.pages.E005"]

    def test_a_skip_name_the_router_declares_leaves_the_structure_check(
        self, tmp_path
    ) -> None:
        """A parameter directory below a refused name raises no structural report."""
        (tmp_path / "drafts" / "[id]").mkdir(parents=True)

        with patch_checks_route_manager_with_routers(
            routers=[SkippingRouter([tmp_path], frozenset({"drafts"}))]
        ):
            assert check_pages_structure(None) == []

        reset_check_caches()
        with patch_checks_route_manager_with_routers(
            routers=[RootPagesRouter([tmp_path])]
        ):
            assert [m.id for m in check_pages_structure(None)] == ["next.pages.E003"]

    def test_a_child_route_under_a_skip_name_does_not_answer_for_the_skip(
        self, tmp_path
    ) -> None:
        """A page under a refused name is no child route, so the parameter dir is bare."""
        page_file = self._write_bodyless_page(tmp_path, "items/[id]/drafts")
        page_file.with_name("template.djx").write_text("ok")

        with patch_checks_route_manager_with_routers(
            routers=[SkippingRouter([tmp_path], frozenset({"drafts"}))]
        ):
            messages = check_pages_structure(None)
        assert [m.id for m in messages] == ["next.pages.E003"]
        assert 'Parameter directory "items/[id]"' in messages[0].msg

        reset_check_caches()
        with patch_checks_route_manager_with_routers(
            routers=[RootPagesRouter([tmp_path])]
        ):
            assert check_pages_structure(None) == []


class TestThirdPartyBackendReachesEverySeam:
    """A backend that only reports its trees is checked like the file router."""

    def _write_project(self, tree: Path) -> Path:
        broken = tree / "broken"
        broken.mkdir(parents=True)
        (broken / "page.py").write_text("def render( invalid syntax {\n")
        (broken / "layout.djx").write_text("<html><body>no block</body></html>")
        return broken / "page.py"

    def test_the_import_check_sees_its_pages(self, tmp_path) -> None:
        # next.pages.E007 reaches the pairs by the framework's walk, not the backend's.
        broken = self._write_project(tmp_path)

        with patch_checks_route_manager_with_routers(
            routers=[RootPagesRouter([tmp_path])]
        ):
            messages = check_page_module_imports(None)

        assert [(m.id, m.obj) for m in messages] == [("next.pages.E007", str(broken))]

    def test_the_layout_check_sees_its_layouts(self, tmp_path) -> None:
        self._write_project(tmp_path)

        with patch_checks_route_manager_with_routers(
            routers=[RootPagesRouter([tmp_path])]
        ):
            warnings = check_layout_templates(None)

        assert [w.id for w in warnings] == ["next.pages.W001"]

    def test_the_keyless_context_checks_see_its_pages(self, tmp_path) -> None:
        page_file = tmp_path / "hello" / "page.py"
        page_file.parent.mkdir()
        page_file.write_text(
            "from next.pages import page\n\n"
            "@page.context\n"
            "def first() -> str:\n"
            "    return {}\n\n"
            "@page.context\n"
            "def second() -> str:\n"
            "    return {}\n"
        )

        with patch_checks_route_manager_with_routers(
            routers=[RootPagesRouter([tmp_path])]
        ):
            annotations = check_context_functions(None)
            keyless = check_single_keyless_context(None)

        assert [m.id for m in annotations] == ["next.pages.E010"]
        assert [m.id for m in keyless] == ["next.pages.E008"]

    def test_the_registration_file_check_sees_its_pages(self, tmp_path) -> None:
        page_file = tmp_path / "hello" / "page.py"
        page_file.parent.mkdir()
        page_file.write_text(
            "from next.pages import page\n"
            "from tests.support.attribution import handler_declared_here\n\n"
            "page.context('greeting')(handler_declared_here)\n"
        )

        with (
            patch.object(page, "_context_manager", PageContextRegistry()),
            patch_checks_route_manager_with_routers(
                routers=[RootPagesRouter([tmp_path])]
            ),
        ):
            messages = check_context_registration_files(None)

        assert [m.id for m in messages] == ["next.pages.E015"]


class TestUnroutedWorkingDirectoryPages:
    """`next.pages.W002` names a pages tree beside the process that nobody routes."""

    def _write_unrouted_tree(self, root: Path) -> Path:
        pages = root / "pages" / "hello"
        pages.mkdir(parents=True)
        (pages / "page.py").write_text('template = "ok"\n')
        return root / "pages"

    def test_an_unrouted_tree_is_named_once(self, tmp_path, monkeypatch) -> None:
        directory = self._write_unrouted_tree(tmp_path)
        monkeypatch.chdir(tmp_path)

        with patch("next.utils.settings", Mock(BASE_DIR=None)):
            router = file_router(app_dirs=False)
            with patch_checks_route_manager_with_routers(routers=[router]):
                messages = check_unrouted_working_directory_pages(None)

        assert [(m.id, m.obj) for m in messages] == [
            ("next.pages.W002", str(directory.resolve()))
        ]
        assert "no configured router routes" in messages[0].msg
        assert "BASE_DIR" in messages[0].msg
        assert "DIRS" in messages[0].msg

    def test_the_page_checks_leave_the_unrouted_tree_alone(
        self, tmp_path, monkeypatch
    ) -> None:
        # The tree is not walked, so one warning stands for the body and import hits.
        self._write_unrouted_tree(tmp_path)
        (tmp_path / "pages" / "bare").mkdir()
        (tmp_path / "pages" / "bare" / "page.py").write_text("")
        monkeypatch.chdir(tmp_path)

        with patch("next.utils.settings", Mock(BASE_DIR=None)):
            router = file_router(app_dirs=False)
            with patch_checks_route_manager_with_routers(routers=[router]):
                functions = check_page_functions(None)
                structure = check_pages_structure(None)

        assert functions == []
        assert structure == []

    def test_a_tree_routed_through_dirs_is_silent(self, tmp_path, monkeypatch) -> None:
        directory = self._write_unrouted_tree(tmp_path)
        monkeypatch.chdir(tmp_path)

        router = file_router(app_dirs=False, dirs=[directory])
        with patch_checks_route_manager_with_routers(routers=[router]):
            assert check_unrouted_working_directory_pages(None) == []

    def test_a_tree_routed_through_base_dir_is_silent(
        self, tmp_path, monkeypatch
    ) -> None:
        self._write_unrouted_tree(tmp_path)
        monkeypatch.chdir(tmp_path)

        with patch("next.utils.settings", Mock(BASE_DIR=tmp_path)):
            router = file_router(app_dirs=False)
            with patch_checks_route_manager_with_routers(routers=[router]):
                assert check_unrouted_working_directory_pages(None) == []

    def test_a_project_without_the_directory_is_silent(
        self, tmp_path, monkeypatch
    ) -> None:
        monkeypatch.chdir(tmp_path)

        with patch("next.utils.settings", Mock(BASE_DIR=None)):
            router = file_router(app_dirs=False)
            with patch_checks_route_manager_with_routers(routers=[router]):
                assert check_unrouted_working_directory_pages(None) == []

    def test_a_directory_holding_no_page_is_silent(self, tmp_path, monkeypatch) -> None:
        # An app package named like PAGES_DIR holds no page, so naming it is noise.
        (tmp_path / "pages").mkdir()
        (tmp_path / "pages" / "__init__.py").write_text("")
        (tmp_path / "pages" / "models.py").write_text("")
        monkeypatch.chdir(tmp_path)

        with patch("next.utils.settings", Mock(BASE_DIR=None)):
            router = file_router(app_dirs=False)
            with patch_checks_route_manager_with_routers(routers=[router]):
                assert check_unrouted_working_directory_pages(None) == []

    def test_an_application_named_pages_is_silent(self, tmp_path, monkeypatch) -> None:
        # `pages/pages/` is the tree of an app called `pages`, so the parent is served.
        app_pages = tmp_path / "pages" / "pages" / "hello"
        app_pages.mkdir(parents=True)
        (app_pages / "page.py").write_text('template = "ok"\n')
        monkeypatch.chdir(tmp_path)

        router = file_router(app_dirs=False, dirs=[tmp_path / "pages" / "pages"])
        with patch_checks_route_manager_with_routers(routers=[router]):
            assert check_unrouted_working_directory_pages(None) == []

    def test_a_failing_route_manager_reports_nothing(
        self, tmp_path, monkeypatch
    ) -> None:
        self._write_unrouted_tree(tmp_path)
        monkeypatch.chdir(tmp_path)

        with patch(
            "next.pages.checks.structure.get_route_manager",
            return_value=(None, [ImportError("boom")]),
        ):
            assert check_unrouted_working_directory_pages(None) == []

    def test_a_backend_naming_no_pages_dir_contributes_no_candidate(
        self, tmp_path, monkeypatch
    ) -> None:
        self._write_unrouted_tree(tmp_path)
        monkeypatch.chdir(tmp_path)
        entry = {"BACKEND": "tests.support.routers.RootPagesRouter"}

        with (
            override_settings(NEXT_FRAMEWORK={"PAGE_BACKENDS": [entry]}),
            patch_checks_route_manager_with_routers(routers=[RootPagesRouter([])]),
        ):
            assert check_unrouted_working_directory_pages(None) == []

    def test_a_non_list_backend_setting_names_no_candidate(
        self, tmp_path, monkeypatch
    ) -> None:
        self._write_unrouted_tree(tmp_path)
        monkeypatch.chdir(tmp_path)
        stand_in = next_framework_settings_stand_in(PAGE_BACKENDS="not a list")

        with (
            patch("next.pages.checks.structure.next_framework_settings", stand_in),
            patch_checks_route_manager_with_routers(routers=[RootPagesRouter([])]),
        ):
            assert check_unrouted_working_directory_pages(None) == []


class TestPagesStructureWalk:
    """`check_pages_structure` skips a missing tree and reports one it cannot walk."""

    def test_a_missing_tree_is_skipped(self, tmp_path) -> None:
        with patch_checks_route_manager_with_routers(
            routers=[RootPagesRouter([tmp_path / "missing"])]
        ):
            assert check_pages_structure(None) == []

    def test_a_tree_that_fails_to_walk_reports_the_walk_failure(self, tmp_path) -> None:
        with (
            patch_checks_route_manager_with_routers(
                routers=[RootPagesRouter([tmp_path])]
            ),
            patch(
                "next.pages.checks.structure._iter_routed_directories",
                side_effect=OSError("denied"),
            ),
        ):
            messages = check_pages_structure(None)
        assert [m.id for m in messages] == ["next.pages.E017"]
        assert "denied" in messages[0].msg


class TestBracketDirectoryNamesDjangoRefuses:
    """A bracket directory Django cannot compile is a report, not a traceback."""

    def _messages(self, tmp_path: Path, name: str) -> list:
        directory = tmp_path / name
        directory.mkdir(parents=True)
        (directory / "page.py").write_text('template = "ok"\n')
        router = file_router(app_dirs=False, dirs=[tmp_path])
        reset_check_caches()
        with patch_checks_route_manager_with_routers(routers=[router]):
            return check_pages_structure(None)

    @pytest.mark.parametrize(
        ("name", "fragment"),
        [
            ("[integer:pk]", "registered under the name 'integer'"),
            ("[user.id]", "Parameter name 'user.id'"),
            ("[int:user.id]", "Parameter name 'user.id'"),
            ("[2fa]", "Parameter name '2fa'"),
            ("[:pk]", "Use [param] or [type:param] format."),
            ("[int:]", "Use [param] or [type:param] format."),
            ("[int:a:b]", "Use [param] or [type:param] format."),
        ],
        ids=[
            "unregistered_converter",
            "dotted_name",
            "dotted_name_with_converter",
            "name_opening_with_a_digit",
            "empty_converter",
            "empty_name",
            "two_converters",
        ],
    )
    def test_a_parameter_directory_django_refuses_reports_an_error(
        self, tmp_path, name, fragment
    ) -> None:
        """Each refusal carries the reason that names the offending half."""
        messages = self._messages(tmp_path, name)
        assert [m.id for m in messages] == ["next.pages.E001"]
        assert fragment in messages[0].msg

    @pytest.mark.parametrize(
        "name",
        [
            "[id]",
            "[int:pk]",
            "[slug:post-slug]",
            "[uuid:pk]",
            "[[args]]",
            "[[doc-path]]",
        ],
    )
    def test_a_directory_django_compiles_is_silent(self, tmp_path, name) -> None:
        """Every form the file router documents still passes the check."""
        assert self._messages(tmp_path, name) == []

    @pytest.mark.parametrize(
        ("name", "fragment"),
        [
            ("[[doc path]]", "Parameter name 'doc path'"),
            ("[[int:rest]]", "Parameter name 'int:rest'"),
            ("[[ ]]", "Use [[args]] format."),
        ],
        ids=["whitespace_in_the_name", "converter_in_a_wildcard", "blank_name"],
    )
    def test_a_wildcard_directory_django_refuses_reports_an_error(
        self, tmp_path, name, fragment
    ) -> None:
        """The wildcard form captures its name whole, so no trimming saves it."""
        messages = self._messages(tmp_path, name)
        assert [m.id for m in messages] == ["next.pages.E002"]
        assert fragment in messages[0].msg

    @pytest.mark.parametrize("name", ["[args", "[[args"], ids=["one", "two"])
    def test_a_directory_that_never_closes_its_bracket_reports_an_error(
        self, tmp_path, name
    ) -> None:
        """An unclosed bracket is neither form, so it carries a code of its own."""
        messages = self._messages(tmp_path, name)
        assert [m.id for m in messages] == ["next.pages.E016"]
        assert "Incomplete args syntax" in messages[0].msg
        assert "Use [[args]] format." in messages[0].msg

    def test_the_converter_registry_is_read_per_check(self, tmp_path) -> None:
        """A converter a project registers of its own counts as one Django knows."""
        with patch(
            "next.pages.checks.structure.get_converters",
            return_value={**get_converters(), "four_digit_year": object()},
        ):
            assert self._messages(tmp_path, "[four_digit_year:year]") == []


def _touch(root: Path, files: tuple[str, ...]) -> None:
    for name in files:
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("")


class TestParameterDirectoryServesAPage:
    """A parameter directory answers for itself through a page at any routed depth."""

    @pytest.mark.parametrize(
        "files",
        [
            pytest.param(
                ("[app]/[model]/deep/page.py", "[app]/[model]/deep/template.djx"),
                id="deep-page",
            ),
            pytest.param(("[id]/a/b/template.djx",), id="deep-virtual-page"),
            pytest.param(("_drafts/[id]/notes.txt",), id="under-a-private-folder"),
        ],
    )
    def test_no_report(self, tmp_path: Path, files: tuple[str, ...]) -> None:
        _touch(tmp_path, files)

        with patch_checks_route_manager_with_routers(
            routers=[RootPagesRouter([tmp_path])]
        ):
            assert check_pages_structure(None) == []

    @pytest.mark.parametrize(
        ("files", "reported"),
        [
            pytest.param(("[id]/a/b/notes.txt",), "[id]", id="no-page-at-any-depth"),
            pytest.param(("[id]/layout.djx",), "[id]", id="layout"),
            pytest.param(("[id]/a/page.py",), "[id]", id="page-without-a-body"),
            pytest.param(
                ("[id]/_private/page.py",), "[id]", id="page-in-a-private-folder"
            ),
            pytest.param(
                ("[id]/[slug]/notes.txt", "[id]/page.py", "[id]/template.djx"),
                "[id]/[slug]",
                id="nested",
            ),
        ],
    )
    def test_report(
        self, tmp_path: Path, files: tuple[str, ...], reported: str
    ) -> None:
        _touch(tmp_path, files)

        with patch_checks_route_manager_with_routers(
            routers=[RootPagesRouter([tmp_path])]
        ):
            messages = check_pages_structure(None)
        assert [m.id for m in messages] == ["next.pages.E003"]
        assert f'Parameter directory "{reported}"' in messages[0].msg
