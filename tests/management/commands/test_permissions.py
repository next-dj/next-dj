from io import StringIO
from pathlib import Path

import pytest
from django.conf import settings
from django.core.management import CommandError, call_command
from django.test import override_settings

from tests.support import routed, write_page
from tests.support.access import (
    COMPONENTS,
    PAGE_HEAD,
    login_required_middleware,
    page_source,
    write_access_project,
    write_guard,
)
from tests.support.cases.intercepts import zone_body


pytestmark = pytest.mark.usefixtures("form_registries")

VIEWS_URLCONF = "tests.permissions.urls_views"

SUBCLASS = "tests.permissions.test_access.LoginRequiredSubclass"


def _permissions(
    tmp_path: Path,
    *args: str,
    base_dir: Path | None,
    urlconf: str = "tests.urls.urls_namespaced",
    **framework: object,
) -> list[str]:
    root = write_access_project(tmp_path / "pages")
    out = StringIO()
    with (
        routed(root, urlconf=urlconf, COMPONENT_BACKENDS=COMPONENTS, **framework),
        override_settings(BASE_DIR=base_dir),
    ):
        call_command("permissions", *args, stdout=out)
    return out.getvalue().splitlines()


def _row(lines: list[str], kind: str, endpoint: str) -> list[str]:
    [found] = [
        line.split()[2:] for line in lines if line.split()[:2] == [kind, endpoint]
    ]
    return found


class TestPermissionsCommand:
    """`manage.py permissions` prints the rule of every endpoint and its sources."""

    def test_one_page_with_its_action_and_component(self, tmp_path) -> None:
        assert _permissions(tmp_path, "/", base_dir=tmp_path) == [
            (
                "Kind       Endpoint                      Access                      "
                "Sources"
            ),
            (
                "page       /                             public                      "
                "public (pages/page.py)"
            ),
            (
                "action     guarded_ping (pages/page.py)  login, perm auth.add_group  "
                "pages/page.py"
            ),
            (
                "component  card                          login                       "
                "pages/_components/card/component.py"
            ),
        ]

    def test_every_endpoint_without_a_url(self, tmp_path) -> None:
        lines = _permissions(tmp_path, base_dir=tmp_path)

        assert lines[0].split() == ["Kind", "Endpoint", "Access", "Sources"]
        assert [line.split(maxsplit=2)[:2] for line in lines[1:5]] == [
            ["page", "/"],
            ["page", "/broken/"],
            ["page", "/notes/<int:group>/"],
            ["page", "/open/"],
        ]
        assert lines[2].split()[2:] == ["broken", "pages/broken/page.py"]
        assert lines[3].split()[2:] == [
            "login,",
            "perm",
            "auth.change_group",
            "on",
            "auth.Group",
            "pages/notes/page.py,",
            "pages/notes/[int:group]/page.py",
        ]
        assert lines[4].split()[2:] == ["-", "-"]
        assert [line.split()[0] for line in lines[5:]].count("component") == 1
        assert lines[-1].split() == [
            "view",
            "/_next/form/<str:uid>/",
            "per",
            "action",
            "see",
            "the",
            "action",
            "rows",
        ]

    def test_an_action_names_the_file_declaring_it(self, tmp_path) -> None:
        lines = _permissions(tmp_path, base_dir=tmp_path)

        assert _row(lines, "action", "open_ping") == ["(pages/open/page.py)", "-", "-"]

    def test_without_a_base_dir_sources_stay_absolute(self, tmp_path) -> None:
        lines = _permissions(tmp_path, "/", base_dir=None)

        assert lines[1].endswith(f"public ({tmp_path / 'pages' / 'page.py'})")
        assert f"guarded_ping ({tmp_path / 'pages' / 'page.py'})" in lines[2]

    def test_a_url_nothing_answers_is_an_error(self, tmp_path) -> None:
        with pytest.raises(
            CommandError, match="No page or view answers the URL '/missing/'"
        ):
            _permissions(tmp_path, "/missing/", base_dir=tmp_path)

    def test_a_lifted_page_names_the_file_that_lifted(self, tmp_path) -> None:
        root = tmp_path / "pages"
        write_guard(root / "booking", "page.login_required(inherit=True)\n")
        write_page(
            root, "booking/[int:booking]/receipt", page_source("page.public()\n")
        )
        out = StringIO()
        with routed(root), override_settings(BASE_DIR=tmp_path):
            call_command("permissions", "/booking/1/receipt/", stdout=out)
        assert out.getvalue().splitlines()[1].split() == [
            "page",
            "/booking/<int:booking>/receipt/",
            "public",
            "public",
            "(pages/booking/[int:booking]/receipt/page.py)",
        ]


