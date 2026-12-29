from collections.abc import Iterable
from pathlib import Path

from django.conf import settings
from django.dispatch import receiver

from next.assets.signals import (
    asset_backend_loaded,
    asset_registered,
    collector_finalized,
    html_injected,
)
from next.boundaries.signals import boundary_failed
from next.components import ComponentInfo
from next.components.signals import (
    component_backend_loaded,
    component_registered,
    component_rendered,
    components_registered,
)
from next.conf.signals import settings_reloaded
from next.deps.signals import provider_registered
from next.forms.signals import (
    action_dispatched,
    action_hook_failed,
    action_refused,
    action_registered,
    form_backend_loaded,
    form_validation_failed,
    wizard_backend_loaded,
)
from next.pages.signals import context_registered, page_rendered, template_loaded
from next.partial.signals import partial_backend_loaded
from next.realtime import Upstream
from next.realtime.frames import UpstreamError
from next.realtime.signals import (
    message_published,
    stream_subscribed,
    stream_unsubscribed,
    upstream_received,
    upstream_rejected,
)
from next.requests import PrefetchDepth, Purpose
from next.server.signals import watch_specs_ready
from next.urls.signals import page_backend_loaded, route_registered, routes_reloaded

from .exporter import (
    MESSAGES_PUBLISHED,
    PRESENCE_SNAPSHOTS,
    RENDERS_BY_PURPOSE,
    STREAM_DURATION,
    STREAM_UNSUBSCRIBES,
    STREAMS_OPEN,
    UPSTREAM_EVENTS,
    UPSTREAM_REJECTED,
    render_labels,
    topic_family,
)
from .metrics import incr


BACKEND_LOADED_SIGNALS = (
    component_backend_loaded,
    form_backend_loaded,
    page_backend_loaded,
    partial_backend_loaded,
    asset_backend_loaded,
    wizard_backend_loaded,
)


def page_key(file_path: Path) -> str:
    """Return the page path relative to the project root.

    The signal carries an absolute path that would leak the home directory.
    """
    try:
        return str(file_path.relative_to(settings.BASE_DIR))
    except ValueError:
        return str(file_path)


@receiver(settings_reloaded)
def on_settings_reloaded(**kwargs: object) -> None:
    """Bump the conf counter on every framework settings reload."""
    incr("conf", "settings_reloaded")


@receiver(provider_registered)
def on_provider_registered(**kwargs: object) -> None:
    """Bump the deps counter on every DI provider class definition."""
    incr("deps", "provider_registered")


@receiver(template_loaded)
def on_template_loaded(*, file_path: Path, **_: object) -> None:
    """Count the distinct page templates loaded."""
    incr("pages.template", page_key(file_path))


@receiver(context_registered)
def on_context_registered(*, file_path: Path, **_: object) -> None:
    """Count the `@context` registrations."""
    incr("pages.context", page_key(file_path))


@receiver(page_rendered)
def on_page_rendered(
    *,
    file_path: Path,
    duration_ms: float,
    purpose: Purpose,
    depth: PrefetchDepth | None,
    **_: object,
) -> None:
    """Count page renders, accumulate their milliseconds and label them by purpose."""
    key = page_key(file_path)
    incr("pages.rendered", key)
    RENDERS_BY_PURPOSE.labels(**render_labels(purpose, depth)).inc()
    incr("pages.duration_ms_total", key, by=int(duration_ms) or 1)


@receiver(route_registered)
def on_route_registered(*, url_path: str, **_: object) -> None:
    """Count the routes seen during file router scans."""
    incr("urls.route", url_path)


@receiver(routes_reloaded)
def on_routes_reloaded(**kwargs: object) -> None:
    """Count the router rebuilds."""
    incr("urls", "routes_reloaded")


@receiver(component_registered)
def on_component_registered(*, info: ComponentInfo, **_: object) -> None:
    """Count the discovered components by name."""
    incr("components.registered", info.name)


@receiver(components_registered)
def on_components_registered(*, infos: Iterable[ComponentInfo], **_: object) -> None:
    """Count the bulk-registered components by name."""
    for info in infos:
        incr("components.registered", info.name)


