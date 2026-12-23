from __future__ import annotations

import sys
from types import ModuleType
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest
from django.conf import settings
from django.contrib import admin
from django.contrib.admin.apps import AdminConfig
from django.contrib.auth import get_user_model
from django.core.checks import ERROR, WARNING, Warning as DjangoWarning
from django.test import override_settings
from django.urls import path

from next.apps.checks import (
    check_admin_order,
    check_csrf_header_name,
    check_csrf_token_state,
    check_silenced_checks_known,
    check_templates_backend,
    check_templates_builtins,
    check_templates_loaders,
)
from next.apps.codes import W_APPS_SILENCED_CHECK_UNKNOWN
from next.checks import CheckCode
from next.csrf import token_contract
from tests.support import check_ids
from tests.support.urlconfs import run_cold, two_hosts


if TYPE_CHECKING:
    from pathlib import Path

    from django.core.checks import CheckMessage
    from django.http import HttpRequest


_DJANGO_BACKEND = "django.template.backends.django.DjangoTemplates"
_NEXT_BACKEND = "next.templates.NextTemplates"
_STRINGS_BACKEND = "django.template.backends.dummy.TemplateStrings"
_CLASHING = "tests.apps.clashing"
_HUMANIZE = "django.contrib.humanize.templatetags.humanize"
_UNKNOWN_SHAPED = "next.apps.W999"
_UNKNOWN_OTHER = "next.W999"
_UNKNOWN_FREE = "next.nowhere"
_HINT = (
    "Correct the entry or remove it. `manage.py check` prints the id of every "
    "message, and the system checks reference lists them all."
)


def _warning(entry: str) -> DjangoWarning:
    return DjangoWarning(
        f"SILENCED_SYSTEM_CHECKS lists {entry!r}, which is no check id of "
        "next-dj, so it silences nothing.",
        hint=_HINT,
        obj=settings,
        id="next.apps.W003",
    )


class TestTemplatesBackendCheck:
    """``check_templates_backend`` requires an engine of the next.dj backend."""

    @pytest.mark.parametrize(
        "engines",
        [
            pytest.param([{"BACKEND": _STRINGS_BACKEND}], id="strings-only"),
            pytest.param([], id="none"),
            pytest.param([{"BACKEND": _DJANGO_BACKEND}], id="stock-django-only"),
        ],
    )
    def test_no_framework_backend_is_an_error_naming_the_entry(
        self, engines: list[dict[str, object]]
    ) -> None:
        with override_settings(TEMPLATES=engines):
            messages = check_templates_backend(app_configs=None)
        assert check_ids(messages) == ["next.apps.E005"]
        assert messages[0].level == ERROR
        assert '"BACKEND": "next.templates.NextTemplates"' in messages[0].msg

    def test_a_framework_backend_beside_others_passes(self) -> None:
        with override_settings(
            TEMPLATES=[
                {"BACKEND": _STRINGS_BACKEND},
                {"BACKEND": _DJANGO_BACKEND},
                {"BACKEND": _NEXT_BACKEND},
            ]
        ):
            assert check_templates_backend(app_configs=None) == []

    def test_a_foreign_engine_is_never_built(self) -> None:
        broken = {"BACKEND": _STRINGS_BACKEND, "OPTIONS": {"unknown": True}}
        with override_settings(TEMPLATES=[broken, {"BACKEND": _NEXT_BACKEND}]):
            assert check_templates_backend(app_configs=None) == []
            assert check_templates_loaders(app_configs=None) == []


class TestTemplatesLoadersCheck:
    """``check_templates_loaders`` keeps every loader of the backend in the dialect."""

    def test_the_default_loaders_pass(self) -> None:
        assert check_templates_loaders(app_configs=None) == []

    @pytest.mark.parametrize(
        "loaders",
        [
            pytest.param(["next.djx.FilesystemLoader"], id="framework"),
            pytest.param(
                [
                    (
                        "next.djx.CachedLoader",
                        [("django.template.loaders.locmem.Loader", {})],
                    )
                ],
                id="framework-cached-over-locmem",
            ),
        ],
    )
    def test_framework_loaders_pass(self, loaders: list[object]) -> None:
        entry = {"BACKEND": _NEXT_BACKEND, "OPTIONS": {"loaders": loaders}}
        with override_settings(TEMPLATES=[entry]):
            assert check_templates_loaders(app_configs=None) == []

    def test_a_django_loader_is_an_error_naming_the_framework_ones(self) -> None:
        entry = {
            "BACKEND": _NEXT_BACKEND,
            "NAME": "site",
            "OPTIONS": {"loaders": ["django.template.loaders.filesystem.Loader"]},
        }
        with override_settings(TEMPLATES=[{"BACKEND": _DJANGO_BACKEND}, entry]):
            messages = check_templates_loaders(app_configs=None)
        assert check_ids(messages) == ["next.apps.E006"]
        assert messages[0].level == ERROR
        assert "'site'" in messages[0].msg
        assert "django.template.loaders.filesystem.Loader" in messages[0].msg
        assert "next.djx.CachedLoader" in messages[0].hint


