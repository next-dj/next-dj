import ast
import inspect
import pathlib

import pytest
from django.apps import apps
from django.contrib.auth import get_user_model
from django.contrib.auth.models import User
from django.core import checks as django_checks
from django.core.checks import CheckMessage
from django.core.checks.registry import CheckRegistry
from django.core.exceptions import ImproperlyConfigured

import next.checks as checks_package
from next.checks.codes import CheckCode, declared_codes
from next.errors import SettingImportError, SettingNotSubclassError, SettingShapeError


_NEXT_ROOT = pathlib.Path(inspect.getfile(checks_package)).parent.parent


class TestLeafPackage:
    """`next.checks` holds the shared tags, the registration and the check codes."""

    def test_all_is_the_two_tags_the_codes_and_the_registration(self) -> None:
        assert checks_package.__all__ == [
            "NEXT",
            "SEO",
            "CheckCode",
            "declared_codes",
            "register",
        ]

    def test_the_codes_are_the_ones_of_their_module(self) -> None:
        assert checks_package.CheckCode is CheckCode
        assert checks_package.declared_codes is declared_codes

    def test_package_imports_only_the_codes_module_beside_it(self) -> None:
        tree = ast.parse(pathlib.Path(inspect.getfile(checks_package)).read_text())
        relative = {
            node.module
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom) and node.level
        }
        assert relative == {"codes"}

    def test_tags_keep_their_values(self) -> None:
        assert (checks_package.NEXT, checks_package.SEO) == ("next", "seo")

    def test_package_imports_no_area_of_the_framework(self) -> None:
        tree = ast.parse(pathlib.Path(inspect.getfile(checks_package)).read_text())
        framework = {
            node.module
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom)
            and (node.module or "").split(".")[0] == "next"
        }
        assert framework == {"next.errors"}


@pytest.fixture()
def local_registry(monkeypatch) -> CheckRegistry:
    """Swap Django's registry for an empty one, so a test check never leaks."""
    held = CheckRegistry()
    monkeypatch.setattr(django_checks, "register", held.register)
    return held


class TestRegister:
    """`register` hands Django a check that yields to the check of a bad setting."""

    @pytest.mark.parametrize(
        "error",
        [
            SettingShapeError(["NEXT_FRAMEWORK['DEFER']['MAX_DEPTH'] must be 1."]),
            SettingImportError("CUT", "nowhere.Cut", ImportError("no"), scope="ROUTER"),
            SettingNotSubclassError("CUT", "builtins.object", "NavigationCut"),
        ],
        ids=["shape", "import", "subclass"],
    )
    def test_a_setting_error_yields_no_message(self, local_registry, error) -> None:
        @checks_package.register(checks_package.NEXT)
        def check(*args: object, **kwargs: object) -> list[CheckMessage]:
            raise error

        assert check() == []
        assert local_registry.run_checks() == []

    def test_any_other_error_still_raises(self, local_registry) -> None:
        @checks_package.register(checks_package.NEXT)
        def check(*args: object, **kwargs: object) -> list[CheckMessage]:
            msg = "broken"
            raise ImproperlyConfigured(msg)

        with pytest.raises(ImproperlyConfigured, match="broken"):
            check()

    def test_the_check_runs_flagged_and_keeps_its_tags(self, local_registry) -> None:
        seen: list[bool] = []

        @checks_package.register(checks_package.NEXT, deploy=True)
        def check(*args: object, **kwargs: object) -> list[CheckMessage]:
            seen.append(checks_package.CHECKING.get())
            return []

        assert local_registry.run_checks(include_deployment_checks=True) == []
        assert seen == [True]
        assert checks_package.CHECKING.get() is False
        assert check.tags == (checks_package.NEXT,)
        assert local_registry.run_checks() == []
        assert len(seen) == 1

    def test_every_framework_check_registers_through_it(self) -> None:
        direct = sorted(
            str(path.relative_to(_NEXT_ROOT.parent))
            for path in _NEXT_ROOT.rglob("*.py")
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
            if isinstance(node, ast.ImportFrom)
            and node.module in {"django.core.checks", "django.core.checks.registry"}
            and any(alias.name == "register" for alias in node.names)
        )
        assert direct == []


class TestAppNarrowing:
    """`manage.py check <app>` keeps the messages about that app and the project."""

    @staticmethod
    def _probe(obj: object) -> None:
        @checks_package.register(checks_package.NEXT)
        def check(*args: object, **kwargs: object) -> list[CheckMessage]:
            return [django_checks.Warning("probe", obj=obj)]

    @staticmethod
    def _run(registry: CheckRegistry, *labels: str) -> list[object]:
        chosen = [apps.get_app_config(label) for label in labels] or None
        return [message.obj for message in registry.run_checks(app_configs=chosen)]

    def test_a_file_of_another_app_is_left_out(self, local_registry) -> None:
        inside = str(pathlib.Path(apps.get_app_config("auth").path) / "models.py")
        self._probe(inside)
        assert self._run(local_registry, "contenttypes") == []
        assert self._run(local_registry, "auth") == [inside]

    def test_a_file_outside_every_app_stays(self, local_registry, tmp_path) -> None:
        self._probe(tmp_path)
        assert self._run(local_registry, "auth") == [tmp_path]

    def test_a_class_of_another_app_is_left_out(self, local_registry) -> None:
        self._probe(User)
        assert self._run(local_registry, "contenttypes") == []
        assert self._run(local_registry, "auth") == [User]

    def test_a_function_is_placed_by_its_module(self, local_registry) -> None:
        self._probe(get_user_model)
        assert self._run(local_registry, "contenttypes") == []

    @pytest.mark.parametrize(
        "obj", [None, "NEXT_FRAMEWORK['SITE']", int], ids=["none", "name", "builtin"]
    )
    def test_a_project_wide_subject_stays(self, local_registry, obj) -> None:
        self._probe(obj)
        assert self._run(local_registry, "auth") == [obj]

    def test_a_run_naming_no_app_keeps_everything(self, local_registry) -> None:
        self._probe(User)
        assert self._run(local_registry) == [User]

    def test_a_run_with_no_message_reads_no_app(self, local_registry) -> None:
        @checks_package.register(checks_package.NEXT)
        def check(*args: object, **kwargs: object) -> list[CheckMessage]:
            return []

        assert self._run(local_registry, "auth") == []
