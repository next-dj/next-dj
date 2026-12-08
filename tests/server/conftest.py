from __future__ import annotations

from contextlib import ExitStack
from typing import TYPE_CHECKING, Any

import pytest
from django.test import override_settings


if TYPE_CHECKING:
    from collections.abc import Callable, Generator


@pytest.fixture()
def apply_component_backends() -> Generator[Callable[[list[Any]], None], None, None]:
    """Install ``COMPONENT_BACKENDS`` entries with no page backends configured."""
    with ExitStack() as stack:

        def apply(entries: list[Any]) -> None:
            stack.enter_context(
                override_settings(
                    NEXT_FRAMEWORK={"PAGE_BACKENDS": [], "COMPONENT_BACKENDS": entries}
                )
            )

        yield apply
