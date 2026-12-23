import sys
from collections.abc import Sequence
from importlib import import_module
from pathlib import Path
from types import ModuleType
from unittest.mock import patch

import pytest
from django.core.exceptions import AppRegistryNotReady
from django.urls import clear_url_caches, get_resolver, include, path
from django.urls.resolvers import RegexPattern, URLResolver
from django.utils import translation

from next.checks.urlconfs import active_urlconf
from next.urls import urlconf
from next.urls.mount import tree_router
from next.urls.urlconf import (
    MountPoint,
    ProjectMounts,
    mount_in,
    project_mounts,
    qualified,
    tree_mounts,
)
from next.utils import PageRoot, TreeMount
from tests.support import I18N, installed_apps, write_app, write_urlconf


_NEXT_URLS = 'path("", include("next.urls"))'
_WALKS_HELD = 64


class _Untouchable(Sequence):
    """A lazy pattern list the walk must leave alone."""

    def __getitem__(self, index: int) -> object:
        raise AssertionError

    def __len__(self) -> int:
        raise AssertionError


def _walked(
    root: Path, *names: str, main: str, listed: Sequence[str] = ()
) -> ProjectMounts:
    with installed_apps(
        root, *names, urlconf=main, framework={"URLCONFS": list(listed)}
    ):
        return project_mounts()


def _points(found: ProjectMounts) -> list[tuple[str | None, str]]:
    return [
        (None if point.mount is None else point.mount.app, point.at.route)
        for point in found.points
    ]


class TestUrlconfWalk:
    """The walk records every include of `next.urls` and of a `pages()` tree."""

    def test_the_framework_urlconf_is_its_own_include(self) -> None:
        at = TreeMount("next.urls")

        assert project_mounts() == ProjectMounts(
            points=(MountPoint(at),), includes=(at,)
        )

    @pytest.mark.parametrize(
        ("entries", "points", "includes"),
        [
            pytest.param(
                ('path("app/", include("next.urls"))',),
                [(None, "app/")],
                ["app/"],
                id="prefixed-include",
            ),
            pytest.param(
                ('path("audit/", pages("audit"))',),
                [("audit", "audit/")],
                [],
                id="not-included",
            ),
            pytest.param(
                (
                    'path("a/", pages("audit"))',
                    _NEXT_URLS,
                    'path("b/", pages("audit", namespace="b"))',
                ),
                [("audit", "a/"), (None, ""), ("audit", "b/")],
                [""],
                id="around",
            ),
            pytest.param(
                (
                    'path("org/<int:org>/", include([path("audit/", pages("audit"))]))',
                    'path("x/", include([path("y/", include("next.urls"))]))',
                ),
                [("audit", "org/<int:org>/audit/"), (None, "x/y/")],
                ["x/y/"],
                id="nested",
            ),
            pytest.param(
                (
                    'path("one/", include("next.urls"))',
                    'path("two/", include("next.urls", namespace="again"))',
                ),
                [(None, "one/"), (None, "two/")],
                ["one/", "two/"],
                id="every-include",
            ),
        ],
    )
    def test_where_each_include_sits(self, tmp_path, entries, points, includes) -> None:
        write_app(tmp_path, "audit")
        main = write_urlconf(tmp_path, "walk_urls", *entries)

        found = _walked(tmp_path, "audit", main=main)

        assert _points(found) == points
        assert [at.route for at in found.includes] == includes
        assert found.claimed == {("audit", "pages") for app, _route in points if app}
        assert {point.at.urlconf for point in found.points} == {main}

    @pytest.mark.parametrize(
        ("entry", "route", "trail"),
        [
            pytest.param(
                're_path(r"^a/", include([re_path(r"^b/", pages("audit"))]))',
                "^a/b/",
                "a/b",
                id="one-anchor",
            ),
            pytest.param(
                'path("o/<int:org>/", include('
                '[re_path(r"^y/(?P<year>[0-9]{4})/", pages("audit"))]))',
                "o/<int:org>/y/(?P<year>[0-9]{4})/",
                "o/[int:org]/y/[year]",
                id="as-django-reverses-it",
            ),
        ],
    )
    def test_a_regex_include_joins_the_route_above_it(
        self, tmp_path, entry, route, trail
    ) -> None:
        write_app(tmp_path, "audit")
        main = write_urlconf(tmp_path, "regex_walk_urls", entry)

        [point] = _walked(tmp_path, "audit", main=main).points

        assert (point.at.route, point.at.trail) == (route, trail)

    def test_a_tuple_of_patterns_is_walked(self, tmp_path) -> None:
        write_app(tmp_path, "audit")
        (tmp_path / "tuple_urls.py").write_text(
            "from django.urls import path\n\n"
            "from next.urls import pages\n\n\n"
            'urlpatterns = (path("t/", pages("audit")),)\n'
        )

        found = _walked(tmp_path, "audit", main="tuple_urls")

        assert _points(found) == [("audit", "t/")]

    def test_no_lazy_sequence_is_iterated(self, tmp_path) -> None:
        write_app(tmp_path, "audit")
        main = write_urlconf(
            tmp_path, "lazy_urls", 'path("a/", pages("audit"))', _NEXT_URLS
        )

        with (
            installed_apps(tmp_path, "audit", urlconf=main),
            patch("next.urls.mount._tree_patterns") as built,
            patch("next.urls.manager._LazyUrlPatterns._patterns") as assembled,
        ):
            clear_url_caches()
            get_resolver().url_patterns.append(
                URLResolver(RegexPattern(r"^lazy/"), _Untouchable())
            )
            found = project_mounts()

        assert _points(found) == [("audit", "a/"), (None, "")]
        assert found.complete is True
        built.assert_not_called()
        assembled.assert_not_called()


