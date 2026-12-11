from __future__ import annotations

from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from django.db import transaction
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

from next.components.signals import component_rendered
from next.forms.signals import form_access_denied
from next.pages.signals import page_rendered

from .cache import invalidate_flag
from .metrics import event_count, record_event, record_render
from .models import Flag


if TYPE_CHECKING:
    from next.components import ComponentInfo


PAGES_ROOT = Path(__file__).resolve().parent / "pages"
GUARD_EVENT = "feature_guard"
DENIED_EVENT = "access_denied"


def _page_key(file_path: Path) -> str:
    """Return a stable per-page key derived from the path under `PAGES_ROOT`."""
    try:
        segments = file_path.parent.relative_to(PAGES_ROOT).parts
    except ValueError:
        return file_path.stem
    return "/".join(segments) if segments else "/"


@receiver(post_save, sender=Flag)
def _invalidate_on_save(instance: Flag, **kwargs: object) -> None:
    """Drop the cached entry once the save commits, so no reader caches the old row."""
    transaction.on_commit(partial(invalidate_flag, instance.name))


@receiver(post_delete, sender=Flag)
def _invalidate_on_delete(instance: Flag, **kwargs: object) -> None:
    """Drop the cached entry once the removal of the flag commits."""
    transaction.on_commit(partial(invalidate_flag, instance.name))


@receiver(page_rendered)
def _count_page_render(file_path: Path, **kwargs: object) -> None:
    """Count how many times each page rendered while the process is alive."""
    record_render(_page_key(file_path))


@receiver(component_rendered)
def _count_feature_guard(info: ComponentInfo, **kwargs: object) -> None:
    """Bump a counter every time the `feature_guard` component is rendered."""
    if info.name != "feature_guard":
        return
    record_event(GUARD_EVENT)


@receiver(form_access_denied)
def _count_access_denied(**kwargs: object) -> None:
    """Bump a counter whenever a form permission hook denies a request."""
    record_event(DENIED_EVENT)


def feature_guard_count() -> int:
    """Return the number of `feature_guard` component renders this process."""
    return event_count(GUARD_EVENT)


def access_denied_count() -> int:
    """Return the number of permission-hook denials this process."""
    return event_count(DENIED_EVENT)
