from collections.abc import Iterator

import pytest
from django.core.exceptions import ImproperlyConfigured
from django.http import HttpResponse
from django.test import override_settings
from django.urls import path, re_path
from django.urls.resolvers import RegexPattern, RoutePattern
from django.utils import translation
from django.utils.functional import Promise
from django.utils.translation import gettext_lazy

from next.bridge.checks import check_route_surface
from next.bridge.routes import (
    anchored_end,
    end_contract,
    raw_contract,
    raw_regex,
    raw_route,
    regex_contract,
    require_route_contract,
    route_language,
    translated_route,
)
from next.urls import TrieURLResolver


_BUILD = RoutePattern.__init__


def _renamed(pattern: RoutePattern, *args, **kwargs) -> None:
    _BUILD(pattern, *args, **kwargs)
    pattern._text = vars(pattern).pop("_route")


def _plain(pattern: RoutePattern, *args, **kwargs) -> None:
    _BUILD(pattern, *args, **kwargs)
    pattern._route = str(pattern._route)


_COMPILE = RegexPattern.__init__


def _unkept(pattern: RegexPattern, *args, **kwargs) -> None:
    _COMPILE(pattern, *args, **kwargs)
    pattern._text = vars(pattern).pop("_regex")


def _eager(pattern: RegexPattern, *args, **kwargs) -> None:
    _COMPILE(pattern, *args, **kwargs)
    pattern._regex = str(pattern._regex)


def _view(_request) -> HttpResponse:
    return HttpResponse()


_PATTERN = RoutePattern.regex


class _Unanchored:
    """A regex whose endpoint form ends with a dollar rather than the end anchor."""

    def __get__(self, pattern: RoutePattern, owner: type) -> object:
        regex = _PATTERN.__get__(pattern, owner)
        return type("Regex", (), {"pattern": regex.pattern.replace("\\Z", "$")})()


@pytest.fixture()
def fresh_contract() -> Iterator[None]:
    raw_contract.cache_clear()
    regex_contract.cache_clear()
    end_contract.cache_clear()
    yield
    raw_contract.cache_clear()
    regex_contract.cache_clear()
    end_contract.cache_clear()


class TestInstalledDjango:
    """The installed Django keeps the raw route the trie resolver reads."""

    def test_a_lazy_route_stays_a_promise_and_a_plain_one_a_str(self) -> None:
        lazy = raw_route(RoutePattern(gettext_lazy("x")))
        plain = raw_route(RoutePattern("x"))
        assert isinstance(lazy, Promise)
        assert type(plain) is str
        assert plain == "x"

    def test_a_translated_route_is_told_from_a_plain_one(self) -> None:
        assert translated_route(RoutePattern(gettext_lazy("x/"))) is True
        assert translated_route(RoutePattern("x/")) is False

    def test_a_lazy_regex_stays_a_promise_and_a_plain_one_a_str(self) -> None:
        lazy = raw_regex(RegexPattern(gettext_lazy("^x$")))
        plain = raw_regex(RegexPattern("^x$"))
        assert isinstance(lazy, Promise)
        assert type(plain) is str
        assert plain == "^x$"

    def test_a_translated_regex_is_told_from_a_plain_one(self) -> None:
        assert translated_route(RegexPattern(gettext_lazy("^x/$"))) is True
        assert translated_route(RegexPattern("^x/$")) is False

    def test_the_contract_holds_and_the_check_is_silent(self, fresh_contract) -> None:
        assert raw_contract() is None
        assert regex_contract() is None
        assert end_contract() is None
        require_route_contract()
        assert check_route_surface() == []

    def test_an_endpoint_regex_is_anchored_and_a_prefix_is_not(self) -> None:
        assert anchored_end(RoutePattern("a/<int:x>", is_endpoint=True)) is True
        assert anchored_end(RoutePattern("a/<int:x>", is_endpoint=False)) is False


