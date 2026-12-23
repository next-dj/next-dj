from __future__ import annotations

import copy
import subprocess
import sys
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

import pytest
from django.test import override_settings
from django.utils.functional import Promise
from django.utils.translation import gettext_lazy
from pytest_lazy_fixtures import lf

from next.conf import DEFAULTS as PUBLIC_DEFAULTS, next_framework_settings
from next.conf.frozen import FrozenDict, FrozenList
from next.conf.merge import (
    BOOL_KEYS,
    DICT_KEYS,
    FROZEN_DEFAULTS,
    LIST_KEYS,
    OPTIONAL_STR_KEYS,
    PATH_LIST_KEYS,
    STR_KEYS,
    UNSET,
    WARNED_KEYS,
    accepted_value,
    merge_user_settings,
    mistyped,
)
from next.conf.settings import NextFrameworkSettings
from tests.django_setup import PROJECT_ROOT


if TYPE_CHECKING:
    from collections.abc import Mapping


DEFAULTS: Mapping[str, Any] = NextFrameworkSettings.DEFAULTS

KEY_CLASSES = (LIST_KEYS, DICT_KEYS, STR_KEYS, OPTIONAL_STR_KEYS, BOOL_KEYS)


class TestKeyClasses:
    """Every declared default belongs to exactly one shape class."""

    @pytest.mark.parametrize("key", sorted(DEFAULTS))
    def test_each_default_key_has_one_shape(self, key: str) -> None:
        assert sum(key in shape for shape in KEY_CLASSES) == 1

    def test_no_shape_names_an_undeclared_key(self) -> None:
        named = set[str]().union(*KEY_CLASSES)
        assert named <= set(DEFAULTS)


class TestAcceptedValue:
    """`accepted_value` answers the merged value or `UNSET` per key shape."""

    @pytest.mark.parametrize(
        ("key", "raw"),
        [
            pytest.param("URL_RESOLVER", "myapp.Resolver", id="str"),
            pytest.param("PAGE_BACKENDS", [{"BACKEND": "myapp.Router"}], id="list"),
            pytest.param("NEXT_JS_OPTIONS", {"policy": "disabled"}, id="dict"),
            pytest.param("METADATA", {"CANONICAL_QUERY": ["page"]}, id="metadata_dict"),
            pytest.param("SITE", {"URL": "https://acme.example"}, id="site_dict"),
            pytest.param("JS_CONTEXT_SERIALIZER", "myapp.dumps", id="optional_str"),
            pytest.param("JS_CONTEXT_SERIALIZER", None, id="optional_none"),
            pytest.param("CSP_NONCE", False, id="nonce_off"),
        ],
    )
    def test_usable_value_is_taken(self, key: str, raw: object) -> None:
        assert accepted_value(key, raw) == raw

    @pytest.mark.parametrize(
        ("key", "raw"),
        [
            pytest.param("URL_RESOLVER", 42, id="str"),
            pytest.param("PAGE_BACKENDS", "myapp.Router", id="list"),
            pytest.param("NEXT_JS_OPTIONS", [], id="dict"),
            pytest.param("METADATA", [], id="metadata_list"),
            pytest.param("SITE", "https://acme.example", id="site_str"),
            pytest.param("JS_CONTEXT_SERIALIZER", 42, id="optional_str"),
            pytest.param("URLCONFS", "site.urls", id="path_list_str"),
            pytest.param("URLCONFS", ["site.urls", 5], id="path_list_item"),
            pytest.param("URLCONFS", ["site.urls", ""], id="path_list_empty_item"),
        ],
    )
    def test_unusable_type_is_unset(self, key: str, raw: object) -> None:
        assert accepted_value(key, raw) is UNSET

    @pytest.mark.parametrize("raw", ["False", 0, 1, [], None], ids=str)
    def test_bool_key_takes_a_bool_alone(self, raw: object) -> None:
        assert accepted_value("STRICT_LOADING", raw) is UNSET

    @pytest.mark.parametrize("key", sorted(LIST_KEYS))
    def test_a_tuple_merges_as_a_frozen_list(self, key: str) -> None:
        item = "site.urls" if key in PATH_LIST_KEYS else {"BACKEND": "myapp.Router"}
        merged = accepted_value(key, (item,))
        assert type(merged) is FrozenList
        assert merged == [item]

    def test_metadata_defaults_freeze_with_their_lazy_text_intact(self) -> None:
        """A `gettext_lazy` proxy deep-copies to itself, so the freeze keeps it lazy."""
        site_name = gettext_lazy("Yes")
        merged = accepted_value("METADATA", {"DEFAULTS": {"site_name": site_name}})
        assert isinstance(merged, FrozenDict)
        assert isinstance(merged["DEFAULTS"], FrozenDict)
        assert isinstance(merged["DEFAULTS"]["site_name"], Promise)

    def test_key_outside_every_shape_is_unset(self) -> None:
        """A key no shape class names merges to nothing."""
        assert accepted_value("THIRD_PARTY_KEY", "value") is UNSET


