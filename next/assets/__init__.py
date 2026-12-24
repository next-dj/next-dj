"""Discover and inject co-located assets for pages and components."""

from __future__ import annotations

from . import checks, signals
from .assets import CollectedAsset, KindRegistry, default_kinds, static_name
from .backends import AssetBackend, StaticFilesBackend
from .collector import (
    AssetCollector,
    DedupStrategy,
    DeepMergePolicy,
    FirstWinsPolicy,
    HashContentDedup,
    IdentityDedup,
    JsContextPolicy,
    LastWinsPolicy,
    PlaceholderRegistry,
    PlaceholderSlot,
    RaiseOnConflictPolicy,
    UrlDedup,
    default_placeholders,
)
from .defaults import register_defaults
from .discovery import AssetDiscovery, default_stems
from .errors import AssetNotFoundError, AssetTraversalError
from .finders import NextStaticFilesFinder
from .manager import (
    AssetManager,
    collect_component_assets,
    get_asset_manager,
    reset_asset_manager,
)
from .runtime import NextScriptBuilder, ScriptInjectionPolicy


__all__ = [
    "AssetBackend",
    "AssetCollector",
    "AssetDiscovery",
    "AssetManager",
    "AssetNotFoundError",
    "AssetTraversalError",
    "CollectedAsset",
    "DedupStrategy",
    "DeepMergePolicy",
    "FirstWinsPolicy",
    "HashContentDedup",
    "IdentityDedup",
    "JsContextPolicy",
    "KindRegistry",
    "LastWinsPolicy",
    "NextScriptBuilder",
    "NextStaticFilesFinder",
    "PlaceholderRegistry",
    "PlaceholderSlot",
    "RaiseOnConflictPolicy",
    "ScriptInjectionPolicy",
    "StaticFilesBackend",
    "UrlDedup",
    "checks",
    "collect_component_assets",
    "default_kinds",
    "default_placeholders",
    "default_stems",
    "get_asset_manager",
    "register_defaults",
    "reset_asset_manager",
    "signals",
    "static_name",
]
