import importlib
import importlib.util
import os
import sys
from pathlib import Path
from types import ModuleType
from typing import ClassVar
from unittest.mock import MagicMock, patch

import pytest
from django import forms as django_forms
from django.contrib.auth.models import Group
from django.http import HttpRequest
from django.test import override_settings

from next.conf import next_framework_settings
from next.forms import (
    ActionRegistration,
    Form,
    ModelForm,
    PermissionOutcome,
    base as forms_base,
    wizard as forms_wizard,
)
from next.forms.base import (
    _DJANGO_FORMS_ROOT,
    _FOREIGN_ROOTS,
    _FRAMEWORK_ROOT,
    _auto_register_form_class,
    _compute_scope,
    _definition_file_of,
    _is_self_registered,
    _record_invalid_meta_scope,
    _to_snake_case,
)
from next.forms.manager import form_action_manager
from next.forms.registration import registration_diagnostics
from next.introspect import defining_file
from next.pages.loaders import _load_python_module
from next.transactions import AtomicOverride
from next.transactions.checks import check_atomic_declarations
from tests.support import importable_dir


class TestAutoRegistration:
    """__init_subclass__ hook registers form classes automatically."""

    def test_form_subclass_registers_in_shared_scope(self, settings, tmp_path) -> None:
        """Form in a non-anchor file registers as scope='shared'."""
        settings.BASE_DIR = tmp_path
        app_dir = tmp_path / "myapp"
        app_dir.mkdir()
        (app_dir / "__init__.py").write_text("")
        fake_path = str(app_dir / "forms.py")
        Path(fake_path).write_text("")

        with patch("next.forms.base._definition_file_of", return_value=fake_path):

            class SharedRegistrationForm(Form):
                title = django_forms.CharField()

        backend = form_action_manager.default_backend
        meta = backend.get_meta("shared_registration_form")
        assert meta is not None
        assert meta["scope"] == "shared"

    def test_form_subclass_registers_in_page_scope(self, settings, tmp_path) -> None:
        """Form declared in page.py registers as scope='page'."""
        settings.BASE_DIR = tmp_path
        page_dir = tmp_path / "myapp"
        page_dir.mkdir()
        fake_path = str(page_dir / "page.py")
        Path(fake_path).write_text("")

        with patch("next.forms.base._definition_file_of", return_value=fake_path):

            class PageScopeForm(Form):
                title = django_forms.CharField()

        backend = form_action_manager.default_backend
        meta = backend.get_meta("page_scope_form", fake_path)
        assert meta is not None
        assert meta["scope"] == "page"

    def test_form_subclass_registers_in_component_scope(
        self, settings, tmp_path
    ) -> None:
        """Form declared in component.py registers as scope='page'."""
        settings.BASE_DIR = tmp_path
        comp_dir = tmp_path / "myapp"
        comp_dir.mkdir()
        fake_path = str(comp_dir / "component.py")
        Path(fake_path).write_text("")

        with patch("next.forms.base._definition_file_of", return_value=fake_path):

            class ComponentScopeForm(Form):
                title = django_forms.CharField()

        backend = form_action_manager.default_backend
        meta = backend.get_meta("component_scope_form", fake_path)
        assert meta is not None
        assert meta["scope"] == "page"

    def test_meta_scope_page_override(self, settings, tmp_path) -> None:
        """Meta.scope='page' overrides the filename-based detection."""
        settings.BASE_DIR = tmp_path
        app_dir = tmp_path / "myapp"
        app_dir.mkdir()
        fake_path = str(app_dir / "other.py")
        Path(fake_path).write_text("")

        with patch("next.forms.base._definition_file_of", return_value=fake_path):

            class MetaPageForm(Form):
                title = django_forms.CharField()

                class Meta:
                    scope = "page"

        backend = form_action_manager.default_backend
        meta = backend.get_meta("meta_page_form", fake_path)
        assert meta is not None
        assert meta["scope"] == "page"

    def test_meta_scope_shared_override(self, settings, tmp_path) -> None:
        """Meta.scope='shared' overrides the filename-based detection even for page.py."""
        settings.BASE_DIR = tmp_path
        page_dir = tmp_path / "myapp"
        page_dir.mkdir()
        fake_path = str(page_dir / "page.py")
        Path(fake_path).write_text("")

        with patch("next.forms.base._definition_file_of", return_value=fake_path):

            class MetaSharedForm(Form):
                title = django_forms.CharField()

                class Meta:
                    scope = "shared"

        backend = form_action_manager.default_backend
        meta = backend.get_meta("meta_shared_form")
        assert meta is not None
        assert meta["scope"] == "shared"

    def test_meta_scope_invalid_records_error(self, settings, tmp_path) -> None:
        """Invalid Meta.scope is recorded as a diagnostic without registering."""
        settings.BASE_DIR = tmp_path
        app_dir = tmp_path / "myapp"
        app_dir.mkdir()
        fake_path = str(app_dir / "forms.py")
        Path(fake_path).write_text("")

        registration_diagnostics.clear()
        with patch("next.forms.base._definition_file_of", return_value=fake_path):

            class BadMetaScopeForm(Form):
                title = django_forms.CharField()

                class Meta:
                    scope = "invalid_scope"

        assert any(
            "BadMetaScopeForm" in name
            for name, _ in registration_diagnostics.invalid_meta_scope
        )
        backend = form_action_manager.default_backend
        meta = backend.get_meta("bad_meta_scope_form")
        assert meta is None

    def test_outside_base_dir_records_warning(self, settings, tmp_path) -> None:
        """Form outside BASE_DIR is recorded as a diagnostic without registering."""
        settings.BASE_DIR = tmp_path / "project_root"
        outside = tmp_path / "outside"
        outside.mkdir()
        fake_path = str(outside / "forms.py")
        Path(fake_path).write_text("")

        registration_diagnostics.clear()
        with patch("next.forms.base._definition_file_of", return_value=fake_path):

            class OutsideForm(Form):
                title = django_forms.CharField()

        assert any(
            "OutsideForm" in name
            for name, _ in registration_diagnostics.outside_base_dir
        )
        backend = form_action_manager.default_backend
        assert backend.get_meta("outside_form") is None

    def test_sibling_of_base_dir_records_warning(self, settings, tmp_path) -> None:
        """A directory whose name extends BASE_DIR is outside it."""
        settings.BASE_DIR = tmp_path / "project"
        sibling = tmp_path / "project-extra"
        sibling.mkdir()
        fake_path = str(sibling / "forms.py")
        Path(fake_path).write_text("")

        registration_diagnostics.clear()
        with patch("next.forms.base._definition_file_of", return_value=fake_path):

            class SiblingOfBaseDirForm(Form):
                title = django_forms.CharField()

        assert any(
            "SiblingOfBaseDirForm" in name
            for name, _ in registration_diagnostics.outside_base_dir
        )
        backend = form_action_manager.default_backend
        assert backend.get_meta("sibling_of_base_dir_form") is None

    def test_filesystem_root_base_dir_contains_every_path(
        self, settings, tmp_path
    ) -> None:
        """A BASE_DIR that already ends in a separator still contains its files."""
        settings.BASE_DIR = os.sep
        app_dir = tmp_path / "myapp"
        app_dir.mkdir()
        fake_path = str(app_dir / "forms.py")
        Path(fake_path).write_text("")

        with patch("next.forms.base._definition_file_of", return_value=fake_path):

            class RootBaseDirForm(Form):
                title = django_forms.CharField()

        backend = form_action_manager.default_backend
        assert backend.get_meta("root_base_dir_form") is not None

    def test_form_declared_inside_the_framework_never_registers(
        self, settings, tmp_path
    ) -> None:
        """A Form declared in a framework file registers nowhere when imported."""
        settings.BASE_DIR = tmp_path
        module_file = tmp_path / "framework_internal_forms.py"
        module_file.write_text(
            "from next.forms import CharField, Form\n"
            "\n"
            "\n"
            "class FrameworkInternalForm(Form):\n"
            "    title = CharField()\n"
        )
        # Treating tmp_path as a framework root makes the stack walk see importlib.
        foreign_roots = (*_FOREIGN_ROOTS, (str(tmp_path), str(tmp_path) + os.sep))

        with (
            patch.object(forms_base, "_FOREIGN_ROOTS", foreign_roots),
            patch.dict(forms_base._foreign_file_cache, {}, clear=True),
            importable_dir(tmp_path),
        ):
            importlib.import_module("framework_internal_forms")

        backend = form_action_manager.default_backend
        assert backend.get_meta("framework_internal_form") is None

    def test_virtual_path_skipped(self) -> None:
        """Files with paths starting with '<' (interactive/virtual) are skipped."""
        with patch("next.forms.base._definition_file_of", return_value="<stdin>"):

            class VirtualForm(Form):
                title = django_forms.CharField()

        backend = form_action_manager.default_backend
        assert backend.get_meta("virtual_form") is None

    def test_empty_path_skipped(self) -> None:
        """Empty file path from _definition_file_of is skipped."""
        with patch("next.forms.base._definition_file_of", return_value=""):

            class EmptyPathForm(Form):
                title = django_forms.CharField()

        backend = form_action_manager.default_backend
        assert backend.get_meta("empty_path_form") is None

    def test_duplicate_name_same_scope_records_collision(
        self, settings, tmp_path
    ) -> None:
        """Two registrations of one name with different handlers are a collision."""
        settings.BASE_DIR = tmp_path
        app_dir = tmp_path / "myapp"
        app_dir.mkdir()
        fake_path = str(app_dir / "forms.py")
        Path(fake_path).write_text("")

        registration_diagnostics.action_collisions.clear()

        def handler_v1() -> None:
            pass

        def handler_v2() -> None:
            pass

        handler_v1.__qualname__ = "collision_v1"
        handler_v2.__qualname__ = "collision_v2"

        form_action_manager.register_action(
            ActionRegistration(
                name="dup_test", file_path=fake_path, scope="shared", handler=handler_v1
            )
        )
        form_action_manager.register_action(
            ActionRegistration(
                name="dup_test", file_path=fake_path, scope="shared", handler=handler_v2
            )
        )

        assert len(registration_diagnostics.action_collisions) >= 1

    def test_no_base_dir_still_registers(self, settings, tmp_path) -> None:
        """When BASE_DIR is not set, forms register without location check."""
        settings.BASE_DIR = None
        app_dir = tmp_path / "myapp"
        app_dir.mkdir()
        fake_path = str(app_dir / "forms.py")
        Path(fake_path).write_text("")

        with patch("next.forms.base._definition_file_of", return_value=fake_path):

            class NoDirForm(Form):
                title = django_forms.CharField()

        backend = form_action_manager.default_backend
        meta = backend.get_meta("no_dir_form")
        assert meta is not None


