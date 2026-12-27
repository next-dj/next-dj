from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from django.conf import settings
from django.core.checks import ERROR
from django.test import override_settings

from next.middleware import SharedCacheGuardMiddleware
from next.pages.checks import (
    check_csrf_delivery,
    check_csrf_endpoint_reversible,
    check_csrf_in_session,
    check_page_response_declarations,
    check_personal_shared_cache,
    check_shared_cache_guard,
    check_shared_page_responses,
    responses,
)
from next.testing import reset_framework
from tests.support import (
    FEED_URLCONF,
    I18N,
    I18N_URLCONF,
    RootPagesRouter,
    check_ids,
    routed,
    write_app,
    write_page,
    write_urlconf,
)
from tests.support.checks import written
from tests.support.urlconfs import two_hosts, write_language_urlconf


_NEXT_URLS = 'path("", include("next.urls"))'
_SHARED = "cache = {'public': True, 'max_age': 60}\n"
_CACHED = "template = 'x'\n" + _SHARED

LOCALE = {
    "MIDDLEWARE": [
        "django.contrib.sessions.middleware.SessionMiddleware",
        "django.middleware.locale.LocaleMiddleware",
        "django.middleware.common.CommonMiddleware",
    ],
    **I18N,
}


def _tree(tmp_path: Path, source: str, layout: str = "{% template %}") -> Path:
    root = tmp_path / "pages"
    root.mkdir()
    (root / "layout.djx").write_text(layout)
    write_page(root, "", source)
    return root


@pytest.fixture(autouse=True)
def _fresh_run():
    reset_framework()
    yield
    reset_framework()


class TestDeclarations:
    """`next.pages.E053` names a response declaration the response cannot carry."""

    def test_valid_declarations_are_silent(self, tmp_path) -> None:
        source = (
            "template = 'x'\n"
            "cache = {'public': True, 'max_age': 60}\n"
            "headers = {'X-Team': 'web', 'X-Old': None}\n"
            "frame_ancestors = [\"'self'\", 'https://blog.example']\n"
        )
        with routed(_tree(tmp_path, source)):
            assert check_page_response_declarations() == []

    @pytest.mark.parametrize(
        ("source", "fragment"),
        [
            ("cache = -1\n", "cache = -1, and the age is negative"),
            ("cache = {'public': True, 'no_store': True}\n", "public contradicts"),
            ("headers = {'Vary': 'Cookie'}\n", "Vary is set by cache"),
            ("headers = {'Surrogate-Control': 'max-age=9'}\n", "declare the caching"),
            ("headers = {'Set-Cookie': 'a=b'}\n", "Set-Cookie is set by the"),
            ("headers = {'X-A': 'a\\nb'}\n", "must be ASCII text on one line"),
            ("headers = {'X-Frame-Options': 'DENY'}\n", "lifted by frame_ancestors"),
            (
                "headers = {'Content-Security-Policy': 'x'}\n",
                "or the framing through frame_ancestors",
            ),
            ("frame_ancestors = 'https://a.example'\n", "expected a list"),
            ("frame_ancestors = ['a b']\n", "'a b' is not a frame-ancestors"),
        ],
        ids=[
            "negative",
            "contradiction",
            "vary",
            "cdn",
            "forbidden",
            "break",
            "framing",
            "csp",
            "frame-shape",
            "frame-source",
        ],
    )
    def test_an_unusable_declaration_is_an_error(
        self, tmp_path, source, fragment
    ) -> None:
        with routed(_tree(tmp_path, "template = 'x'\n" + source)):
            [error] = check_page_response_declarations()
        assert error.id == "next.pages.E053"
        assert fragment in error.msg
        assert ";" not in error.msg


class TestCsrfDelivery:
    """`next.pages.E054` names a `CSRF_DELIVERY` that is no delivery mode."""

    @pytest.mark.parametrize("value", ["auto", "eager", "lazy", 3])
    def test_a_known_mode_or_another_type_is_silent(self, value) -> None:
        with written({"CSRF_DELIVERY": value}):
            assert check_csrf_delivery() == []

    def test_an_unknown_mode_is_an_error(self) -> None:
        with override_settings(NEXT_FRAMEWORK={"CSRF_DELIVERY": "never"}):
            [error] = check_csrf_delivery()
        assert error.id == "next.pages.E054"
        assert "'auto', 'eager', 'lazy'" in error.msg