class TestTemplatesBuiltinsCheck:
    """``check_templates_builtins`` refuses a project builtin that shares a name."""

    def test_the_default_entry_passes(self) -> None:
        assert check_templates_builtins(app_configs=None) == []

    def test_a_shared_tag_and_filter_are_errors_naming_both_libraries(self) -> None:
        entry = {
            "BACKEND": _NEXT_BACKEND,
            "NAME": "site",
            "OPTIONS": {"builtins": [_CLASHING]},
        }
        with override_settings(TEMPLATES=[entry]):
            messages = check_templates_builtins(app_configs=None)
        assert check_ids(messages) == ["next.apps.E007", "next.apps.E007"]
        assert {message.level for message in messages} == {ERROR}
        tag, filter_ = (message.msg for message in messages)
        assert "'site'" in tag
        assert f"{_CLASHING!r}" in tag
        assert "tag 'component'" in tag
        assert "'next.templatetags.components'" in tag
        assert "filter 'next_page'" in filter_
        assert "'next.templatetags.partial'" in filter_
        assert "Rename the tag" in messages[0].hint

    @pytest.mark.parametrize(
        "builtins",
        [
            pytest.param([_HUMANIZE], id="third-party"),
            pytest.param(["django.templatetags.static"], id="django"),
            pytest.param(["next.templatetags.components"], id="framework-listed"),
        ],
    )
    def test_a_builtin_sharing_no_name_passes(self, builtins: list[str]) -> None:
        entry = {"BACKEND": _NEXT_BACKEND, "OPTIONS": {"builtins": builtins}}
        with override_settings(TEMPLATES=[entry]):
            assert check_templates_builtins(app_configs=None) == []

    def test_a_stock_engine_listing_the_library_is_left_alone(self) -> None:
        stock = {
            "BACKEND": _DJANGO_BACKEND,
            "NAME": "admin",
            "OPTIONS": {"builtins": [_CLASHING]},
        }
        with override_settings(TEMPLATES=[stock, {"BACKEND": _NEXT_BACKEND}]):
            assert check_templates_builtins(app_configs=None) == []


