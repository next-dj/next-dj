from __future__ import annotations

from typing import TYPE_CHECKING

from django.core.cache import cache

from next.forms.drafts import (
    FormWizardBackend,
    SessionFormWizardBackend,
    decode_draft,
    encode_draft,
)


if TYPE_CHECKING:
    from collections.abc import Mapping

    from django.http import HttpRequest

    from next.forms.drafts import WizardDraft


class ProjectSessionBackend(SessionFormWizardBackend):
    """A session backend a project extends with options of its own."""


class CountingWizardBackend(FormWizardBackend):
    """Counts backend round-trips while delegating to a real backend."""

    def __init__(self, inner: FormWizardBackend) -> None:
        """Wrap a real wizard backend and zero the round-trip counters."""
        self.inner = inner
        self.loads = 0
        self.saves = 0
        self.clears = 0

    def reset_counts(self) -> None:
        self.loads = 0
        self.saves = 0
        self.clears = 0

    def load(self, request: HttpRequest, storage_id: str) -> WizardDraft | None:
        self.loads += 1
        return self.inner.load(request, storage_id)

    def save(self, request: HttpRequest, storage_id: str, draft: WizardDraft) -> bool:
        self.saves += 1
        return self.inner.save(request, storage_id, draft)

    def clear(self, request: HttpRequest, storage_id: str, pass_id: str) -> None:
        self.clears += 1
        self.inner.clear(request, storage_id, pass_id)


class KeyedWizardBackend(FormWizardBackend):
    """Keeps each draft under the session key alone, as a project store would."""

    def __init__(self, config: Mapping[str, object] | None = None) -> None:
        """Take the settings entry every wizard backend is built from."""
        self.config = config

    @staticmethod
    def _key(request: HttpRequest, storage_id: str) -> str:
        if request.session.session_key is None:
            request.session.create()
        return f"keyed:{request.session.session_key}:{storage_id}"

    def load(self, request: HttpRequest, storage_id: str) -> WizardDraft | None:
        return decode_draft(cache.get(self._key(request, storage_id)))

    def save(self, request: HttpRequest, storage_id: str, draft: WizardDraft) -> bool:
        cache.set(self._key(request, storage_id), encode_draft(draft))
        return True

    def clear(self, request: HttpRequest, storage_id: str, pass_id: str) -> None:
        cache.delete(self._key(request, storage_id))
