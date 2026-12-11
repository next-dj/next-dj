"""Context managers for test-scoped overrides.

Each is a plain `@contextlib.contextmanager` that restores state when the block raises.
"""

from __future__ import annotations

import contextlib
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from django.conf import settings as django_settings
from django.test import override_settings

from next.assets.manager import collector_factory, get_asset_manager
from next.components.manager import components_manager
from next.deps.resolver import current_resolver
from next.forms.backends import ActionRegistration
from next.forms.manager import form_action_manager
from next.forms.registration import registration_diagnostics


if TYPE_CHECKING:
    from collections.abc import Callable, Generator

    from django import forms as django_forms

    from next.assets.collector import AssetCollector
    from next.deps.providers import ParameterProvider


@contextlib.contextmanager
def override_next_settings(**overrides: object) -> Generator[None]:
    """Merge `overrides` into `NEXT_FRAMEWORK` for the duration of the block.

    The merge is shallow, and `override_settings` fires the chain that reloads managers.
    """
    current = getattr(django_settings, "NEXT_FRAMEWORK", None) or {}
    merged = {**current, **overrides}
    with override_settings(NEXT_FRAMEWORK=merged):
        yield


@contextlib.contextmanager
def override_dependency(name: str, value: object) -> Generator[None]:
    """Bind `Depends(name)` to `value` for the block.

    Any previous dependency registered under `name` is restored on exit.
    """
    resolver = current_resolver()
    previous = resolver.get_dependency(name)
    resolver.register_dependency(name, lambda: value)
    try:
        yield
    finally:
        if previous is None:
            resolver.unregister_dependency(name)
        else:
            resolver.register_dependency(name, previous)


@contextlib.contextmanager
def override_provider(provider: ParameterProvider) -> Generator[None]:
    """Prepend `provider` to the resolver's provider list for the block.

    Placed first, it wins over any auto-registered provider for the same parameter.
    """
    resolver = current_resolver()
    resolver.prepend_provider(provider)
    try:
        yield
    finally:
        resolver.remove_provider(provider)


@contextlib.contextmanager
def override_form_action(
    name: str,
    handler: Callable[..., Any],
    *,
    form_class: type[django_forms.Form] | Callable[..., Any] | None = None,
) -> Generator[None]:
    """Register `handler` as the named form action for the block.

    Snapshots the registry and diagnostics so no false collision outlives the block.
    """
    saved = form_action_manager.snapshot_actions()
    diagnostics = registration_diagnostics.snapshot()
    form_action_manager.register_action(
        ActionRegistration(
            name=name,
            file_path=__file__,
            scope="shared",
            handler=handler,
            form_class=form_class,
            claims_name_binding=True,
        )
    )
    try:
        yield
    finally:
        form_action_manager.restore_actions(saved)
        registration_diagnostics.restore(diagnostics)


@contextlib.contextmanager
def override_component_backends(*configs: dict[str, Any]) -> Generator[None]:
    """Replace `COMPONENT_BACKENDS` for the block.

    Goes through `override_next_settings`, so `components_manager` rebuilds.
    """
    with override_next_settings(COMPONENT_BACKENDS=list(configs)):
        # Reading the backends builds them now, so the block sees the swapped list.
        _ = components_manager.backends
        yield


@dataclass(slots=True)
class AssetCollectorProxy:
    """Handle that exposes the collector most recently built inside a patch."""

    collector: AssetCollector | None = None


@contextlib.contextmanager
def patch_asset_collector(
    factory: Callable[[], AssetCollector] | None = None,
) -> Generator[AssetCollectorProxy]:
    """Make every collector of the block through `factory`, the manager's build else.

    The swap sits on the factory port, so a settings override inside the block keeps it.
    """
    proxy = AssetCollectorProxy()

    def _create() -> AssetCollector:
        collector = (
            factory() if factory is not None else get_asset_manager().build_collector()
        )
        proxy.collector = collector
        return collector

    previous = collector_factory.swap(_create)
    try:
        yield proxy
    finally:
        collector_factory.swap(previous)


__all__ = [
    "AssetCollectorProxy",
    "override_component_backends",
    "override_dependency",
    "override_form_action",
    "override_next_settings",
    "override_provider",
    "patch_asset_collector",
]
