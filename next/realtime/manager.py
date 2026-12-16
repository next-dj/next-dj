"""Lazy selection of the configured realtime broker backend."""

from collections.abc import Mapping
from typing import Final

from django.core.exceptions import ImproperlyConfigured

from next.backends import SingleBackendManager, resolve_backend_class
from next.bridge.workers import shared_pool
from next.caches import FRAMEWORK
from next.conf.merge import FROZEN_DEFAULTS
from next.conf.scopes import scope_value

from .backends import BrokerBackend
from .signals import broker_backend_loaded


_DEFAULT_BACKEND = str(FROZEN_DEFAULTS["REALTIME"]["BROKER"]["BACKEND"])


def broker_config() -> Mapping[str, object]:
    """Return the `REALTIME.BROKER` entry, refusing anything but a mapping."""
    config = scope_value("REALTIME", "BROKER")
    if not isinstance(config, Mapping):
        msg = "NEXT_FRAMEWORK['REALTIME']['BROKER'] must be a mapping."
        raise ImproperlyConfigured(msg)
    return config


def broker_class(config: Mapping[str, object]) -> type[BrokerBackend]:
    """Resolve the concrete class a broker entry selects without building it."""
    return resolve_backend_class(config, base=BrokerBackend, default=_DEFAULT_BACKEND)


broker_manager: Final = SingleBackendManager(
    "REALTIME",
    base=BrokerBackend,
    default=_DEFAULT_BACKEND,
    signal=broker_backend_loaded,
    config=broker_config,
)
"""The broker of this process, closed and built anew when the framework reloads."""

FRAMEWORK.attach(broker_manager.close)


async def current_broker() -> BrokerBackend:
    """Return the broker, built on the shared pool so no loop waits on settings."""
    held = broker_manager.peek()
    if held is not None:
        return held
    return await shared_pool.run(broker_manager.get)


__all__ = ["broker_class", "broker_config", "broker_manager", "current_broker"]
