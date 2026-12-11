"""Django signals emitted by the permissions subsystem."""

from django.dispatch import Signal


permission_registered: Signal = Signal(use_caching=True)
"""Sent by `PermissionRegistry` whenever `add_perm` binds a predicate to a name."""


__all__ = ["permission_registered"]
