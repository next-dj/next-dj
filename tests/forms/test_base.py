import code
import importlib
import importlib.util
import inspect
import os
import sys
import warnings
from pathlib import Path
from types import ModuleType, NoneType
from typing import ClassVar, get_args
from unittest.mock import MagicMock, patch

import pytest
from django import forms as django_forms
from django.contrib.auth.models import Group
from django.db.models import Model
from django.forms.renderers import DjangoTemplates
from django.http import HttpRequest
from django.http.response import HttpResponseBase
from django.test import override_settings

from next.conf import next_framework_settings
from next.forms import (
    ActionAnswer,
    ActionRegistration,
    Form,
    FormWizard,
    ModelForm,
    PermissionOutcome,
    base as forms_base,
    wizard as forms_wizard,
)
from next.forms.base import (
    _auto_register_form_class,
    _module_file_of,
    _record_invalid_meta_scope,
    compute_scope,
    is_self_registered,
    to_snake_case,
)
from next.forms.manager import form_action_manager
from next.forms.registration import registration_diagnostics
from next.introspect import loading
from next.pages.loaders import _load_python_module, load_page_module
from next.testing import NextClient
from next.transactions import AtomicOverride
from next.transactions.checks import check_atomic_declarations
from tests.support import importable_dir, routed, write_page


@pytest.fixture()
def shared_file(settings, tmp_path) -> str:
    """Return the path of an empty `forms.py` inside a BASE_DIR app package."""
    settings.BASE_DIR = tmp_path
    app_dir = tmp_path / "myapp"
    app_dir.mkdir()
    (app_dir / "__init__.py").write_text("")
    path = app_dir / "forms.py"
    path.write_text("")
    return str(path)


