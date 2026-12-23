from collections.abc import Sequence

import pytest
from django.http import HttpRequest, HttpResponse
from django.test import override_settings
from django.test.utils import override_script_prefix
from django.urls import URLResolver, include, path
from django.urls.resolvers import RegexPattern, RoutePattern
from django.utils import translation

from next.checks.urlconfs import active_urlconf
from next.urlconfs import (
    current_urlconf,
    language_prefixes,
    served_urlconfs,
    url_place,
    walk,
)
from tests.support import I18N, I18N_PREFIXED_URLCONF, I18N_URLCONF, NAMESPACED_URLCONF


class _Untouchable(Sequence):
    """A pattern sequence nothing may read."""

    def __getitem__(self, index: int) -> object:
        raise AssertionError

    def __len__(self) -> int:
        raise AssertionError


def _view(request: HttpRequest) -> HttpResponse:
    return HttpResponse()


class TestServedUrlconfs:
    """The root URLconf leads the ones `URLCONFS` lists, each of them once."""

    @pytest.mark.parametrize(
        ("root", "listed", "served"),
        [
            pytest.param("main", [], ("main",), id="root-alone"),
            pytest.param("main", ["sub", "api"], ("main", "sub", "api"), id="listed"),
            pytest.param(
                "main",
                ["sub", "main", "api", "sub"],
                ("main", "sub", "api"),
                id="twice",
            ),
            pytest.param(None, ["sub"], (), id="no-root"),
            pytest.param("", ["sub"], (), id="empty-root"),
        ],
    )
    def test_the_order_of_the_served_ones(self, root, listed, served) -> None:
        with override_settings(ROOT_URLCONF=root, NEXT_FRAMEWORK={"URLCONFS": listed}):
            assert served_urlconfs() == served

    def test_a_project_that_sets_no_root_serves_none(self, settings) -> None:
        del settings.ROOT_URLCONF

        assert (served_urlconfs(), current_urlconf()) == ((), None)


class TestUrlPlace:
    """An address depends on the URLconf, the script prefix and the language."""

    @pytest.mark.parametrize(
        ("active", "given", "expected"),
        [
            pytest.param(None, None, "main", id="root"),
            pytest.param("sub", None, "sub", id="active"),
            pytest.param("sub", "api", "api", id="given"),
        ],
    )
    def test_the_urlconf_an_address_is_read_in(self, active, given, expected) -> None:
        with (
            override_settings(ROOT_URLCONF="main"),
            override_script_prefix("/app/"),
            translation.override("de"),
            active_urlconf(active),
        ):
            assert url_place(given) == (expected, "/app/", "de")

    @pytest.mark.parametrize(
        ("active", "expected"),
        [
            pytest.param(None, "main", id="root"),
            pytest.param("sub", "sub", id="active"),
        ],
    )
    def test_the_current_urlconf(self, active, expected) -> None:
        with override_settings(ROOT_URLCONF="main"), active_urlconf(active):
            assert current_urlconf() == expected


@pytest.mark.parametrize(
    ("urlconf", "expected"),
    [
        pytest.param(None, (False, False), id="none"),
        pytest.param(NAMESPACED_URLCONF, (False, False), id="unprefixed"),
        pytest.param(I18N_URLCONF, (True, False), id="default-unprefixed"),
        pytest.param(I18N_PREFIXED_URLCONF, (True, True), id="default-prefixed"),
    ],
)
def test_the_language_prefixes_of_a_urlconf(urlconf, expected) -> None:
    with override_settings(**I18N):
        assert language_prefixes(urlconf) == expected


class TestWalk:
    """The walk yields every view and every include it is refused, in route order."""

    @staticmethod
    def _resolver() -> URLResolver:
        inner = [path("b/", _view), path("deep/", include([path("c/", _view)]))]
        return URLResolver(
            RegexPattern(r"^/"),
            [
                path("a/", _view),
                path("in/", include(inner)),
                URLResolver(RoutePattern("lazy/"), _Untouchable()),
                path("z/", _view),
            ],
        )

    @pytest.mark.parametrize(
        ("refused", "expected"),
        [
            pytest.param(
                {"lazy/"},
                [
                    ("", "a/"),
                    ("in/", "b/"),
                    ("in/deep/", "c/"),
                    ("", "lazy/"),
                    ("", "z/"),
                ],
                id="lazy-one",
            ),
            pytest.param(
                {"lazy/", "deep/"},
                [
                    ("", "a/"),
                    ("in/", "b/"),
                    ("in/", "deep/"),
                    ("", "lazy/"),
                    ("", "z/"),
                ],
                id="nested-one",
            ),
            pytest.param(
                {"lazy/", "in/"},
                [("", "a/"), ("", "in/"), ("", "lazy/"), ("", "z/")],
                id="outer-one",
            ),
        ],
    )
    def test_the_state_each_entry_is_met_in(self, refused, expected) -> None:
        def enter(above: str, entry: URLResolver) -> str | None:
            route = str(entry.pattern)
            return None if route in refused else above + route

        found = walk(self._resolver(), "", enter)

        assert [(above, str(entry.pattern)) for above, entry in found] == expected

    def test_an_empty_state_still_enters(self) -> None:
        resolver = URLResolver(
            RegexPattern(r"^/"), [path("in/", include([path("b/", _view)]))]
        )

        found = walk(resolver, (), lambda state, _include: state)

        assert [(state, str(entry.pattern)) for state, entry in found] == [((), "b/")]
