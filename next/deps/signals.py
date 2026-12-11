"""Django signals emitted by the dependency-injection layer."""

from django.dispatch import Signal


provider_registered: Signal = Signal()
"""Emitted when a `RegisteredParameterProvider` subclass registers itself."""

batch_started: Signal = Signal(use_caching=True)
"""Sent by `Loader` as a batch call begins, with the loader and its count of keys."""

batch_finished: Signal = Signal(use_caching=True)
"""Sent by `Loader` as a batch call ends, with its loader, keys, seconds and error.

The error is what the call raised, `None` once it returned.
"""


__all__ = ["batch_finished", "batch_started", "provider_registered"]