class TestSilencedChecksKnown:
    """``check_silenced_checks_known`` reports silenced ids that match no check."""

    def test_no_setting_emits_nothing(self) -> None:
        with override_settings(SILENCED_SYSTEM_CHECKS=[]):
            assert check_silenced_checks_known(app_configs=None) == []

    def test_missing_setting_emits_nothing(self) -> None:
        with override_settings():
            del settings.SILENCED_SYSTEM_CHECKS
            assert check_silenced_checks_known(app_configs=None) == []

    def test_foreign_ids_are_left_alone(self) -> None:
        with override_settings(SILENCED_SYSTEM_CHECKS=["security.W004", "fields.W342"]):
            assert check_silenced_checks_known(app_configs=None) == []

    def test_declared_ids_are_known_in_any_area(self) -> None:
        with override_settings(
            SILENCED_SYSTEM_CHECKS=["next.apps.E005", "next.transactions.W002"]
        ):
            assert check_silenced_checks_known(app_configs=None) == []

    def test_unknown_id_emits_a_warning(self) -> None:
        with override_settings(SILENCED_SYSTEM_CHECKS=[_UNKNOWN_SHAPED]):
            messages = check_silenced_checks_known(app_configs=None)
        assert messages == [_warning(_UNKNOWN_SHAPED)]
        assert messages[0].id == "next.apps.W003"
        assert messages[0].level == WARNING
        assert messages[0].obj is settings

    def test_unknown_id_of_another_shape_emits_a_warning(self) -> None:
        with override_settings(SILENCED_SYSTEM_CHECKS=[_UNKNOWN_OTHER, _UNKNOWN_FREE]):
            messages = check_silenced_checks_known(app_configs=None)
        assert messages == [_warning(_UNKNOWN_OTHER), _warning(_UNKNOWN_FREE)]

    def test_duplicate_is_reported_once(self) -> None:
        with override_settings(
            SILENCED_SYSTEM_CHECKS=[_UNKNOWN_SHAPED, _UNKNOWN_SHAPED]
        ):
            messages = check_silenced_checks_known(app_configs=None)
        assert messages == [_warning(_UNKNOWN_SHAPED)]

    def test_non_string_entry_is_ignored(self) -> None:
        with override_settings(SILENCED_SYSTEM_CHECKS=[42, None, ("next.",)]):
            assert check_silenced_checks_known(app_configs=None) == []

    @pytest.mark.parametrize("check_id", ["next.apps.E005", "shop.E001"])
    def test_check_code_entry_of_a_known_or_foreign_id_is_left_alone(
        self, check_id: str
    ) -> None:
        with override_settings(SILENCED_SYSTEM_CHECKS=[CheckCode(check_id)]):
            assert check_silenced_checks_known(app_configs=None) == []

    def test_check_code_entry_of_an_unknown_id_emits_a_warning_once(self) -> None:
        code = CheckCode(_UNKNOWN_SHAPED)
        with override_settings(SILENCED_SYSTEM_CHECKS=[code, code, _UNKNOWN_SHAPED]):
            messages = check_silenced_checks_known(app_configs=None)
        assert messages == [_warning(_UNKNOWN_SHAPED)]

    def test_check_code_entry_silences_its_message(self) -> None:
        with override_settings(SILENCED_SYSTEM_CHECKS=[_UNKNOWN_SHAPED]):
            message = check_silenced_checks_known(app_configs=None)[0]
        with override_settings(SILENCED_SYSTEM_CHECKS=[W_APPS_SILENCED_CHECK_UNKNOWN]):
            assert message.is_silenced()

    def test_order_follows_the_setting(self) -> None:
        entries = [_UNKNOWN_OTHER, "security.W004", _UNKNOWN_SHAPED, _UNKNOWN_FREE]
        with override_settings(SILENCED_SYSTEM_CHECKS=entries):
            messages = check_silenced_checks_known(app_configs=None)
        assert [m.msg.split("'")[1] for m in messages] == [
            _UNKNOWN_OTHER,
            _UNKNOWN_SHAPED,
            _UNKNOWN_FREE,
        ]

    def test_warning_is_silenced_by_its_own_id(self) -> None:
        with override_settings(SILENCED_SYSTEM_CHECKS=[_UNKNOWN_SHAPED]):
            message = check_silenced_checks_known(app_configs=None)[0]
            assert not message.is_silenced()
        with override_settings(
            SILENCED_SYSTEM_CHECKS=[_UNKNOWN_SHAPED, "next.apps.W003"]
        ):
            assert message.is_silenced()


def _renamed(request: HttpRequest) -> str:
    request.META["CSRF_SECRET"] = "s" * 32
    return "masked"


class TestCsrfTokenState:
    """`next.apps.E003` reports a Django whose `get_token` sets other request state."""

    @pytest.fixture(autouse=True)
    def _probe_again(self):
        token_contract.cache_clear()
        yield
        token_contract.cache_clear()

    def test_the_installed_django_is_silent(self) -> None:
        assert check_csrf_token_state(app_configs=None) == []

    def test_a_renamed_key_is_an_error(self) -> None:
        with patch("next.csrf.get_token", _renamed):
            [error] = check_csrf_token_state(app_configs=None)
        assert (error.id, error.level) == ("next.apps.E003", ERROR)
        assert "META['CSRF_COOKIE_NEEDS_UPDATE']" in error.msg
        assert error.obj is settings


class TestCsrfHeaderName:
    """`next.apps.E004` reports a `CSRF_HEADER_NAME` no request header sets."""

    @pytest.mark.parametrize("name", ["HTTP_X_CSRFTOKEN", "HTTP_X_MY_TOKEN"])
    def test_a_header_key_is_silent(self, name: str) -> None:
        with override_settings(CSRF_HEADER_NAME=name):
            assert check_csrf_header_name(app_configs=None) == []

    @pytest.mark.parametrize("name", ["X_MY_TOKEN", "CSRF_TOKEN_META", "HTTP_"])
    def test_a_key_no_header_sets_is_an_error(self, name: str) -> None:
        with override_settings(CSRF_HEADER_NAME=name):
            [error] = check_csrf_header_name(app_configs=None)
        assert (error.id, error.level) == ("next.apps.E004", ERROR)
        assert repr(name) in error.msg
        assert "HTTP_X_CSRFTOKEN" in error.hint
        assert error.obj is settings


