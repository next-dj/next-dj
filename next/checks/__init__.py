"""Shared system-check tags and the registration every `next-dj` check goes through."""

import functools
import inspect
from collections.abc import Callable, Iterable
from contextvars import ContextVar
from pathlib import Path, PurePath

from django.apps import AppConfig, apps
from django.core import checks

from next.errors import SettingError

from .codes import CheckCode, declared_codes


NEXT: str = "next"
"""Shared system-check tag that selects every `next-dj` check."""

SEO: str = "seo"
"""System-check tag selecting the `next.seo` checks."""

CHECKING: ContextVar[bool] = ContextVar("next_checking", default=False)
"""Whether a framework check runs, so a read of a mistyped setting raises to yield."""

type Check = Callable[..., list[checks.CheckMessage]]


class _Selection:
    """The installed apps a `manage.py check <app>` run names, and every app's tree."""

    __slots__ = ("_labels", "_trees")

    def __init__(self, chosen: Iterable[AppConfig]) -> None:
        """Hold the labels chosen and the resolved tree of every installed app."""
        self._labels = frozenset(config.label for config in chosen)
        self._trees = sorted(
            (
                (Path(config.path).resolve(), config.label)
                for config in apps.get_app_configs()
            ),
            key=lambda tree: len(tree[0].parts),
            reverse=True,
        )

    def _owner_of_path(self, path: Path) -> str | None:
        """Return the label of the deepest installed app holding `path`, if any."""
        resolved = path.resolve()
        return next(
            (label for tree, label in self._trees if resolved.is_relative_to(tree)),
            None,
        )

    def _owner(self, obj: object) -> str | None:
        """Return the label of the app `obj` belongs to, `None` for a project one."""
        if isinstance(obj, PurePath | str):
            path = Path(obj)
            return self._owner_of_path(path) if path.is_absolute() else None
        if inspect.isclass(obj) or inspect.isfunction(obj):
            config = apps.get_containing_app_config(obj.__module__)
            return None if config is None else config.label
        return None

    def keeps(self, message: checks.CheckMessage) -> bool:
        """Whether `message` concerns a chosen app or the project as a whole."""
        owner = self._owner(message.obj)
        return owner is None or owner in self._labels


def _narrowed(
    messages: list[checks.CheckMessage], app_configs: object
) -> list[checks.CheckMessage]:
    """Return `messages` without the ones about an installed app the run left out.

    Django passes the apps a run names, so a report on another app's file or class goes.
    """
    if not isinstance(app_configs, list | tuple) or not messages:
        return messages
    selection = _Selection(app_configs)
    return [message for message in messages if selection.keeps(message)]


def register(*tags: str, deploy: bool = False) -> Callable[[Check], Check]:
    """Register a check under `tags` that yields to the check of an unusable setting.

    That check names the value, so one mistake reads as one report rather than a crash.
    """

    def wrap(check: Check) -> Check:
        @functools.wraps(check)
        def run(*args: object, **kwargs: object) -> list[checks.CheckMessage]:
            token = CHECKING.set(True)
            try:
                messages = check(*args, **kwargs)
            except SettingError:
                return []
            finally:
                CHECKING.reset(token)
            return _narrowed(messages, kwargs.get("app_configs"))

        checks.register(*tags, deploy=deploy)(run)
        return run

    return wrap


__all__ = ["NEXT", "SEO", "CheckCode", "declared_codes", "register"]