def _exec_module_from_file(module_name: str, module_file: Path) -> ModuleType:
    """Execute a file as a module the way the import system does."""
    spec = importlib.util.spec_from_file_location(module_name, module_file)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # The entry must exist before the body runs, or its classes lose their module.
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture()
def user_module():
    """Load user files as modules and drop their sys.modules entries afterwards."""
    names: list[str] = []

    def load(module_name: str, module_file: Path) -> ModuleType:
        names.append(module_name)
        return _exec_module_from_file(module_name, module_file)

    yield load

    for name in names:
        sys.modules.pop(name, None)


class TestUserFormsPackageRegistration:
    """Forms declared in a user forms/ package register under their own file."""

    def test_form_in_forms_package_module_registers(
        self, settings, tmp_path, user_module
    ) -> None:
        """A Form in myapp/forms/models.py registers with its own file_path."""
        settings.BASE_DIR = tmp_path
        forms_pkg = tmp_path / "myapp" / "forms"
        forms_pkg.mkdir(parents=True)
        (tmp_path / "myapp" / "__init__.py").write_text("")
        (forms_pkg / "__init__.py").write_text("")
        module_file = forms_pkg / "models.py"
        module_file.write_text(
            "from next.forms import CharField, Form\n"
            "\n"
            "\n"
            "class PackagedModelsForm(Form):\n"
            "    title = CharField()\n"
        )

        user_module("user_forms_pkg_models", module_file)

        backend = form_action_manager.default_backend
        meta = backend.get_meta("packaged_models_form")
        assert meta is not None
        assert meta["file_path"] == str(module_file.resolve())
        assert meta["scope"] == "shared"

    def test_form_in_forms_package_init_registers(
        self, settings, tmp_path, user_module
    ) -> None:
        """A Form in myapp/forms/__init__.py registers with its own file_path."""
        settings.BASE_DIR = tmp_path
        forms_pkg = tmp_path / "myapp" / "forms"
        forms_pkg.mkdir(parents=True)
        (tmp_path / "myapp" / "__init__.py").write_text("")
        module_file = forms_pkg / "__init__.py"
        module_file.write_text(
            "from next.forms import CharField, Form\n"
            "\n"
            "\n"
            "class PackagedInitForm(Form):\n"
            "    title = CharField()\n"
        )

        user_module("user_forms_pkg_init", module_file)

        backend = form_action_manager.default_backend
        meta = backend.get_meta("packaged_init_form")
        assert meta is not None
        assert meta["file_path"] == str(module_file.resolve())
        assert meta["scope"] == "shared"


