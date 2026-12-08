"""Framework-agnostic helpers for testing next-dj apps.

Pure-Python utilities for Django `TestCase`, unittest and pytest.
"""

from __future__ import annotations

from .actions import build_form_for, resolve_action_url
from .boundaries import boundary_errors, boundary_gate, parallel_boundaries
from .capture import (
    SignalEvent,
    SignalRecorder,
    capture_framework_signals,
    capture_signals,
)
from .client import (
    AsyncNextClient,
    Navigation,
    NextClient,
    PartialEnvelope,
    ReloadedBoundary,
    declared_layouts,
    envelope_of,
)
from .deps import make_resolution_context, resolve_call
from .html import (
    assert_has_class,
    assert_missing_class,
    find_anchor,
    find_form,
    form_action,
    form_fields,
    hidden_fields,
    init_payload,
)
from .ids import code_problems
from .isolation import (
    reset_check_caches,
    reset_component_templates,
    reset_components,
    reset_failure_logs,
    reset_form_actions,
    reset_form_registration_state,
    reset_page_cache,
    reset_registries,
    reset_scripts,
    reset_seo,
)
from .loaders import (
    eager_load_components,
    eager_load_pages,
    loaded_module,
    reset_loaded_pages,
)
from .metadata import assert_metadata
from .patching import (
    AssetCollectorProxy,
    override_component_backends,
    override_dependency,
    override_form_action,
    override_next_settings,
    override_provider,
    patch_asset_collector,
)
from .realtime import (
    MemoryPort,
    PublishedMessages,
    SocketTicket,
    SseEvent,
    SseReader,
    WebSocketCommunicator,
    aissue_socket_ticket,
    capture_published,
    issue_socket_ticket,
    memory_broker,
    override_websocket_mount,
    sse_events,
)
from .rendering import render_component_by_name, render_page
from .seo import SitemapUrl, parse_sitemap
from .streaming import StreamedChunk, StreamedPage, aread_stream, read_stream
from .tokens import (
    FrozenClock,
    NoSeal,
    expire_boundary_token,
    freeze_token_clock,
    issue_boundary_token,
)


__all__ = [
    "AssetCollectorProxy",
    "AsyncNextClient",
    "FrozenClock",
    "MemoryPort",
    "Navigation",
    "NextClient",
    "NoSeal",
    "PartialEnvelope",
    "PublishedMessages",
    "ReloadedBoundary",
    "SignalEvent",
    "SignalRecorder",
    "SitemapUrl",
    "SocketTicket",
    "SseEvent",
    "SseReader",
    "StreamedChunk",
    "StreamedPage",
    "WebSocketCommunicator",
    "aissue_socket_ticket",
    "aread_stream",
    "assert_has_class",
    "assert_metadata",
    "assert_missing_class",
    "boundary_errors",
    "boundary_gate",
    "build_form_for",
    "capture_framework_signals",
    "capture_published",
    "capture_signals",
    "code_problems",
    "declared_layouts",
    "eager_load_components",
    "eager_load_pages",
    "envelope_of",
    "expire_boundary_token",
    "find_anchor",
    "find_form",
    "form_action",
    "form_fields",
    "freeze_token_clock",
    "hidden_fields",
    "init_payload",
    "issue_boundary_token",
    "issue_socket_ticket",
    "loaded_module",
    "make_resolution_context",
    "memory_broker",
    "override_component_backends",
    "override_dependency",
    "override_form_action",
    "override_next_settings",
    "override_provider",
    "override_websocket_mount",
    "parallel_boundaries",
    "parse_sitemap",
    "patch_asset_collector",
    "read_stream",
    "render_component_by_name",
    "render_page",
    "reset_check_caches",
    "reset_component_templates",
    "reset_components",
    "reset_failure_logs",
    "reset_form_actions",
    "reset_form_registration_state",
    "reset_loaded_pages",
    "reset_page_cache",
    "reset_registries",
    "reset_scripts",
    "reset_seo",
    "resolve_action_url",
    "resolve_call",
    "sse_events",
]