class TestTreeAddress:
    """An address joins the kwargs and the namespaces of every include on the way."""

    def test_captured_groups_and_extra_kwargs_add_up(self, tmp_path) -> None:
        write_app(tmp_path, "audit")
        main = write_urlconf(
            tmp_path,
            "kwargs_walk_urls",
            're_path(r"^o/(?P<org>[0-9]+)/(x)/", include('
            '[path("a/<int:team>/", pages("audit"))]))',
            'path("t/<slug:tenant>/", include("next.urls"), {"mode": "x"})',
        )

        found = _walked(tmp_path, "audit", main=main)

        assert [point.at.kwargs for point in found.points] == [
            {"org", "team"},
            {"tenant", "mode"},
        ]

    @pytest.mark.parametrize(
        ("entry", "namespace"),
        [
            pytest.param(_NEXT_URLS, "next", id="next-urls"),
            pytest.param(
                'path("", include("next.urls", namespace="again"))',
                "again",
                id="next-urls-renamed",
            ),
            pytest.param('path("", pages("audit"))', "audit", id="tree"),
            pytest.param(
                'path("o/", include(([path("a/", pages("audit", namespace="crew"))], '
                '"outer")))',
                "outer:crew",
                id="nested",
            ),
        ],
    )
    def test_the_namespace_an_address_reverses_in(
        self, tmp_path, entry, namespace
    ) -> None:
        write_app(tmp_path, "audit")
        main = write_urlconf(tmp_path, "namespace_walk_urls", entry)

        [point] = _walked(tmp_path, "audit", main=main).points

        assert point.at.namespace == namespace

    @pytest.mark.parametrize(
        ("namespace", "name", "joined"),
        [("", "", ""), ("a:b", "", "a:b"), ("", "c", "c"), ("a:b", "c", "a:b:c")],
        ids=["empty", "namespace", "name", "both"],
    )
    def test_a_name_joins_its_namespace(self, namespace, name, joined) -> None:
        assert qualified(namespace, name) == joined


def _three_urlconfs(root: Path) -> tuple[str, list[str]]:
    for app in ("audit", "blog"):
        write_app(root, app)
    main = write_urlconf(
        root,
        "three_main_urls",
        'path("a/", pages("audit"))',
        'path("b/", pages("audit", namespace="b"))',
    )
    sub = write_urlconf(root, "three_sub_urls", _NEXT_URLS, 'path("s/", pages("blog"))')
    api = write_urlconf(root, "three_api_urls", 'path("x/", pages("audit"))')
    return main, [api, main, sub, api]


class TestSeveralUrlconfs:
    """The walk reads the root URLconf and then each listed one, each of them once."""

    def test_the_urlconfs_follow_in_order(self, tmp_path) -> None:
        main, listed = _three_urlconfs(tmp_path)

        found = _walked(tmp_path, "audit", "blog", main=main, listed=listed)

        assert [(point.at.urlconf, point.at.route) for point in found.points] == [
            ("three_main_urls", "a/"),
            ("three_main_urls", "b/"),
            ("three_api_urls", "x/"),
            ("three_sub_urls", ""),
            ("three_sub_urls", "s/"),
        ]
        assert found.claimed == {("audit", "pages"), ("blog", "pages")}

    def test_a_tree_is_one_root_with_every_address(self, tmp_path) -> None:
        main, listed = _three_urlconfs(tmp_path)

        with installed_apps(
            tmp_path, "audit", "blog", urlconf=main, framework={"URLCONFS": listed}
        ):
            roots = tree_router().page_roots()

        assert [
            (root.path, [(at.urlconf, at.route) for at in root.mounts])
            for root in roots
        ] == [
            (
                tmp_path / "audit" / "pages",
                [
                    ("three_main_urls", "a/"),
                    ("three_main_urls", "b/"),
                    ("three_api_urls", "x/"),
                ],
            ),
            (tmp_path / "blog" / "pages", [("three_sub_urls", "s/")]),
        ]

    @pytest.mark.parametrize(
        ("mounts", "expected"),
        [
            pytest.param((), (TreeMount("next.urls"),), id="with-next-urls"),
            pytest.param(
                (TreeMount("next.urls", "a/"),),
                (TreeMount("next.urls", "a/"),),
                id="of-its-own",
            ),
        ],
    )
    def test_the_addresses_of_a_tree(self, tmp_path, mounts, expected) -> None:
        assert tree_mounts(PageRoot(tmp_path, "x", mounts=mounts)) == expected