class TestRouterLoadedPageRegistration:
    """A page.py the file router execs registers its forms under that page."""

    def test_form_in_router_loaded_page_registers_under_that_page(
        self, settings, tmp_path
    ) -> None:
        """A Form declared in a router-loaded page.py registers with that page's path."""
        settings.BASE_DIR = tmp_path
        page_file = tmp_path / "page.py"
        page_file.write_text(
            "from next.forms import CharField, Form\n"
            "\n"
            "\n"
            "class RouterLoadedForm(Form):\n"
            "    title = CharField()\n"
        )

        module = _load_python_module(page_file)

        assert module is not None
        # The router leaves no sys.modules entry, so only the stack names the file.
        assert sys.modules.get("page_module") is None
        backend = form_action_manager.default_backend
        meta = backend.get_meta("router_loaded_form", str(page_file))
        assert meta is not None
        assert meta["file_path"] == str(page_file.resolve())
        assert meta["scope"] == "page"


class TestDefinitionFileOf:
    """_definition_file_of attributes a form class to its declaration site."""

    @pytest.mark.parametrize(
        ("file_name", "class_name"),
        [("page.py", "AnchoredForm"), ("shared_forms.py", "SharedModuleForm")],
        ids=["anchor_file", "shared_module"],
    )
    def test_class_declared_in_imported_module(
        self, tmp_path, user_module, file_name, class_name
    ) -> None:
        """A Form is attributed to the module file declaring it."""
        module_file = tmp_path / file_name
        module_file.write_text(
            "from next.forms import CharField, Form\n"
            "\n"
            "\n"
            f"class {class_name}(Form):\n"
            "    title = CharField()\n"
        )

        module = user_module(f"attribution_{module_file.stem}", module_file)

        assert _definition_file_of(getattr(module, class_name)) == str(module_file)

    def test_class_from_unimportable_module_falls_back_to_stack(self) -> None:
        """A class whose module is absent from sys.modules falls back to the stack."""

        class Detached:
            pass

        Detached.__module__ = "next_dj_virtual_module"
        assert _definition_file_of(Detached) == __file__

    def test_class_from_main_without_file_falls_back_to_stack(self) -> None:
        """A __main__ class with no __file__ falls back to the stack."""

        class Detached:
            pass

        Detached.__module__ = "__main__"
        interactive = ModuleType("__main__")
        # The module binds the class, so only its missing __file__ can refuse.
        interactive.Detached = Detached
        with patch.dict(sys.modules, {"__main__": interactive}):
            assert _definition_file_of(Detached) == __file__

    def test_class_built_inside_django_forms_falls_back_to_stack(self) -> None:
        """A class attributed to django.forms falls back to the stack."""
        assert _definition_file_of(django_forms.models.ModelForm) == __file__

    def test_class_built_inside_framework_falls_back_to_stack(self) -> None:
        """A class attributed to next.forms falls back to the stack."""
        assert _definition_file_of(Form) == __file__

    def test_module_holding_another_class_of_that_name_is_ignored(
        self, tmp_path, user_module
    ) -> None:
        """A same-named module that never declared the class does not answer for it."""
        impostor_file = tmp_path / "impostor.py"
        impostor_file.write_text("class Shadowed:\n    pass\n")
        impostor = user_module("attribution_impostor", impostor_file)

        class Shadowed:
            pass

        Shadowed.__module__ = impostor.__name__
        # The impostor binds a different class under that name, the collision to notice.
        assert impostor.Shadowed is not Shadowed
        assert _definition_file_of(Shadowed) == __file__

    def test_fallback_returns_empty_when_stack_exhausted(self) -> None:
        """The fallback returns '' once sys._getframe runs out of frames."""
        # Every frame reports a framework file, so the walk never accepts one.
        framework_file = str(_FRAMEWORK_ROOT / "forms" / "fake.py")
        call_count = {"n": 0}

        def mock_getframe(depth: int) -> object:
            call_count["n"] += 1
            if call_count["n"] > 3:
                msg = "call stack is not deep enough"
                raise ValueError(msg)
            frame = MagicMock()
            frame.f_code.co_filename = framework_file
            return frame

        with patch.object(sys, "_getframe", side_effect=mock_getframe):
            assert _definition_file_of(django_forms.models.ModelForm) == ""


