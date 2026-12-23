from __future__ import annotations

import pytest
from django.conf import settings
from django.core.checks import run_checks
from django.test import override_settings

from next.assets.checks import check_js_context_serializer
from next.checks import NEXT
from next.conf.checks import (
    _TYPED_KEYS,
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
from tests.support.checks import written


VALID_TYPED_VALUES: dict[str, object] = {
    "PAGE_BACKENDS": [],
    "COMPONENT_BACKENDS": [],
    "ASSET_BACKENDS": [],
    "TEMPLATE_LOADERS": [],
    "URLCONFS": ["next.urls"],
    "URL_NAME_TEMPLATE": "page_{name}",
    "URL_RESOLVER": "next.urls.TrieURLResolver",
    "ROUTE_VISIBILITY": "next.urls.PageRuleVisibility",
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
    "BRIDGE": {},
    "DEFER": {},
    "COMPRESSION": {},
    "ROUTER": {},
    "FORM_IDEMPOTENCY": {},
    "ASSET_VERSION": "2026.9.19",
    "STRICT_CONTEXT": True,
    "STRICT_LOADING": False,
    "LOGIN_REQUIRED": False,
    "LAZY_COMPONENT_MODULES": True,
    "FORM_AUTODISCOVER": True,
    "ASSET_DISCOVERY_CACHE": True,
    "CSP_NONCE": False,
}


class TestValueTypeErrors:
    """`check_next_framework_value_types` reports mistyped keys as next.conf.E005."""

    def test_the_typed_keys_are_exactly_the_keys_without_a_check_of_their_own(
        self,
    ) -> None:
        assert set(_TYPED_KEYS) == set(VALID_TYPED_VALUES)

    @pytest.mark.parametrize(
        ("key", "bad_value"),
        [
            ("PAGE_BACKENDS", "x"),
            ("COMPONENT_BACKENDS", {}),
            ("ASSET_BACKENDS", {}),
            ("TEMPLATE_LOADERS", {}),
            ("URLCONFS", "next.urls"),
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
            ("ASSET_VERSION", 42),
            ("STRICT_CONTEXT", "no"),
            ("LOGIN_REQUIRED", 1),
        ],
        ids=[
            "list_key_given_str",
            "list_key_given_dict",
            "list_key_given_dict_static",
            "list_key_given_dict_loaders",
            "path_list_key_given_str",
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
            "bool_key_given_str",
            "bool_key_given_int",
        ],
    )
    def test_mistyped_key_yields_error(self, key: str, bad_value: object) -> None:
        with written({key: bad_value}):
            messages = check_next_framework_value_types()
        assert [m.id for m in messages] == ["next.conf.E005"]
        assert f"NEXT_FRAMEWORK[{key!r}]" in messages[0].msg

    @pytest.mark.parametrize(
        "key", sorted(_TYPED_KEYS & NextFrameworkSettings.LIST_KEYS)
    )
    def test_a_tuple_stands_for_a_list(self, key: str) -> None:
        with written({key: ()}):
            assert check_next_framework_value_types() == []

    def test_an_explicit_none_survives_an_optional_key(self) -> None:
        with override_settings(NEXT_FRAMEWORK={"ASSET_VERSION": None}):
            assert check_next_framework_value_types() == []

    def test_an_explicit_none_on_a_required_key_still_errors(self) -> None:
        with written({"URL_RESOLVER": None}):
            messages = check_next_framework_value_types()
        assert [m.id for m in messages] == ["next.conf.E005"]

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
        assert message.id == "next.conf.E006"
        assert message.msg == (
            "NEXT_FRAMEWORK must be a dict, got 'int'. The settings keep the "
            "framework defaults and every page and action request raises "
            "ImproperlyConfigured until it is fixed."
        )
        assert message.hint == (
            "Fix the value in settings.NEXT_FRAMEWORK, or silence this check "
            "by adding its id to SILENCED_SYSTEM_CHECKS."
        )


class TestBoolFlags:
    """A bool key takes a bool alone, any other value is next.conf.E005."""

    @pytest.mark.parametrize("key", sorted(NextFrameworkSettings.BOOL_KEYS))
    @pytest.mark.parametrize("value", ["False", 0, None], ids=["str", "int", "none"])
    def test_a_non_bool_flag_is_an_error(self, key: str, value: object) -> None:
        with written({key: value}):
            messages = check_next_framework_value_types()
        assert [m.id for m in messages] == ["next.conf.E005"]
        assert f"NEXT_FRAMEWORK[{key!r}] must be a bool" in messages[0].msg

    @pytest.mark.parametrize("key", sorted(NextFrameworkSettings.BOOL_KEYS))
    @pytest.mark.parametrize("value", [True, False], ids=["true", "false"])
    def test_silent_on_strict_bool(self, key: str, value: object) -> None:
        with override_settings(NEXT_FRAMEWORK={key: value}):
            assert check_next_framework_value_types() == []


class TestKeysWithDedicatedRawChecks:
    """Keys with their own raw checks stay outside the typed keys."""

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
        assert not self.DEDICATED_KEYS & _TYPED_KEYS

    def test_every_default_key_has_exactly_one_owner(self) -> None:
        owners = (_TYPED_KEYS, self.DEDICATED_KEYS)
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
            assert [m.id for m in check_form_anchor_files()] == ["next.forms.E029"]
            assert [m.id for m in check_form_action_backends_configuration()] == [
                "next.forms.E028"
            ]
            assert [m.id for m in check_js_context_serializer()] == ["next.assets.W003"]
            assert [m.id for m in check_partial_backends_is_a_list()] == [
                "next.partial.E020"
            ]


class TestSilencing:
    """SILENCED_SYSTEM_CHECKS mutes each new code independently."""

    def test_a_non_bool_flag_is_silenced_with_every_mistyped_value(self) -> None:
        with (
            written({"PAGE_BACKENDS": "x", "STRICT_CONTEXT": "False"}),
            override_settings(SILENCED_SYSTEM_CHECKS=["next.conf.E005"]),
        ):
            messages = check_next_framework_value_types()
            silenced = [(m.id, m.is_silenced()) for m in messages]
        assert silenced == [("next.conf.E005", True)] * 2

    def test_non_dict_setting_is_reported_by_one_check_only(self) -> None:
        """No second area repeats "NEXT_FRAMEWORK is not a dict" under its own id."""
        with override_settings(NEXT_FRAMEWORK=["not a dict"]):  # type: ignore[arg-type]
            messages = run_checks(tags=[NEXT])
        assert [
            m.id for m in messages if m.msg.startswith("NEXT_FRAMEWORK must be")
        ] == ["next.conf.E006"]

    def test_silencing_a_mistyped_key_leaves_the_whole_setting_reported(self) -> None:
        """A project deaf to next.conf.E005 still hears NEXT_FRAMEWORK is ignored."""
        with override_settings(
            NEXT_FRAMEWORK="nonsense",  # type: ignore[arg-type]
            SILENCED_SYSTEM_CHECKS=["next.conf.E005"],
        ):
            (message,) = check_next_framework_value_types()
        assert message.id == "next.conf.E006"
        assert message.is_silenced() is False


class TestMessageWording:
    """Golden message texts stay stable for the documentation phase."""

    @pytest.mark.parametrize(
        ("written_settings", "sentence"),
        [
            pytest.param(
                {"PAGE_BACKENDS": "x"},
                "NEXT_FRAMEWORK['PAGE_BACKENDS'] must be a list or a tuple, got 'str'.",
                id="list",
            ),
            pytest.param(
                {"STRICT_CONTEXT": "False"},
                "NEXT_FRAMEWORK['STRICT_CONTEXT'] must be a bool, got 'str'.",
                id="bool",
            ),
            pytest.param(
                {"URLCONFS": ["next.urls", 5]},
                "NEXT_FRAMEWORK['URLCONFS'][1] must be a dotted path, got 5.",
                id="path-in-a-list",
            ),
        ],
    )
    def test_error_message_text(
        self, written_settings: dict[str, object], sentence: str
    ) -> None:
        with written(written_settings):
            (message,) = check_next_framework_value_types()
        assert message.id == "next.conf.E005"
        assert message.msg == (
            f"{sentence} The settings keep its default and every page and action "
            "request raises ImproperlyConfigured until it is fixed."
        )
        assert message.hint == (
            "Fix the value in settings.NEXT_FRAMEWORK, or silence this check "
            "by adding its id to SILENCED_SYSTEM_CHECKS."
        )

    @pytest.mark.parametrize(
        "listed", ["sub_urls", [""], [1]], ids=["string", "empty", "number"]
    )
    def test_a_mistyped_urlconfs_draws_one_report(self, listed) -> None:
        with written({"URLCONFS": listed}):
            messages = run_checks(tags=[NEXT])

        assert [message.id for message in messages if "URLCONFS" in message.msg] == [
            "next.conf.E005"
        ]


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
        assert misfit.id == "next.conf.E005"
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
