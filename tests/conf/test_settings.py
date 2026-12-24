from __future__ import annotations

import json
import threading
from http import HTTPStatus
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
from django.core.exceptions import ImproperlyConfigured
from django.core.signals import got_request_exception, request_finished
from django.test import Client, override_settings
from django.test.client import ClientHandler

from next.components.checks import check_next_components_configuration
from next.conf import NextFrameworkSettings, next_framework_settings
from next.conf.checks import check_next_framework_unknown_top_level_keys
from next.conf.merge import merge_user_settings, mistyped
from next.conf.settings import refuse_mistyped
from next.errors import SettingShapeError
from next.testing import capture_signals, override_next_settings
from next.urls.checks import check_next_pages_configuration
from tests.support.checks import written
from tests.support.streams import Tag


if TYPE_CHECKING:
    from django.http import HttpRequest
    from django.http.response import HttpResponseBase


class _OwnedHandler(ClientHandler):
    """Name itself as the sender of the `request_finished` its responses send."""

    def get_response(self, request: HttpRequest) -> HttpResponseBase:
        response = super().get_response(request)
        response._handler_class = type(self)
        return response


class TestNextFrameworkSettingsDjangoIntegration:
    """Global next_framework_settings with override_settings(NEXT_FRAMEWORK=...)."""

    @pytest.mark.parametrize("next_framework", [{}, 42], ids=["empty_dict", "non_dict"])
    def test_falls_back_to_default_page_backend(self, next_framework: object) -> None:
        """Empty or invalid NEXT_FRAMEWORK keeps the default file page backend."""
        with override_settings(NEXT_FRAMEWORK=next_framework):  # type: ignore[arg-type]
            assert next_framework_settings.PAGE_BACKENDS[0]["BACKEND"] == (
                "next.urls.FilePageBackend"
            )

    def test_default_page_routers_replaces_default_list_entirely(self) -> None:
        """Providing PAGE_BACKENDS replaces the default list."""
        custom = [
            {
                "BACKEND": "next.urls.FilePageBackend",
                "PAGES_DIR": "custom_pages",
                "APP_DIRS": False,
                "DIRS": [],
                "OPTIONS": {},
            }
        ]
        with override_settings(NEXT_FRAMEWORK={"PAGE_BACKENDS": custom}):
            assert custom == next_framework_settings.PAGE_BACKENDS
            assert (
                next_framework_settings.PAGE_BACKENDS[0]["PAGES_DIR"] == "custom_pages"
            )

    def test_components_only_merge_leaves_routers_default(self) -> None:
        """Overriding only COMPONENT_BACKENDS leaves page routers as defaults."""
        with override_settings(
            NEXT_FRAMEWORK={
                "COMPONENT_BACKENDS": [
                    {
                        "BACKEND": "next.components.FileComponentsBackend",
                        "DIRS": ["/tmp/x"],
                        "COMPONENTS_DIR": "_components",
                    }
                ]
            }
        ):
            assert next_framework_settings.PAGE_BACKENDS[0]["PAGES_DIR"] == "pages"
            assert next_framework_settings.COMPONENT_BACKENDS[0]["DIRS"] == ["/tmp/x"]

    @pytest.mark.parametrize(
        "bad_attr",
        ["NOT_A_KEY", "FOO", "PAGES", ""],
        ids=["unknown_upper", "unknown_short", "old_key_name", "empty_string"],
    )
    def test_unknown_attribute_raises(self, bad_attr: str) -> None:
        """Only top level keys from DEFAULTS are valid attributes."""
        with pytest.raises(AttributeError, match="Invalid Next framework setting"):
            getattr(next_framework_settings, bad_attr)

    def test_only_url_name_template_overridden(self) -> None:
        """Setting only URL_NAME_TEMPLATE keeps default page backends."""
        with override_settings(NEXT_FRAMEWORK={"URL_NAME_TEMPLATE": "view_{name}"}):
            assert next_framework_settings.URL_NAME_TEMPLATE == "view_{name}"
            assert (
                NextFrameworkSettings.DEFAULTS["PAGE_BACKENDS"]
                == next_framework_settings.PAGE_BACKENDS
            )

    @pytest.mark.parametrize(
        ("next_framework", "setting_name"),
        [
            ({"PAGE_BACKENDS": "invalid"}, "PAGE_BACKENDS"),
            ({"URL_NAME_TEMPLATE": 123}, "URL_NAME_TEMPLATE"),
        ],
        ids=["invalid_routers_type", "invalid_url_name_template"],
    )
    def test_a_mistyped_key_keeps_its_default_and_is_named(
        self, next_framework: dict[str, Any], setting_name: str
    ) -> None:
        held = NextFrameworkSettings()
        with written(next_framework):
            assert getattr(held, setting_name) == held.DEFAULTS[setting_name]
            (problem,) = held.mistyped()
        assert problem.startswith(f"NEXT_FRAMEWORK[{setting_name!r}] must be")

    def test_a_mistyped_key_is_refused(self) -> None:
        with override_settings(NEXT_FRAMEWORK={"ASSET_VERSION": 5}):
            for _ in range(2):
                with pytest.raises(SettingShapeError, match="ASSET_VERSION"):
                    refuse_mistyped()

    def test_a_non_dict_setting_is_refused(self) -> None:
        with override_settings(NEXT_FRAMEWORK=["not a dict"]):
            (problem,) = next_framework_settings.mistyped()
            assert problem == "NEXT_FRAMEWORK must be a dict, got 'list'."
            with pytest.raises(SettingShapeError, match="must be a dict"):
                refuse_mistyped()

    def test_a_page_request_is_refused_through_django_error_handling(
        self, client: Client
    ) -> None:
        client.raise_request_exception = False
        client.handler = _OwnedHandler(enforce_csrf_checks=False)
        tag = Tag()
        with (
            override_next_settings(ASSET_VERSION=5),
            capture_signals(
                got_request_exception,
                request_finished,
                where=lambda event: event.sender is _OwnedHandler or tag(event),
            ) as recorder,
        ):
            response = client.get("/counted/", headers=tag.headers)
        assert response.status_code == HTTPStatus.INTERNAL_SERVER_ERROR
        assert [event.signal for event in recorder.events] == [
            got_request_exception,
            request_finished,
        ]

    def test_a_request_outside_the_framework_views_is_served(
        self, client: Client
    ) -> None:
        with override_next_settings(ASSET_VERSION=5):
            response = client.get("/no-such-page/")
        assert response.status_code == HTTPStatus.NOT_FOUND

    def test_usable_settings_let_a_request_through(self) -> None:
        with override_settings(NEXT_FRAMEWORK={"ASSET_VERSION": "build-1"}):
            assert refuse_mistyped() is None


