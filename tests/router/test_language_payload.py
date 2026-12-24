from pathlib import Path

import pytest
from django.test import Client

from next.testing import init_payload
from tests.support import write_app
from tests.support.navigation import ROOT_LAYOUT
from tests.support.urlconfs import two_languages, write_language_urlconf


def _router(client: Client, code: str) -> dict[str, object]:
    document = client.get(f"/{code}/about/").content.decode()
    return init_payload(document)["$router"]


def _admin(entry: dict[str, object]) -> list[str]:
    return [prefix for prefix in entry["exclude"] if prefix.endswith("/admin/")]


@pytest.mark.parametrize(
    "order",
    [
        pytest.param(("en", "fr"), id="english-first"),
        pytest.param(("fr", "en"), id="french-first"),
    ],
)
class TestEachLanguage:
    """A document names the route table or the exclusions of its own language."""

    def _entries(
        self, root: Path, order: tuple[str, ...], **router: object
    ) -> list[dict[str, object]]:
        app = write_app(root, "guide", {"pages": ("about",)})
        (app / "pages" / "layout.djx").write_text(ROOT_LAYOUT)
        urlconf = write_language_urlconf(
            root, 'path("admin/", admin.site.urls)', 'path("", include("next.urls"))'
        )
        client = Client()
        with two_languages(
            root,
            "django.contrib.admin.apps.SimpleAdminConfig",
            "guide",
            urlconf=urlconf,
            framework={"ROUTER": {"ENABLED": True, **router}},
        ):
            return [_router(client, code) for code in order]

    def test_the_table_is_its_own_and_no_admin_is_named(self, tmp_path, order) -> None:
        entries = self._entries(tmp_path, order)
        tables = [entry["routes"].partition("_next/")[0] for entry in entries]
        assert tables == [f"/{code}/" for code in order]
        assert [_admin(entry) for entry in entries] == [[], []]

    def test_the_admin_is_excluded_by_its_own_prefix(self, tmp_path, order) -> None:
        entries = self._entries(tmp_path, order, SCOPE="all")
        assert [_admin(entry) for entry in entries] == [
            [f"/{code}/admin/"] for code in order
        ]