class TestSharedPages:
    """`next.pages.W017` and `next.pages.W018` warn about a page a CDN may hold."""

    def test_a_csrf_token_tag_is_a_warning(self, tmp_path) -> None:
        source = "template = '{% csrf_token %}'\ncache = {'s_maxage': 60}\n"
        with routed(_tree(tmp_path, source)):
            assert check_ids(check_shared_page_responses()) == ["next.pages.W017"]

    def test_a_callable_cache_counts_as_possibly_shared(self, tmp_path) -> None:
        source = "template = '{% csrf_token %}'\n\ndef cache():\n    return 60\n"
        with routed(_tree(tmp_path, source)):
            [warning] = check_shared_page_responses()
        assert warning.id == "next.pages.W017"
        assert "page.py (callable cache) declares" in warning.msg

    def test_locale_middleware_outside_i18n_patterns_is_a_warning(
        self, tmp_path
    ) -> None:
        with routed(_tree(tmp_path, _CACHED)), override_settings(**LOCALE):
            assert check_ids(check_shared_page_responses()) == ["next.pages.W018"]

    def test_prefixed_pages_mix_no_languages(self, tmp_path) -> None:
        with (
            routed(_tree(tmp_path, _CACHED), urlconf=I18N_URLCONF),
            override_settings(**LOCALE),
        ):
            assert check_shared_page_responses() == []

    def test_one_language_mixes_nothing(self, tmp_path) -> None:
        with (
            routed(_tree(tmp_path, _CACHED)),
            override_settings(**{**LOCALE, "LANGUAGES": [("en", "English")]}),
        ):
            assert check_shared_page_responses() == []

    def test_an_unrouted_token_endpoint_leaves_the_prefix_unknown(
        self, tmp_path
    ) -> None:
        with (
            routed(_tree(tmp_path, _CACHED), urlconf=FEED_URLCONF),
            override_settings(**LOCALE),
        ):
            assert check_shared_page_responses() == []

    def test_a_page_two_routers_reach_is_read_once(self, tmp_path) -> None:
        root = _tree(tmp_path, "template = 'x'\ncache = -1\n")
        manager = MagicMock()
        manager.backends = (RootPagesRouter([root]), RootPagesRouter([root]))
        with patch.object(responses, "get_route_manager", return_value=(manager, [])):
            assert check_ids(check_page_response_declarations()) == ["next.pages.E053"]


def _pages(tmp_path: Path, *sources: str) -> Path:
    root = tmp_path / "pages"
    root.mkdir()
    for index, source in enumerate(sources):
        write_page(root, f"p{index}", "template = 'x'\n" + source)
    return root


class TestCsrfInSession:
    """`next.pages.W019` names `CSRF_USE_SESSIONS` taking every shared page private."""

    def test_csrf_in_its_cookie_is_silent(self, tmp_path) -> None:
        with routed(_pages(tmp_path, _SHARED)):
            assert check_csrf_in_session() == []

    def test_csrf_in_the_session_is_a_warning(self, tmp_path) -> None:
        with (
            routed(_pages(tmp_path, "cache = {'s_maxage': 60}\n")),
            override_settings(CSRF_USE_SESSIONS=True),
        ):
            [warning] = check_csrf_in_session()
        assert warning.id == "next.pages.W019"
        assert "p0" in warning.msg
        assert "CSRF_USE_SESSIONS" in warning.msg

    def test_no_shared_page_is_silent(self, tmp_path) -> None:
        sources = ("", "cache = False\n", "cache = 60\n", "cache = {'max_age': 60}\n")
        with (
            routed(_pages(tmp_path, *sources)),
            override_settings(CSRF_USE_SESSIONS=True),
        ):
            assert check_csrf_in_session() == []

    def test_a_callable_cache_is_listed_and_marked(self, tmp_path) -> None:
        with (
            routed(_pages(tmp_path, "def cache():\n    return False\n")),
            override_settings(CSRF_USE_SESSIONS=True),
        ):
            [warning] = check_csrf_in_session()
        assert "page.py (callable cache)" in warning.msg

    def test_a_long_list_of_pages_is_counted(self, tmp_path) -> None:
        with (
            routed(_pages(tmp_path, *[_SHARED] * 5)),
            override_settings(CSRF_USE_SESSIONS=True),
        ):
            [warning] = check_csrf_in_session()
        assert "and 2 more" in warning.msg


