from collections.abc import Generator

import pytest
from django.contrib.auth.models import Group
from django.db.models import QuerySet
from django.test import Client

from next.deps.objects import SCOPE_DEPENDENCY
from tests.forms import actions
from tests.support import GuardedTenantForm, bound_dependency, isolated_form_registries


# `actions` registers baseline form actions on import, so bind it for the snapshot.
_BASELINE_ACTIONS = actions


@pytest.fixture()
def client_no_csrf():
    """Test client without CSRF checks (form action POSTs supply fields manually)."""
    return Client(enforce_csrf_checks=False)


@pytest.fixture(autouse=True)
def _isolate_form_registries():
    """Snapshot and restore the form registry around each test.

    Tests that add actions see a clean slate relative to the import-time baseline.
    """
    with isolated_form_registries():
        yield


@pytest.fixture(autouse=True)
def _clear_guarded_tenant_resolutions():
    """Empty the shared provider log on the guarded form around each test.

    The list is class state, so no test reading it may depend on an earlier writer.
    """
    GuardedTenantForm.resolutions.clear()
    yield
    GuardedTenantForm.resolutions.clear()


def _every_group(scope: object) -> QuerySet[Group]:
    return Group.objects.all()


@pytest.fixture()
def open_groups(monkeypatch: pytest.MonkeyPatch) -> Generator[None, None, None]:
    """Show every group to every scope, the `visible_to` of a lookup public on purpose."""
    monkeypatch.setattr(
        Group._default_manager, "visible_to", _every_group, raising=False
    )
    with bound_dependency(SCOPE_DEPENDENCY, lambda: None):
        yield
