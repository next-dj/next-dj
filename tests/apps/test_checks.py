from __future__ import annotations

import pkgutil
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.conf import settings
from django.core.checks import WARNING, Warning as DjangoWarning
from django.test import override_settings

from next.apps import checks
from next.apps.checks import (
    check_builtin_tag_libraries_complete,
    check_django_templates_backend_present,
    check_silenced_checks_known,
)
from next.apps.codes import W_APPS_SILENCED_CHECK_UNKNOWN
from next.apps.templates import _BUILTIN_MODULES
from next.checks import CheckCode
from tests.support import check_ids


_DJANGO_BACKEND = "django.template.backends.django.DjangoTemplates"
_JINJA_BACKEND = "django.template.backends.jinja2.Jinja2"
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


class TestDjangoTemplatesBackendCheck:
    """``check_django_templates_backend_present`` guards tag availability."""

    def test_missing_backend_emits_a_warning(self) -> None:
        with override_settings(TEMPLATES=[{"BACKEND": _JINJA_BACKEND}]):
            messages = check_django_templates_backend_present(app_configs=None)
        assert check_ids(messages) == ["next.apps.W001"]
        assert isinstance(messages[0], DjangoWarning)

    def test_empty_templates_emits_a_warning(self) -> None:
        with override_settings(TEMPLATES=[]):
            messages = check_django_templates_backend_present(app_configs=None)
        assert check_ids(messages) == ["next.apps.W001"]

    def test_present_backend_emits_nothing(self) -> None:
        with override_settings(TEMPLATES=[{"BACKEND": _DJANGO_BACKEND}]):
            messages = check_django_templates_backend_present(app_configs=None)
        assert messages == []

    def test_mixed_engines_with_django_backend_pass(self) -> None:
        with override_settings(
            TEMPLATES=[{"BACKEND": _JINJA_BACKEND}, {"BACKEND": _DJANGO_BACKEND}]
        ):
            messages = check_django_templates_backend_present(app_configs=None)
        assert messages == []


class TestBuiltinTagLibrariesComplete:
    """``check_builtin_tag_libraries_complete`` guards the builtin tuple."""

    def test_discovery_finds_every_builtin(self) -> None:
        discovered = checks._iter_tag_library_modules()
        assert set(discovered) == set(_BUILTIN_MODULES)

    def test_complete_list_emits_nothing(self) -> None:
        messages = check_builtin_tag_libraries_complete(app_configs=None)
        assert messages == []

    def test_unregistered_library_emits_a_warning(self) -> None:
        with patch.object(checks, "_BUILTIN_MODULES", ("next.templatetags.forms",)):
            messages = check_builtin_tag_libraries_complete(app_configs=None)
        assert check_ids(messages) == ["next.apps.W002"] * (len(_BUILTIN_MODULES) - 1)
        assert all(isinstance(m, DjangoWarning) for m in messages)
        objs = {m.obj for m in messages}
        assert "next.templatetags.forms" not in objs
        assert "next.templatetags.partial" in objs

    def test_discovery_skips_packages_and_modules_without_library(self) -> None:
        infos = [
            pkgutil.ModuleInfo(None, "nested", ispkg=True),
            pkgutil.ModuleInfo(None, "plain", ispkg=False),
        ]
        with (
            patch.object(checks.pkgutil, "iter_modules", return_value=infos),
            patch.object(
                checks, "import_module", return_value=SimpleNamespace()
            ) as importer,
        ):
            assert checks._iter_tag_library_modules() == []
        importer.assert_called_once_with("next.templatetags.plain")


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
            SILENCED_SYSTEM_CHECKS=["next.apps.W001", "next.transactions.W002"]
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

    @pytest.mark.parametrize("check_id", ["next.apps.W001", "shop.E001"])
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