class TestCsrfEndpoint:
    """`next.pages.E039` names a deferred token whose endpoint ROOT_URLCONF lacks."""

    def test_lazy_delivery_without_the_endpoint_is_an_error(self, tmp_path) -> None:
        with routed(_pages(tmp_path), urlconf=FEED_URLCONF, CSRF_DELIVERY="lazy"):
            [error] = check_csrf_endpoint_reversible()
        assert error.id == "next.pages.E039"
        assert "'lazy'" in error.msg
        assert "include('next.urls')" in error.hint

    def test_auto_delivery_without_a_shared_page_is_silent(self, tmp_path) -> None:
        root = _pages(tmp_path, "cache = False\n", "cache = 60\n")
        with routed(root, urlconf=FEED_URLCONF):
            assert check_csrf_endpoint_reversible() == []

    def test_auto_delivery_with_a_shared_page_is_an_error(self, tmp_path) -> None:
        with routed(_pages(tmp_path, _SHARED), urlconf=FEED_URLCONF):
            assert check_ids(check_csrf_endpoint_reversible()) == ["next.pages.E039"]

    def test_eager_delivery_needs_no_endpoint(self, tmp_path) -> None:
        with routed(
            _pages(tmp_path, _SHARED), urlconf=FEED_URLCONF, CSRF_DELIVERY="eager"
        ):
            assert check_csrf_endpoint_reversible() == []

    def test_a_routed_endpoint_is_silent(self, tmp_path) -> None:
        with routed(_pages(tmp_path, _SHARED), CSRF_DELIVERY="lazy"):
            assert check_csrf_endpoint_reversible() == []

    def test_an_unknown_mode_is_left_to_its_own_code(self, tmp_path) -> None:
        with routed(
            _pages(tmp_path, _SHARED), urlconf=FEED_URLCONF, CSRF_DELIVERY="never"
        ):
            assert check_csrf_endpoint_reversible() == []


class TestCsrfEndpointPerUrlconf:
    """`next.pages.E039` judges each URLconf that routes a page deferring its token."""

    @pytest.mark.parametrize(
        ("delivery", "source", "named"),
        [
            pytest.param("auto", _CACHED, True, id="auto-shared"),
            pytest.param("auto", "template = 'x'\n", False, id="auto-private"),
            pytest.param("lazy", "template = 'x'\n", True, id="lazy-private"),
            pytest.param("lazy", None, False, id="lazy-without-a-page"),
        ],
    )
    def test_a_second_urlconf_without_the_endpoint(
        self, tmp_path, delivery, source, named
    ) -> None:
        write_app(tmp_path, "home", {"pages": ()})
        write_page(tmp_path / "home" / "pages", source=_CACHED)
        write_app(tmp_path, "subs", {"link": ()})
        if source is not None:
            write_page(tmp_path / "subs" / "link", source=source)
        main = write_urlconf(tmp_path, "endpoint_urls", _NEXT_URLS)
        sub = write_urlconf(
            tmp_path, "endpointless_urls", 'path("link/", pages("subs", "link"))'
        )

        with two_hosts(
            tmp_path,
            "home",
            "subs",
            main=main,
            sub=sub,
            framework={"CSRF_DELIVERY": delivery},
        ):
            messages = check_csrf_endpoint_reversible()

        where = "the URLconf 'endpointless_urls'"
        assert check_ids(messages) == ["next.pages.E039"] * named
        assert all(f"but {where} does not route it" in m.msg for m in messages)
        assert all(m.hint.endswith(f"to {where}.") for m in messages)


