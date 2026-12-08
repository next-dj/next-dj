import pytest
from django.contrib.auth.models import Group
from django.core.paginator import Page, Paginator
from django.db import connection
from django.test.utils import CaptureQueriesContext

from next.defer.connections import fresh_querysets


@pytest.mark.django_db()
class TestFreshQuerysets:
    """Each job gets lazy clones of the shell's querysets, at no query."""

    def test_unevaluated_querysets_and_pages_are_cloned_without_a_query(self) -> None:
        Group.objects.create(name="one")
        evaluated = Group.objects.all()
        list(evaluated)
        lazy = Group.objects.filter(name="one")
        page = Paginator(Group.objects.order_by("pk"), 10).page(1)
        done = Paginator(Group.objects.order_by("pk"), 10).page(1)
        list(done)
        data = {
            "lazy": lazy,
            "evaluated": evaluated,
            "page": page,
            "done": done,
            "n": 1,
        }
        with CaptureQueriesContext(connection) as queries:
            fresh = fresh_querysets(data)
        assert queries.captured_queries == []
        assert fresh["lazy"] is not lazy
        assert str(fresh["lazy"].query) == str(lazy.query)
        assert fresh["evaluated"] is evaluated
        assert fresh["page"] is not page
        assert fresh["page"].object_list is not page.object_list
        assert fresh["page"].number == page.number
        assert fresh["page"].paginator is page.paginator
        assert fresh["done"] is done
        assert fresh["n"] == 1
        assert data["lazy"] is lazy
        assert [group.name for group in fresh["page"]] == ["one"]

    def test_a_page_of_a_list_is_kept(self) -> None:
        page = Paginator(["a", "b"], 1).page(1)
        assert fresh_querysets({"page": page})["page"] is page

    def test_a_page_subclass_keeps_its_type_and_its_attributes(self) -> None:
        class Labelled(Page):
            def __init__(self, label: str, *args: object) -> None:
                super().__init__(*args)
                self.label = label

        paginator = Paginator(Group.objects.order_by("pk"), 10)
        page = Labelled("first", paginator.object_list[0:10], 1, paginator)
        page.elided = ["1", "2"]

        fresh = fresh_querysets({"page": page})["page"]

        assert type(fresh) is Labelled
        assert fresh is not page
        assert fresh.object_list is not page.object_list
        assert fresh.paginator is paginator
        assert fresh.label == "first"
        assert fresh.elided == ["1", "2"]


@pytest.mark.django_db()
class TestQuerySetContract:
    """The evaluation flag `fresh_querysets` reads is where Django keeps the rows."""

    def test_the_row_cache_stays_empty_until_the_queryset_runs(self) -> None:
        queryset = Group.objects.all()
        assert vars(queryset)["_result_cache"] is None
        list(queryset)
        assert vars(queryset)["_result_cache"] == []