class TestRouteLanguage:
    """Routes key on the active language only while one of them is translated."""

    def test_untranslated_routes_read_in_no_language(self) -> None:
        with translation.override("de"):
            assert route_language(translated=False) is None

    def test_translated_routes_read_in_the_active_language(self) -> None:
        with translation.override("de"):
            assert route_language(translated=True) == "de"

    def test_without_i18n_translated_routes_read_the_default_language(self) -> None:
        with override_settings(USE_I18N=False, LANGUAGE_CODE="fr"):
            assert route_language(translated=True) == "fr"


class TestMovedSurface:
    """A Django that moves the raw route fails the check and the first index build."""

    @pytest.mark.parametrize("build", [_renamed, _plain], ids=["renamed", "eager"])
    def test_the_check_and_the_resolver_refuse_with_one_text(
        self, build, monkeypatch: pytest.MonkeyPatch, fresh_contract
    ) -> None:
        resolver = TrieURLResolver(RoutePattern(""), [path("one/", _view)])
        monkeypatch.setattr(RoutePattern, "__init__", build)
        problem = raw_contract()
        assert problem is not None
        assert problem.startswith("django.urls.resolvers.RoutePattern no longer")
        [error] = check_route_surface()
        assert (error.id, error.msg) == ("next.bridge.E002", problem)
        assert error.hint == "Install a supported Django release."
        with pytest.raises(ImproperlyConfigured) as raised:
            resolver.resolve("one/")
        assert str(raised.value) == problem


class TestMovedRegex:
    """A Django that moves the raw regex of a `re_path()` fails the same ways."""

    @pytest.mark.parametrize("build", [_unkept, _eager], ids=["renamed", "eager"])
    def test_the_check_and_the_resolver_refuse_with_one_text(
        self, build, monkeypatch: pytest.MonkeyPatch, fresh_contract
    ) -> None:
        resolver = TrieURLResolver(RoutePattern(""), [re_path("^one/$", _view)])
        monkeypatch.setattr(RegexPattern, "__init__", build)
        problem = regex_contract()
        assert problem is not None
        assert problem.startswith("django.urls.resolvers.RegexPattern no longer")
        assert raw_contract() is None
        [error] = check_route_surface()
        assert (error.id, error.msg) == ("next.bridge.E004", problem)
        assert error.hint == "Install a supported Django release."
        with pytest.raises(ImproperlyConfigured) as raised:
            resolver.resolve("one/")
        assert str(raised.value) == problem

    def test_a_moved_route_and_regex_report_both(
        self, monkeypatch: pytest.MonkeyPatch, fresh_contract
    ) -> None:
        monkeypatch.setattr(RoutePattern, "__init__", _renamed)
        monkeypatch.setattr(RegexPattern, "__init__", _unkept)
        assert [error.id for error in check_route_surface()] == [
            "next.bridge.E002",
            "next.bridge.E004",
        ]


class TestMovedEndAnchor:
    """A Django that stops anchoring an endpoint regex at its end fails the same ways."""

    def test_the_check_and_the_resolver_refuse_with_one_text(
        self, monkeypatch: pytest.MonkeyPatch, fresh_contract
    ) -> None:
        resolver = TrieURLResolver(RoutePattern(""), [path("one/", _view)])
        monkeypatch.setattr(RoutePattern, "regex", _Unanchored())
        problem = end_contract()
        assert problem is not None
        assert problem.startswith("django.urls.resolvers.RoutePattern no longer ends")
        assert raw_contract() is None
        [error] = check_route_surface()
        assert (error.id, error.msg) == ("next.bridge.E003", problem)
        with pytest.raises(ImproperlyConfigured) as raised:
            resolver.resolve("one/")
        assert str(raised.value) == problem

    def test_a_prefix_regex_anchored_too_breaks_the_contract(
        self, monkeypatch: pytest.MonkeyPatch, fresh_contract
    ) -> None:
        monkeypatch.setattr("next.bridge.routes.anchored_end", lambda _pattern: True)
        assert end_contract() is not None
