"""The sitemap and robots.txt routes, served by the sitemap backends and a module."""

from . import checks, signals
from .backends import PageTreeSitemapBackend, SitemapBackend
from .decorators import sitemap
from .errors import (
    RobotsRuleError,
    SeoSourceImportError,
    SitemapEntryError,
    SitemapTrailError,
)
from .markers import RobotsRule, SitemapEntry


__all__ = [
    "PageTreeSitemapBackend",
    "RobotsRule",
    "RobotsRuleError",
    "SeoSourceImportError",
    "SitemapBackend",
    "SitemapEntry",
    "SitemapEntryError",
    "SitemapTrailError",
    "checks",
    "signals",
    "sitemap",
]
