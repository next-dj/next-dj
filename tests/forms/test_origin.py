from pathlib import Path
from typing import ClassVar
from unittest.mock import MagicMock

import pytest
from django import forms as django_forms
from django.http import HttpRequest, HttpResponse, QueryDict
from django.test import RequestFactory
from django.urls import ResolverMatch, clear_script_prefix, set_script_prefix

from next.forms import Form, origin
from next.forms.build import form_action_context_callable
from next.forms.origin import (
    OriginMatch,
    _page_path_from_view,
    form_origin,
    redirect_back,
    resolve_url_to_match,
    return_path,
    url_kwargs_for_request,
)
from next.forms.uid import ORIGIN_FIELD_NAME, ORIGIN_HEADER
from next.requests import next_of
from next.utils import meta_key
from tests.support.cases.forms import (
    FORM_PAGE,
    LAYER_HOST,
    REDIRECT_BACK_CASES,
    RETURN_PATH_CASES,
    SITE_PAGES,
    URL_MATCH_CASES,
    ReturnCase,
    UrlMatchCase,
)


def _view(request: HttpRequest) -> HttpResponse:
    return HttpResponse()


def _match(url_name: str, kwargs: dict[str, object]) -> ResolverMatch:
    return ResolverMatch(_view, (), kwargs, url_name=url_name)


def _origin_post(value: str) -> QueryDict:
    post = QueryDict(mutable=True)
    post["_next_form_origin"] = value
    return post


def _sent(
    method: str, *, host: str | None = None, page: str | None = FORM_PAGE
) -> HttpRequest:
    data = {} if page is None else {ORIGIN_FIELD_NAME: page}
    meta = {} if host is None else {meta_key(ORIGIN_HEADER): host}
    factory = RequestFactory()
    send = factory.post if method == "POST" else factory.get
    return send("/_next/form/x/", data, **meta)


class TestFormOrigin:
    """`form_origin` turns the posted origin into a typed page identity."""

    def test_root_origin_resolves_to_page_source(self, http_request) -> None:
        req = http_request(method="POST", POST=_origin_post("/"))
        match = form_origin(req)
        assert match is not None
        assert match.page_path == SITE_PAGES / "page.py"
        assert match.url_kwargs == {}
        assert match.origin == "/"

    def test_typed_kwargs_come_from_url_converters(self, http_request) -> None:
        req = http_request(method="POST", POST=_origin_post("/items/42/"))
        match = form_origin(req)
        assert match is not None
        assert match.url_kwargs == {"id": 42}
        assert match.page_path == SITE_PAGES / "items" / "[int:id]" / "page.py"

    def test_query_string_is_kept_on_origin_but_not_resolved(
        self, http_request
    ) -> None:
        req = http_request(method="POST", POST=_origin_post("/items/7/?q=x"))
        match = form_origin(req)
        assert match is not None
        assert match.origin == "/items/7/?q=x"
        assert match.url_kwargs == {"id": 7}

    def test_encoded_question_mark_stays_in_its_segment(self, http_request) -> None:
        req = http_request(method="POST", POST=_origin_post("/groups/a%3Fb/?q=x"))
        match = form_origin(req)
        assert match is not None
        assert match.url_kwargs == {"name": "a?b"}
        assert match.origin == "/groups/a%3Fb/?q=x"

    @pytest.mark.parametrize(
        "host", [None, "/"], ids=("form-page", "layer-host-naming-another-page")
    )
    def test_the_header_never_names_the_form_page(self, host: str | None) -> None:
        match = form_origin(_sent("POST", host=host))
        assert match is not None
        assert match.page_path == SITE_PAGES / "items" / "[int:id]" / "page.py"
        assert match.origin == FORM_PAGE

    def test_get_request_yields_none(self) -> None:
        req = RequestFactory().get("/", {ORIGIN_FIELD_NAME: "/items/"})
        assert form_origin(req) is None

    def test_missing_origin_field_yields_none(self, http_request) -> None:
        req = http_request(method="POST", POST=QueryDict())
        assert form_origin(req) is None

    def test_unresolvable_origin_yields_none(self, http_request) -> None:
        req = http_request(method="POST", POST=_origin_post("/no/such/route/anywhere/"))
        assert form_origin(req) is None

    def test_result_is_memoised_on_the_request(self, http_request, monkeypatch) -> None:
        calls = {"n": 0}
        original = origin.resolve

        def counting_resolve(path, urlconf=None):
            calls["n"] += 1
            return original(path, urlconf=urlconf)

        monkeypatch.setattr(origin, "resolve", counting_resolve)
        req = http_request(method="POST", POST=_origin_post("/"))
        first = form_origin(req)
        second = form_origin(req)
        assert first is second
        assert calls["n"] == 1
        assert next_of(req).origin_match is first

    def test_none_result_is_memoised_too(self, http_request) -> None:
        req = http_request(method="POST", POST=QueryDict())
        assert form_origin(req) is None
        assert next_of(req).origin_match is None
        assert form_origin(req) is None

    def test_script_prefix_is_stripped_before_resolve(self, http_request) -> None:
        set_script_prefix("/app/")
        try:
            req = http_request(method="POST", POST=_origin_post("/app/items/3/"))
            match = form_origin(req)
        finally:
            clear_script_prefix()
        assert match is not None
        assert match.url_kwargs == {"id": 3}
        assert match.origin == "/app/items/3/"

    def test_per_request_urlconf_wins(self, http_request) -> None:
        req = http_request(
            method="POST",
            POST=_origin_post("/tenant/acme/"),
            urlconf="tests.forms.urls_tenant",
        )
        match = form_origin(req)
        assert match is not None
        assert match.url_kwargs == {"slug": "acme"}
        assert match.page_path == Path("/tenant/pages/page.py")

    def test_i18n_prefixed_origin_resolves_under_active_language(
        self, http_request
    ) -> None:
        req = http_request(
            method="POST",
            POST=_origin_post("/en-us/docs/intro/"),
            urlconf="tests.forms.urls_i18n",
        )
        match = form_origin(req)
        assert match is not None
        assert match.url_kwargs == {"slug": "intro"}
        assert match.page_path == Path("/i18n/pages/page.py")

    def test_i18n_origin_under_inactive_language_yields_none(
        self, http_request
    ) -> None:
        req = http_request(
            method="POST",
            POST=_origin_post("/fr/docs/intro/"),
            urlconf="tests.forms.urls_i18n",
        )
        assert form_origin(req) is None

    def test_view_without_page_path_attribute_yields_none_path(
        self, http_request
    ) -> None:
        req = http_request(
            method="POST",
            POST=_origin_post("/bare/"),
            urlconf="tests.forms.urls_tenant",
        )
        match = form_origin(req)
        assert match is not None
        assert match.page_path is None
        assert match.url_kwargs == {}


