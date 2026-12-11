"""Registry of the patch verbs the builder side of the protocol accepts."""

from typing import override

from next.caches import Registry
from next.partial.errors import BuiltinPatchOpError
from next.partial.signals import patch_op_registered


BUILTIN_OPS: frozenset[str] = frozenset(
    {
        "morph",
        "replace",
        "inner",
        "append",
        "prepend",
        "remove",
        "refresh",
        "context",
        "event",
        "toast",
        "layer.open",
        "layer.close",
        "url",
        "visit",
        "meta",
    }
)


class PatchOpRegistry(Registry):
    """Ordered record of the custom patch verbs a project adds to the built-in ones.

    Membership is what `op()` consults and the names are what the checks read.
    """

    def __init__(self) -> None:
        """Start with no custom verb on record, the built-ins seed the reads."""
        super().__init__()
        self._ordered: list[str] = []
        self._by_name: dict[str, int] = {}

    def register(self, name: str) -> None:
        """Register a custom verb and announce it to subscribers.

        A built-in raises `BuiltinPatchOpError`, since a custom handler would never run.
        """
        if name in BUILTIN_OPS:
            raise BuiltinPatchOpError(name)
        if name not in self._by_name:
            self._by_name[name] = len(self._ordered)
            self._ordered.append(name)
            self.changed()
        patch_op_registered.send(sender=type(self), name=name)

    def __contains__(self, name: object) -> bool:
        """Return True when the verb is built in or registered by a project."""
        return name in BUILTIN_OPS or name in self._by_name

    def custom_names(self) -> frozenset[str]:
        """Return every verb name a project registered itself."""
        return frozenset(self._ordered)

    @override
    def clear(self) -> None:
        """Drop every custom verb."""
        self._ordered.clear()
        self._by_name.clear()


patch_op_registry = PatchOpRegistry()


def register_patch_op(name: str) -> None:
    """Register a custom patch verb with the builder side of the protocol.

    A built-in verb raises `BuiltinPatchOpError`.
    """
    patch_op_registry.register(name)


__all__ = ["BUILTIN_OPS", "PatchOpRegistry", "patch_op_registry", "register_patch_op"]