class TestWalkMemo:
    """The walk is held for one set of resolvers, whichever URLconf is active."""

    def test_a_cleared_resolver_is_walked_again(self) -> None:
        clear_url_caches()

        with patch.object(urlconf, "_unread", wraps=urlconf._unread) as unread:
            first = project_mounts()
            again = project_mounts()
            walks = unread.call_count
            clear_url_caches()
            project_mounts()

        assert first is again
        assert (walks, unread.call_count) == (1, 2)

    def test_reads_from_two_urlconfs_share_one_walk(self, tmp_path) -> None:
        write_app(tmp_path, "audit")
        main = write_urlconf(tmp_path, "shared_main_urls", _NEXT_URLS)
        sub = write_urlconf(
            tmp_path, "shared_sub_urls", 'path("a/", pages("audit"))', _NEXT_URLS
        )
        reads: list[ProjectMounts] = []

        with (
            installed_apps(
                tmp_path, "audit", urlconf=main, framework={"URLCONFS": [sub]}
            ),
            patch.object(urlconf, "_unread", wraps=urlconf._unread) as unread,
        ):
            clear_url_caches()
            for name in (main, sub, main, sub):
                with active_urlconf(name):
                    reads.append(project_mounts())

        assert all(read is reads[0] for read in reads)
        walked = [call.args[0].urlconf_name for call in unread.call_args_list]
        assert walked == [main, sub]

    def test_a_half_imported_urlconf_is_walked_again(
        self, tmp_path, monkeypatch
    ) -> None:
        write_app(tmp_path, "audit")
        main = write_urlconf(tmp_path, "whole_urls", 'path("a/", pages("audit"))')
        half = ModuleType("half_urls")
        monkeypatch.setitem(sys.modules, "half_urls", half)

        with installed_apps(
            tmp_path, "audit", urlconf=main, framework={"URLCONFS": ["half_urls"]}
        ):
            early = project_mounts()
            half.urlpatterns = [path("", include("next.urls"))]
            later = project_mounts()
            again = project_mounts()

        assert (_points(early), early.complete) == ([("audit", "a/")], False)
        assert _points(later) == [("audit", "a/"), (None, "")]
        assert later.complete is True
        assert again is later

    def test_a_registry_that_is_not_ready_is_walked_again(self, tmp_path) -> None:
        write_app(tmp_path, "audit")
        main = write_urlconf(tmp_path, "early_main_urls", _NEXT_URLS)
        sub = write_urlconf(tmp_path, "early_sub_urls", 'path("a/", pages("audit"))')

        with installed_apps(
            tmp_path, "audit", urlconf=main, framework={"URLCONFS": [sub]}
        ):
            with patch(
                "next.urls.mount.apps.get_app_configs",
                side_effect=AppRegistryNotReady("Apps aren't loaded yet."),
            ):
                early = project_mounts()
            later = project_mounts()

        assert early.complete is False
        assert ("audit", "a/") not in _points(early)
        assert _points(later) == [(None, ""), ("audit", "a/")]
        assert later.complete is True

    @pytest.mark.parametrize(
        ("main", "listed"),
        [
            pytest.param("no_such_urlconf", [], id="root"),
            pytest.param("next.urls", ["no_such_urlconf"], id="listed"),
        ],
    )
    def test_a_urlconf_that_fails_to_import_raises_on_every_read(
        self, tmp_path, main, listed
    ) -> None:
        with installed_apps(tmp_path, urlconf=main, framework={"URLCONFS": listed}):
            for _read in range(2):
                with pytest.raises(ModuleNotFoundError, match="no_such_urlconf"):
                    project_mounts()

    def test_no_root_urlconf_mounts_nothing(self, settings) -> None:
        del settings.ROOT_URLCONF

        assert project_mounts() == ProjectMounts()


class TestLocalePrefix:
    """An `i18n_patterns()` prefix is read in `LANGUAGE_CODE`, not the active one."""

    def test_the_prefix_reads_in_the_default_language(self, tmp_path) -> None:
        write_app(tmp_path, "audit", {"pages": ("log",)})
        (tmp_path / "i18n_urls.py").write_text(
            "from django.conf.urls.i18n import i18n_patterns\n"
            "from django.urls import path\n\n"
            "from next.urls import pages\n\n\n"
            'urlpatterns = i18n_patterns(path("audit/", pages("audit")))\n'
        )

        with (
            installed_apps(tmp_path, "audit", urlconf="i18n_urls", **I18N),
            translation.override("de"),
        ):
            found = project_mounts()

        assert _points(found) == [("audit", "en/audit/")]