class TestNextFrameworkSettingsFlatMerge:
    """Unit tests for the merge behind `NextFrameworkSettings`."""

    @pytest.mark.parametrize(
        ("user", "expected_routers_len"),
        [(None, 1), ({}, 1), ({"PAGE_BACKENDS": []}, 0)],
        ids=["none_user", "empty_user_dict", "explicit_empty_routers"],
    )
    def test_build_flat_merged_routers_length(
        self,
        fresh_next_framework_settings: NextFrameworkSettings,
        user: dict[str, Any] | None,
        expected_routers_len: int,
    ) -> None:
        """PAGE_BACKENDS length follows the merged user value."""
        merged = merge_user_settings(fresh_next_framework_settings.DEFAULTS, user)
        assert len(merged["PAGE_BACKENDS"]) == expected_routers_len

    def test_build_flat_merge_empty_component_backends(
        self, fresh_next_framework_settings: NextFrameworkSettings
    ) -> None:
        """Explicit empty COMPONENT_BACKENDS is preserved."""
        user = {"COMPONENT_BACKENDS": []}
        merged = merge_user_settings(fresh_next_framework_settings.DEFAULTS, user)
        assert merged["COMPONENT_BACKENDS"] == []


class TestFlatNextFrameworkBehavior:
    """Per key overrides without nested PAGES or COMPONENTS namespaces."""

    def test_cannot_assign_framework_keys(self) -> None:
        """Top level keys must not be assigned on the settings object."""
        with pytest.raises(AttributeError, match="cannot be assigned"):
            next_framework_settings.URL_NAME_TEMPLATE = "x"  # type: ignore[misc]

    def test_setattr_allows_internal_attributes(self) -> None:
        """Attributes outside DEFAULTS keys may be set for tests or hooks."""
        try:
            next_framework_settings._test_hook_marker = 1
            assert next_framework_settings._test_hook_marker == 1
        finally:
            del next_framework_settings._test_hook_marker