class TestLanguagesPerUrlconf:
    """`next.pages.W018` names each URLconf that serves a shared page at one URL."""

    @pytest.mark.parametrize(
        "flat",
        [
            pytest.param(("main",), id="root"),
            pytest.param(("sub",), id="second"),
            pytest.param(("main", "sub"), id="both"),
            pytest.param((), id="neither"),
        ],
    )
    def test_each_urlconf_without_a_language_prefix_is_named(
        self, tmp_path, flat
    ) -> None:
        write_app(tmp_path, "home", {"pages": ()})
        write_page(tmp_path / "home" / "pages", source=_CACHED)
        urlconfs = {
            place: write_urlconf(tmp_path, f"flat_{place}_urls", _NEXT_URLS)
            if place in flat
            else write_language_urlconf(tmp_path, _NEXT_URLS)
            for place in ("main", "sub")
        }

        with two_hosts(tmp_path, "home", **urlconfs), override_settings(**LOCALE):
            messages = check_shared_page_responses()

        assert check_ids(messages) == ["next.pages.W018"] * len(flat)
        for place, message in zip(flat, messages, strict=True):
            assert f"i18n_patterns() in the URLconf 'flat_{place}_urls'," in message.msg


class TestSharedPagePaths:
    """The shared pages are read once per check run."""

    def test_a_run_reads_the_page_modules_once(self, tmp_path) -> None:
        with (
            routed(_pages(tmp_path, _SHARED)),
            patch.object(
                responses, "_page_modules", wraps=responses._page_modules
            ) as read,
        ):
            first = responses.shared_page_paths()
            assert responses.shared_page_paths() is first
            reset_framework()
            assert responses.shared_page_paths() == first
        assert read.call_count == 2


class TestNoRouteManager:
    """The checks read no page while the routers fail to build."""

    def test_no_page_is_read_and_none_is_shared(self) -> None:
        with patch.object(responses, "get_route_manager", return_value=(None, ["x"])):
            assert list(responses._page_modules()) == []
            assert responses.shared_page_paths() == ()
            assert check_personal_shared_cache() == []
            assert check_page_response_declarations() == []


GUARD = "next.middleware.SharedCacheGuardMiddleware"
UPDATE_CACHE = "django.middleware.cache.UpdateCacheMiddleware"
COMBINED_CACHE = "django.middleware.cache.CacheMiddleware"
SECURITY = "django.middleware.security.SecurityMiddleware"
SESSIONS = "django.contrib.sessions.middleware.SessionMiddleware"


class ProjectGuard(SharedCacheGuardMiddleware):
    """A project subclass of the shared cache guard."""


def _pages(tmp_path: Path, *sources: str) -> Path:
    root = tmp_path / "pages"
    root.mkdir()
    for index, source in enumerate(sources):
        write_page(root, f"p{index}", "template = 'x'\n" + source)
    return root


