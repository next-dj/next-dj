"""Django signals emitted by the seo subsystem."""

from django.dispatch import Signal


sitemap_backend_loaded: Signal = Signal(use_caching=True)

sitemap_items_registered: Signal = Signal(use_caching=True)
"""Sent by `SitemapItemsRegistry` once an `@sitemap.items` callable binds its trail."""


__all__ = ["sitemap_backend_loaded", "sitemap_items_registered"]
