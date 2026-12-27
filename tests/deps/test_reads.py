import pytest

from next.deps import Depends, RegisteredParameterProvider
from next.deps.reads import Analysis, CallableReads
from next.deps.resolver import current_resolver
from tests.support import restored_provider_registry


_READING_FACTORY = Depends(lambda a: a)


def _reads(a: int, b: int = _READING_FACTORY) -> int:
    return a + b


def _plain(a: int) -> int:
    return a


def _analysed(func) -> CallableReads:
    return Analysis(current_resolver()).callable_reads(func, frozenset())


@pytest.mark.usefixtures("framework_providers")
class TestAnalysis:
    """The analysis reads a callable's keys through the providers that may fill it."""

    def test_the_keys_a_callable_reads_include_its_dependencies(self) -> None:
        found = _analysed(_reads)
        assert (found.keys, found.every) == (frozenset({"a"}), False)

    def test_a_named_key_is_direct_and_may_be_a_segment(self) -> None:
        named = frozenset({"a"})
        assert _analysed(_plain) == CallableReads(
            named, every=False, direct=named, segments=named
        )

    def test_the_segments_a_callable_reads_include_its_dependencies(self) -> None:
        def through(b: int = _READING_FACTORY) -> int:
            return b

        found = _analysed(through)
        assert (found.direct, found.segments) == (frozenset(), frozenset({"a"}))

    def test_a_provider_silent_on_its_reads_reads_every_key(self) -> None:
        with restored_provider_registry():

            class Anything(RegisteredParameterProvider):
                def can_handle(self, param, context) -> bool:
                    return param.name == "a"

                def resolve(self, param, context) -> object:
                    return 1

            found = _analysed(_plain)

        assert found.every
