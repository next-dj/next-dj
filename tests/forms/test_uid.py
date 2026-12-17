import pytest
from django.test import RequestFactory
from django.utils.http import MAX_URL_LENGTH

from next.forms.uid import (
    MAX_ORIGIN_LENGTH,
    ORIGIN_FIELD_NAME,
    current_origin_path,
    posted_origin_path,
    validated_origin_path,
)


_LONG_QUERY_ORIGIN = "/items/?q=" + "x" * MAX_URL_LENGTH


class TestPostedOriginPath:
    """`posted_origin_path` reads the origin field of a POST and nothing else."""

    def test_post_yields_its_validated_origin(self) -> None:
        request = RequestFactory().post("/", {ORIGIN_FIELD_NAME: "/items/?q=x"})
        assert posted_origin_path(request) == "/items/?q=x"

    def test_post_with_an_over_cap_origin_yields_none(self) -> None:
        oversize = "/" + '"' * 2_500_000
        request = RequestFactory().post("/", {ORIGIN_FIELD_NAME: oversize})
        assert posted_origin_path(request) is None

    def test_post_with_an_offsite_origin_yields_none(self) -> None:
        request = RequestFactory().post("/", {ORIGIN_FIELD_NAME: "//evil.example/"})
        assert posted_origin_path(request) is None

    def test_non_post_request_yields_none(self) -> None:
        request = RequestFactory().get("/", {ORIGIN_FIELD_NAME: "/items/"})
        assert posted_origin_path(request) is None


class TestCurrentOriginPath:
    """`current_origin_path` names the URL a form should return to."""

    def test_path_without_query(self) -> None:
        request = RequestFactory().get("/admin/library/book/")
        assert current_origin_path(request) == "/admin/library/book/"

    def test_query_string_rides_along(self) -> None:
        request = RequestFactory().get(
            "/admin/library/book/", {"status__exact": "draft", "p": "2"}
        )
        assert current_origin_path(request) == (
            "/admin/library/book/?status__exact=draft&p=2"
        )

    def test_query_string_keeps_its_client_encoding(self) -> None:
        request = RequestFactory().get("/search/?q=a%20b&tag=%D1%8F")
        assert current_origin_path(request) == "/search/?q=a%20b&tag=%D1%8F"

    def test_non_ascii_path_is_percent_encoded(self) -> None:
        request = RequestFactory().get("/notes/\u0442\u0435\u0441\u0442/")
        assert current_origin_path(request) == "/notes/%D1%82%D0%B5%D1%81%D1%82/"

    def test_question_mark_in_a_segment_stays_in_the_path(self) -> None:
        request = RequestFactory().get("/groups/a%3Fb/", {"q": "1"})
        assert current_origin_path(request) == "/groups/a%3Fb/?q=1"


class TestValidatedOriginPath:
    """`validated_origin_path` keeps a same-site path and refuses everything else."""

    @pytest.mark.parametrize(
        "target", ["/items/9/", "/items/9/?q=x"], ids=("path", "path_with_query")
    )
    def test_relative_path_survives(self, target: str) -> None:
        assert validated_origin_path(target) == target

    @pytest.mark.parametrize(
        "target",
        [
            pytest.param("https://attacker.example.com/x/", id="offsite-https"),
            pytest.param("http://attacker.example.com/x/", id="offsite-http"),
            pytest.param("//attacker.example.com/x/", id="protocol-relative"),
            pytest.param("http://testserver/x/", id="same-host-absolute"),
            pytest.param("//testserver/x/", id="same-host-protocol-relative"),
        ],
    )
    def test_absolute_target_is_refused(self, target: str) -> None:
        """Only a path comes back, so no absolute URL survives, own host included."""
        assert validated_origin_path(target) is None

    @pytest.mark.parametrize(
        "target",
        [
            pytest.param("/\\attacker.example.com/x/", id="offsite-backslash"),
            pytest.param("/\\testserver/x/", id="same-host-backslash"),
            pytest.param("/\t/attacker.example.com/x/", id="tab"),
            pytest.param("/\n/attacker.example.com/x/", id="newline"),
            pytest.param("/\r/testserver/x/", id="carriage-return-same-host"),
        ],
    )
    def test_disguised_absolute_target_is_refused(self, target: str) -> None:
        """A browser drops the backslash and the control character, so both refuse."""
        assert validated_origin_path(target) is None

    def test_a_path_carrying_a_dropped_code_point_is_refused(self) -> None:
        assert validated_origin_path("/items/?q=x\ty") is None

    def test_a_path_past_the_url_length_cap_survives(self) -> None:
        """A long filter query past Django's 2048 URL cap is still a same-site path."""
        assert validated_origin_path(_LONG_QUERY_ORIGIN) == _LONG_QUERY_ORIGIN

    def test_a_path_at_the_origin_cap_survives(self) -> None:
        at_cap = "/" + "a" * (MAX_ORIGIN_LENGTH - 1)
        assert validated_origin_path(at_cap) == at_cap

    def test_a_path_past_the_origin_cap_is_refused(self) -> None:
        assert validated_origin_path("/" + "a" * MAX_ORIGIN_LENGTH) is None

    def test_the_cap_reads_the_length_before_the_strip(self) -> None:
        """Padding counts, so an over-cap value is refused without stripping it."""
        padded = " " + "/" + "a" * (MAX_ORIGIN_LENGTH - 1)
        assert validated_origin_path(padded) is None

    def test_a_long_real_page_url_survives(self) -> None:
        page_url = "/catalog/" + "b" * 3000 + "/?page=2"
        assert validated_origin_path(page_url) == page_url

    def test_a_non_string_is_refused(self) -> None:
        assert validated_origin_path(None) is None
