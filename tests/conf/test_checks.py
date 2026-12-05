from __future__ import annotations

import pytest
from django.conf import settings
from django.core.checks import run_checks
from django.test import override_settings

from next.checks import NEXT
from next.conf.checks import (
    _KEY_TYPES,
    check_boundaries_settings,
    check_next_framework_value_types,
)
from next.conf.settings import NextFrameworkSettings
from next.forms.checks import (
    check_form_action_backends_configuration,
    check_form_anchor_files,
    check_form_wizard_backend,
)
from next.partial.checks import check_partial_backends_is_a_list
from next.static.checks import check_js_context_serializer
from tests.support.checks import written


VALID_TYPED_VALUES: dict[str, object] = {
    "PAGE_BACKENDS": [],
    "COMPONENT_BACKENDS": [],
    "STATIC_BACKENDS": [],
    "TEMPLATE_LOADERS": [],
    "URL_NAME_TEMPLATE": "page_{name}",
    "URL_RESOLVER": "next.urls.TrieURLResolver",
    "DEPENDENCY_RESOLVER": "next.deps.DependencyResolver",
    "DEV_SERVER": "next.server.asgi.UvicornServer",
    "COMPONENT_TEMPLATE_LOADER": "next.components.CachedComponentTemplateLoader",
    "CSRF_DELIVERY": "auto",
    "NEXT_JS_OPTIONS": {},
    "METADATA": {},
    "REALTIME": {},
    "SITE": {},
    "SEO": {},
    "CONSENT": {},
    "TRANSACTIONS": {},
    "BOUNDARIES": {},
    "LOADER": {},
    "DEFER": {},
    "COMPRESSION": {},
    "ROUTER": {},
    "STATIC_VERSION": "2026.9.19",
}


