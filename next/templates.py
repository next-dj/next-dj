"""The template backend a project names in `TEMPLATES` to compile next.dj templates."""

from __future__ import annotations

import pkgutil
from importlib import import_module
from typing import override

from django.template import Library

import next.templatetags
from next.caches import pure_cache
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


@pure_cache()
def _framework_libraries() -> tuple[str, ...]:
    """Return the tag libraries of the framework, imported on the first engine built."""
    return tag_libraries()


class NextTemplates(Backend):
    """`DjangoTemplates` with every next.dj tag library as a builtin.

    The project's `OPTIONS` pass through, its builtins listed after the framework's.
    """

    @classmethod
    @override
    def libraries(cls) -> tuple[str, ...]:
        """Return every next.dj tag library, found once the first engine is built."""
        return _framework_libraries()


__all__ = ["NextTemplates", "tag_libraries"]
