"""Django signals emitted by the compression area."""

from django.dispatch import Signal


coding_negotiated: Signal = Signal(use_caching=True)
compression_backend_loaded: Signal = Signal(use_caching=True)
response_compressed: Signal = Signal(use_caching=True)


__all__ = ["coding_negotiated", "compression_backend_loaded", "response_compressed"]