class TestAutoRegistration:
    """__init_subclass__ hook registers form classes automatically."""

    def test_form_subclass_registers_in_shared_scope(self, shared_file) -> None:
        """Form in a non-anchor file registers as scope='shared'."""
        fake_path = shared_file

        with patch("next.forms.base._module_file_of", return_value=fake_path):

            class SharedRegistrationForm(Form):
                title = django_forms.CharField()

        backend = form_action_manager.default_backend
        meta = backend.get_meta("shared_registration_form")
        assert meta is not None
        assert meta.scope == "shared"

    def test_form_subclass_registers_in_page_scope(self, settings, tmp_path) -> None:
        """Form declared in page.py registers as scope='page'."""
        settings.BASE_DIR = tmp_path
        page_dir = tmp_path / "myapp"
        page_dir.mkdir()
        fake_path = str(page_dir / "page.py")
        Path(fake_path).write_text("")

        with patch("next.forms.base._module_file_of", return_value=fake_path):

            class PageScopeForm(Form):
                title = django_forms.CharField()

        backend = form_action_manager.default_backend
        meta = backend.get_meta("page_scope_form", fake_path)
        assert meta is not None
        assert meta.scope == "page"

    def test_form_subclass_registers_in_component_scope(
        self, settings, tmp_path
    ) -> None:
        """Form declared in component.py registers as scope='page'."""
        settings.BASE_DIR = tmp_path
        comp_dir = tmp_path / "myapp"
        comp_dir.mkdir()
        fake_path = str(comp_dir / "component.py")
        Path(fake_path).write_text("")

        with patch("next.forms.base._module_file_of", return_value=fake_path):

            class ComponentScopeForm(Form):
                title = django_forms.CharField()

        backend = form_action_manager.default_backend
        meta = backend.get_meta("component_scope_form", fake_path)
        assert meta is not None
        assert meta.scope == "page"

    def test_meta_scope_page_override(self, settings, tmp_path) -> None:
        """Meta.scope='page' overrides the filename-based detection."""
        settings.BASE_DIR = tmp_path
        app_dir = tmp_path / "myapp"
        app_dir.mkdir()
        fake_path = str(app_dir / "other.py")
        Path(fake_path).write_text("")

        with patch("next.forms.base._module_file_of", return_value=fake_path):

            class MetaPageForm(Form):
                title = django_forms.CharField()

                class Meta:
                    scope = "page"

        backend = form_action_manager.default_backend
        meta = backend.get_meta("meta_page_form", fake_path)
        assert meta is not None
        assert meta.scope == "page"

    def test_meta_scope_shared_override(self, settings, tmp_path) -> None:
        """Meta.scope='shared' overrides the filename-based detection even for page.py."""
        settings.BASE_DIR = tmp_path
        page_dir = tmp_path / "myapp"
        page_dir.mkdir()
        fake_path = str(page_dir / "page.py")
        Path(fake_path).write_text("")

        with patch("next.forms.base._module_file_of", return_value=fake_path):

            class MetaSharedForm(Form):
                title = django_forms.CharField()

                class Meta:
                    scope = "shared"

        backend = form_action_manager.default_backend
        meta = backend.get_meta("meta_shared_form")
        assert meta is not None
        assert meta.scope == "shared"

    def test_meta_scope_invalid_records_error(self, shared_file) -> None:
        """Invalid Meta.scope is recorded as a diagnostic without registering."""
        fake_path = shared_file

        registration_diagnostics.clear()
        with patch("next.forms.base._module_file_of", return_value=fake_path):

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
        with patch("next.forms.base._module_file_of", return_value=fake_path):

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
        with patch("next.forms.base._module_file_of", return_value=fake_path):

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

        with patch("next.forms.base._module_file_of", return_value=fake_path):

            class RootBaseDirForm(Form):
                title = django_forms.CharField()

        backend = form_action_manager.default_backend
        assert backend.get_meta("root_base_dir_form") is not None

    @pytest.mark.parametrize("base", [Form, ModelForm], ids=["form", "model_form"])
    def test_the_framework_bases_serve_no_action(self, base) -> None:
        """`Form` and `ModelForm` are abstract, so importing them registers nothing."""
        assert not is_self_registered(base)
        backend = form_action_manager.default_backend
        assert backend.get_meta(to_snake_case(base.__name__)) is None

    def test_duplicate_name_same_scope_records_collision(self, shared_file) -> None:
        """Two registrations of one name with different handlers are a collision."""
        fake_path = shared_file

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

        with patch("next.forms.base._module_file_of", return_value=fake_path):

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
        assert meta.file_path == str(module_file.resolve())
        assert meta.scope == "shared"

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
        assert meta.file_path == str(module_file.resolve())
        assert meta.scope == "shared"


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
        # The router leaves no sys.modules entry, so only its loader names the file.
        assert sys.modules.get("page_module") is None
        backend = form_action_manager.default_backend
        meta = backend.get_meta("router_loaded_form", str(page_file))
        assert meta is not None
        assert meta.file_path == str(page_file.resolve())
        assert meta.scope == "page"


_FACTORY_LIB = """
from next.forms import CharField, Form, FormWizard


class HeldForm(Form):
    title = CharField(required=False)


def make_form(name):
    body = {"title": CharField(required=False), "__module__": __name__}
    return type(name, (Form,), body)


def make_wizard(name):
    return type(name, (FormWizard,), {})


def declare_form():
    class LocalForm(Form):
        title = CharField(required=False)

    return LocalForm
"""


@pytest.fixture()
def factory_lib(settings, tmp_path) -> Path:
    """Write a helper module of form factories on an importable path under BASE_DIR."""
    settings.BASE_DIR = tmp_path
    lib = tmp_path / "lib"
    lib.mkdir()
    module_file = lib / "owner_factory_lib.py"
    module_file.write_text(_FACTORY_LIB)
    with importable_dir(lib):
        yield module_file


def _loaded_page(tmp_path: Path, source: str) -> Path:
    """Load a `page.py` of `source` through the page loader and return its path."""
    page_file = write_page(tmp_path / "pages", "secure", source)
    assert _load_python_module(page_file) is not None
    return page_file


_ABSTRACT = type("Meta", (), {"abstract": True})


