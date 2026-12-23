import pytest
from django.test import Client

from next.testing import init_payload
from tests.support import write_app
from tests.support.navigation import ROOT_LAYOUT
from tests.support.urlconfs import two_languages, write_language_urlconf


def _router(client: Client, code: str) -> dict[str, object]:
    document = client.get(f"/{code}/about/").content.decode()
    return init_payload(document)["$router"]


@pytest.mark.parametrize(
    "order",
    [
        pytest.param(("en", "fr"), id="english-first"),
        pytest.param(("fr", "en"), id="french-first"),
    ],
)
def test_each_language_names_its_own_route_table_and_exclusions(
    tmp_path, order
) -> None:
    app = write_app(tmp_path, "guide", {"pages": ("about",)})
    (app / "pages" / "layout.djx").write_text(ROOT_LAYOUT)
    urlconf = write_language_urlconf(
        tmp_path, 'path("admin/", admin.site.urls)', 'path("", include("next.urls"))'
    )
    client = Client()

    with two_languages(
        tmp_path,
        "django.contrib.admin.apps.SimpleAdminConfig",
        "guide",
        urlconf=urlconf,
        framework={"ROUTER": {"ENABLED": True}},
    ):
        entries = [_router(client, code) for code in order]

    tables = [entry["routes"].partition("_next/")[0] for entry in entries]
    excluded = [
        [prefix for prefix in entry["exclude"] if prefix.endswith("/admin/")]
        for entry in entries
    ]
    assert tables == [f"/{code}/" for code in order]
    assert excluded == [[f"/{code}/admin/"] for code in order]