class TestUrlResolverSetting:
    """URL_RESOLVER default, string merge, and check acceptance."""

    def test_default_is_trie_resolver_path(self) -> None:
        """The setting defaults to the trie resolver dotted path."""
        assert (
            NextFrameworkSettings.DEFAULTS["URL_RESOLVER"]
            == "next.urls.TrieURLResolver"
        )
        next_framework_settings.reload()
        assert next_framework_settings.URL_RESOLVER == "next.urls.TrieURLResolver"

    def test_string_override_reaches_merged_settings(self) -> None:
        """A dotted-path string lands in next_framework_settings unchanged."""
        with override_settings(
            NEXT_FRAMEWORK={"URL_RESOLVER": "django.urls.resolvers.URLResolver"}
        ):
            assert (
                next_framework_settings.URL_RESOLVER
                == "django.urls.resolvers.URLResolver"
            )

    @pytest.mark.parametrize(
        "raw", [123, None, ["next.urls.TrieURLResolver"]], ids=["int", "none", "list"]
    )
    def test_a_non_string_override_is_named_mistyped(self, raw: object) -> None:
        user = {"URL_RESOLVER": raw}
        assert mistyped(NextFrameworkSettings.DEFAULTS, user)

    def test_key_passes_unknown_key_check(self) -> None:
        """System checks accept URL_RESOLVER as a known top-level key."""
        with override_settings(
            NEXT_FRAMEWORK={"URL_RESOLVER": "next.urls.TrieURLResolver"}
        ):
            errors = check_next_framework_unknown_top_level_keys()
        assert errors == []


class TestDependencyResolverSetting:
    """DEPENDENCY_RESOLVER default, string merge, and check acceptance."""

    def test_default_is_the_core_resolver_path(self) -> None:
        """The setting defaults to the core dependency resolver dotted path."""
        assert (
            NextFrameworkSettings.DEFAULTS["DEPENDENCY_RESOLVER"]
            == "next.deps.DependencyResolver"
        )
        next_framework_settings.reload()
        assert (
            next_framework_settings.DEPENDENCY_RESOLVER
            == "next.deps.DependencyResolver"
        )

    def test_string_override_reaches_merged_settings(self) -> None:
        """A dotted-path string lands in next_framework_settings unchanged."""
        with override_settings(
            NEXT_FRAMEWORK={
                "DEPENDENCY_RESOLVER": "tests.deps.test_setting.WideSkipResolver"
            }
        ):
            assert (
                next_framework_settings.DEPENDENCY_RESOLVER
                == "tests.deps.test_setting.WideSkipResolver"
            )

    @pytest.mark.parametrize(
        "raw",
        [123, None, ["next.deps.DependencyResolver"]],
        ids=["int", "none", "list"],
    )
    def test_a_non_string_override_is_named_mistyped(self, raw: object) -> None:
        user = {"DEPENDENCY_RESOLVER": raw}
        assert mistyped(NextFrameworkSettings.DEFAULTS, user)

    def test_key_passes_unknown_key_check(self) -> None:
        """System checks accept DEPENDENCY_RESOLVER as a known top-level key."""
        with override_settings(
            NEXT_FRAMEWORK={"DEPENDENCY_RESOLVER": "next.deps.DependencyResolver"}
        ):
            errors = check_next_framework_unknown_top_level_keys()
        assert errors == []


class TestComponentTemplateLoaderSetting:
    """COMPONENT_TEMPLATE_LOADER default, string merge, and check acceptance."""

    def test_default_is_the_cached_loader_path(self) -> None:
        """The setting defaults to the caching component template loader."""
        assert (
            NextFrameworkSettings.DEFAULTS["COMPONENT_TEMPLATE_LOADER"]
            == "next.components.CachedComponentTemplateLoader"
        )
        next_framework_settings.reload()
        assert (
            next_framework_settings.COMPONENT_TEMPLATE_LOADER
            == "next.components.CachedComponentTemplateLoader"
        )

    def test_string_override_reaches_merged_settings(self) -> None:
        """A dotted-path string lands in next_framework_settings unchanged."""
        with override_settings(
            NEXT_FRAMEWORK={
                "COMPONENT_TEMPLATE_LOADER": "next.components.ComponentTemplateLoader"
            }
        ):
            assert (
                next_framework_settings.COMPONENT_TEMPLATE_LOADER
                == "next.components.ComponentTemplateLoader"
            )

    @pytest.mark.parametrize(
        "raw",
        [123, None, ["next.components.ComponentTemplateLoader"]],
        ids=["int", "none", "list"],
    )
    def test_a_non_string_override_is_named_mistyped(self, raw: object) -> None:
        user = {"COMPONENT_TEMPLATE_LOADER": raw}
        assert mistyped(NextFrameworkSettings.DEFAULTS, user)

    def test_key_passes_unknown_key_check(self) -> None:
        """System checks accept COMPONENT_TEMPLATE_LOADER as a known key."""
        with override_settings(
            NEXT_FRAMEWORK={
                "COMPONENT_TEMPLATE_LOADER": "next.components.ComponentTemplateLoader"
            }
        ):
            errors = check_next_framework_unknown_top_level_keys()
        assert errors == []


