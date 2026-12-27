"""What the parameters of a callable read of a context, through the providers."""

from __future__ import annotations

from typing import TYPE_CHECKING, Final, NamedTuple

from next.introspect import HINT_ERRORS

from .introspect import cached_signature, cached_type_hints, prepared_parameter
from .providers import READS_EVERY


if TYPE_CHECKING:
    import inspect
    from collections.abc import Callable, Iterator

    from .providers import ContextReads, ParameterProvider
    from .resolver import DependencyResolver


class CallableReads(NamedTuple):
    """The context keys a callable may read, `direct` the ones its parameters name.

    `names` holds the dependency and factory keys the callable reaches, each one once,
    and `segments` the URL kwargs it reads, one a context key beats included.
    """

    keys: frozenset[str]
    every: bool
    direct: frozenset[str] = frozenset()
    names: frozenset[str] = frozenset()
    segments: frozenset[str] = frozenset()


_NOTHING: Final = CallableReads(frozenset(), every=False)
_EVERY: Final = CallableReads(frozenset(), every=True)


def _joined(first: CallableReads, second: CallableReads) -> CallableReads:
    """Return what `first` and `second` read together."""
    return CallableReads(
        first.keys | second.keys,
        first.every or second.every,
        first.direct | second.direct,
        first.names | second.names,
        first.segments | second.segments,
    )


def _nested(reads: CallableReads, names: frozenset[str] = frozenset()) -> CallableReads:
    """Return `reads` as a dependency makes them, none of them direct."""
    return reads._replace(direct=frozenset(), names=reads.names | names)


class Analysis:
    """Find what each parameter reads through the provider the resolver claims it by.

    A provider without `static_reads` may read any key, so its parameter reads all.
    """

    __slots__ = ("providers", "resolver", "version")

    def __init__(self, resolver: DependencyResolver) -> None:
        """Read the version and then the providers once, so a racing change shows."""
        self.resolver = resolver
        self.version = resolver.version
        self.providers = resolver.providers

    def callable_reads(
        self, func: Callable[..., object], seen: frozenset[str | int]
    ) -> CallableReads:
        """Return what the parameters of `func` read, a callable seen before nothing."""
        if id(func) in seen:
            return _NOTHING
        inner = seen | {id(func)}
        found = _NOTHING
        for param in self.parameters(func):
            found = _joined(found, self.parameter_reads(param, inner))
        return found

    def parameters(self, func: Callable[..., object]) -> Iterator[inspect.Parameter]:
        """Yield each parameter of `func` the resolver fills, its hint resolved."""
        try:
            signature = cached_signature(func)
        except (ValueError, TypeError):
            return
        try:
            hints = cached_type_hints(func)
        except HINT_ERRORS:
            hints = {}
        skips = self.resolver.skips
        for name, raw in signature.parameters.items():
            if not skips(raw):
                yield prepared_parameter(name, raw, hints)[0]

    def dependency_reads(self, name: str, seen: frozenset[str | int]) -> CallableReads:
        """Return what the dependency bound to `name` reads, a cycle reading nothing."""
        if name in seen:
            return _NOTHING
        bound = self.resolver.get_dependency(name)
        if bound is None:
            return _NOTHING
        found = self.callable_reads(bound, seen | {name})
        return _nested(found, frozenset({name}))

    def parameter_reads(
        self, param: inspect.Parameter, seen: frozenset[str | int]
    ) -> CallableReads:
        """Return what the providers that may fill `param` read, in claim order."""
        found = _NOTHING
        for provider in self.providers:
            verdict = provider.static_can_handle(param)
            if verdict is False:
                continue
            found = _joined(found, self._provider_reads(provider, param, seen))
            if verdict is True:
                break
        return found

    def _provider_reads(
        self,
        provider: ParameterProvider,
        param: inspect.Parameter,
        seen: frozenset[str | int],
    ) -> CallableReads:
        """Return what `provider` reads to fill `param`, every key for one silent on it.

        Its keys, the dependencies it resolves and the callables it runs add up.
        """
        hook = getattr(provider, "static_reads", None)
        declared: ContextReads = READS_EVERY if hook is None else hook(param)
        if declared.every:
            return _EVERY
        keys = declared.keys
        found = CallableReads(
            keys | declared.nested, every=False, direct=keys, segments=declared.segments
        )
        for name in declared.dependencies:
            found = _joined(found, self.dependency_reads(name, seen))
        for key, func in declared.calls:
            names = frozenset() if key is None else frozenset({key})
            found = _joined(found, _nested(self.callable_reads(func, seen), names))
        return found


__all__ = ["Analysis", "CallableReads"]