class TestResolveUrlToMatch:
    """`resolve_url_to_match` decodes a URL the way Django decodes `request.path`."""

    @pytest.mark.parametrize("case", URL_MATCH_CASES, ids=lambda case: case.id)
    def test_resolves_the_decoded_path_and_keeps_the_url(
        self, http_request, case: UrlMatchCase
    ) -> None:
        request = http_request(urlconf=case.urlconf)
        assert resolve_url_to_match(case.url, request) == OriginMatch(
            page_path=case.page_path, url_kwargs=case.url_kwargs, origin=case.url
        )

    @pytest.mark.parametrize(
        "url",
        [
            pytest.param("/%2F/evil.example.com/", id="encoded-slash"),
            pytest.param("/%5C/evil.example.com/", id="encoded-backslash"),
            pytest.param("/%09/evil.example.com/", id="encoded-tab"),
            pytest.param("/%FF/", id="invalid-utf8"),
        ],
    )
    def test_refuses_an_encoded_trick(self, http_request, url: str) -> None:
        assert resolve_url_to_match(url, http_request()) is None


class TestReturnPath:
    """`return_path` names the host of a layer POST, else the form page."""

    @pytest.mark.parametrize("case", RETURN_PATH_CASES, ids=lambda case: case.id)
    def test_the_return_page(self, case: ReturnCase) -> None:
        sent = _sent(case.method, host=case.host, page=case.page)
        assert return_path(sent) == case.expected


class TestRedirectBack:
    """`redirect_back` redirects to the return page, else to its fallback."""

    @pytest.mark.parametrize("case", REDIRECT_BACK_CASES, ids=lambda case: case.id)
    def test_the_location(self, case: ReturnCase) -> None:
        sent = _sent(case.method, host=case.host, page=case.page)
        response = redirect_back(sent, "/safe/")
        assert response.status_code == 302
        assert response.url == case.expected

    @pytest.mark.parametrize(
        ("spoken", "location"), [(True, LAYER_HOST), (False, FORM_PAGE)]
    )
    def test_a_page_outside_the_protocol_reads_no_layer_host(
        self, spoken, location: str
    ) -> None:
        def view(request: HttpRequest) -> HttpResponse:
            return HttpResponse()

        view.next_protocol = spoken
        request = _sent("POST", host=LAYER_HOST)
        request.resolver_match = ResolverMatch(view, (), {})
        assert redirect_back(request)["Location"] == location

    @pytest.mark.usefixtures("cap_redirects")
    def test_a_page_past_the_redirect_cap_uses_the_fallback(self) -> None:
        request = _sent("POST", page="/search/?q=" + "я" * 3000)
        assert redirect_back(request, fallback="/safe/").url == "/safe/"


