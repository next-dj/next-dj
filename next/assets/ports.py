"""Assets implementation bound into the `next.ports` slot at app startup."""

from __future__ import annotations

from typing import TYPE_CHECKING, override

from next.ports import Assets

from .manager import collect_component_assets, get_asset_manager
from .runtime import ScriptInjectionPolicy


if TYPE_CHECKING:
    from pathlib import Path

    from django.http import HttpRequest

    from next.components.info import ComponentInfo

    from .collector import AssetCollector


class AssetsImpl(Assets):
    """Binds the port to the discovery and injection entry points of the area."""

    @override
    def create_collector(self) -> AssetCollector:
        """Return a fresh sink for the assets one render references."""
        return get_asset_manager().create_collector()

    @override
    def discover_page_assets(self, file_path: Path, collector: AssetCollector) -> None:
        """Collect the assets co-located with one page."""
        get_asset_manager().discover_page_assets(file_path, collector)

    @override
    def collect_component_assets(
        self, info: ComponentInfo, collector: AssetCollector | None
    ) -> None:
        """Collect the assets co-located with one composite component."""
        collect_component_assets(info, collector)

    @override
    def inject(
        self,
        html: str,
        collector: AssetCollector,
        *,
        page_path: Path,
        request: HttpRequest | None,
    ) -> str:
        """Replace every placeholder token in `html` with rendered tags."""
        return get_asset_manager().inject(
            html, collector, page_path=page_path, request=request
        )

    @override
    def runtime_loads(self) -> bool:
        """Return whether a page loads the runtime script, which every retry needs."""
        policy = get_asset_manager().script_builder().policy
        return policy is not ScriptInjectionPolicy.DISABLED


__all__ = ["AssetsImpl"]
