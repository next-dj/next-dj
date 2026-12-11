from __future__ import annotations

from contextlib import contextmanager
from fractions import Fraction
from typing import TYPE_CHECKING
from unittest.mock import patch

from django.urls.converters import REGISTERED_CONVERTERS, get_converters


if TYPE_CHECKING:
    from collections.abc import Iterator


class ThirdsConverter:
    """A converter of a project's own, which reads its digits as thirds."""

    regex = r"\d+"

    def to_python(self, value: str) -> Fraction:
        return Fraction(int(value), 3)

    def to_url(self, value: Fraction) -> str:
        return str(value * 3)


@contextmanager
def converters_registered(**converters: object) -> Iterator[None]:
    """Register `converters` by name for the block, around a fresh Django lookup."""
    get_converters.cache_clear()
    with patch.dict(REGISTERED_CONVERTERS, converters):
        yield
    get_converters.cache_clear()
