from contextlib import AbstractContextManager
from io import StringIO
from pathlib import Path

import pytest
from django.core.management import CommandError, call_command

from tests.support import write_app, write_urlconf
from tests.support.urlconfs import two_hosts, write_ask_page


pytestmark = pytest.mark.usefixtures("form_registries")

_MAIN = "listed_main_urls"
_SUB = "listed_sub_urls"
_NEXT_URLS = 'path("", include("next.urls"))'
_FRAMEWORK_VIEWS = (
    ("view", "/_next/csrf/"),
    ("view", "/_next/routes/<str:digest>/"),
    ("view", "/_next/form/<str:uid>/"),
)


def _project(root: Path, *, lone: bool = False) -> AbstractContextManager[None]:
    """Serve the pages of `home` on both hosts and a tree of `subs` on the second."""
    write_app(root, "home", {"pages": ("h",)})
    write_app(root, "subs", {"link": ()})
    write_ask_page(root / "subs" / "link", "form")
    main = write_urlconf(root, _MAIN, _NEXT_URLS)
    sub = write_urlconf(root, _SUB, 'path("l/", pages("subs", "link"))', _NEXT_URLS)
    return two_hosts(root, "home", "subs", main=main, sub=main if lone else sub)


def _rows(command: str, *args: str) -> list[list[str]]:
    out = StringIO()
    call_command(command, *args, stdout=out)
    return [line.split() for line in out.getvalue().splitlines()]


@pytest.mark.parametrize(
    ("lone", "table"),
    [
        pytest.param(
            True, [("Kind", "Endpoint"), ("page", "/h/"), *_FRAMEWORK_VIEWS], id="lone"
        ),
        pytest.param(
            False,
            [
                ("URLconf", "Kind", "Endpoint"),
                (_MAIN, "page", "/h/"),
                (_SUB, "page", "/l/form/"),
                (_SUB, "page", "/h/"),
                ("-", "action", "ask_name"),
                *((_MAIN, *view) for view in _FRAMEWORK_VIEWS),
                *((_SUB, *view) for view in _FRAMEWORK_VIEWS),
            ],
            id="two",
        ),
    ],
)
def test_permissions_names_the_urlconf_of_a_row_among_several(
    tmp_path, lone, table
) -> None:
    width = len(table[0])

    with _project(tmp_path, lone=lone):
        rows = _rows("permissions")

    of_the_project = [
        tuple(row[:width])
        for row in rows
        if "action" not in row[:2] or "(subs/link/form/page.py)" in row
    ]
    assert of_the_project == table


class TestUrlconfOption:
    """A command that takes a URL resolves it in the URLconf `--urlconf` names."""

    @pytest.mark.parametrize(
        ("args", "row"),
        [
            pytest.param(("/h/",), [_MAIN, "page", "/h/"], id="default"),
            pytest.param(
                ("/h/", "--urlconf", _MAIN), [_MAIN, "page", "/h/"], id="root"
            ),
            pytest.param(
                ("/h/", "--urlconf", _SUB), [_SUB, "page", "/h/"], id="page-of-both"
            ),
            pytest.param(
                ("/_next/csrf/", "--urlconf", _SUB),
                [_SUB, "view", "/_next/csrf/"],
                id="view",
            ),
        ],
    )
    def test_permissions_lists_the_row_of_the_chosen_one(
        self, tmp_path, args, row
    ) -> None:
        with _project(tmp_path):
            [_header, found] = _rows("permissions", *args)

        assert found[:3] == row

    def test_permissions_refuses_the_option_without_a_url(self, tmp_path) -> None:
        with (
            _project(tmp_path),
            pytest.raises(CommandError, match="so pass the URL too"),
        ):
            _rows("permissions", "--urlconf", _SUB)

    def test_showmetadata_shows_the_page_of_the_chosen_one(self, tmp_path) -> None:
        with _project(tmp_path):
            rows = _rows("showmetadata", "/l/form/", "--urlconf", _SUB)

        assert rows == [[str(tmp_path / "subs" / "link" / "form" / "page.py")]]

    @pytest.mark.parametrize(
        "lone", [pytest.param(True, id="lone"), pytest.param(False, id="two")]
    )
    @pytest.mark.parametrize(
        ("command", "miss"),
        [
            pytest.param(
                "permissions",
                r"No page or view answers the URL '/l/form/'{place}\.$",
                id="permissions",
            ),
            pytest.param(
                "showmetadata",
                r"^/l/form/ resolves to no URL{place}$",
                id="showmetadata",
            ),
        ],
    )
    def test_a_miss_names_the_urlconf_it_read(
        self, tmp_path, command, miss, *, lone
    ) -> None:
        place = "" if lone else f" in the URLconf '{_MAIN}'"

        with (
            _project(tmp_path, lone=lone),
            pytest.raises(CommandError, match=miss.format(place=place)),
        ):
            _rows(command, "/l/form/")

    @pytest.mark.parametrize("command", ["permissions", "showmetadata"])
    def test_a_name_the_project_does_not_serve_is_refused(
        self, tmp_path, command
    ) -> None:
        with (
            _project(tmp_path),
            pytest.raises(CommandError, match="serves no URLconf 'absent_urls'"),
        ):
            _rows(command, "/h/", "--urlconf", "absent_urls")
