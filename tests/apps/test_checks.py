from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest
from django.conf import settings
from django.core.checks import ERROR, WARNING, Warning as DjangoWarning
from django.test import override_settings

from next.apps.checks import (
    check_csrf_header_name,
    check_csrf_token_state,
    check_shared_cache_guard,
    check_silenced_checks_known,
    check_templates_backend,
    check_templates_loaders,
)
from next.apps.codes import W_APPS_SILENCED_CHECK_UNKNOWN
from next.checks import CheckCode
from next.csrf import token_contract
from next.middleware import SharedCacheGuardMiddleware
from tests.support import check_ids, routed, write_page


if TYPE_CHECKING:
    from pathlib import Path

    from django.http import HttpRequest


_DJANGO_BACKEND = "django.template.backends.django.DjangoTemplates"
_NEXT_BACKEND = "next.templates.NextTemplates"
_STRINGS_BACKEND = "django.template.backends.dummy.TemplateStrings"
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


GUARD = "next.middleware.SharedCacheGuardMiddleware"
UPDATE_CACHE = "django.middleware.cache.UpdateCacheMiddleware"
COMBINED_CACHE = "django.middleware.cache.CacheMiddleware"
SECURITY = "django.middleware.security.SecurityMiddleware"
SESSIONS = "django.contrib.sessions.middleware.SessionMiddleware"


class ProjectGuard(SharedCacheGuardMiddleware):
    """A project subclass of the shared cache guard."""


def _pages(tmp_path: Path, *sources: str) -> Path:
    root = tmp_path / "pages"
    root.mkdir()
    for index, source in enumerate(sources):
        write_page(root, f"p{index}", "template = 'x'\n" + source)
    return root


class TestSharedCacheGuard:
    """A page that declares a shared cache needs the guard on the last seam."""

    @pytest.mark.parametrize(
        "middleware",
        [
            [GUARD, SECURITY, SESSIONS],
            [UPDATE_CACHE, GUARD, SESSIONS],
            [COMBINED_CACHE, GUARD, SESSIONS],
            [f"{__name__}.ProjectGuard", SESSIONS],
        ],
        ids=["first", "below_update_cache", "below_the_combined_cache", "subclass"],
    )
    def test_the_guard_on_the_last_seam_is_silent(self, tmp_path, middleware) -> None:
        with (
            routed(_pages(tmp_path, "cache = 60\n")),
            override_settings(MIDDLEWARE=middleware),
        ):
            assert check_shared_cache_guard(app_configs=None) == []

    @pytest.mark.parametrize(
        "middleware", [[SESSIONS], [SESSIONS, GUARD], [GUARD, UPDATE_CACHE]]
    )
    def test_a_site_that_shares_no_page_needs_none(self, tmp_path, middleware) -> None:
        with (
            routed(_pages(tmp_path, "cache = {'max_age': 60}\n", "")),
            override_settings(MIDDLEWARE=middleware),
        ):
            assert check_shared_cache_guard(app_configs=None) == []

    @pytest.mark.parametrize(
        "source",
        ["cache = 60\n", "def cache():\n    return None\n"],
        ids=["static", "callable"],
    )
    def test_a_missing_guard_is_an_error(self, tmp_path, source) -> None:
        root = _pages(tmp_path, source, source)
        with routed(root), override_settings(MIDDLEWARE=[SECURITY, SESSIONS]):
            [error] = check_shared_cache_guard(app_configs=None)
        assert (error.id, error.level) == ("next.apps.E001", ERROR)
        assert error.msg.startswith("2 routed pages declare a cache a CDN may hold")
        assert str(root / "p0" / "page.py") in error.msg
        assert f"does not list {GUARD}" in error.msg
        assert error.hint.startswith(f"List {GUARD} first")
        assert error.obj is settings

    def test_a_middleware_above_the_guard_is_an_error(self, tmp_path) -> None:
        with (
            routed(_pages(tmp_path, "cache = 60\n")),
            override_settings(MIDDLEWARE=[UPDATE_CACHE, SECURITY, SESSIONS, GUARD]),
        ):
            [error] = check_shared_cache_guard(app_configs=None)
        assert (error.id, error.level) == ("next.apps.E002", ERROR)
        assert f"lists {SECURITY}, {SESSIONS} above it" in error.msg
        assert UPDATE_CACHE not in error.msg
        assert error.hint.startswith(f"List {GUARD} first")

    def test_the_django_cache_below_the_guard_is_an_error(self, tmp_path) -> None:
        with (
            routed(_pages(tmp_path, "cache = 60\n")),
            override_settings(MIDDLEWARE=[GUARD, SESSIONS, UPDATE_CACHE]),
        ):
            [error] = check_shared_cache_guard(app_configs=None)
        assert error.id == "next.apps.E002"
        assert f"lists {UPDATE_CACHE} below it" in error.msg
        assert "above it" not in error.msg

    def test_both_misplacements_are_named_in_one_error(self, tmp_path) -> None:
        with (
            routed(_pages(tmp_path, "cache = 60\n")),
            override_settings(MIDDLEWARE=[SESSIONS, GUARD, UPDATE_CACHE]),
        ):
            [error] = check_shared_cache_guard(app_configs=None)
        assert f"lists {SESSIONS} above it" in error.msg
        assert f" and {UPDATE_CACHE} below it" in error.msg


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
