from __future__ import annotations

import pytest

from next.forms.backends import ActionRegistration
from next.forms.manager import FormActionManager
from tests.benchmarks.factories import noop_form_handler


_REGISTRY_SIZE = 50


class TestBenchFormActionReload:
    @pytest.mark.benchmark(group="testing.isolation")
    def test_form_action_reload_only(self, benchmark) -> None:
        """Times a form-action manager reload on a private manager with a per-round populate.

        A reload drops every import-time registration, so the shared manager stays out.
        """
        manager = FormActionManager()

        def setup() -> tuple[tuple[object, ...], dict[str, object]]:
            backend = manager.default_backend
            for i in range(_REGISTRY_SIZE):
                backend.register_action(
                    ActionRegistration(
                        name=f"act_{i}",
                        file_path=__file__,
                        scope="shared",
                        handler=noop_form_handler,
                        public=True,
                    )
                )
            return (), {}

        benchmark.pedantic(manager.reload, setup=setup, rounds=200, iterations=1)