def _hold_built_form(module: ModuleType, page_file: Path) -> None:
    """Build a form naming `module` while `page_file` loads and bind it there."""
    with loading(page_file, "page_module"):
        module.HeldForm = type("HeldForm", (Form,), {"__module__": module.__name__})


class TestModuleFileOf:
    """_module_file_of names the file of the module that declared a class, or None."""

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

        assert _module_file_of(getattr(module, class_name)) == str(module_file)

    @pytest.mark.parametrize(
        "module",
        ["next_dj_virtual_module", "builtins", "__main__", "django.forms.widgets"],
        ids=["no-import", "no-file", "program", "its-metaclass"],
    )
    def test_a_class_no_module_file_declares_has_none(self, module) -> None:
        """A class the import of a module never declared names no file to belong to."""
        detached = type("Detached", (Form,), {"__module__": module, "Meta": _ABSTRACT})
        program = ModuleType("__main__")
        program.__file__ = __file__
        with patch.dict(sys.modules, {"__main__": program}):
            assert _module_file_of(detached) is None


class TestFormOwner:
    """The loader of a file names the owner of the forms its load creates."""

    def test_a_form_outside_any_load_or_import_serves_no_action(self, tmp_path) -> None:
        """A file executed by hand names no module, so its form is a plain form."""
        module_file = tmp_path / "page.py"
        module_file.write_text(
            "from next.forms import Form\n\n\nclass HandExecutedForm(Form):\n    pass\n"
        )
        spec = importlib.util.spec_from_file_location("hand_executed", module_file)
        module = importlib.util.module_from_spec(spec)

        with pytest.warns(RuntimeWarning, match="'HandExecutedForm'"):
            spec.loader.exec_module(module)

        backend = form_action_manager.default_backend
        assert backend.get_meta("hand_executed_form") is None
        assert module.HandExecutedForm(data={}).is_valid()

    def test_an_abstract_form_needs_no_owner(self) -> None:
        """An abstract class registers nothing, so it is never asked for an owner."""
        meta = type("Meta", (), {"abstract": True})
        body = {"__module__": "next_dj_virtual_module", "Meta": meta}

        abstract = type("OwnerlessAbstractForm", (Form,), body)

        assert not is_self_registered(abstract)

    @pytest.mark.parametrize(
        ("build", "name"),
        [
            ('make_form("FactoryBuiltForm")', "factory_built_form"),
            ('make_wizard("FactoryBuiltWizard")', "factory_built_wizard"),
            ("declare_form()", "local_form"),
        ],
        ids=["type_form", "type_wizard", "function_local_class"],
    )
    def test_a_class_a_helper_builds_for_a_loading_page_belongs_to_the_page(
        self, factory_lib, tmp_path, build, name
    ) -> None:
        """No module holds a factory product, so the page that asked for it owns it."""
        page_file = _loaded_page(
            tmp_path, f"from owner_factory_lib import *\n\nBuilt = {build}\n"
        )

        backend = form_action_manager.default_backend
        meta = backend.get_meta(name, str(page_file))
        assert meta is not None
        assert (meta.file_path, meta.scope) == (str(page_file.resolve()), "page")

    def test_a_module_first_imported_by_a_page_keeps_its_own_forms(
        self, factory_lib, tmp_path
    ) -> None:
        """A class the importing module holds under its name belongs to that module."""
        _loaded_page(tmp_path, "from owner_factory_lib import HeldForm\n")

        backend = form_action_manager.default_backend
        meta = backend.get_meta("held_form")
        assert meta is not None
        assert (meta.file_path, meta.scope) == (str(factory_lib.resolve()), "shared")

    def test_a_form_of_another_module_registers_when_the_load_fails(
        self, factory_lib, tmp_path
    ) -> None:
        """The import ran once, so its forms register even past a broken page body."""
        page_file = write_page(
            tmp_path / "pages",
            "broken",
            "from owner_factory_lib import HeldForm\n\nraise RuntimeError('boom')\n",
        )

        with pytest.raises(RuntimeError, match="boom"):
            _load_python_module(page_file)

        assert form_action_manager.default_backend.get_meta("held_form") is not None

    def test_asking_whether_a_waiting_class_registers_settles_it(
        self, factory_lib, tmp_path
    ) -> None:
        """`@action(form_class=)` refuses a form that a first import still registers."""
        page_file = write_page(
            tmp_path / "pages",
            "wrapped",
            "from next.forms import action\n"
            "from owner_factory_lib import HeldForm\n"
            "\n"
            "\n"
            "@action('wrapped', form_class=HeldForm)\n"
            "def wrapped(form):\n"
            "    return None\n",
        )

        with pytest.raises(TypeError, match="already registers its own endpoint"):
            _load_python_module(page_file)

        assert form_action_manager.default_backend.get_meta("held_form") is not None

    def test_a_class_held_by_a_module_without_a_file_serves_no_action(
        self, tmp_path
    ) -> None:
        """A held class whose module names no file ends the load as a plain form."""
        fileless = ModuleType("next_dj_fileless_module")

        with (
            patch.dict(sys.modules, {fileless.__name__: fileless}),
            pytest.warns(RuntimeWarning, match="next_dj_fileless_module"),
        ):
            _hold_built_form(fileless, tmp_path / "page.py")

        assert not is_self_registered(fileless.HeldForm)