class TestModelFormFactoryAttribution:
    """A class built by modelform_factory keeps the caller's file, not Django's."""

    def test_factory_built_class_registers_under_calling_module(
        self, settings, tmp_path, user_module
    ) -> None:
        """The registered file_path is the calling module, not Django's."""
        settings.BASE_DIR = tmp_path
        module_file = tmp_path / "admin_forms.py"
        module_file.write_text(
            "from django.contrib.auth.models import User\n"
            "\n"
            "from next.forms import ModelForm, modelform_factory\n"
            "\n"
            "\n"
            "def user_form_factory():\n"
            "    return modelform_factory(User, form=ModelForm, fields=['username'])\n"
        )
        module = user_module("attribution_factory_module", module_file)

        form_class = module.user_form_factory()

        backend = form_action_manager.default_backend
        meta = backend.get_meta("user_form")
        assert meta is not None
        assert meta["file_path"] == str(module_file.resolve())
        # Plain attribution resolves into Django, so registration used the stack.
        assert (
            Path(defining_file(form_class)).resolve().is_relative_to(_DJANGO_FORMS_ROOT)
        )


class TestModelFormAutoRegistration:
    """BaseModelForm.__init_subclass__ hook registers ModelForm subclasses."""

    def test_model_form_subclass_registers_in_shared_scope(
        self, settings, tmp_path
    ) -> None:
        """ModelForm in a non-anchor file registers as scope='shared'."""
        settings.BASE_DIR = tmp_path
        app_dir = tmp_path / "myapp"
        app_dir.mkdir()
        (app_dir / "__init__.py").write_text("")
        fake_path = str(app_dir / "forms.py")
        Path(fake_path).write_text("")

        with patch("next.forms.base._definition_file_of", return_value=fake_path):

            class AuthorModelForm(ModelForm):
                class Meta:
                    model = MagicMock()
                    fields = "__all__"

        backend = form_action_manager.default_backend
        meta = backend.get_meta("author_model_form")
        assert meta is not None
        assert meta["scope"] == "shared"

    def test_model_form_subclass_registers_in_page_scope(
        self, settings, tmp_path
    ) -> None:
        """ModelForm in page.py registers as scope='page'."""
        settings.BASE_DIR = tmp_path
        page_dir = tmp_path / "myapp"
        page_dir.mkdir()
        fake_path = str(page_dir / "page.py")
        Path(fake_path).write_text("")

        with patch("next.forms.base._definition_file_of", return_value=fake_path):

            class PageModelForm(ModelForm):
                class Meta:
                    model = MagicMock()
                    fields = "__all__"

        backend = form_action_manager.default_backend
        meta = backend.get_meta("page_model_form", fake_path)
        assert meta is not None
        assert meta["scope"] == "page"

    def test_diagnostics_clear_empties_both_lists(self) -> None:
        """registration_diagnostics.clear empties both tracking lists."""
        registration_diagnostics.outside_base_dir.append(("FakeOuter", "/fake/path.py"))
        registration_diagnostics.invalid_meta_scope.append(("FakeInvalid", "bad_scope"))
        registration_diagnostics.clear()
        assert registration_diagnostics.outside_base_dir == []
        assert registration_diagnostics.invalid_meta_scope == []