class TestPagePathFromView:
    """`_page_path_from_view` accepts Path or str attributes."""

    def test_path_attribute_passes_through(self) -> None:
        view = MagicMock()
        view.next_page_path = Path("/x/page.py")
        assert _page_path_from_view(view) == Path("/x/page.py")

    def test_str_attribute_becomes_path(self) -> None:
        view = MagicMock()
        view.next_page_path = "/y/page.py"
        assert _page_path_from_view(view) == Path("/y/page.py")

    def test_other_types_yield_none(self) -> None:
        view = MagicMock()
        view.next_page_path = 42
        assert _page_path_from_view(view) is None


class TestUrlKwargsForRequest:
    """`url_kwargs_for_request` picks resolver kwargs or the origin match."""

    def test_dispatch_route_match_resolves_origin(self, http_request) -> None:
        match = _match("form_action", {"uid": "abcdef1234567890"})
        req = http_request(
            method="POST", POST=_origin_post("/items/5/"), resolver_match=match
        )
        assert url_kwargs_for_request(req) == {"id": 5}

    def test_dispatch_route_match_without_origin_yields_empty(
        self, http_request
    ) -> None:
        match = _match("form_action", {"uid": "abcdef1234567890"})
        req = http_request(method="POST", POST=QueryDict(), resolver_match=match)
        assert url_kwargs_for_request(req) == {}

    def test_page_resolver_kwargs_pass_through(self, http_request) -> None:
        match = _match("items_int_id", {"slug": "tea"})
        req = http_request(method="GET", resolver_match=match)
        assert url_kwargs_for_request(req) == {"slug": "tea"}

    def test_reserved_keys_are_filtered_from_resolver_kwargs(
        self, http_request
    ) -> None:
        match = _match("page", {"slug": "tea", "request": "spoof"})
        req = http_request(method="GET", resolver_match=match)
        assert url_kwargs_for_request(req) == {"slug": "tea"}

    def test_post_without_resolver_match_uses_origin(self, http_request) -> None:
        req = http_request(
            method="POST", POST=_origin_post("/items/9/"), resolver_match=None
        )
        assert url_kwargs_for_request(req) == {"id": 9}

    def test_post_without_origin_yields_empty(self, http_request) -> None:
        req = http_request(method="POST", POST=QueryDict(), resolver_match=None)
        assert url_kwargs_for_request(req) == {}

    def test_get_without_match_yields_empty(self, http_request) -> None:
        req = http_request(method="GET", resolver_match=None)
        assert url_kwargs_for_request(req) == {}


class TestOriginMatchValue:
    """`OriginMatch` is a plain frozen value object."""

    def test_fields_round_trip(self) -> None:
        match = OriginMatch(
            page_path=Path("/p/page.py"), url_kwargs={"id": 1}, origin="/p/1/"
        )
        assert match.page_path == Path("/p/page.py")
        assert match.url_kwargs == {"id": 1}
        assert match.origin == "/p/1/"

    def test_path_drops_the_query_string(self) -> None:
        match = OriginMatch(page_path=None, url_kwargs={}, origin="/p/1/?q=x&r=y")
        assert match.path == "/p/1/"

    def test_path_equals_the_origin_without_a_query(self) -> None:
        match = OriginMatch(page_path=None, url_kwargs={}, origin="/p/1/")
        assert match.path == "/p/1/"


class TestSiblingFormReRenderKwargs:
    """Sibling forms built on a dispatch POST see typed origin kwargs, not the uid."""

    def test_sibling_get_initial_receives_origin_kwargs(self, http_request) -> None:
        class SiblingInitialForm(Form):
            name = django_forms.CharField(max_length=10, required=False)

            seen: ClassVar[list] = []

            @classmethod
            def get_initial(cls, request: HttpRequest, **kwargs) -> dict:
                cls.seen.append(dict(kwargs))
                return {}

        match = _match("form_action", {"uid": "abcdef1234567890"})
        req = http_request(
            method="POST", POST=_origin_post("/items/5/"), resolver_match=match
        )
        form_action_context_callable(SiblingInitialForm)(req)
        assert SiblingInitialForm.seen == [{"id": 5}]
