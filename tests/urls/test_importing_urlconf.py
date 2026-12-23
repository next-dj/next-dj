from contextlib import AbstractContextManager
from pathlib import Path

import pytest
from django.core.exceptions import ImproperlyConfigured
from django.test import Client

from tests.support import write_app, write_urlconf
from tests.support.urlconfs import two_hosts


_PATTERNS = 'urlpatterns = [path("s/", pages("shop"))]\n'
_EAGER = 'HOME = reverse("next:page_h", urlconf="reversed_main_urls")\n'
_LAZY = 'HOME = reverse_lazy("next:page_h", urlconf="reversed_main_urls")\n'


def _reversing_project(root: Path, body: str) -> AbstractContextManager[None]:
    """Serve a second URLconf whose module reverses a page of the root one in `body`."""
    write_app(root, "home", {"pages": ("h",)})
    write_app(root, "shop", {"pages": ("cart",)})
    main = write_urlconf(root, "reversed_main_urls", 'path("", include("next.urls"))')
    (root / "reversing_urls.py").write_text(
        "from django.urls import path, reverse, reverse_lazy\n\n"
        f"from next.urls import pages\n\n\n{body}"
    )
    return two_hosts(root, "home", "shop", main=main, sub="reversing_urls")


class TestUrlconfThatReversesOnImport:
    """The pages of `next.urls` wait until every served URLconf has its patterns."""

    def test_a_reverse_above_the_patterns_is_refused(self, tmp_path) -> None:
        with (
            _reversing_project(tmp_path, _EAGER + _PATTERNS),
            pytest.raises(ImproperlyConfigured, match=r"Use reverse_lazy\(\) for a"),
        ):
            Client().get("/h/")

    @pytest.mark.parametrize(
        ("url", "status"),
        [pytest.param("/h/", 200, id="own"), pytest.param("/cart/", 404, id="claimed")],
    )
    @pytest.mark.parametrize(
        "body",
        [
            pytest.param(_LAZY + _PATTERNS, id="lazy"),
            pytest.param(_PATTERNS + _EAGER, id="below-the-patterns"),
        ],
    )
    def test_any_other_reverse_leaves_the_routes_whole(
        self, tmp_path, body, url, status
    ) -> None:
        with _reversing_project(tmp_path, body):
            assert Client().get(url).status_code == status