class TestAutoRegisterFormClassDirectly:
    """Direct _auto_register_form_class calls cover the edge-case branches."""

    def test_skips_when_no_base_dir_and_no_package(self, settings, tmp_path) -> None:
        """Form at a standalone path (no __init__.py) registers with stem as scope_key."""
        settings.BASE_DIR = None
        fake_path = str(tmp_path / "standalone_forms.py")
        Path(fake_path).write_text("")

        class DirectForm(Form):
            title = django_forms.CharField()

        with patch("next.forms.base._definition_file_of", return_value=fake_path):
            _auto_register_form_class(DirectForm)

        backend = form_action_manager.default_backend
        assert backend.get_meta("direct_form") is not None


class TestRecordInvalidMetaScope:
    """_record_invalid_meta_scope appends (qualname, bad_value) pairs."""

    def test_appends_entry(self) -> None:
        """Calling _record_invalid_meta_scope adds an entry to the list."""
        registration_diagnostics.clear()

        class FakeForm:
            __qualname__ = "FakeForm"

        _record_invalid_meta_scope(FakeForm, "notvalid")
        assert ("FakeForm", "notvalid") in registration_diagnostics.invalid_meta_scope
        registration_diagnostics.clear()


class TestBaseFormOnValid:
    """BaseForm.on_valid and BaseModelForm.on_valid default implementations."""

    def test_base_form_on_valid_redirects_to_origin(self) -> None:
        """BaseForm.on_valid calls redirect_to_origin and returns 302."""

        class BasicForm(Form):
            name = django_forms.CharField()

        form = BasicForm(data={"name": "Alice"})
        assert form.is_valid()

        request = HttpRequest()
        request.method = "POST"
        request.POST = {"_next_form_origin": "/origin/"}
        response = form.on_valid(request)
        assert response.status_code == 302
        assert response.url == "/origin/"

    def test_base_model_form_on_valid_saves_and_redirects(self) -> None:
        """BaseModelForm.on_valid calls self.save() and redirects to origin."""
        mock_model = MagicMock()
        mock_model._meta = MagicMock()
        mock_model._meta.get_fields.return_value = []

        class SimpleModelForm(ModelForm):
            name = django_forms.CharField()

            class Meta:
                model = mock_model
                fields = ("name",)

        instance = MagicMock()
        instance._meta = MagicMock()
        instance._meta.model = mock_model

        form = SimpleModelForm(data={"name": "Bob"}, instance=instance)
        form.is_valid()

        request = HttpRequest()
        request.method = "POST"
        request.POST = {"_next_form_origin": "/model-origin/"}

        response = form.on_valid(request)
        assert response.status_code == 302
        assert response.url == "/model-origin/"
        instance.save.assert_called_once()


