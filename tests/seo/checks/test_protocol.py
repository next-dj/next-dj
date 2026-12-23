from pathlib import Path

import pytest

from next.seo.checks import check_sitemap_dynamic_routes
from tests.support import write_page
from tests.support.access import PAGE_HEAD
from tests.support.cases.protocol import OUTSIDE
from tests.support.checks import located, run_check, write_files


class TestDynamicRoutes:
    """next.seo.W003 asks no page outside the protocol to list its address."""

    @pytest.mark.parametrize(
        ("head", "flagged"),
        [
            pytest.param(
                PAGE_HEAD, [("next.seo.W003", "posts/[slug]/page.py")], id="inside"
            ),
            pytest.param(OUTSIDE, [], id="outside"),
        ],
    )
    def test_an_unlisted_dynamic_route(
        self, root: Path, head: str, flagged: list[tuple[str, str]]
    ) -> None:
        write_files(root, {"sitemap.py": ""})
        write_page(root, "posts/[slug]", head, body="<p>x</p>")

        messages = run_check(check_sitemap_dynamic_routes, root)

        assert located(messages, root) == flagged