@receiver(component_rendered)
def on_component_rendered(*, info: ComponentInfo, **_: object) -> None:
    """Count the component render passes by name."""
    incr("components.rendered", info.name)


@receiver(action_registered)
def on_action_registered(*, action_name: str, **_: object) -> None:
    """Count the form action registrations."""
    incr("forms.action_registered", action_name)


@receiver(action_dispatched)
def on_action_dispatched(*, action_name: str, **_: object) -> None:
    """Count the form action dispatches."""
    incr("forms.action_dispatched", action_name)


@receiver(form_validation_failed)
def on_form_validation_failed(*, action_name: str, **_: object) -> None:
    """Count the validation failures by action."""
    incr("forms.validation_failed", action_name)


@receiver(action_refused)
def on_action_refused(*, action_name: str, **_: object) -> None:
    """Count the refusals for a reason the form does not check, by action."""
    incr("forms.action_refused", action_name)


@receiver(action_hook_failed)
def on_action_hook_failed(*, action_name: str, **_: object) -> None:
    """Count the commit and rollback hooks that raised, by action."""
    incr("forms.action_hook_failed", action_name)


@receiver(boundary_failed)
def on_boundary_failed(name: str, **kwargs: object) -> None:
    """Count the failures a boundary contained, by boundary name."""
    incr("boundaries.failed", name)


@receiver(asset_registered)
def on_asset_registered(**kwargs: object) -> None:
    """Record one entry per asset registration."""
    incr("assets", "asset_registered")


@receiver(collector_finalized)
def on_collector_finalized(**kwargs: object) -> None:
    """Record one entry per finalized asset collector."""
    incr("assets", "collector_finalized")


@receiver(html_injected)
def on_html_injected(*, injected_bytes: int, **_: object) -> None:
    """Record HTML injection events and accumulate the byte total."""
    incr("assets", "html_injected")
    if injected_bytes:
        incr("assets", "injected_bytes_total", by=injected_bytes)


@receiver(watch_specs_ready)
def on_watch_specs_ready(**kwargs: object) -> None:
    """Count the watcher reload spec resolutions."""
    incr("server", "watch_specs_ready")


@receiver(BACKEND_LOADED_SIGNALS)
def on_backend_loaded(*, instance: object, **_: object) -> None:
    """Count every built backend under the `backends` kind, keyed by its class.

    Six settings-driven families share one `config` and `instance` payload.
    """
    incr("backends", type(instance).__name__)


@receiver(stream_subscribed)
def on_stream_subscribed(transport: str, **kwargs: object) -> None:
    """Count one more live stream on its transport."""
    STREAMS_OPEN.labels(transport=transport).inc()


@receiver(stream_unsubscribed)
def on_stream_unsubscribed(
    transport: str, duration: float, reason: str, **kwargs: object
) -> None:
    """Release the live stream, count why it ended and observe how long it lived."""
    STREAMS_OPEN.labels(transport=transport).dec()
    STREAM_UNSUBSCRIBES.labels(transport=transport, reason=str(reason)).inc()
    STREAM_DURATION.labels(transport=transport).observe(duration)


@receiver(message_published)
def on_message_published(topic: str, *, ephemeral: bool, **kwargs: object) -> None:
    """Count a publication by topic family, an ephemeral presence snapshot apart."""
    metric = PRESENCE_SNAPSHOTS if ephemeral else MESSAGES_PUBLISHED
    metric.labels(family=topic_family(topic)).inc()


@receiver(upstream_received)
def on_upstream_received(upstream: Upstream, **kwargs: object) -> None:
    """Count one upstream event by name, a set bounded by the registered handlers."""
    UPSTREAM_EVENTS.labels(name=upstream.name).inc()


@receiver(upstream_rejected)
def on_upstream_rejected(reason: UpstreamError, **kwargs: object) -> None:
    """Count one undelivered upstream event by reason, a closed enum.

    The topic and name the client sent are unchecked, so neither becomes a label.
    """
    UPSTREAM_REJECTED.labels(reason=str(reason)).inc()