class TestAbstractForms:
    """Meta.abstract opts a base form class out of auto-registration."""

    def test_abstract_meta_form_skips_registration(self) -> None:
        """A form with Meta.abstract = True is not auto-registered."""
        backend = form_action_manager.default_backend

        class AbstractIntermediateForm(Form):
            class Meta:
                abstract = True

        assert backend.get_meta("abstract_intermediate_form") is None

    def test_concrete_subclass_of_abstract_base_registers(
        self, settings, tmp_path
    ) -> None:
        """A subclass inheriting Meta.abstract from its base still registers."""
        settings.BASE_DIR = tmp_path
        app_dir = tmp_path / "myapp"
        app_dir.mkdir()
        (app_dir / "__init__.py").write_text("")
        fake_path = str(app_dir / "forms.py")
        Path(fake_path).write_text("")

        with patch("next.forms.base._definition_file_of", return_value=fake_path):

            class AbstractTenantForm(Form):
                class Meta:
                    abstract = True

            class ConcreteInviteForm(AbstractTenantForm):
                email = django_forms.EmailField()

        backend = form_action_manager.default_backend
        assert backend.get_meta("abstract_tenant_form") is None
        assert backend.get_meta("concrete_invite_form") is not None

    def test_subclass_redeclaring_abstract_skips_registration(
        self, settings, tmp_path
    ) -> None:
        """A subclass with its own Meta.abstract = True stays unregistered."""
        settings.BASE_DIR = tmp_path
        app_dir = tmp_path / "myapp"
        app_dir.mkdir()
        (app_dir / "__init__.py").write_text("")
        fake_path = str(app_dir / "forms.py")
        Path(fake_path).write_text("")

        with patch("next.forms.base._definition_file_of", return_value=fake_path):

            class RegisteredBaseForm(Form):
                title = django_forms.CharField()

            class ReabstractedForm(RegisteredBaseForm):
                class Meta:
                    abstract = True

        backend = form_action_manager.default_backend
        assert backend.get_meta("registered_base_form") is not None
        assert backend.get_meta("reabstracted_form") is None


