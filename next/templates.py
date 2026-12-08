"""The template backend a project names in `TEMPLATES` to compile next.dj templates."""

from __future__ import annotations

import pkgutil
from importlib import import_module
from typing import ClassVar

from django.template import Library

import next.templatetags
from next.djx import Backend


def tag_libraries() -> tuple[str, ...]:
    """Return the dotted name of each `next.templatetags` module with a Library."""
    package = next.templatetags
    found: list[str] = []
    for info in pkgutil.iter_modules(package.__path__, f"{package.__name__}."):
        module = import_module(info.name)
        if isinstance(getattr(module, "register", None), Library):
            found.append(info.name)
    return tuple(found)


class NextTemplates(Backend):
    """`DjangoTemplates` with every next.dj tag library as a builtin.

    The project's `OPTIONS` pass through, its builtins listed ahead of the framework's.
    """

    libraries: ClassVar[tuple[str, ...]] = tag_libraries()


__all__ = ["NextTemplates", "tag_libraries"]