@pytest.mark.parametrize(
    "settings_obj",
    [lf("fresh_next_framework_settings"), next_framework_settings],
    ids=["isolated", "global"],
)
class TestMergeUserSettings:
    """The merge lays usable user values over frozen defaults, one level deep.

    The isolated instance and the singleton both walk this matrix.
    """

    @pytest.mark.parametrize("user", [None, {}], ids=["none", "empty"])
    def test_no_user_mapping_yields_the_defaults(
        self, settings_obj, user: dict[str, Any] | None
    ) -> None:
        merged = merge_user_settings(settings_obj.DEFAULTS, user)
        assert merged == DEFAULTS
        assert merged["PAGE_BACKENDS"] is not DEFAULTS["PAGE_BACKENDS"]

    def test_defaults_reach_the_caller_frozen(self, settings_obj) -> None:
        merged = merge_user_settings(settings_obj.DEFAULTS, None)
        assert isinstance(merged["PAGE_BACKENDS"], FrozenList)
        assert isinstance(merged["PAGE_BACKENDS"][0], FrozenDict)

    def test_a_key_outside_defaults_is_ignored(self, settings_obj) -> None:
        merged = merge_user_settings(settings_obj.DEFAULTS, {"MADE_UP": 1})
        assert "MADE_UP" not in merged

    def test_a_usable_value_replaces_the_default(self, settings_obj) -> None:
        with override_settings(NEXT_FRAMEWORK={"URL_NAME_TEMPLATE": "route_{name}"}):
            settings_obj.reload()
            assert settings_obj.URL_NAME_TEMPLATE == "route_{name}"

    def test_none_stands_where_the_default_is_none(self, settings_obj) -> None:
        merged = merge_user_settings(settings_obj.DEFAULTS, {"FORM_ANCHOR_FILES": None})
        assert merged["FORM_ANCHOR_FILES"] is None

    @pytest.mark.parametrize(
        ("key", "value", "problem"),
        [
            ("URL_NAME_TEMPLATE", 42, " must be a str, got 'int'."),
            ("PAGE_BACKENDS", "x", " must be a list or a tuple, got 'str'."),
            ("STRICT_LOADING", "no", " must be a bool, got 'str'."),
            ("DEFER", [], " must be a dict, got 'list'."),
            ("ASSET_VERSION", 3, " must be a str or None, got 'int'."),
            ("URLCONFS", "site.urls", " must be a list or a tuple, got 'str'."),
            ("URLCONFS", ["site.urls", 5], "[1] must be a dotted path, got 5."),
            ("URLCONFS", ("", None), "[0] must be a dotted path, got ''."),
        ],
    )
    def test_an_unusable_value_keeps_the_default_and_is_named_mistyped(
        self, settings_obj, key: str, value: object, problem: str
    ) -> None:
        merged = merge_user_settings(settings_obj.DEFAULTS, {key: value})
        assert merged[key] == FROZEN_DEFAULTS[key]
        assert mistyped(settings_obj.DEFAULTS, {key: value}) == {
            key: f"NEXT_FRAMEWORK[{key!r}]{problem}"
        }

    def test_a_warned_key_is_never_named_mistyped(self, settings_obj) -> None:
        user = dict.fromkeys(WARNED_KEYS, 3)
        assert mistyped(settings_obj.DEFAULTS, user) == {}

    def test_usable_values_and_no_settings_name_nothing(self, settings_obj) -> None:
        assert mistyped(settings_obj.DEFAULTS, None) == {}
        assert mistyped(settings_obj.DEFAULTS, {"ASSET_VERSION": None}) == {}

    def test_a_reload_drops_the_merged_view_of_the_previous_settings(
        self, settings_obj
    ) -> None:
        """The merge runs once per reload, and both objects cache it their own way."""
        with override_settings(NEXT_FRAMEWORK={"URL_NAME_TEMPLATE": "route_{name}"}):
            settings_obj.reload()
            assert settings_obj.URL_NAME_TEMPLATE == "route_{name}"
        settings_obj.reload()
        assert DEFAULTS["URL_NAME_TEMPLATE"] == settings_obj.URL_NAME_TEMPLATE