class TestPermissionsUnderTheDefaultLogin:
    """What the default login closes names what turned it on as its source."""

    def test_a_closed_page_and_action_name_the_middleware(self, tmp_path) -> None:
        with login_required_middleware():
            lines = _permissions(tmp_path, "/open/", base_dir=tmp_path)

        assert [line.split()[-3:] for line in lines[1:]] == [
            ["login", "(default)", "LoginRequiredMiddleware"],
            ["login", "(default)", "LoginRequiredMiddleware"],
            ["(pages/open/page.py)", "login", "pages/open/page.py"],
        ]

    def test_a_closed_page_and_action_name_the_setting(self, tmp_path) -> None:
        lines = _permissions(tmp_path, "/open/", base_dir=tmp_path, LOGIN_REQUIRED=True)

        assert [line.split()[-3:] for line in lines[1:3]] == [
            ["login", "(default)", "LOGIN_REQUIRED"],
            ["login", "(default)", "LOGIN_REQUIRED"],
        ]

    def test_a_subclass_names_itself(self, tmp_path) -> None:
        with override_settings(MIDDLEWARE=[*settings.MIDDLEWARE, SUBCLASS]):
            lines = _permissions(tmp_path, "/open/", base_dir=tmp_path)

        assert lines[1].split()[-1] == "LoginRequiredSubclass"


class TestPermissionsOfViews:
    """A view outside the page trees is a row, read off its `login_required` mark."""

    def test_every_view_follows_the_page_endpoints(self, tmp_path) -> None:
        lines = _permissions(tmp_path, base_dir=tmp_path, urlconf=VIEWS_URLCONF)

        views = [line.split() for line in lines if line.startswith("view ")]
        assert views[:3] == [
            ["view", "/sw.js", "?", "tests.permissions.urls_views.worker"],
            [
                "view",
                "/api/report/",
                "no",
                "login",
                "login_not_required",
                "(tests.permissions.urls_views.Report)",
            ],
            [
                "view",
                "/robots.txt",
                "no",
                "login",
                "login_not_required",
                "(tests.permissions.urls_views.robots)",
            ],
        ]
        assert [
            "view",
            "/_next/csrf/",
            "public",
            "public",
            "(next.csrf.csrf_view)",
        ] in (views)
        assert [
            "view",
            "/_next/routes/<str:digest>/",
            "public",
            "public",
            "(next.urls.scope.scope_view)",
        ] in (views)
        assert all(line.split()[0] != "view" for line in lines[: -len(views)])

    def test_under_the_middleware_an_unmarked_view_is_closed(self, tmp_path) -> None:
        with login_required_middleware():
            lines = _permissions(
                tmp_path, "/sw.js", base_dir=tmp_path, urlconf=VIEWS_URLCONF
            )

        assert lines == [
            "Kind  Endpoint  Access              Sources",
            "view  /sw.js    login (middleware)  LoginRequiredMiddleware",
        ]

    @pytest.mark.parametrize(
        ("url", "view"),
        [
            ("/account/", "account"),
            ("/staff/", "staff"),
            ("/members/", "Members"),
            ("/gate/", "Gate"),
        ],
        ids=["login", "permission", "mixin", "dispatch"],
    )
    def test_an_unmarked_view_reads_a_question_mark(self, tmp_path, url, view) -> None:
        lines = _permissions(tmp_path, url, base_dir=tmp_path, urlconf=VIEWS_URLCONF)

        assert lines[1].split() == [
            "view",
            url,
            "?",
            f"tests.permissions.urls_views.{view}",
        ]

    def test_a_url_answers_for_a_view_under_an_include(self, tmp_path) -> None:
        lines = _permissions(
            tmp_path, "/api/report/", base_dir=tmp_path, urlconf=VIEWS_URLCONF
        )

        assert lines[1:] == [
            (
                "view  /api/report/  no login  "
                "login_not_required (tests.permissions.urls_views.Report)"
            )
        ]

    def test_a_view_asking_no_login_may_still_refuse(self, tmp_path) -> None:
        lines = _permissions(
            tmp_path, "/secret/", base_dir=tmp_path, urlconf=VIEWS_URLCONF
        )

        assert lines[1:] == [
            (
                "view  /secret/  no login  "
                "login_not_required (tests.permissions.urls_views.secret)"
            )
        ]


class TestPermissionsThroughAGroup:
    """A group directory passes its inherited rule to the pages below it."""

    def test_the_page_names_the_group_file_that_closed_it(self, tmp_path) -> None:
        root = tmp_path / "pages"
        write_guard(root / "(app)", "page.login_required(inherit=True)\n")
        write_page(root, "(app)/dash")
        out = StringIO()

        with routed(root), override_settings(BASE_DIR=tmp_path):
            call_command("permissions", "/dash/", stdout=out)

        assert out.getvalue().splitlines()[1].split() == [
            "page",
            "/dash/",
            "login",
            "pages/(app)/page.py",
        ]


