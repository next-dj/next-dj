from collections.abc import Iterator
from typing import ClassVar, override

import pytest
from django.http import HttpResponse
from django.test import Client

from next.testing import init_payload
from next.urls import FilePageBackend, PageRoot
from tests.support import file_router_config_entry, write_app, write_urlconf
from tests.support.navigation import ROOT_LAYOUT
from tests.support.urlconfs import (
    MAIN_HOST,
    SUB_HOST,
    submitted,
    two_hosts,
    write_ask_page,
)


pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("form_registries")]

_PAGES = {MAIN_HOST: "/ask/", SUB_HOST: "/link/form/"}


class CountedRoots(FilePageBackend):
    """A file router that notes every read of its page trees."""

    reads: ClassVar[list[str]] = []

    @override
    def page_roots(self) -> list[PageRoot]:
        self.reads.append(self.pages_dir)
        return super().page_roots()


_ROUTER = {
    **file_router_config_entry(app_dirs=True),
    "BACKEND": f"{__name__}.{CountedRoots.__name__}",
}


@pytest.fixture(autouse=True)
def _forgotten_reads() -> Iterator[None]:
    CountedRoots.reads.clear()
    yield
    CountedRoots.reads.clear()


def _load_page(client: Client, host: str) -> HttpResponse:
    return client.get(_PAGES[host], HTTP_HOST=host)


def _post_form(client: Client, host: str) -> HttpResponse:
    return submitted(client, _PAGES[host], host=host)


def _load_route_table(client: Client, host: str) -> HttpResponse:
    document = _load_page(client, host).content.decode()
    return client.get(init_payload(document)["$router"]["routes"], HTTP_HOST=host)


@pytest.mark.parametrize("host", [MAIN_HOST, SUB_HOST])
@pytest.mark.parametrize(
    ("send", "status"),
    [
        pytest.param(_load_page, 200, id="page"),
        pytest.param(_post_form, 302, id="form"),
        pytest.param(_load_route_table, 200, id="route-table"),
    ],
)
def test_a_repeated_request_reads_no_page_tree(tmp_path, send, status, host) -> None:
    write_app(tmp_path, "home", {"pages": ()})
    write_app(tmp_path, "subs", {"link": ()})
    for tree, trail in (("home/pages", "ask"), ("subs/link", "form")):
        write_ask_page(tmp_path / tree, trail)
        (tmp_path / tree / "layout.djx").write_text(ROOT_LAYOUT)
    main = write_urlconf(tmp_path, "warm_main_urls", 'path("", include("next.urls"))')
    sub = write_urlconf(
        tmp_path,
        "warm_sub_urls",
        'path("link/", pages("subs", "link", namespace="link"))',
        'path("", include("next.urls"))',
    )
    framework = {"PAGE_BACKENDS": [_ROUTER], "ROUTER": {"ENABLED": True}}
    client = Client()

    with two_hosts(tmp_path, "home", "subs", main=main, sub=sub, framework=framework):
        for _ in range(2):
            send(client, host)
        cold = len(CountedRoots.reads)
        CountedRoots.reads.clear()
        response = send(client, host)
        warm = len(CountedRoots.reads)

    assert response.status_code == status
    assert cold > 0
    assert warm == 0
