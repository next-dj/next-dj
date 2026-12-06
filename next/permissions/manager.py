"""The object permissions of a project and the answers a backend gives about them.

Nothing here imports a model, so the area loads before the app registry is ready.
"""

import logging
from collections.abc import Callable, Iterable, Mapping
from functools import partial
from typing import Final

from django.apps import apps
from django.conf import settings
from django.db.models import Model
from django.utils.module_loading import import_string

from next.caches import IdentityMemo

from .access import auth_installed
from .markers import Test
from .registry import PermissionRegistry


logger = logging.getLogger(__name__)

_NEIGHBOURS: Final[Mapping[str, str]] = {
    "rules.permissions.ObjectPermissionBackend": "rules.permissions.perm_exists"
}


def _active(user: object) -> bool:
    """Return whether `user` is active, as an inactive one holds nothing in Django."""
    return bool(getattr(user, "is_active", False))


class PermissionManager:
    """Registers object permissions and answers `has_perm` questions about them."""

    def __init__(self, registry: PermissionRegistry | None = None) -> None:
        """Start with a registry of its own unless given one."""
        self._registry = registry if registry is not None else PermissionRegistry()
        self._models: IdentityMemo[frozenset[str]] = IdentityMemo()
        self._objectless: set[str] = set()

    @property
    def registry(self) -> PermissionRegistry:
        """Return the registry the manager reads and writes."""
        return self._registry

    @property
    def version(self) -> int:
        """Return the counter the registry bumps on every change."""
        return self._registry.version

    def add(self, name: str, predicate: Test) -> None:
        """Register `predicate` under the permission `name`."""
        self._registry.add(name, predicate)

    def is_registered(self, perm: str) -> bool:
        """Return whether `perm` is registered here."""
        return perm in self._registry

    def has_perm(self, user: object, perm: str, obj: object = None) -> bool:
        """Return whether an active `user` holds the registered `perm` on `obj`."""
        if not _active(user):
            return False
        rule = self._registry.get(perm)
        return rule is not None and self._ask(perm, rule, user, obj)

    def perms_for(self, user: object, obj: object = None) -> frozenset[str]:
        """Return every registered permission an active `user` holds on `obj`."""
        if not _active(user):
            return frozenset()
        return frozenset(
            name
            for name, rule in self._registry.items()
            if self._ask(name, rule, user, obj)
        )

    def has_module_perms(self, user: object, app_label: str) -> bool:
        """Return whether an active `user` holds any registered perm of `app_label`."""
        if not _active(user):
            return False
        prefix = f"{app_label}."
        return any(
            name.startswith(prefix) and self._ask(name, rule, user, None)
            for name, rule in self._registry.items()
        )

    def _ask(self, name: str, rule: Test, user: object, obj: object) -> bool:
        """Ask `rule` about `obj`, denying a model question a row-only rule cannot read.

        Django asks without an object for the admin and `get_all_permissions` alike.
        """
        if obj is not None:
            return bool(rule(user, obj))
        try:
            return bool(rule(user, None))
        except (AttributeError, TypeError):
            if name not in self._objectless:
                self._objectless.add(name)
                logger.warning(
                    "The predicate of %s failed without an object, so it denies.",
                    name,
                    exc_info=True,
                )
            return False

    def known(self, perm: str) -> bool:
        """Return whether `perm` names a permission something can grant.

        Django's model permissions count, so do the registered ones and a neighbour's.
        """
        if perm in self._registry or perm in self._model_permissions():
            return True
        return any(exists(perm) for exists in _neighbour_checks())

    def _model_permissions(self) -> frozenset[str]:
        """Return the permissions Django creates for the installed models.

        The set is kept while the app registry hands out the same model list.
        """
        if not auth_installed():
            return frozenset()
        models = apps.get_models()
        return self._models.get(models, partial(_permissions_of, models))

    def reset(self) -> None:
        """Drop every registered permission and the model permission memo."""
        self._registry.reset()
        self._models.forget()
        self._objectless.clear()


def _permissions_of(models: Iterable[type[Model]]) -> frozenset[str]:
    """Return the permissions Django creates for `models`."""
    found: set[str] = set()
    for model in models:
        opts = model._meta
        found.update(
            f"{opts.app_label}.{action}_{opts.model_name}"
            for action in opts.default_permissions
        )
        found.update(f"{opts.app_label}.{codename}" for codename, _ in opts.permissions)
    return frozenset(found)


def _class_paths(path: str) -> frozenset[str]:
    """Return the dotted path of the backend at `path` and of every class it inherits.

    A backend failing to import inherits nothing, which `next.permissions.E002` flags.
    """
    try:
        backend = import_string(path)
    except ImportError:
        return frozenset()
    if not isinstance(backend, type):
        return frozenset()
    return frozenset(f"{cls.__module__}.{cls.__qualname__}" for cls in backend.__mro__)


def listed_backends() -> frozenset[str]:
    """Return the dotted path of every listed authentication backend and its bases."""
    listed = settings.AUTHENTICATION_BACKENDS
    return frozenset(listed).union(*(_class_paths(path) for path in listed))


def _neighbour_checks() -> list[Callable[[str], bool]]:
    """Return the existence check of every configured compatible backend.

    A subclass counts, and the match is by name, so no unconfigured neighbour imports.
    """
    configured = listed_backends()
    checks: list[Callable[[str], bool]] = []
    for backend, path in _NEIGHBOURS.items():
        if backend not in configured:
            continue
        try:
            checks.append(import_string(path))
        except ImportError:
            continue
    return checks


permission_manager = PermissionManager()


def add_perm(name: str, predicate: Test) -> None:
    """Register `predicate` as the object permission `name`, `app_label.codename`."""
    permission_manager.add(name, predicate)


def has_perm(user: object, perm: str, obj: object = None) -> bool:
    """Return whether an active `user` holds the registered `perm` on `obj`."""
    return permission_manager.has_perm(user, perm, obj)


__all__ = [
    "PermissionManager",
    "add_perm",
    "has_perm",
    "listed_backends",
    "permission_manager",
]
