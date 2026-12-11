from catalog.deps import DFilters
from catalog.models import Category, Filters
from django.urls import reverse

from next import component


@component.context("submit_url")
def submit_url(current_category: Category | None = None) -> str:
    """Return the URL the filter form submits to, the category listing inside one."""
    if current_category is None:
        return reverse("next:page_catalog")
    return reverse(
        "next:page_catalog_category", kwargs={"category": current_category.slug}
    )


@component.context("current_filters")
def current_filters(filters: DFilters) -> Filters:
    """Return the current `Filters` snapshot used to pre-fill the form fields."""
    return filters