class TestPermissionsOfIntercepts:
    """An intercept row follows its target page row and names the zones it serves."""

    @pytest.fixture()
    def site(self, tmp_path) -> Path:
        root = tmp_path / "pages"
        write_page(root, "other")
        write_page(root, "feed/photo", page_source("page.public()\n"))
        write_page(
            root,
            "feed/(.)photo",
            f'{PAGE_HEAD}page.permission_required("auth.add_user")\n',
            body=zone_body("peek", "info"),
        )
        return root

    def _lines(self, root: Path, *args: str) -> list[str]:
        out = StringIO()
        with routed(root), override_settings(BASE_DIR=root.parent):
            call_command("permissions", *args, stdout=out)
        return out.getvalue().splitlines()

    def test_the_full_listing_places_the_row_right_after_its_target(self, site) -> None:
        lines = self._lines(site)

        rows = [line.split() for line in lines[1:]]
        assert [row[:2] for row in rows if row[0] in ("page", "intercept")] == [
            ["page", "/other/"],
            ["page", "/feed/photo/"],
            ["intercept", "/feed/photo/"],
        ]
        assert rows[2] == [
            "intercept",
            "/feed/photo/",
            "(peek,",
            "info)",
            "perm",
            "auth.add_user",
            "pages/feed/(.)photo/page.py",
        ]

    def test_a_page_url_keeps_its_intercept_row(self, site) -> None:
        lines = self._lines(site, "/feed/photo/")

        assert [line.split()[:2] for line in lines[1:]] == [
            ["page", "/feed/photo/"],
            ["intercept", "/feed/photo/"],
        ]
        assert lines[1].split()[2:] == [
            "public",
            "public",
            "(pages/feed/photo/page.py)",
        ]

    def test_the_sources_run_from_the_target_through_the_host(self, tmp_path) -> None:
        root = tmp_path / "pages"
        write_page(root, "photo/[int:pk]", page_source("page.login_required()\n"))
        write_guard(
            root / "admin",
            'page.permission_required("auth.view_group", inherit=True)\n',
        )
        write_guard(
            root / "admin" / "(...)photo",
            'page.permission_required("auth.change_group", inherit=True)\n',
        )
        write_page(
            root,
            "admin/(...)photo/[int:pk]",
            f'{PAGE_HEAD}page.permission_required("auth.add_user")\n',
            body=zone_body("peek"),
        )

        lines = self._lines(root, "/photo/1/")

        assert [line.split() for line in lines[1:]] == [
            ["page", "/photo/<int:pk>/", "login", "pages/photo/[int:pk]/page.py"],
            [
                "intercept",
                "/photo/<int:pk>/",
                "(peek)",
                "login,",
                "perm",
                "auth.view_group,",
                "perm",
                "auth.change_group,",
                "perm",
                "auth.add_user",
                "pages/photo/[int:pk]/page.py,",
                "pages/admin/page.py,",
                "pages/admin/(...)photo/page.py,",
                "pages/admin/(...)photo/[int:pk]/page.py",
            ],
        ]

    def test_a_page_url_lists_the_actions_of_its_intercepts(self, tmp_path) -> None:
        root = tmp_path / "pages"
        write_page(root, "other", f"{_ACTION_HEAD}{_ping('other_ping')}")
        write_page(
            root,
            "feed/photo",
            f"{_ACTION_HEAD}page.public()\ntemplate = 'ok'\n{_ping('photo_ping')}",
        )
        write_page(
            root,
            "feed/(.)photo",
            f'{_ACTION_HEAD}page.permission_required("auth.add_user")\n'
            f"{_ping('peek_ping')}",
            body=zone_body("peek"),
        )

        lines = self._lines(root, "/feed/photo/")

        assert [line.split()[:2] for line in lines[1:]] == [
            ["page", "/feed/photo/"],
            ["intercept", "/feed/photo/"],
            ["action", "photo_ping"],
            ["action", "peek_ping"],
        ]
        assert lines[4].split()[2:] == [
            "(pages/feed/(.)photo/page.py)",
            "perm",
            "auth.add_user",
            "pages/feed/(.)photo/page.py",
        ]


_ACTION_HEAD = "from next.forms import action\nfrom next.pages import page\n\n"


def _ping(name: str) -> str:
    return f'\n\n@action("{name}")\ndef {name}():\n    return None\n'
