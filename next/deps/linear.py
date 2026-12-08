"""Reference resolver that fills parameters without a compiled plan."""

from __future__ import annotations

import inspect
from typing import TYPE_CHECKING, Any, override

from .errors import UnansweredParameterError, UnknownDependencyError
from .introspect import (
    HINT_ERRORS,
    cached_signature,
    cached_type_hints,
    prepared_parameter,
)
from .plan import Unanswered
from .resolver import DependencyResolver


if TYPE_CHECKING:
    from collections.abc import Callable

    from .context import ResolutionContext


type _FillTarget = tuple[str, inspect.Parameter, object]
"""Name, resolved parameter, and fallback of one parameter the walk fills."""


class LinearDependencyResolver(DependencyResolver):
    """Fill each parameter from the first provider whose `can_handle` claims it.

    Selectable via `NEXT_FRAMEWORK["DEPENDENCY_RESOLVER"]`, at a full walk each.
    """

    def _fill_targets(self, func: Callable[..., Any]) -> tuple[_FillTarget, ...]:
        """Return the parameters of `func` to fill, prepared the way a compile does.

        Unresolved hints keep the raw annotations, so a later import is picked up.
        """
        try:
            signature = cached_signature(func)
        except (ValueError, TypeError):
            return ()
        try:
            hints: dict[str, Any] = cached_type_hints(func)
        except HINT_ERRORS:
            hints = {}
        targets: list[_FillTarget] = []
        for name, raw in signature.parameters.items():
            if self.skips(raw):
                continue
            param, fallback = prepared_parameter(name, raw, hints)
            targets.append((name, param, fallback))
        return tuple(targets)

    @override
    def resolve[T](
        self, func: Callable[..., T], context: ResolutionContext
    ) -> dict[str, Any]:
        """Return keyword arguments for `func` by asking every provider in turn.

        A missing dependency names the callable filled here, matching the plan replay.
        """
        self._sync_providers()
        providers = self._providers
        result: dict[str, Any] = {}
        try:
            for name, param, fallback in self._fill_targets(func):
                for provider in providers:
                    if provider.can_handle(param, context):
                        result[name] = provider.resolve(param, context)
                        break
                else:
                    if param.default is inspect.Parameter.empty:
                        Unanswered(name)(context)
                    result[name] = fallback
        except (UnknownDependencyError, UnansweredParameterError) as exc:
            exc.attribute_to(func)
            raise
        return result

    @override
    def provides(
        self,
        func: Callable[..., Any],
        param: inspect.Parameter,
        context: ResolutionContext,
    ) -> bool:
        """Return whether a provider fills `param` of `func` in `context`.

        The walk sees the signature's own parameter, so a foreign name is never claimed.
        """
        self._sync_providers()
        target = next(
            (
                resolved
                for name, resolved, _fallback in self._fill_targets(func)
                if name == param.name
            ),
            None,
        )
        if target is None:
            return False
        return any(provider.can_handle(target, context) for provider in self._providers)


__all__ = ["LinearDependencyResolver"]