_LOGIN_PAGE = """
from next.pages import page
from owner_factory_lib import make_form

page.login_required()

FactoryBuiltForm = make_form("FactoryBuiltForm")
"""

_OPEN_PAGE = "from next.pages import page\n\npage.public()\n"


@pytest.mark.django_db()
class TestFactoryBuiltFormKeepsThePageRule:
    """A form a helper builds for a page answers to the rule of that page."""

    @pytest.mark.parametrize("origin", ["/open/", "/secure/"])
    def test_an_anonymous_post_is_sent_to_the_login(
        self, factory_lib, root, origin
    ) -> None:
        """Naming a public origin does not run the action of a login-only page."""
        load_page_module(write_page(root, "open", _OPEN_PAGE, body="<p>x</p>"))
        secure = write_page(root, "secure", _LOGIN_PAGE, body="<p>x</p>")
        assert load_page_module(secure)[1] is None

        with routed(root):
            response = NextClient().post_action(
                "factory_built_form", {"title": "x"}, origin=origin
            )

        assert response.status_code == 302
        assert response["Location"].startswith("/accounts/login/")


class TestModelFormFactoryAttribution:
    """A class `modelform_factory` builds names Django, so only a load can own it."""

    _SOURCE = (
        "from django.contrib.auth.models import User\n"
        "\n"
        "from next.forms import ModelForm, modelform_factory\n"
        "\n"
        "\n"
        "def user_form_factory():\n"
        "    return modelform_factory(User, form=ModelForm, fields=['username'])\n"
    )

    def test_a_class_built_for_a_loading_page_registers_under_the_page(
        self, settings, tmp_path
    ) -> None:
        """The page that calls the factory while it loads owns the built class."""
        settings.BASE_DIR = tmp_path
        page_file = _loaded_page(
            tmp_path, f"{self._SOURCE}\n\nUserForm = user_form_factory()\n"
        )

        meta = form_action_manager.default_backend.get_meta("user_form", str(page_file))
        assert meta is not None
        assert meta.file_path == str(page_file.resolve())

    @pytest.mark.parametrize("django_inside", [False, True], ids=["apart", "inside"])
    def test_a_class_built_outside_a_load_serves_no_action(
        self, settings, tmp_path, user_module, django_inside
    ) -> None:
        """No module file declared the class, so no call registers it or records it."""
        settings.BASE_DIR = Path(tmp_path.anchor) if django_inside else tmp_path
        module_file = tmp_path / "admin_forms.py"
        module_file.write_text(self._SOURCE)
        module = user_module("attribution_factory_module", module_file)
        registration_diagnostics.clear()

        with pytest.warns(RuntimeWarning, match="'UserForm'"):
            built = [module.user_form_factory() for _ in range(3)]

        assert form_action_manager.default_backend.get_meta("user_form") is None
        assert registration_diagnostics.outside_base_dir == []
        assert not any(is_self_registered(form) for form in built)

    _ROW = (
        "from django.contrib.auth.models import Group\n"
        "\n"
        "from next.forms import ModelForm, modelform_factory, modelformset_factory\n"
        "\n"
        "\n"
        "class GroupRow(ModelForm):\n"
        "    class Meta:\n"
        "        model = Group\n"
        "        fields = ['name']\n"
        "        abstract = True\n"
        "\n"
        "\n"
    )

    @pytest.mark.parametrize(
        "built",
        [
            pytest.param("modelform_factory(Group, form=GroupRow)", id="form"),
            pytest.param("modelformset_factory(Group, form=GroupRow)", id="formset"),
            pytest.param(
                "modelformset_factory(\n"
                "    Group, form=modelform_factory(Group, form=GroupRow)\n"
                ")",
                id="formset-over-a-built-form",
            ),
        ],
    )
    def test_a_class_built_over_an_abstract_form_opens_no_action(
        self, settings, tmp_path, built
    ) -> None:
        """No author declared the built class, so the page serves no POST for it."""
        settings.BASE_DIR = tmp_path
        page_file = _loaded_page(tmp_path, f"{self._ROW}Built = {built}\n")

        backend = form_action_manager.default_backend
        assert backend.get_meta("group_form", str(page_file)) is None

    def test_a_row_form_of_a_plain_module_is_built_in_silence(
        self, settings, tmp_path, user_module
    ) -> None:
        settings.BASE_DIR = tmp_path
        module_file = tmp_path / "row_forms.py"
        module_file.write_text(
            f"{self._ROW}GroupRows = modelformset_factory(Group, form=GroupRow)\n"
        )

        with warnings.catch_warnings():
            warnings.simplefilter("error", RuntimeWarning)
            module = user_module("abstract_row_module", module_file)

        assert not is_self_registered(module.GroupRows.form)

    @pytest.mark.parametrize(
        "heir",
        [
            pytest.param("class GroupEditForm(GroupRow):\n    pass\n", id="statement"),
            pytest.param(
                "Built = type(GroupRow)('GroupEditForm', (GroupRow,), {})\n", id="type"
            ),
        ],
    )
    def test_any_other_heir_of_an_abstract_form_registers(
        self, settings, tmp_path, heir
    ) -> None:
        settings.BASE_DIR = tmp_path
        page_file = _loaded_page(tmp_path, f"{self._ROW}{heir}")

        backend = form_action_manager.default_backend
        assert backend.get_meta("group_edit_form", str(page_file)) is not None