class TestValueTypeErrors:
    """`check_next_framework_value_types` reports mistyped keys as next.conf.E002."""

    def test_key_types_map_covers_exactly_the_typed_keys(self) -> None:
        assert set(_KEY_TYPES) == set(VALID_TYPED_VALUES)

    @pytest.mark.parametrize(
        ("key", "bad_value"),
        [
            ("PAGE_BACKENDS", "x"),
            ("COMPONENT_BACKENDS", {}),
            ("STATIC_BACKENDS", {}),
            ("TEMPLATE_LOADERS", {}),
            ("URL_NAME_TEMPLATE", []),
            ("URL_RESOLVER", []),
            ("DEPENDENCY_RESOLVER", []),
            ("COMPONENT_TEMPLATE_LOADER", []),
            ("CSRF_DELIVERY", False),
            ("NEXT_JS_OPTIONS", []),
            ("METADATA", []),
            ("SEO", []),
            ("TRANSACTIONS", []),
            ("DEFER", []),
            ("STATIC_VERSION", 42),
        ],
        ids=[
            "list_key_given_str",
            "list_key_given_dict",
            "list_key_given_dict_static",
            "list_key_given_dict_loaders",
            "str_key_given_list",
            "str_key_given_list_resolver",
            "str_key_given_list_deps_resolver",
            "str_key_given_list_template_loader",
            "str_key_given_bool_csrf_delivery",
            "dict_key_given_list",
            "dict_key_given_list_metadata",
            "dict_key_given_list_seo",
            "dict_key_given_list_transactions",
            "dict_key_given_list_defer",
            "optional_str_key_given_int",
        ],
    )
    def test_mistyped_key_yields_error(self, key: str, bad_value: object) -> None:
        with written({key: bad_value}):
            messages = check_next_framework_value_types()
        assert [m.id for m in messages] == ["next.conf.E002"]
        assert f"NEXT_FRAMEWORK[{key!r}]" in messages[0].msg

    def test_an_explicit_none_survives_an_optional_key(self) -> None:
        with override_settings(NEXT_FRAMEWORK={"STATIC_VERSION": None}):
            assert check_next_framework_value_types() == []

    def test_an_explicit_none_on_a_required_key_still_errors(self) -> None:
        with written({"URL_RESOLVER": None}):
            messages = check_next_framework_value_types()
        assert [m.id for m in messages] == ["next.conf.E002"]

    def test_silent_on_valid_map_of_every_typed_key(self) -> None:
        with override_settings(NEXT_FRAMEWORK=dict(VALID_TYPED_VALUES)):
            assert check_next_framework_value_types() == []

    def test_silent_when_setting_is_absent(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delattr(settings, "NEXT_FRAMEWORK")
        assert check_next_framework_value_types() == []

    @pytest.mark.parametrize(
        "next_framework",
        [{}, {"STRICT_CONTEXT": True}],
        ids=["empty_dict", "typed_key_absent"],
    )
    def test_silent_without_typed_keys(self, next_framework: object) -> None:
        with override_settings(NEXT_FRAMEWORK=next_framework):  # type: ignore[arg-type]
            assert check_next_framework_value_types() == []

    def test_non_dict_setting_yields_error(self) -> None:
        with override_settings(NEXT_FRAMEWORK=42):  # type: ignore[arg-type]
            (message,) = check_next_framework_value_types()
        assert message.id == "next.conf.E003"
        assert message.msg == (
            "NEXT_FRAMEWORK must be a dict, got 'int'. The settings layer "
            "ignores a non-dict value entirely and uses the framework "
            "defaults."
        )
        assert message.hint == (
            "Fix the value in settings.NEXT_FRAMEWORK, or silence this check "
            "by adding its id to SILENCED_SYSTEM_CHECKS."
        )


class TestBoolCoercionWarnings:
    """`check_next_framework_value_types` flags non-bool flags as next.conf.W001."""

    @pytest.mark.parametrize("key", sorted(NextFrameworkSettings.BOOL_KEYS))
    def test_non_bool_flag_yields_warning(self, key: str) -> None:
        with override_settings(NEXT_FRAMEWORK={key: "False"}):
            messages = check_next_framework_value_types()
        assert [m.id for m in messages] == ["next.conf.W001"]
        assert f"NEXT_FRAMEWORK[{key!r}]" in messages[0].msg

    @pytest.mark.parametrize("key", sorted(NextFrameworkSettings.BOOL_KEYS))
    @pytest.mark.parametrize("value", [True, False], ids=["true", "false"])
    def test_silent_on_strict_bool(self, key: str, value: object) -> None:
        with override_settings(NEXT_FRAMEWORK={key: value}):
            assert check_next_framework_value_types() == []


class TestKeysWithDedicatedRawChecks:
    """Keys with their own raw checks stay outside the type map and bool branch."""

    DEDICATED_KEYS = frozenset(
        {
            "FORM_WIZARD_BACKEND",
            "FORM_ANCHOR_FILES",
            "FORM_ACTION_BACKENDS",
            "JS_CONTEXT_SERIALIZER",
            "PARTIAL_BACKENDS",
        }
    )

    def test_dedicated_keys_excluded_from_both_branches(self) -> None:
        covered = set(_KEY_TYPES) | NextFrameworkSettings.BOOL_KEYS
        assert not self.DEDICATED_KEYS & covered

    def test_every_default_key_has_exactly_one_owner(self) -> None:
        owners = (
            set(_KEY_TYPES),
            set(NextFrameworkSettings.BOOL_KEYS),
            set(self.DEDICATED_KEYS),
        )
        for key in NextFrameworkSettings.DEFAULTS:
            assert sum(key in owner for owner in owners) == 1, key

    def test_dedicated_checks_still_fire_without_duplicates(self) -> None:
        with written(
            {
                "FORM_WIZARD_BACKEND": "oops",
                "FORM_ANCHOR_FILES": 42,
                "FORM_ACTION_BACKENDS": "oops",
                "JS_CONTEXT_SERIALIZER": 42,
                "PARTIAL_BACKENDS": "oops",
            }
        ):
            assert check_next_framework_value_types() == []
            assert [m.id for m in check_form_wizard_backend()] == ["next.forms.E009"]
            assert [m.id for m in check_form_anchor_files()] == ["next.forms.E010"]
            assert [m.id for m in check_form_action_backends_configuration()] == [
                "next.forms.E002"
            ]
            assert [m.id for m in check_js_context_serializer()] == ["next.static.W003"]
            assert [m.id for m in check_partial_backends_is_a_list()] == [
                "next.partial.E006"
            ]


class TestSilencing:
    """SILENCED_SYSTEM_CHECKS mutes each new code independently."""

    def test_silences_error_code_only(self) -> None:
        with (
            written({"PAGE_BACKENDS": "x", "STRICT_CONTEXT": "False"}),
            override_settings(SILENCED_SYSTEM_CHECKS=["next.conf.E002"]),
        ):
            messages = check_next_framework_value_types()
            silenced = {m.id: m.is_silenced() for m in messages}
        assert silenced == {"next.conf.E002": True, "next.conf.W001": False}

    def test_silences_warning_code_only(self) -> None:
        with (
            written({"PAGE_BACKENDS": "x", "STRICT_CONTEXT": "False"}),
            override_settings(SILENCED_SYSTEM_CHECKS=["next.conf.W001"]),
        ):
            messages = check_next_framework_value_types()
            silenced = {m.id: m.is_silenced() for m in messages}
        assert silenced == {"next.conf.E002": False, "next.conf.W001": True}

    def test_non_dict_setting_is_reported_by_one_check_only(self) -> None:
        """No second area repeats "NEXT_FRAMEWORK is not a dict" under its own id."""
        with override_settings(NEXT_FRAMEWORK=["not a dict"]):  # type: ignore[arg-type]
            messages = run_checks(tags=[NEXT])
        assert [
            m.id for m in messages if m.msg.startswith("NEXT_FRAMEWORK must be")
        ] == ["next.conf.E003"]

    def test_silencing_a_mistyped_key_leaves_the_whole_setting_reported(self) -> None:
        """A project deaf to next.conf.E002 still hears NEXT_FRAMEWORK is ignored."""
        with override_settings(
            NEXT_FRAMEWORK="nonsense",  # type: ignore[arg-type]
            SILENCED_SYSTEM_CHECKS=["next.conf.E002"],
        ):
            (message,) = check_next_framework_value_types()
        assert message.id == "next.conf.E003"
        assert message.is_silenced() is False


class TestMessageWording:
    """Golden message texts stay stable for the documentation phase."""

    def test_error_message_text(self) -> None:
        with written({"PAGE_BACKENDS": "x"}):
            (message,) = check_next_framework_value_types()
        assert message.msg == (
            "NEXT_FRAMEWORK['PAGE_BACKENDS'] must be a list, got 'str'. "
            "The settings keep its default and every request raises "
            "ImproperlyConfigured until it is fixed."
        )
        assert message.hint == (
            "Fix the value in settings.NEXT_FRAMEWORK, or silence this check "
            "by adding its id to SILENCED_SYSTEM_CHECKS."
        )

    def test_warning_message_text(self) -> None:
        with override_settings(NEXT_FRAMEWORK={"STRICT_CONTEXT": "False"}):
            (message,) = check_next_framework_value_types()
        assert message.msg == (
            "NEXT_FRAMEWORK['STRICT_CONTEXT'] should be a bool, got 'str'. "
            "The bool() coercion turns falsy-looking strings such as 'False' "
            "into True."
        )
        assert message.hint == (
            "Fix the value in settings.NEXT_FRAMEWORK, or silence this check "
            "by adding its id to SILENCED_SYSTEM_CHECKS."
        )


class TestBoundariesShape:
    """`check_boundaries_settings` reports `BOUNDARIES` misfits."""

    def test_silent_without_the_setting(self) -> None:
        with written(None):
            assert check_boundaries_settings() == []

    def test_silent_for_a_usable_scope(self) -> None:
        with written({"BOUNDARIES": {"RAISE": True}}):
            assert check_boundaries_settings() == []

    def test_a_scope_that_is_no_dict_is_left_to_the_shape_check(self) -> None:
        with written({"BOUNDARIES": "loud"}):
            assert check_boundaries_settings() == []

    def test_unknown_keys_and_misfits_are_named(self) -> None:
        with written({"BOUNDARIES": {"ERRORS": {}, "KINDS": "brief"}}):
            unknown, misfit = check_boundaries_settings()
        assert unknown.id == "next.conf.E001"
        assert unknown.msg.startswith(
            "NEXT_FRAMEWORK['BOUNDARIES'] has unknown keys 'ERRORS'."
        )
        assert misfit.id == "next.conf.E002"
        assert misfit.msg.startswith(
            "NEXT_FRAMEWORK['BOUNDARIES']['KINDS'] must be 'detailed' or 'opaque'"
        )

    @pytest.mark.parametrize(
        ("path", "problem"),
        [("nowhere.report", "does not import"), ("next.checks.NEXT", "no callable")],
    )
    def test_a_reporter_that_names_no_callable_is_an_error(self, path, problem) -> None:
        with written({"BOUNDARIES": {"REPORTER": path}}):
            (message,) = check_boundaries_settings()
        assert message.id == "next.conf.E004"
        assert message.msg.startswith(
            f"NEXT_FRAMEWORK['BOUNDARIES']['REPORTER'] {path!r}"
        )
        assert problem in message.msg

    def test_a_reporter_that_names_a_callable_is_silent(self) -> None:
        with written({"BOUNDARIES": {"REPORTER": "builtins.print"}}):
            assert check_boundaries_settings() == []