class TestSelfRegisteredMarker:
    """_is_self_registered reflects the own-dict auto-registration marker."""

    def test_registered_class_is_marked(self) -> None:
        """A class that auto-registered carries the marker."""

        class MarkedForm(Form):
            name = django_forms.CharField()

        assert _is_self_registered(MarkedForm)

    def test_abstract_class_is_not_marked(self) -> None:
        """A Meta.abstract class skips registration and carries no marker."""

        class UnmarkedAbstractForm(Form):
            class Meta:
                abstract = True

        assert not _is_self_registered(UnmarkedAbstractForm)

    def test_marker_is_not_inherited_by_unregistered_subclass(self) -> None:
        """A subclass that opted out via Meta.abstract does not inherit the marker."""

        class MarkedBaseForm(Form):
            title = django_forms.CharField()

        class OptedOutForm(MarkedBaseForm):
            class Meta:
                abstract = True

        assert _is_self_registered(MarkedBaseForm)
        assert not _is_self_registered(OptedOutForm)


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("ArticleEditForm", "article_edit_form"),
        ("Form", "form"),
        ("VoteForm", "vote_form"),
        ("CreateLinkForm", "create_link_form"),
        ("ContactUsForm", "contact_us_form"),
        ("XMLForm", "xml_form"),
        ("XMLParserForm", "xml_parser_form"),
        ("myform", "myform"),
    ],
)
def test_to_snake_case(name: str, expected: str) -> None:
    """_to_snake_case converts CamelCase class names to snake_case."""
    assert _to_snake_case(name) == expected


class TestIsForeignFile:
    """_is_foreign_file detects paths inside django.forms or the framework."""

    @pytest.mark.parametrize(
        "root", [_DJANGO_FORMS_ROOT, _FRAMEWORK_ROOT], ids=["django", "framework"]
    )
    def test_file_under_foreign_root_detected(self, root: Path) -> None:
        """A path inside either foreign root is foreign."""
        assert forms_base._is_foreign_file(str(root / "widgets.py")) is True

    @pytest.mark.parametrize(
        "root", [_DJANGO_FORMS_ROOT, _FRAMEWORK_ROOT], ids=["django", "framework"]
    )
    def test_sibling_root_with_shared_prefix_not_detected(self, root: Path) -> None:
        """A sibling directory whose name extends a foreign root is outside it."""
        sibling = root.parent / f"{root.name}-extra"
        assert forms_base._is_foreign_file(str(sibling / "widgets.py")) is False

    def test_decision_is_memoised(self, tmp_path) -> None:
        """The second call answers from the cache instead of resolving the path."""
        user_path = str(tmp_path / "myapp" / "forms.py")
        forms_base._foreign_file_cache.pop(user_path)

        assert forms_base._is_foreign_file(user_path) is False
        assert forms_base._foreign_file_cache[user_path] is False

        # A poisoned entry can only win if the second call skips resolution.
        forms_base._foreign_file_cache[user_path] = True
        assert forms_base._is_foreign_file(user_path) is True


class TestComputeScope:
    """_compute_scope maps anchor file names to page scope, others to shared."""

    def test_default_anchor_names(self, tmp_path) -> None:
        """Without FORM_ANCHOR_FILES, page.py and component.py are anchors."""
        assert _compute_scope(str(tmp_path / "page.py")) == "page"
        assert _compute_scope(str(tmp_path / "component.py")) == "page"
        assert _compute_scope(str(tmp_path / "forms.py")) == "shared"

    def test_form_anchor_files_setting_overrides_defaults(self, tmp_path) -> None:
        """FORM_ANCHOR_FILES replaces which file names count as anchors."""
        with override_settings(NEXT_FRAMEWORK={"FORM_ANCHOR_FILES": ["screen.py"]}):
            assert _compute_scope(str(tmp_path / "screen.py")) == "page"
            assert _compute_scope(str(tmp_path / "page.py")) == "shared"
        next_framework_settings.reload()

    def test_empty_form_anchor_files_disables_anchors(self, tmp_path) -> None:
        """An explicit empty FORM_ANCHOR_FILES means no file name is an anchor."""
        with override_settings(NEXT_FRAMEWORK={"FORM_ANCHOR_FILES": []}):
            assert _compute_scope(str(tmp_path / "page.py")) == "shared"
            assert _compute_scope(str(tmp_path / "component.py")) == "shared"
        next_framework_settings.reload()