class TestAFormTypedIntoAShell:
    """A class typed into a shell or a notebook is a plain form that serves no action."""

    @pytest.mark.parametrize(
        "namespace", [{}, {"__name__": "__main__"}], ids=["shell", "ipython"]
    )
    def test_the_class_validates_and_registers_nothing(
        self, settings, tmp_path, namespace
    ) -> None:
        settings.BASE_DIR = tmp_path
        program = ModuleType("__main__")
        program.__file__ = str(tmp_path / "manage.py")
        session = {"Form": Form, "CharField": django_forms.CharField, **namespace}
        source = "class ShellForm(Form):\n    title = CharField()\n\n"

        with (
            patch.dict(sys.modules, {"__main__": program}),
            pytest.warns(RuntimeWarning, match="'ShellForm'"),
        ):
            code.InteractiveInterpreter(session).runsource(source)

        assert session["ShellForm"](data={"title": "x"}).is_valid()
        assert form_action_manager.default_backend.get_meta("shell_form") is None
        assert registration_diagnostics.outside_base_dir == []


class TestModelFormAutoRegistration:
    """BaseModelForm.__init_subclass__ hook registers ModelForm subclasses."""

    def test_model_form_subclass_registers_in_shared_scope(self, shared_file) -> None:
        """ModelForm in a non-anchor file registers as scope='shared'."""
        fake_path = shared_file

        with patch("next.forms.base._module_file_of", return_value=fake_path):

            class AuthorModelForm(ModelForm):
                class Meta:
                    model = MagicMock()
                    fields = "__all__"

        backend = form_action_manager.default_backend
        meta = backend.get_meta("author_model_form")
        assert meta is not None
        assert meta.scope == "shared"

    def test_model_form_subclass_registers_in_page_scope(
        self, settings, tmp_path
    ) -> None:
        """ModelForm in page.py registers as scope='page'."""
        settings.BASE_DIR = tmp_path
        page_dir = tmp_path / "myapp"
        page_dir.mkdir()
        fake_path = str(page_dir / "page.py")
        Path(fake_path).write_text("")

        with patch("next.forms.base._module_file_of", return_value=fake_path):

            class PageModelForm(ModelForm):
                class Meta:
                    model = MagicMock()
                    fields = "__all__"

        backend = form_action_manager.default_backend
        meta = backend.get_meta("page_model_form", fake_path)
        assert meta is not None
        assert meta.scope == "page"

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

        with patch("next.forms.base._module_file_of", return_value=fake_path):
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

    @pytest.mark.parametrize(
        "hook",
        [Form.on_valid, ModelForm.on_valid, Form.on_invalid],
        ids=["form", "model-form", "invalid"],
    )
    def test_a_hook_is_typed_by_all_the_dispatcher_takes(self, hook) -> None:
        assert inspect.signature(hook).return_annotation is ActionAnswer
        taken = {HttpResponseBase, str, Model, NoneType}
        assert set(get_args(ActionAnswer.__value__)) == taken

    def test_base_form_on_valid_redirects_to_the_return_page(self) -> None:
        """BaseForm.on_valid calls redirect_back and returns 302."""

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
        """BaseModelForm.on_valid calls self.save() and redirects to the return page."""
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

    def test_concrete_subclass_of_abstract_base_registers(self, shared_file) -> None:
        """A subclass inheriting Meta.abstract from its base still registers."""
        fake_path = shared_file

        with patch("next.forms.base._module_file_of", return_value=fake_path):

            class AbstractTenantForm(Form):
                class Meta:
                    abstract = True

            class ConcreteInviteForm(AbstractTenantForm):
                email = django_forms.EmailField()

        backend = form_action_manager.default_backend
        assert backend.get_meta("abstract_tenant_form") is None
        assert backend.get_meta("concrete_invite_form") is not None

    def test_subclass_redeclaring_abstract_skips_registration(
        self, shared_file
    ) -> None:
        """A subclass with its own Meta.abstract = True stays unregistered."""
        fake_path = shared_file

        with patch("next.forms.base._module_file_of", return_value=fake_path):

            class RegisteredBaseForm(Form):
                title = django_forms.CharField()

            class ReabstractedForm(RegisteredBaseForm):
                class Meta:
                    abstract = True

        backend = form_action_manager.default_backend
        assert backend.get_meta("registered_base_form") is not None
        assert backend.get_meta("reabstracted_form") is None

    @pytest.mark.parametrize("wizard", [False, True], ids=["form", "wizard"])
    def test_meta_subclassing_an_abstract_meta_does_not_inherit_it(
        self, shared_file, wizard
    ) -> None:
        """`class Meta(Base.Meta)` registers, abstract counts only in its own Meta."""
        fake_path = shared_file
        base = FormWizard if wizard else Form

        with patch("next.forms.base._module_file_of", return_value=fake_path):

            class AbstractBase(base):
                class Meta:
                    abstract = True

            class MetaHeir(AbstractBase):
                class Meta(AbstractBase.Meta):
                    login_required = True

        backend = form_action_manager.default_backend
        assert backend.get_meta("abstract_base") is None
        assert backend.get_meta("meta_heir") is not None