class TestAssetDiscoveryCacheSetting:
    """ASSET_DISCOVERY_CACHE default, typed read, and bool coercion."""

    def test_default_is_true(self) -> None:
        """Asset plans are cached unless a project turns the key off."""
        assert NextFrameworkSettings.DEFAULTS["ASSET_DISCOVERY_CACHE"] is True
        next_framework_settings.reload()
        assert next_framework_settings.ASSET_DISCOVERY_CACHE is True

    def test_is_a_bool_key(self) -> None:
        """The key is coerced and checked like every other bool flag."""
        assert "ASSET_DISCOVERY_CACHE" in NextFrameworkSettings.BOOL_KEYS

    def test_typed_read_of_override(self) -> None:
        """Turning the key off reaches the merged settings as a real bool."""
        with override_settings(NEXT_FRAMEWORK={"ASSET_DISCOVERY_CACHE": False}):
            assert next_framework_settings.ASSET_DISCOVERY_CACHE is False

    def test_key_passes_unknown_key_check(self) -> None:
        """System checks accept ASSET_DISCOVERY_CACHE as a known key."""
        with override_settings(NEXT_FRAMEWORK={"ASSET_DISCOVERY_CACHE": False}):
            errors = check_next_framework_unknown_top_level_keys()
        assert errors == []


class TestNextFrameworkChecksUnknownKeys:
    """System checks reject keys that are not part of the supported schema."""

    def test_next_framework_top_level_unknown_key(self) -> None:
        """NEXT_FRAMEWORK must not contain keys outside framework defaults."""
        with override_settings(
            NEXT_FRAMEWORK={
                "PAGE_BACKENDS": [
                    {
                        "BACKEND": "next.urls.FilePageBackend",
                        "PAGES_DIR": "pages",
                        "APP_DIRS": True,
                        "DIRS": [],
                        "OPTIONS": {},
                    }
                ],
                "NOT_A_FRAMEWORK_KEY": True,
            }
        ):
            errors = check_next_framework_unknown_top_level_keys()
        assert any(e.id == "next.conf.E001" for e in errors)

    def test_file_router_entry_unknown_key(self) -> None:
        """FilePageBackend dicts only allow documented top-level keys."""
        with override_settings(
            NEXT_FRAMEWORK={
                "PAGE_BACKENDS": [
                    {
                        "BACKEND": "next.urls.FilePageBackend",
                        "PAGES_DIR": "pages",
                        "APP_DIRS": True,
                        "DIRS": [],
                        "OPTIONS": {},
                        "made_up_option": True,
                    }
                ]
            }
        ):
            errors = check_next_pages_configuration()
        assert any(e.id == "next.conf.E001" for e in errors)

    def test_file_router_rejects_components_dir_key(self) -> None:
        """``COMPONENTS_DIR`` belongs on component backends, not page router dicts."""
        with override_settings(
            NEXT_FRAMEWORK={
                "PAGE_BACKENDS": [
                    {
                        "BACKEND": "next.urls.FilePageBackend",
                        "PAGES_DIR": "pages",
                        "APP_DIRS": True,
                        "DIRS": [],
                        "OPTIONS": {},
                        "COMPONENTS_DIR": "_components",
                    }
                ]
            }
        ):
            errors = check_next_pages_configuration()
        assert any(e.id == "next.conf.E001" for e in errors)

    def test_component_backend_unknown_key(self) -> None:
        """Component backend dicts only allow BACKEND, DIRS, and COMPONENTS_DIR."""
        with override_settings(
            NEXT_FRAMEWORK={
                "COMPONENT_BACKENDS": [
                    {
                        "BACKEND": "next.components.FileComponentsBackend",
                        "DIRS": [],
                        "COMPONENTS_DIR": "_components",
                        "extra_key": 1,
                    }
                ]
            }
        ):
            errors = check_next_components_configuration()
        assert any(e.id == "next.conf.E001" for e in errors)

    def test_non_file_router_entry_only_backend_key(self) -> None:
        """Non-file router entries must not carry extra configuration keys."""
        backend_path = "tests.support.routers.EntryRouter"

        with override_settings(
            NEXT_FRAMEWORK={
                "PAGE_BACKENDS": [{"BACKEND": backend_path, "PAGES_DIR": "pages"}]
            }
        ):
            errors = check_next_pages_configuration()

        assert any(e.id == "next.conf.E001" for e in errors)