class TestSharedCacheGuard:
    """A page that declares a shared cache needs the guard on the last seam."""

    @pytest.mark.parametrize(
        "middleware",
        [
            [GUARD, SECURITY, SESSIONS],
            [UPDATE_CACHE, GUARD, SESSIONS],
            [COMBINED_CACHE, GUARD, SESSIONS],
            [f"{__name__}.ProjectGuard", SESSIONS],
        ],
        ids=["first", "below_update_cache", "below_the_combined_cache", "subclass"],
    )
    def test_the_guard_on_the_last_seam_is_silent(self, tmp_path, middleware) -> None:
        with (
            routed(_pages(tmp_path, _SHARED)),
            override_settings(MIDDLEWARE=middleware),
        ):
            assert check_shared_cache_guard(app_configs=None) == []

    @pytest.mark.parametrize(
        "middleware", [[SESSIONS], [SESSIONS, GUARD], [GUARD, UPDATE_CACHE]]
    )
    def test_a_site_that_shares_no_page_needs_none(self, tmp_path, middleware) -> None:
        with (
            routed(_pages(tmp_path, "cache = {'max_age': 60}\n", "cache = 60\n", "")),
            override_settings(MIDDLEWARE=middleware),
        ):
            assert check_shared_cache_guard(app_configs=None) == []

    @pytest.mark.parametrize(
        "source",
        [_SHARED, "def cache():\n    return None\n"],
        ids=["static", "callable"],
    )
    def test_a_missing_guard_is_an_error(self, tmp_path, source) -> None:
        root = _pages(tmp_path, source, source)
        with routed(root), override_settings(MIDDLEWARE=[SECURITY, SESSIONS]):
            [error] = check_shared_cache_guard(app_configs=None)
        assert (error.id, error.level) == ("next.pages.E057", ERROR)
        assert error.msg.startswith("2 routed pages declare a cache a CDN may hold")
        assert str(root / "p0" / "page.py") in error.msg
        assert f"does not list {GUARD}" in error.msg
        assert error.hint.startswith(f"List {GUARD} first")
        assert error.obj is settings

    def test_a_middleware_above_the_guard_is_an_error(self, tmp_path) -> None:
        with (
            routed(_pages(tmp_path, _SHARED)),
            override_settings(MIDDLEWARE=[UPDATE_CACHE, SECURITY, SESSIONS, GUARD]),
        ):
            [error] = check_shared_cache_guard(app_configs=None)
        assert (error.id, error.level) == ("next.pages.E058", ERROR)
        assert f"lists {SECURITY}, {SESSIONS} above it" in error.msg
        assert UPDATE_CACHE not in error.msg
        assert error.hint.startswith(f"List {GUARD} first")

    def test_the_django_cache_below_the_guard_is_an_error(self, tmp_path) -> None:
        with (
            routed(_pages(tmp_path, _SHARED)),
            override_settings(MIDDLEWARE=[GUARD, SESSIONS, UPDATE_CACHE]),
        ):
            [error] = check_shared_cache_guard(app_configs=None)
        assert error.id == "next.pages.E058"
        assert f"lists {UPDATE_CACHE} below it" in error.msg
        assert "above it" not in error.msg

    def test_both_misplacements_are_named_in_one_error(self, tmp_path) -> None:
        with (
            routed(_pages(tmp_path, _SHARED)),
            override_settings(MIDDLEWARE=[SESSIONS, GUARD, UPDATE_CACHE]),
        ):
            [error] = check_shared_cache_guard(app_configs=None)
        assert f"lists {SESSIONS} above it" in error.msg
        assert f" and {UPDATE_CACHE} below it" in error.msg


_GATED_SHARED = (
    "from next.pages import page\n\n"
    "page.login_required()\n"
    "cache = {'public': True, 's_maxage': 600}\n"
)
_GUARDED_SHARED = (
    "from next.pages import context\n\n"
    f"{_SHARED}\n\n"
    "@context('gate', guard=True)\n"
    "def gate():\n"
    "    return 'open'\n"
)


class TestPersonalSharedCache:
    """`next.pages.E059` names a gated page that declares a shared cache."""

    @pytest.mark.parametrize(
        "source", [_GATED_SHARED, _GUARDED_SHARED], ids=["rule", "guard"]
    )
    def test_a_gated_shared_page_is_an_error(self, tmp_path, source) -> None:
        with routed(_pages(tmp_path, source)):
            errors = check_personal_shared_cache()
            shared = responses.shared_page_paths()
        assert check_ids(errors) == ["next.pages.E059"]
        assert errors[0].level == ERROR
        assert "Drop public and s_maxage, as an age alone is sent private" in (
            errors[0].msg
        )
        assert shared == ()

    def test_an_open_shared_page_is_silent(self, tmp_path) -> None:
        with routed(_pages(tmp_path, _SHARED)):
            assert check_personal_shared_cache() == []

    @pytest.mark.parametrize("cache", ["False", "60", '{"max_age": 60}'])
    def test_a_gated_private_page_is_silent(self, tmp_path, cache) -> None:
        source = (
            f"from next.pages import page\n\npage.login_required()\ncache = {cache}\n"
        )
        with routed(_pages(tmp_path, source)):
            assert check_personal_shared_cache() == []

    def test_the_default_login_gates_an_undeclared_page(self, tmp_path) -> None:
        with routed(_pages(tmp_path, _SHARED), LOGIN_REQUIRED=True):
            assert check_ids(check_personal_shared_cache()) == ["next.pages.E059"]