class TestMountInAServedUrlconf:
    """A tree has the first of its addresses in the URLconf asked for, or none."""

    @pytest.mark.parametrize(
        "read", [str, import_module], ids=["dotted-path", "module"]
    )
    @pytest.mark.parametrize(
        ("name", "route"),
        [("held_main_urls", "a/"), ("held_sub_urls", "s/"), ("held_api_urls", None)],
        ids=["root", "listed", "without-the-tree"],
    )
    def test_a_module_and_its_path_name_one_urlconf(
        self, tmp_path, name, route, read
    ) -> None:
        write_app(tmp_path, "audit")
        write_urlconf(
            tmp_path,
            "held_main_urls",
            'path("a/", pages("audit"))',
            'path("b/", pages("audit", namespace="b"))',
        )
        write_urlconf(tmp_path, "held_sub_urls", 'path("s/", pages("audit"))')
        write_urlconf(tmp_path, "held_api_urls", _NEXT_URLS)

        with installed_apps(
            tmp_path,
            "audit",
            urlconf="held_main_urls",
            framework={"URLCONFS": ["held_sub_urls", "held_api_urls"]},
        ):
            [root] = tree_router().page_roots()
            at = mount_in(root, read(name))

        assert (None if at is None else (at.urlconf, at.route)) == (
            None if route is None else (name, route)
        )

    def test_no_urlconf_holds_no_address(self, tmp_path) -> None:
        assert mount_in(PageRoot(tmp_path, "x"), None) is None


class TestMountInAnotherUrlconf:
    """A URLconf no setting names is walked by itself, held for a bounded number."""

    @pytest.mark.parametrize(
        ("mounts", "entries", "route"),
        [
            pytest.param(
                (TreeMount("next.urls", "a/"),),
                ('path("t/", pages("audit"))', 'path("u/", pages("audit"))'),
                "t/",
                id="mounted-there",
            ),
            pytest.param(
                (TreeMount("next.urls", "a/"),),
                ('path("t/", include("next.urls"))',),
                None,
                id="mounted-elsewhere",
            ),
            pytest.param(
                (), ('path("t/", include("next.urls"))',), "t/", id="with-next-urls"
            ),
            pytest.param(
                (),
                (_NEXT_URLS, 'path("t/", pages("audit"))'),
                "t/",
                id="mounted-there-alone",
            ),
            pytest.param((), (), None, id="without-an-include"),
        ],
    )
    def test_the_address_of_a_tree(self, tmp_path, mounts, entries, route) -> None:
        write_app(tmp_path, "audit")
        tenant = write_urlconf(tmp_path, "tenant_urls", *entries)
        root = PageRoot(tmp_path / "audit" / "pages", "x", mounts=mounts)

        with installed_apps(tmp_path, "audit"):
            at = mount_in(root, tenant)

        assert (None if at is None else (at.urlconf, at.route)) == (
            None if route is None else (tenant, route)
        )

    def test_a_half_built_one_is_walked_again(self, tmp_path) -> None:
        root = PageRoot(tmp_path, "x")
        tenant = ModuleType("half_tenant_urls")

        early = mount_in(root, tenant)
        tenant.urlpatterns = [path("t/", include("next.urls"))]
        later = mount_in(root, tenant)
        clear_url_caches()

        assert early is None
        assert (later.urlconf, later.route) == (tenant, "t/")

    def test_alternating_reads_walk_each_one_once(self, tmp_path) -> None:
        root = PageRoot(tmp_path, "x")
        tenants = []
        for index in range(2):
            tenant = ModuleType(f"alternating_{index}_urls")
            tenant.urlpatterns = [path(f"t{index}/", include("next.urls"))]
            tenants.append(tenant)

        with patch.object(urlconf, "_unread", wraps=urlconf._unread) as unread:
            routes = [mount_in(root, tenant).route for tenant in tenants * 3]
        clear_url_caches()

        assert routes == ["t0/", "t1/"] * 3
        walked = [call.args[0].urlconf_name for call in unread.call_args_list]
        assert walked == tenants

    def test_the_walks_held_are_bounded(self, tmp_path) -> None:
        root = PageRoot(tmp_path, "x")

        for index in range(_WALKS_HELD + 1):
            tenant = ModuleType(f"crowd_{index}_urls")
            tenant.urlpatterns = []
            mount_in(root, tenant)
        clear_url_caches()

        assert len(urlconf._other_walks) == _WALKS_HELD