class TestStrictLoadingSetting:
    """STRICT_LOADING default, typed read, and bool coercion."""

    def test_default_is_false(self) -> None:
        assert NextFrameworkSettings.DEFAULTS["STRICT_LOADING"] is False
        next_framework_settings.reload()
        assert next_framework_settings.STRICT_LOADING is False

    def test_is_a_bool_key(self) -> None:
        assert "STRICT_LOADING" in NextFrameworkSettings.BOOL_KEYS

    def test_typed_read_of_override(self) -> None:
        with override_settings(NEXT_FRAMEWORK={"STRICT_LOADING": True}):
            assert next_framework_settings.STRICT_LOADING is True

    @pytest.mark.parametrize(
        "raw",
        [1, 0, "", "False", [], None],
        ids=["one", "zero", "empty_str", "false_str", "empty_list", "none"],
    )
    @pytest.mark.parametrize("key", sorted(NextFrameworkSettings.BOOL_KEYS))
    def test_a_non_bool_keeps_the_default_and_is_named(
        self,
        fresh_next_framework_settings: NextFrameworkSettings,
        key: str,
        raw: object,
    ) -> None:
        """No bool key coerces a value, so `"False"` never reads as True."""
        defaults = fresh_next_framework_settings.DEFAULTS
        merged = merge_user_settings(defaults, {key: raw})
        assert merged[key] is defaults[key]
        assert key in mistyped(defaults, {key: raw})


class TestPartialBackendsDefault:
    """The default PARTIAL_BACKENDS names the protocol backend with OPTIONS."""

    def test_default_lists_protocol_backend(self) -> None:
        entry = NextFrameworkSettings.DEFAULTS["PARTIAL_BACKENDS"][0]
        assert entry["BACKEND"] == "next.partial.JsonPartialProtocolBackend"

    def test_default_options(self) -> None:
        options = NextFrameworkSettings.DEFAULTS["PARTIAL_BACKENDS"][0]["OPTIONS"]
        assert options["VERSION"] is None
        assert options["PUSH_WIZARD_STEPS"] is False

    def test_default_sse_options(self) -> None:
        options = NextFrameworkSettings.DEFAULTS["PARTIAL_BACKENDS"][0]["OPTIONS"]
        assert options["SSE"]["HEARTBEAT_SECONDS"] == 25
        assert options["SSE"]["RETRY_MS"] == 3000

    def test_accessible_via_settings(self) -> None:
        assert next_framework_settings.PARTIAL_BACKENDS[0]["BACKEND"] == (
            "next.partial.JsonPartialProtocolBackend"
        )

    def test_is_known_top_level_key(self) -> None:
        assert "PARTIAL_BACKENDS" in NextFrameworkSettings.DEFAULTS


# One case per merge branch that freezes a user value, each with a way to edit it.
REUSED_MERGED_CASES = [
    pytest.param(
        "PAGE_BACKENDS",
        [{"BACKEND": "next.urls.X", "DIRS": []}],
        lambda value: value[0]["DIRS"].append("/tmp/x"),
        id="backend_list",
    ),
    pytest.param(
        "NEXT_JS_OPTIONS",
        {"a": {"b": 1}},
        lambda value: value["a"].__setitem__("b", 2),
        id="options_mapping",
    ),
    pytest.param(
        "FORM_WIZARD_BACKEND",
        {"OPTIONS": {"ttl": 1}},
        lambda value: value["OPTIONS"].__setitem__("ttl", 2),
        id="wizard_backend",
    ),
]