class ProjectAdminConfig(AdminConfig):
    """A project admin app that discovers the admin modules like the stock one."""


_ADMIN = "django.contrib.admin"
_SIMPLE_ADMIN = "django.contrib.admin.apps.SimpleAdminConfig"
_PROJECT_ADMIN = f"{__name__}.{ProjectAdminConfig.__name__}"
_ADMIN_URLCONF = """
from django.contrib import admin
from django.urls import include, path

urlpatterns = [path("admin/", admin.site.urls), path("", include("next.urls"))]
"""
_CHANGELIST = """
from django.urls import NoReverseMatch, reverse

from next.apps.checks import check_admin_order

try:
    print(reverse("admin:auth_user_changelist"))
except NoReverseMatch:
    print("lost")
print(*(message.id for message in check_admin_order(app_configs=None)))
"""


class TestAdminOrder:
    """`next.apps.E008` reports the admin URLs `next` above the admin app loses."""

    @pytest.fixture(autouse=True)
    def _undiscovered(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(admin, "autodiscover", lambda: None)

    @staticmethod
    def _found(
        monkeypatch: pytest.MonkeyPatch, above: list[str], below: list[str], *steps: str
    ) -> list[CheckMessage]:
        """Check a project whose URLconf reads the admin and registers in `steps`."""
        urlconf = ModuleType("admin_order_urls")
        urlconf.urlpatterns = []
        monkeypatch.setitem(sys.modules, urlconf.__name__, urlconf)
        installed = [*above, *settings.INSTALLED_APPS, *below]
        with override_settings(INSTALLED_APPS=installed, ROOT_URLCONF="next.urls"):
            site = admin.AdminSite()
            for step in steps:
                if step == "register":
                    site.register(get_user_model())
                else:
                    urlconf.urlpatterns.append(path("admin/", site.urls))
            with override_settings(ROOT_URLCONF=urlconf.__name__):
                return check_admin_order(app_configs=None)

    @pytest.mark.parametrize(
        "entry",
        [pytest.param(_ADMIN, id="stock"), pytest.param(_PROJECT_ADMIN, id="subclass")],
    )
    def test_a_registered_model_without_routes_is_an_error(
        self, monkeypatch: pytest.MonkeyPatch, entry: str
    ) -> None:
        [error] = self._found(monkeypatch, [], [entry], "route", "register")

        assert (error.id, error.level, error.obj) == ("next.apps.E008", ERROR, settings)
        assert f"'next' above {_ADMIN!r}" in error.msg
        assert "the admin routes no page of auth.User." in error.msg
        assert error.hint == f"Move {_ADMIN!r} above 'next' in INSTALLED_APPS."

    @pytest.mark.parametrize(
        ("above", "below", "steps"),
        [
            pytest.param([_ADMIN], [], ("route", "register"), id="admin-above"),
            pytest.param([_PROJECT_ADMIN], [], ("route", "register"), id="subclass"),
            pytest.param([], [_SIMPLE_ADMIN], ("route", "register"), id="simple"),
            pytest.param([], [_ADMIN], ("register", "route"), id="routed-in-time"),
            pytest.param([], [_ADMIN], ("register",), id="admin-not-routed"),
            pytest.param([], [], (), id="no-admin"),
        ],
    )
    def test_any_other_setup_is_silent(
        self,
        monkeypatch: pytest.MonkeyPatch,
        above: list[str],
        below: list[str],
        steps: tuple[str, ...],
    ) -> None:
        assert self._found(monkeypatch, above, below, *steps) == []

    @pytest.mark.parametrize(
        ("above", "below", "found"),
        [
            pytest.param([_ADMIN], [], ["/admin/auth/user/"], id="admin-above"),
            pytest.param([], [_ADMIN], ["lost", "next.apps.E008"], id="next-above"),
        ],
    )
    def test_the_order_decides_the_admin_urls_of_a_fresh_process(
        self, tmp_path: Path, above: list[str], below: list[str], found: list[str]
    ) -> None:
        (tmp_path / "ordered_admin_urls.py").write_text(_ADMIN_URLCONF)

        with (
            override_settings(
                INSTALLED_APPS=[*above, *settings.INSTALLED_APPS, *below]
            ),
            two_hosts(tmp_path, main="ordered_admin_urls", sub="ordered_admin_urls"),
        ):
            completed = run_cold(tmp_path, _CHANGELIST)

        assert completed.returncode == 0, completed.stderr
        assert completed.stdout.split() == found
