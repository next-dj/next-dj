from next import component
from next.urls import page_reverse


NAV_PAGES = (
    ("stats", "Live"),
    ("stats/pages", "Pages"),
    ("stats/components", "Components"),
    ("stats/forms", "Forms"),
    ("stats/assets", "Assets"),
)


@component.context("nav_items")
def nav_items() -> tuple[tuple[str, str], ...]:
    """Return the address and label of each stats tab, reversed from its page."""
    return tuple((page_reverse(page), label) for page, label in NAV_PAGES)
