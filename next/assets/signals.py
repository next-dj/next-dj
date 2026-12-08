"""Django signals emitted across the asset pipeline."""

from django.dispatch import Signal


asset_registered: Signal = Signal(use_caching=True)
collector_finalized: Signal = Signal(use_caching=True)
html_injected: Signal = Signal(use_caching=True)
asset_backend_loaded: Signal = Signal(use_caching=True)


__all__ = [
    "asset_backend_loaded",
    "asset_registered",
    "collector_finalized",
    "html_injected",
]
