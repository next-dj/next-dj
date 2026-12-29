"""Aggregate re-export of every signal emitted by the framework.

Import from here when one module subscribes to several subsystems at once.
"""

from next.assets.signals import (
    asset_backend_loaded,
    asset_registered,
    asset_unresolved,
    collector_finalized,
    html_injected,
)
from next.boundaries.signals import boundary_failed
from next.components.signals import (
    component_backend_loaded,
    component_registered,
    component_rendered,
    components_registered,
)
from next.compression.signals import (
    coding_negotiated,
    compression_backend_loaded,
    response_compressed,
)
from next.conf.signals import settings_reloaded
from next.consent.signals import consent_backend_loaded
from next.defer.signals import (
    boundary_job_finished,
    boundary_job_started,
    boundary_jobs_cut,
    boundary_jobs_hung,
    boundary_settled,
    boundary_state_written,
    boundary_token_rejected,
    defer_backend_loaded,
    page_stream_closed,
    page_stream_declined,
    page_stream_opened,
)
from next.deps.signals import batch_finished, batch_started, provider_registered
from next.forms.signals import (
    action_dispatched,
    action_hook_failed,
    action_refused,
    action_registered,
    form_access_denied,
    form_backend_loaded,
    form_validation_failed,
    wizard_backend_loaded,
    wizard_completed,
    wizard_step_submitted,
)
from next.pages.signals import (
    context_registered,
    metadata_registered,
    page_access_denied,
    page_rendered,
    template_loaded,
)
from next.partial.signals import (
    field_validated,
    intercept_access_denied,
    partial_backend_loaded,
    patch_op_registered,
    sse_stream_closed,
    sse_stream_opened,
    zone_registered,
    zone_rendered,
)
from next.permissions.signals import permission_registered
from next.realtime.signals import (
    broker_backend_loaded,
    message_dropped,
    message_published,
    publish_failed,
    stream_subscribed,
    stream_unsubscribed,
    upstream_received,
    upstream_rejected,
)
from next.router.signals import (
    navigation_rendered,
    router_backend_loaded,
    router_cleared,
    zone_shed,
)
from next.scripts.signals import scripts_registered
from next.seo.signals import sitemap_backend_loaded, sitemap_items_registered
from next.server.signals import watch_specs_ready
from next.urls.signals import (
    intercept_registered,
    page_backend_loaded,
    route_registered,
    routes_reloaded,
)


__all__ = [
    "action_dispatched",
    "action_hook_failed",
    "action_refused",
    "action_registered",
    "asset_backend_loaded",
    "asset_registered",
    "asset_unresolved",
    "batch_finished",
    "batch_started",
    "boundary_failed",
    "boundary_job_finished",
    "boundary_job_started",
    "boundary_jobs_cut",
    "boundary_jobs_hung",
    "boundary_settled",
    "boundary_state_written",
    "boundary_token_rejected",
    "broker_backend_loaded",
    "coding_negotiated",
    "collector_finalized",
    "component_backend_loaded",
    "component_registered",
    "component_rendered",
    "components_registered",
    "compression_backend_loaded",
    "consent_backend_loaded",
    "context_registered",
    "defer_backend_loaded",
    "field_validated",
    "form_access_denied",
    "form_backend_loaded",
    "form_validation_failed",
    "html_injected",
    "intercept_access_denied",
    "intercept_registered",
    "message_dropped",
    "message_published",
    "metadata_registered",
    "navigation_rendered",
    "page_access_denied",
    "page_backend_loaded",
    "page_rendered",
    "page_stream_closed",
    "page_stream_declined",
    "page_stream_opened",
    "partial_backend_loaded",
    "patch_op_registered",
    "permission_registered",
    "provider_registered",
    "publish_failed",
    "response_compressed",
    "route_registered",
    "router_backend_loaded",
    "router_cleared",
    "routes_reloaded",
    "scripts_registered",
    "settings_reloaded",
    "sitemap_backend_loaded",
    "sitemap_items_registered",
    "sse_stream_closed",
    "sse_stream_opened",
    "stream_subscribed",
    "stream_unsubscribed",
    "template_loaded",
    "upstream_received",
    "upstream_rejected",
    "watch_specs_ready",
    "wizard_backend_loaded",
    "wizard_completed",
    "wizard_step_submitted",
    "zone_registered",
    "zone_rendered",
    "zone_shed",
]