class TestPermissionHookAnnotationSafety:
    """The DI-inspected hook modules keep real, non-string annotations."""

    @pytest.mark.parametrize(
        "hook",
        [
            forms_base._PermissionHooks.check_permissions,
            forms_base._PermissionHooks.has_object_permission,
            forms_wizard.FormWizard.check_permissions,
        ],
        ids=["view", "object", "wizard"],
    )
    def test_hook_return_annotation_is_a_real_type(self, hook) -> None:
        """Each hook return annotation is the real alias, not a stringified one."""
        annotation = hook.__annotations__["return"]
        assert annotation is PermissionOutcome
        assert not isinstance(annotation, str)


def _registered_atomic(name: str) -> object:
    meta = form_action_manager.default_backend.get_meta(name)
    assert meta is not None
    return meta.get("atomic")


class TestMetaAtomic:
    """`Meta.atomic` reaches the action meta as `@action(atomic=...)` does."""

    def test_no_declaration_stores_nothing(self) -> None:
        class PlainAtomicForm(Form):
            email = django_forms.EmailField()

        assert _registered_atomic("plain_atomic_form") is None

    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            (True, AtomicOverride(atomic=True)),
            (False, AtomicOverride(atomic=False)),
            ("writes", AtomicOverride(atomic="writes")),
            (
                AtomicOverride(atomic=True, aliases=["default"]),
                AtomicOverride(atomic=True, aliases=("default",)),
            ),
        ],
    )
    def test_a_form_declaration_is_stored(
        self, value: object, expected: AtomicOverride
    ) -> None:
        class DeclaredAtomicForm(Form):
            email = django_forms.EmailField()

            class Meta:
                atomic = value

        assert _registered_atomic("declared_atomic_form") == expected

    def test_a_model_form_declaration_is_stored(self) -> None:
        class GroupAtomicForm(ModelForm):
            class Meta:
                model = Group
                fields = ("name",)
                atomic = False

        assert _registered_atomic("group_atomic_form") == AtomicOverride(atomic=False)

    def test_a_subclass_inherits_the_declaration(self) -> None:
        class BaseAtomicForm(Form):
            class Meta:
                atomic = False

        class ChildAtomicForm(BaseAtomicForm):
            pass

        assert _registered_atomic("child_atomic_form") == AtomicOverride(atomic=False)

    def test_a_wizard_declaration_is_stored(self) -> None:
        class AtomicWizardStep(Form):
            name = django_forms.CharField()

            class Meta:
                abstract = True

        class AtomicWizard(forms_wizard.FormWizard):
            class Meta:
                steps: ClassVar = [("name", AtomicWizardStep)]
                atomic = False

        assert _registered_atomic("atomic_wizard") == AtomicOverride(atomic=False)

    @pytest.mark.parametrize(
        ("value", "fragment"),
        [
            ("no", "atomic must be True, False, 'writes', None or an AtomicOverride"),
            (AtomicOverride(atomic=True, aliases="default"), "aliases must be"),
        ],
    )
    def test_an_unusable_declaration_is_dropped_and_reported(
        self, value: object, fragment: str
    ) -> None:
        class BadAtomicForm(Form):
            email = django_forms.EmailField()

            class Meta:
                atomic = value

        assert _registered_atomic("bad_atomic_form") is None
        (message,) = check_atomic_declarations()
        assert message.id == "next.transactions.E001"
        assert message.msg.startswith("Meta.atomic of 'TestMetaAtomic.")
        assert "BadAtomicForm' declares no transaction, since " in message.msg
        assert fragment in message.msg
        assert "Meta.atomic" in message.hint
