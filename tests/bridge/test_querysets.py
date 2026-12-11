from collections.abc import Iterator

import pytest
from django.contrib.auth.models import Group
from django.core.exceptions import ImproperlyConfigured
from django.db.models import QuerySet

from next.bridge.checks import check_queryset_surface
from next.bridge.querysets import (
    evaluated,
    queryset_contract,
    require_queryset_contract,
)
from next.defer.connections import fresh_querysets


_BUILD = QuerySet.__init__


def _renamed(queryset: QuerySet, *args, **kwargs) -> None:
    _BUILD(queryset, *args, **kwargs)
    queryset._rows = vars(queryset).pop("_result_cache")


def _filled(queryset: QuerySet, *args, **kwargs) -> None:
    _BUILD(queryset, *args, **kwargs)
    queryset._result_cache = []


@pytest.fixture()
def fresh_contract() -> Iterator[None]:
    queryset_contract.cache_clear()
    yield
    queryset_contract.cache_clear()


@pytest.mark.django_db()
class TestInstalledDjango:
    """The installed Django keeps the rows of a queryset where the bridge reads them."""

    def test_a_queryset_reads_evaluated_once_it_ran(self) -> None:
        queryset = Group.objects.all()
        assert evaluated(queryset) is False
        list(queryset)
        assert evaluated(queryset) is True

    def test_the_contract_holds_and_the_check_is_silent(self, fresh_contract) -> None:
        assert queryset_contract() is None
        require_queryset_contract()
        assert check_queryset_surface() == []


class TestMovedCache:
    """A Django that moves the row cache fails the check and the first deferred job."""

    @pytest.mark.parametrize("build", [_renamed, _filled], ids=["renamed", "filled"])
    def test_the_check_and_the_jobs_refuse_with_one_text(
        self, build, monkeypatch: pytest.MonkeyPatch, fresh_contract
    ) -> None:
        monkeypatch.setattr(QuerySet, "__init__", build)
        problem = queryset_contract()
        assert problem is not None
        assert problem.startswith("django.db.models.QuerySet no longer")
        [error] = check_queryset_surface()
        assert (error.id, error.msg) == ("next.bridge.E005", problem)
        assert error.hint == "Install a supported Django release."
        with pytest.raises(ImproperlyConfigured) as raised:
            fresh_querysets({})
        assert str(raised.value) == problem