class TestMetaPublic:
    """Meta.public states that the action is open and is inherited like the guard."""

    @pytest.mark.parametrize("wizard", [False, True], ids=["form", "wizard"])
    def test_the_statement_reaches_the_heir_through_its_meta(
        self, shared_file, wizard
    ) -> None:
        base = FormWizard if wizard else Form

        with patch("next.forms.base._module_file_of", return_value=shared_file):

            class OpenBase(base):
                class Meta:
                    abstract = True
                    public = True

            class OpenHeir(OpenBase):
                class Meta(OpenBase.Meta):
                    title = "x"

            class SilentForm(base):
                pass

        backend = form_action_manager.default_backend
        assert backend.get_meta("open_heir").public is True
        assert backend.get_meta("silent_form").public is False


class TestSelfRegisteredMarker:
    """is_self_registered reflects the own-dict auto-registration marker."""

    def test_registered_class_is_marked(self) -> None:
        """A class that auto-registered carries the marker."""

        class MarkedForm(Form):
            name = django_forms.CharField()

        assert is_self_registered(MarkedForm)

    def test_abstract_class_is_not_marked(self) -> None:
        """A Meta.abstract class skips registration and carries no marker."""

        class UnmarkedAbstractForm(Form):
            class Meta:
                abstract = True

        assert not is_self_registered(UnmarkedAbstractForm)

    def test_marker_is_not_inherited_by_unregistered_subclass(self) -> None:
        """A subclass that opted out via Meta.abstract does not inherit the marker."""

        class MarkedBaseForm(Form):
            title = django_forms.CharField()

        class OptedOutForm(MarkedBaseForm):
            class Meta:
                abstract = True

        assert is_self_registered(MarkedBaseForm)
        assert not is_self_registered(OptedOutForm)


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
    """to_snake_case converts CamelCase class names to snake_case."""
    assert to_snake_case(name) == expected


