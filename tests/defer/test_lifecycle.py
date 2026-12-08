from pathlib import Path
from urllib.parse import urljoin

import pytest
from django.test import Client

from tests.support import routed, write_page


pytestmark = pytest.mark.django_db()


@pytest.fixture()
def catch_all(tmp_path: Path) -> Path:
    root = tmp_path / "pages"
    write_page(root, "[[slug]]", "", body="<p>{{ request.get_full_path }}</p>")
    return root


class TestFieldlessRedirect:
    """The redirect that drops the token field stays on the URL the request named."""

    @pytest.mark.parametrize(
        "path", ["//evil.com/x/", "/\\evil.com/x/", "///evil.com/"]
    )
    def test_a_hostlike_path_stays_on_the_site(self, catch_all, path) -> None:
        with routed(catch_all):
            response = Client().get("/x", PATH_INFO=path, QUERY_STRING="_nb=t&a=1")
        assert (response.status_code, response["Location"]) == (307, "?a=1")

    def test_a_token_alone_leaves_an_empty_query(self, catch_all) -> None:
        with routed(catch_all):
            response = Client().get(
                "/x", PATH_INFO="//evil.com/x/", QUERY_STRING="_nb=t"
            )
        assert (response.status_code, response["Location"]) == (307, "?")

    def test_the_followed_redirect_renders_the_page_without_the_field(
        self, catch_all
    ) -> None:
        client = Client()
        with routed(catch_all):
            redirect = client.get("/docs/a/?q=1&_nb=SENTINEL")
            response = client.get(
                urljoin("/docs/a/?q=1&_nb=SENTINEL", redirect["Location"])
            )
        assert (redirect.status_code, redirect["Location"]) == (307, "?q=1")
        assert response.status_code == 200
        assert "<p>/docs/a/?q=1</p>" in response.content.decode()
