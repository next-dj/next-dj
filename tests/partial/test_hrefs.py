import pytest
from django.test import RequestFactory

from next.partial.hrefs import local_path, same_site, web
from tests.support.cases.hrefs import (
    HOSTED_HREFS,
    HOSTLESS_HREFS,
    UNSAFE_HREFS,
    HrefCase,
)


@pytest.fixture()
def page_request(rf: RequestFactory):
    """Return a GET of a nested page of the test host."""
    return rf.get("/shop/list/")


class TestWeb:
    """`web` admits an http or https URL that names its host and nothing else."""

    @pytest.mark.parametrize("case", HOSTED_HREFS, ids=lambda case: case.id)
    def test_a_web_href_passes(self, case: HrefCase) -> None:
        assert web(case.href)

    @pytest.mark.parametrize(
        "case", [*UNSAFE_HREFS, *HOSTLESS_HREFS], ids=lambda case: case.id
    )
    def test_an_unsafe_href_is_refused(self, case: HrefCase) -> None:
        assert not web(case.href)


class TestSameSite:
    """`same_site` holds for a path and for the host and scheme of the request."""

    @pytest.mark.parametrize(
        "href",
        ["/sheet/1/", "sheet/1/", "?page=2", "http://testserver/sheet/1/"],
        ids=["path", "relative", "query", "own-host"],
    )
    def test_an_href_of_this_site_holds(self, page_request, href: str) -> None:
        assert same_site(href, page_request)

    @pytest.mark.parametrize(
        "href",
        [
            "https://elsewhere.test/sheet/1/",
            "//elsewhere.test/sheet/1/",
            "javascript:/sheet/1/",
            "ftp://testserver/sheet/1/",
            "//[/x",
            "http://[::1/x",
        ],
        ids=["host", "scheme-relative", "script", "ftp", "bracket", "open-bracket"],
    )
    def test_any_other_href_does_not(self, page_request, href: str) -> None:
        assert not same_site(href, page_request)

    def test_a_long_path_holds_past_the_url_cap_of_django(self, page_request) -> None:
        assert same_site("/" + "a" * 3000, page_request)

    def test_a_plain_link_on_a_secure_page_does_not(self, rf: RequestFactory) -> None:
        secure = rf.get("/shop/", secure=True)
        assert not same_site("http://testserver/sheet/1/", secure)


class TestLocalPath:
    """`local_path` names the path an href of this site leads to, else nothing."""

    @pytest.mark.parametrize(
        ("href", "path"),
        [
            ("/sheet/1/?tab=a#top", "/sheet/1/"),
            ("sheet/1/", "/shop/list/sheet/1/"),
            ("../sheet/1/", "/shop/sheet/1/"),
            ("?page=2", "/shop/list/"),
            ("http://testserver/sheet/1/", "/sheet/1/"),
            ("//testserver/sheet/1/", "/sheet/1/"),
        ],
        ids=["absolute", "relative", "parent", "query", "own-host", "scheme-relative"],
    )
    def test_an_href_of_this_site_resolves(
        self, page_request, href: str, path: str
    ) -> None:
        assert local_path(href, page_request) == path

    @pytest.mark.parametrize(
        "href",
        ["https://elsewhere.test/sheet/1/", "javascript:/sheet/1/", "//[/x"],
        ids=["host", "script", "bracket"],
    )
    def test_any_other_href_names_no_path(self, page_request, href: str) -> None:
        assert local_path(href, page_request) is None