class TestReplacementIsWhole:
    """A user value is never blended with the default value for its key."""

    @pytest.mark.parametrize(
        ("key", "user_value"),
        [
            pytest.param(
                "FORM_WIZARD_BACKEND", {"OPTIONS": {"TIMEOUT": 60}}, id="wizard_backend"
            ),
            pytest.param("NEXT_JS_OPTIONS", {"policy": "disabled"}, id="js_options"),
            pytest.param(
                "PAGE_BACKENDS", [{"BACKEND": "myapp.Router"}], id="page_backends"
            ),
        ],
    )
    def test_partial_override_drops_the_default_sub_keys(
        self, key: str, user_value: object
    ) -> None:
        merged = merge_user_settings(DEFAULTS, {key: user_value})
        assert merged[key] == user_value

    def test_wizard_backend_keeps_no_default_backend_path(self) -> None:
        """A user `FORM_WIZARD_BACKEND` replaces the default whole, `BACKEND` included."""
        merged = merge_user_settings(
            DEFAULTS, {"FORM_WIZARD_BACKEND": {"OPTIONS": {"TIMEOUT": 60}}}
        )
        assert "BACKEND" not in merged["FORM_WIZARD_BACKEND"]


class TestDefaultsFrozenOnce:
    """The framework defaults are frozen on import and every merge copies the result."""

    def test_the_defaults_still_match_their_import_time_freeze(self) -> None:
        """Nothing that ran since the import, the whole suite included, edits them."""
        assert dict(FROZEN_DEFAULTS) == DEFAULTS
        assert FROZEN_DEFAULTS.keys() == DEFAULTS.keys()

    def test_the_frozen_defaults_are_a_read_only_view(self) -> None:
        assert isinstance(FROZEN_DEFAULTS, MappingProxyType)

    def test_the_framework_defaults_reuse_the_frozen_values(self) -> None:
        merged = merge_user_settings(DEFAULTS, None)
        assert merged["PAGE_BACKENDS"] is FROZEN_DEFAULTS["PAGE_BACKENDS"]

    def test_the_merged_mapping_is_a_copy(self) -> None:
        merged = merge_user_settings(DEFAULTS, {"URL_NAME_TEMPLATE": "route_{name}"})
        merged["MADE_UP"] = 1
        assert "MADE_UP" not in FROZEN_DEFAULTS
        assert FROZEN_DEFAULTS["URL_NAME_TEMPLATE"] == DEFAULTS["URL_NAME_TEMPLATE"]

    def test_another_defaults_mapping_freezes_per_merge(self) -> None:
        own = copy.deepcopy(dict(DEFAULTS))
        own["PAGE_BACKENDS"] = [{"BACKEND": "own.Backend"}]
        merged = merge_user_settings(own, None)
        assert isinstance(merged["PAGE_BACKENDS"], FrozenList)
        assert merged["PAGE_BACKENDS"] == [{"BACKEND": "own.Backend"}]
        assert merged["PAGE_BACKENDS"] is not own["PAGE_BACKENDS"]


class TestDefaultsReadOnly:
    """`DEFAULTS` refuses every change after import, a new key included."""

    def test_the_settings_view_and_the_package_share_one_read_only_mapping(
        self,
    ) -> None:
        assert DEFAULTS is PUBLIC_DEFAULTS
        assert isinstance(DEFAULTS, MappingProxyType)

    @pytest.mark.parametrize(
        "mutate",
        [
            lambda defaults: defaults.__setitem__("THIRD_PARTY", {}),
            lambda defaults: defaults.__setitem__("STRICT_LOADING", True),
            lambda defaults: defaults.__delitem__("STRICT_LOADING"),
            lambda defaults: defaults.update({"THIRD_PARTY": {}}),
            lambda defaults: defaults.setdefault("THIRD_PARTY", {}),
        ],
        ids=["add", "replace", "delete", "update", "setdefault"],
    )
    def test_a_mutation_raises_and_leaves_the_keys_alone(self, mutate) -> None:
        keys = set(DEFAULTS)
        with pytest.raises((TypeError, AttributeError)):
            mutate(DEFAULTS)
        assert set(DEFAULTS) == keys
        assert "THIRD_PARTY" not in DEFAULTS


class TestSentinelHome:
    """The configuration layer defines the sentinel and imports no area helper."""

    def test_the_merge_imports_no_framework_helper(self) -> None:
        completed = subprocess.run(
            [
                sys.executable,
                "-c",
                (
                    "import sys\n"
                    "from django.conf import settings\n"
                    "from tests.django_setup import build_test_settings\n"
                    "settings.configure(**build_test_settings())\n"
                    "import next.conf.merge\n"
                    "print('next.utils' in sys.modules)\n"
                ),
            ],
            cwd=PROJECT_ROOT,
            capture_output=True,
            text=True,
            check=True,
        )
        assert completed.stdout.strip() == "False"
