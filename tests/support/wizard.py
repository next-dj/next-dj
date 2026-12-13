from __future__ import annotations

from typing import TYPE_CHECKING

from next.forms.drafts import FormWizardBackend


if TYPE_CHECKING:
    from django.http import HttpRequest

    from next.forms.drafts import WizardDraft


class CountingWizardBackend(FormWizardBackend):
    """Counts backend round-trips while delegating to a real backend."""

    def __init__(self, inner: FormWizardBackend) -> None:
        """Wrap a real wizard backend and zero the round-trip counters."""
        self.inner = inner
        self.loads = 0
        self.saves = 0
        self.claims = 0
        self.releases = 0
        self.clears = 0

    def reset_counts(self) -> None:
        self.loads = 0
        self.saves = 0
        self.claims = 0
        self.releases = 0
        self.clears = 0

    def load(self, request: HttpRequest, storage_id: str) -> WizardDraft | None:
        self.loads += 1
        return self.inner.load(request, storage_id)

    def save(self, request: HttpRequest, storage_id: str, draft: WizardDraft) -> bool:
        self.saves += 1
        return self.inner.save(request, storage_id, draft)

    def claim(self, request: HttpRequest, storage_id: str, draft: WizardDraft) -> bool:
        self.claims += 1
        return self.inner.claim(request, storage_id, draft)

    def release(
        self, request: HttpRequest, storage_id: str, draft: WizardDraft
    ) -> None:
        self.releases += 1
        self.inner.release(request, storage_id, draft)

    def clear(self, request: HttpRequest, storage_id: str, run: str) -> None:
        self.clears += 1
        self.inner.clear(request, storage_id, run)
