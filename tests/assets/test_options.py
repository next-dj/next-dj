from __future__ import annotations

from django.test import override_settings

from next.assets import AssetManager
from next.assets.collector import (
    DeepMergePolicy,
    FirstWinsPolicy,
    HashContentDedup,
    LastWinsPolicy,
    UrlDedup,
)


CONFIG_HASH_DEEP = {
    "NEXT_FRAMEWORK": {
        "ASSET_BACKENDS": [
            {
                "BACKEND": "next.assets.StaticFilesBackend",
                "OPTIONS": {
                    "DEDUP_STRATEGY": "next.assets.collector.HashContentDedup",
                    "JS_CONTEXT_POLICY": "next.assets.collector.DeepMergePolicy",
                },
            }
        ]
    }
}

CONFIG_LAST_WINS_ONLY = {
    "NEXT_FRAMEWORK": {
        "ASSET_BACKENDS": [
            {
                "BACKEND": "next.assets.StaticFilesBackend",
                "OPTIONS": {
                    "JS_CONTEXT_POLICY": "next.assets.collector.LastWinsPolicy"
                },
            }
        ]
    }
}


class TestCreateCollectorDefaults:
    """Without OPTIONS the collector uses the built-in defaults."""

    def test_default_dedup_is_url_dedup(self) -> None:
        manager = AssetManager()
        collector = manager.create_collector()
        assert isinstance(collector._dedup, UrlDedup)

    def test_default_policy_is_first_wins(self) -> None:
        manager = AssetManager()
        collector = manager.create_collector()
        assert isinstance(collector._js_policy, FirstWinsPolicy)

    def test_bundles_resolve_through_the_manager(self) -> None:
        manager = AssetManager()
        assert manager.create_collector().bundle_url == manager.chunk_url


class TestCreateCollectorWithOptions:
    """With OPTIONS the collector uses the configured strategies."""

    @override_settings(**CONFIG_HASH_DEEP)
    def test_hash_dedup_is_wired(self) -> None:
        manager = AssetManager()
        collector = manager.create_collector()
        assert isinstance(collector._dedup, HashContentDedup)

    @override_settings(**CONFIG_HASH_DEEP)
    def test_deep_merge_policy_is_wired(self) -> None:
        manager = AssetManager()
        collector = manager.create_collector()
        assert isinstance(collector._js_policy, DeepMergePolicy)

    @override_settings(**CONFIG_LAST_WINS_ONLY)
    def test_partial_options_keep_other_default(self) -> None:
        manager = AssetManager()
        collector = manager.create_collector()
        assert isinstance(collector._js_policy, LastWinsPolicy)
        assert isinstance(collector._dedup, UrlDedup)

    @override_settings(**CONFIG_HASH_DEEP)
    def test_every_call_returns_a_fresh_collector(self) -> None:
        manager = AssetManager()
        a = manager.create_collector()
        b = manager.create_collector()
        assert a is not b
        assert a._dedup is not b._dedup
