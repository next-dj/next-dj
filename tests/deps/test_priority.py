import pytest
from django.http import HttpRequest
from django.test import RequestFactory

from next.consent.markers import UNDECIDED, Consent
from next.deps import DependencyResolver, current_resolver
from next.forms import DForm
from next.testing import override_provider
from next.urls import DQuery, DUrl
from tests.support import AForm, DeferringProvider, OtherForm, build_mock_http_request


_REQUEST = RequestFactory().get("/?value=3")
_FORM = AForm()


def _theme(theme: HttpRequest | None = None) -> None:
    return None


def _flag(flag: str = "") -> None:
    return None


def _forms(
    form=None, exact: DForm[AForm] = None, wrong: DForm[OtherForm] = None
) -> None:
    return None


def _query(page: DQuery[int] = 1) -> None:
    return None


class TestPriorityOutcomes:
    """The plan keeps the priority verdict wherever the signature leaves it open."""

    @pytest.mark.parametrize(
        ("annotation", "expected"),
        [
            pytest.param(HttpRequest, _REQUEST, id="request"),
            pytest.param(HttpRequest | None, _REQUEST, id="optional-request"),
            pytest.param(DUrl[int], 7, id="segment"),
            pytest.param(DUrl["slug"], "seven", id="named-segment"),
            pytest.param(DQuery[int], 3, id="query"),
            pytest.param(DForm[AForm], _FORM, id="form"),
            pytest.param(Consent, UNDECIDED, id="consent"),
            pytest.param(str, "context", id="plain-name"),
        ],
    )
    def test_a_marker_beats_a_context_key_of_its_name(
        self, annotation: object, expected: object
    ) -> None:
        def fill(value) -> object:
            return value

        fill.__annotations__ = {"value": annotation}

        assert current_resolver().resolve_dependencies(
            fill,
            request=_REQUEST,
            form=_FORM,
            _context_data={"value": "context"},
            value="7",
            slug="seven",
        ) == {"value": expected}

    def test_a_query_marker_never_takes_a_segment(self) -> None:
        absent = RequestFactory().get("/list/7/")
        given = RequestFactory().get("/list/7/?page=2")
        found = [
            current_resolver().resolve_dependencies(_query, request=request, page="7")
            for request in (absent, given)
        ]
        assert found == [{"page": 1}, {"page": 2}]

    def test_the_request_annotation_takes_the_request_of_the_call(self) -> None:
        request = build_mock_http_request()
        assert current_resolver().resolve_dependencies(_theme, request=request) == {
            "theme": request
        }
        assert current_resolver().resolve_dependencies(_theme) == {"theme": None}

    def test_protocol_provider_deferring_its_verdict_is_consulted_at_resolve(
        self,
    ) -> None:
        instance = DependencyResolver()
        assert instance.resolve_dependencies(_flag) == {"flag": ""}
        instance.add_provider(DeferringProvider("flag"))
        assert instance.resolve_dependencies(_flag) == {"flag": "STUB"}

    def test_override_provider_wins_inside_the_block_only(self) -> None:
        assert current_resolver().resolve_dependencies(_flag) == {"flag": ""}
        with override_provider(DeferringProvider("flag")):
            assert current_resolver().resolve_dependencies(_flag) == {"flag": "STUB"}
        assert current_resolver().resolve_dependencies(_flag) == {"flag": ""}

    def test_dform_matches_only_the_bound_form_class(self) -> None:
        form = AForm()
        assert current_resolver().resolve_dependencies(_forms, form=form) == {
            "form": form,
            "exact": form,
            "wrong": None,
        }
        assert current_resolver().resolve_dependencies(_forms) == {
            "form": None,
            "exact": None,
            "wrong": None,
        }

    def test_dquery_falls_back_without_a_request(self) -> None:
        assert current_resolver().resolve_dependencies(_query) == {"page": 1}
        request = RequestFactory().get("/?page=3")
        assert current_resolver().resolve_dependencies(_query, request=request) == {
            "page": 3
        }
