"""Helpers to drop registry state between tests.

Opt-in, since most Django tests expect module-level registrations to persist.
"""

from __future__ import annotations

from next.checks.common import forget_run_memos
from next.components.manager import components_manager
from next.components.modules import forget_component_modules
from next.components.sources import reset_components_manager_cache
from next.diagnostics import reset_failure_logs
from next.discovery import reset_route_manager_cache
from next.forms.manager import form_action_manager
from next.forms.registration import registration_diagnostics
from next.forms.wizard import wizard_backend_manager
from next.pages.manager import page, reset_page_registrations
from next.scripts.manager import forget_scripts
from next.seo.manager import reset_seo_sources
from next.urls.checks import reset_collected_patterns_cache


def reset_form_actions() -> None:
    """Drop cached form-action backends and reload them from settings.

    Forms register at import time, so `settings_reloaded` does not rebuild the manager.
    """
    form_action_manager.reload()


def reset_components() -> None:
    """Drop cached component backends and loaded modules so the next render reloads."""
    components_manager.reload()
    forget_component_modules()


def reset_form_registration_state() -> None:
    """Clear every form registry and registration-warning buffer for test isolation."""
    form_action_manager.clear_registries()
    registration_diagnostics.clear()
    wizard_backend_manager.reset()


def reset_registries() -> None:
    """Reset form and component registries in one call.

    Opt-in, for a test that changes `NEXT_FRAMEWORK` or registers conflicting fixtures.
    """
    reset_form_actions()
    reset_components()


def reset_component_templates() -> None:
    """Drop compiled component templates so the next render reads sources again.

    Outside `DEBUG` the loader reuses a compiled template without checking its source.
    """
    components_manager.clear_template_caches()


def reset_page_cache() -> None:
    """Drop the page template cache and source-mtime bookkeeping.

    `page.render` memoises the composed template string per file path.
    """
    page.clear_template_caches()


def reset_scripts() -> None:
    """Drop every discovered `scripts.py`, so the next render reads them again.

    Outside `DEBUG` a source is read once, so a test that rewrites one needs this.
    """
    forget_scripts()


def reset_seo() -> None:
    """Drop the SEO sources, backends and `@sitemap.items` registrations.

    The next request discovers them again, so a test that rewrites a source needs this.
    """
    reset_seo_sources()


def reset_check_caches() -> None:
    """Drop every per-run check cache so the next `manage.py check` reads from disk.

    A test that rewrites the page or component tree in place needs this.
    """
    reset_route_manager_cache()
    forget_run_memos()
    reset_components_manager_cache()
    reset_collected_patterns_cache()
    reset_page_registrations()
    reset_seo_sources()


__all__ = [
    "reset_check_caches",
    "reset_component_templates",
    "reset_components",
    "reset_failure_logs",
    "reset_form_actions",
    "reset_form_registration_state",
    "reset_page_cache",
    "reset_registries",
    "reset_scripts",
    "reset_seo",
]
