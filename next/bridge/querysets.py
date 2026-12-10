"""The one module that reads the private surface of a Django `QuerySet`.

Django marks no evaluated queryset publicly, so deferred jobs tell a lazy one by this.
"""

from typing import Any

from django.core.exceptions import ImproperlyConfigured
from django.db.models import QuerySet

from next.caches import pure_cache


def evaluated(queryset: QuerySet[Any, Any]) -> bool:
    """Return whether `queryset` already fetched its rows, as Django keeps them."""
    return queryset._result_cache is not None  # noqa: SLF001


@pure_cache()
def queryset_contract() -> str | None:
    """Return how `QuerySet` departs from the row cache read here, `None` if not."""
    try:
        fresh = evaluated(QuerySet[Any, Any]())
    except AttributeError:
        pass
    else:
        if not fresh:
            return None
    return (
        "django.db.models.QuerySet no longer keeps its rows as `_result_cache`, by "
        "which next.dj tells an evaluated queryset of a deferred job from a lazy one, "
        "so each job would run every queryset of its context again. Run a Django "
        "release next.dj supports."
    )


def require_queryset_contract() -> None:
    """Refuse to hand out querysets on a Django whose querysets read wrong."""
    problem = queryset_contract()
    if problem is not None:
        raise ImproperlyConfigured(problem)


__all__ = ["evaluated", "queryset_contract", "require_queryset_contract"]