class TestMergedSettingsAreImmutable:
    """Merged values reject mutation at every depth without changing types."""

    @pytest.mark.parametrize(
        "mutate",
        [
            pytest.param(lambda value: value.append({}), id="append"),
            pytest.param(lambda value: value.__setitem__(0, {}), id="top_level_item"),
            pytest.param(
                lambda value: value[0].__setitem__("PAGES_DIR", "x"), id="nested_item"
            ),
            pytest.param(
                lambda value: value[0].__delitem__("PAGES_DIR"), id="nested_delete"
            ),
            pytest.param(
                lambda value: value[0]["DIRS"].append("/tmp/x"), id="nested_list"
            ),
            pytest.param(
                lambda value: value[0]["OPTIONS"].update({"k": 1}), id="nested_options"
            ),
        ],
    )
    def test_page_backends_reject_mutation(self, mutate) -> None:
        """Every reachable container under PAGE_BACKENDS is frozen."""
        next_framework_settings.reload()
        with pytest.raises(TypeError, match="immutable"):
            mutate(next_framework_settings.PAGE_BACKENDS)
        assert next_framework_settings.PAGE_BACKENDS[0]["PAGES_DIR"] == "pages"

    def test_deeply_nested_partial_options_reject_mutation(self) -> None:
        """PARTIAL_BACKENDS stays frozen three levels down at the SSE options."""
        next_framework_settings.reload()
        sse = next_framework_settings.PARTIAL_BACKENDS[0]["OPTIONS"]["SSE"]
        with pytest.raises(TypeError, match="immutable"):
            sse["RETRY_MS"] = 1
        assert sse["RETRY_MS"] == 3000

    def test_user_supplied_list_is_frozen(self) -> None:
        """A user PAGE_BACKENDS list reaches the merge frozen, not aliased."""
        with (
            override_settings(
                NEXT_FRAMEWORK={
                    "PAGE_BACKENDS": [{"BACKEND": "next.urls.X", "DIRS": []}]
                }
            ),
            pytest.raises(TypeError, match="immutable"),
        ):
            next_framework_settings.PAGE_BACKENDS[0]["DIRS"].append("/tmp/x")

    def test_user_supplied_dict_is_frozen(self) -> None:
        """NEXT_JS_OPTIONS is a frozen mapping once merged."""
        with (
            override_settings(NEXT_FRAMEWORK={"NEXT_JS_OPTIONS": {"a": {"b": 1}}}),
            pytest.raises(TypeError, match="immutable"),
        ):
            next_framework_settings.NEXT_JS_OPTIONS["a"]["b"] = 2

    def test_merged_wizard_backend_is_frozen(self) -> None:
        """FORM_WIZARD_BACKEND replaces the default entry and freezes."""
        with override_settings(
            NEXT_FRAMEWORK={"FORM_WIZARD_BACKEND": {"OPTIONS": {"ttl": 1}}}
        ):
            merged = next_framework_settings.FORM_WIZARD_BACKEND
            assert merged == {"OPTIONS": {"ttl": 1}}
            with pytest.raises(TypeError, match="immutable"):
                merged["OPTIONS"]["ttl"] = 2

    def test_mutating_the_user_mapping_after_reload_is_not_visible(self) -> None:
        """The merge rebuilds the user containers instead of aliasing them."""
        user_entry: dict[str, Any] = {"BACKEND": "next.urls.X", "DIRS": []}
        user_list = [user_entry]
        with override_settings(NEXT_FRAMEWORK={"PAGE_BACKENDS": user_list}):
            merged = next_framework_settings.PAGE_BACKENDS
            user_entry["DIRS"].append("/tmp/leak")
            user_entry["BACKEND"] = "next.urls.Y"
            user_list.append({})
            assert merged == [{"BACKEND": "next.urls.X", "DIRS": []}]

    @pytest.mark.parametrize(("key", "user_value", "mutate"), REUSED_MERGED_CASES)
    def test_a_merged_value_put_back_into_settings_stays_frozen(
        self, key, user_value, mutate
    ) -> None:
        """Reusing a merged value as the user value freezes it again."""
        with override_settings(NEXT_FRAMEWORK={key: user_value}):
            reused = getattr(next_framework_settings, key)
        with (
            override_settings(NEXT_FRAMEWORK={key: reused}),
            pytest.raises(TypeError, match="immutable"),
        ):
            mutate(getattr(next_framework_settings, key))

    def test_defaults_stay_plain_containers(self) -> None:
        """The merge leaves DEFAULTS a plain structure it never hands out."""
        next_framework_settings.reload()
        merged = next_framework_settings.PAGE_BACKENDS
        default = NextFrameworkSettings.DEFAULTS["PAGE_BACKENDS"]
        assert merged is not default
        assert merged[0] is not default[0]
        assert type(default) is list
        assert type(default[0]) is dict

    @pytest.mark.parametrize(
        ("key", "expected"),
        [
            ("URL_NAME_TEMPLATE", "page_{name}"),
            ("URL_RESOLVER", "next.urls.TrieURLResolver"),
            ("DEPENDENCY_RESOLVER", "next.deps.DependencyResolver"),
            ("STRICT_CONTEXT", False),
            ("JSON_SERIALIZER", "next.serializers.DjangoJsonSerializer"),
            ("FORM_ANCHOR_FILES", None),
        ],
        ids=["template", "resolver", "deps", "strict", "serializer", "anchors"],
    )
    def test_scalars_are_returned_untouched(self, key: str, expected: object) -> None:
        """Freezing leaves strings, bools, and None exactly as they were."""
        next_framework_settings.reload()
        value = getattr(next_framework_settings, key)
        assert value == expected
        assert type(value) is type(expected)

    def test_cache_hit_returns_the_same_object(self) -> None:
        """Reading twice hands back one identical object, no copy per read."""
        next_framework_settings.reload()
        first = next_framework_settings.PAGE_BACKENDS
        assert next_framework_settings.PAGE_BACKENDS is first

    def test_reload_rebuilds_the_frozen_value(self) -> None:
        """A reload drops the frozen value and builds a fresh one."""
        next_framework_settings.reload()
        first = next_framework_settings.PAGE_BACKENDS
        next_framework_settings.reload()
        assert next_framework_settings.PAGE_BACKENDS is not first

    def test_equality_with_plain_containers_survives(self) -> None:
        """Frozen values keep comparing equal to plain lists and dicts."""
        next_framework_settings.reload()
        merged = next_framework_settings.PARTIAL_BACKENDS
        plain = json.loads(json.dumps(merged))
        assert type(plain) is list
        assert merged == plain
        assert plain.__eq__(merged) is True
        assert next_framework_settings.NEXT_JS_OPTIONS == {}
        assert next_framework_settings.TEMPLATE_LOADERS == [
            "next.pages.loaders.DjxTemplateLoader"
        ]

    def test_self_referential_user_value_is_rejected(self) -> None:
        """A cyclic user value surfaces as ImproperlyConfigured, not RecursionError."""
        cyclic: list[Any] = []
        cyclic.append(cyclic)
        refused = pytest.RaisesExc(ImproperlyConfigured, match="self-referential")
        # The merge runs on the first read, in a reset of the reload or the access below.
        with (
            pytest.RaisesGroup(refused, allow_unwrapped=True, flatten_subgroups=True),
            override_settings(NEXT_FRAMEWORK={"PAGE_BACKENDS": cyclic}),
        ):
            assert next_framework_settings.PAGE_BACKENDS


class TestReloadRace:
    """A read the reload overtakes answers its caller and keeps nothing."""

    def test_a_merge_built_before_the_reload_is_not_kept(self) -> None:
        held = NextFrameworkSettings()
        entered, release = threading.Event(), threading.Event()
        reader = threading.current_thread()

        def merge(defaults: object, raw: object) -> object:
            merged = merge_user_settings(defaults, raw)
            if threading.current_thread() is not reader and not release.is_set():
                entered.set()
                release.wait()
            return merged

        answers: list[object] = []
        with patch("next.conf.settings.merge_user_settings", side_effect=merge):
            late = threading.Thread(target=lambda: answers.append(held.STRICT_LOADING))
            with override_settings(NEXT_FRAMEWORK={"STRICT_LOADING": False}):
                late.start()
                entered.wait()
            with override_settings(NEXT_FRAMEWORK={"STRICT_LOADING": True}):
                held.reload()
                release.set()
                late.join()
                assert answers == [False]
                assert held.STRICT_LOADING is True