class TestComputeScope:
    """compute_scope maps anchor file names to page scope, others to shared."""

    def test_default_anchor_names(self, tmp_path) -> None:
        """Without FORM_ANCHOR_FILES, page.py and component.py are anchors."""
        assert compute_scope(str(tmp_path / "page.py")) == "page"
        assert compute_scope(str(tmp_path / "component.py")) == "page"
        assert compute_scope(str(tmp_path / "forms.py")) == "shared"

    def test_form_anchor_files_setting_overrides_defaults(self, tmp_path) -> None:
        """FORM_ANCHOR_FILES replaces which file names count as anchors."""
        with override_settings(NEXT_FRAMEWORK={"FORM_ANCHOR_FILES": ["screen.py"]}):
            assert compute_scope(str(tmp_path / "screen.py")) == "page"
            assert compute_scope(str(tmp_path / "page.py")) == "shared"
        next_framework_settings.reload()

    def test_empty_form_anchor_files_disables_anchors(self, tmp_path) -> None:
        """An explicit empty FORM_ANCHOR_FILES means no file name is an anchor."""
        with override_settings(NEXT_FRAMEWORK={"FORM_ANCHOR_FILES": []}):
            assert compute_scope(str(tmp_path / "page.py")) == "shared"
            assert compute_scope(str(tmp_path / "component.py")) == "shared"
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
    return meta.atomic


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


class _ParagraphRenderer(DjangoTemplates):
    """A project renderer that lays every form out in paragraphs."""

    form_template_name = "django/forms/p.html"


class _RenderedForm(Form):
    """A form only rendered here, never served as an action."""

    class Meta:
        abstract = True

    name = django_forms.CharField()


class _RenderedGroupForm(ModelForm):
    """A model form only rendered here, never served as an action."""

    class Meta:
        abstract = True
        model = Group
        fields: ClassVar = ["name"]


@pytest.mark.parametrize(
    "form_class", [_RenderedForm, _RenderedGroupForm], ids=["form", "model_form"]
)
class TestRenderer:
    """A next.dj form renders through `FORM_RENDERER` like any Django form."""

    def test_the_default_renderer_lays_the_form_out_in_divs(self, form_class) -> None:
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            html = str(form_class())
        assert html.startswith("<div>")

    def test_the_project_renderer_is_used(self, form_class) -> None:
        with override_settings(FORM_RENDERER=f"{__name__}._ParagraphRenderer"):
            form = form_class()
            html = str(form)
        assert isinstance(form.renderer, _ParagraphRenderer)
        assert html.startswith("<p>")
