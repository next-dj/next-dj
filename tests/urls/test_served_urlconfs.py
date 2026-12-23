from collections.abc import Iterator
from io import StringIO
from pathlib import Path

import pytest
from django.core.checks import run_checks
from django.core.management import call_command
from django.test import Client

from next.assets import NextStaticFilesFinder
from next.checks import NEXT
from next.forms.uid import ORIGIN_FIELD_NAME
from next.server import iter_all_autoreload_watch_specs
from next.testing import find_form, form_action, hidden_fields
from tests.support import write_app, write_page, write_urlconf
from tests.support.access import page_source, write_guard
from tests.support.urlconfs import (
    MAIN_HOST,
    SUB_HOST,
    submitted,
    two_hosts,
    write_ask_page,
    write_lazy_urlconf,
)


pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("form_registries")]

_NEXT_URLS = 'path("", include("next.urls"))'


@pytest.fixture()
def link_tree(tmp_path: Path) -> Iterator[Path]:
    write_app(tmp_path, "home", {"pages": ("",)})
    write_app(tmp_path, "subs", {"link": ("members/list",)})
    tree = tmp_path / "subs" / "link"
    write_ask_page(tree, "form")
    (tree / "form" / "template.css").write_text("body { color: red }\n")
    write_page(tree, "private", page_source("page.login_required()\n"))
    write_guard(tree / "members", "page.login_required(inherit=True)\n")
    main = write_urlconf(tmp_path, "home_urls", _NEXT_URLS)
    sub = write_urlconf(
        tmp_path,
        "subs_urls",
        'path("link/", pages("subs", "link", namespace="link"))',
        _NEXT_URLS,
    )
    with two_hosts(tmp_path, "home", "subs", main=main, sub=sub):
        yield tree


@pytest.mark.usefixtures("link_tree")
class TestTreeOfAnotherUrlconf:
    """A tree `URLCONFS` reaches is served and reported like one of the root URLconf."""

    @pytest.mark.parametrize(
        ("name", "expected"),
        [
            pytest.param("z", (302, "/done/", False), id="valid"),
            pytest.param("", (200, None, True), id="invalid"),
        ],
    )
    def test_its_form_dispatches(self, name, expected) -> None:
        response = submitted(Client(), "/link/form/", name, host=SUB_HOST)

        answer = (
            response.status_code,
            response.get("Location"),
            b"errorlist" in response.content,
        )
        assert answer == expected

    def test_its_action_is_refused_on_another_host(self) -> None:
        client = Client()
        form = find_form(client.get("/link/form/", HTTP_HOST=SUB_HOST).content.decode())
        data = {**hidden_fields(form), ORIGIN_FIELD_NAME: "/", "name": "z"}

        answers = {
            host: client.post(form_action(form), data, HTTP_HOST=host).status_code
            for host in (MAIN_HOST, SUB_HOST)
        }

        assert answers == {MAIN_HOST: 403, SUB_HOST: 302}

    @pytest.mark.parametrize(
        "url",
        [
            pytest.param("/link/private/", id="own"),
            pytest.param("/link/members/list/", id="inherited"),
        ],
    )
    def test_its_login_rule_redirects(self, url) -> None:
        response = Client().get(url, HTTP_HOST=SUB_HOST)

        assert response.status_code == 302
        assert response["Location"] == f"/accounts/login/?next={url}"

    def test_its_access_declarations_bind(self) -> None:
        Client().get("/link/private/", HTTP_HOST=SUB_HOST)

        messages = run_checks(tags=[NEXT])

        assert [m.obj for m in messages if m.id == "next.pages.E041"] == []

    @pytest.mark.parametrize(
        ("command", "cells"),
        [
            pytest.param(
                "routes",
                {"/link/form/", "link:page_form", "subs/link/form/page.py"},
                id="routes",
            ),
            pytest.param(
                "permissions",
                {"page", "/link/private/", "login", "subs/link/private/page.py"},
                id="permissions",
            ),
        ],
    )
    def test_a_command_lists_its_pages_under_their_urlconf(
        self, command, cells
    ) -> None:
        out = StringIO()

        call_command(command, stdout=out)

        rows = [set(line.split()) for line in out.getvalue().splitlines()]
        assert any(row >= {*cells, "subs_urls"} for row in rows), out.getvalue()

    def test_the_finder_lists_its_assets(self, link_tree) -> None:
        listed = NextStaticFilesFinder().list(None)

        sources = {storage.path(name) for name, storage in listed}

        assert str(link_tree / "form" / "template.css") in sources

    def test_the_autoreloader_watches_it(self, link_tree) -> None:
        assert (link_tree.resolve(), "**/page.py") in iter_all_autoreload_watch_specs()


@pytest.mark.parametrize("served_by", [MAIN_HOST, SUB_HOST])
def test_a_page_of_next_urls_in_a_lazy_sequence_dispatches(tmp_path, served_by) -> None:
    write_app(tmp_path, "home", {"pages": ()})
    write_ask_page(tmp_path / "home" / "pages", "ask")
    lazy = write_lazy_urlconf(tmp_path, "lazy_dispatch_urls", _NEXT_URLS)
    plain = write_urlconf(tmp_path, "plain_dispatch_urls", _NEXT_URLS)
    main, sub = (lazy, plain) if served_by == MAIN_HOST else (plain, lazy)

    with two_hosts(tmp_path, "home", main=main, sub=sub):
        response = submitted(Client(), "/ask/", host=served_by)

    assert (response.status_code, response["Location"]) == (302, "/done/")


@pytest.mark.parametrize(
    ("host", "url", "status"),
    [
        pytest.param(MAIN_HOST, "/panel/", 404, id="main-root"),
        pytest.param(SUB_HOST, "/panel/", 404, id="sub-root"),
        pytest.param(SUB_HOST, "/app/panel/", 200, id="sub-prefix"),
    ],
)
def test_an_app_tree_another_urlconf_mounts_answers_under_its_prefix_alone(
    tmp_path, host, url, status
) -> None:
    write_app(tmp_path, "subs", {"pages": ("panel",)})
    main = write_urlconf(tmp_path, "unclaimed_urls", _NEXT_URLS)
    sub = write_urlconf(
        tmp_path, "claiming_urls", 'path("app/", pages("subs"))', _NEXT_URLS
    )

    with two_hosts(tmp_path, "subs", main=main, sub=sub):
        response = Client().get(url, HTTP_HOST=host)

    assert response.status_code == status


@pytest.mark.parametrize(
    ("main_apps", "sub_apps", "conflicts"),
    [
        pytest.param(["audit"], ["blog"], [], id="across"),
        pytest.param(["audit", "blog"], [], [True], id="inside-root"),
        pytest.param([], ["audit", "blog"], [True], id="inside-another"),
    ],
)
def test_equal_routes_conflict_inside_one_urlconf_alone(
    tmp_path, main_apps, sub_apps, conflicts
) -> None:
    for app in ("audit", "blog"):
        write_app(tmp_path, app, {"pages": ("log",)})
    main_mounts = [f'path("same/", pages("{app}"))' for app in main_apps]
    sub_mounts = [f'path("same/", pages("{app}"))' for app in sub_apps]
    main = write_urlconf(tmp_path, "equal_main_urls", *main_mounts, _NEXT_URLS)
    sub = write_urlconf(tmp_path, "equal_sub_urls", *sub_mounts, _NEXT_URLS)

    with two_hosts(tmp_path, "audit", "blog", main=main, sub=sub):
        messages = run_checks(tags=[NEXT])

    found = ['"same/log/"' in m.msg for m in messages if m.id == "next.urls.E007"]
    assert found == conflicts
