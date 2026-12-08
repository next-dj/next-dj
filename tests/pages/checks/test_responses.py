from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from django.test import override_settings

from next.pages.checks import (
    check_csrf_delivery,
    check_csrf_endpoint_reversible,
    check_csrf_in_session,
    check_page_response_declarations,
    check_shared_page_responses,
    responses,
)
from next.testing import reset_check_caches
from tests.support import (
    FEED_URLCONF,
    I18N,
    I18N_URLCONF,
    RootPagesRouter,
    check_ids,
    routed,
    write_page,
)
from tests.support.checks import written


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
    reset_check_caches()
    yield
    reset_check_caches()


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
        with (
            routed(_tree(tmp_path, "template = 'x'\ncache = 60\n")),
            override_settings(**LOCALE),
        ):
            assert check_ids(check_shared_page_responses()) == ["next.pages.W018"]

    def test_prefixed_pages_mix_no_languages(self, tmp_path) -> None:
        with (
            routed(
                _tree(tmp_path, "template = 'x'\ncache = 60\n"), urlconf=I18N_URLCONF
            ),
            override_settings(**LOCALE),
        ):
            assert check_shared_page_responses() == []

    def test_one_language_mixes_nothing(self, tmp_path) -> None:
        with (
            routed(_tree(tmp_path, "template = 'x'\ncache = 60\n")),
            override_settings(**{**LOCALE, "LANGUAGES": [("en", "English")]}),
        ):
            assert check_shared_page_responses() == []

    def test_an_unrouted_token_endpoint_leaves_the_prefix_unknown(
        self, tmp_path
    ) -> None:
        with (
            routed(
                _tree(tmp_path, "template = 'x'\ncache = 60\n"), urlconf=FEED_URLCONF
            ),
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
        with routed(_pages(tmp_path, "cache = 60\n")):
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
        sources = ("", "cache = False\n", "cache = {'max_age': 60}\n")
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
            routed(_pages(tmp_path, *["cache = 60\n"] * 5)),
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
        with routed(_pages(tmp_path, "cache = False\n"), urlconf=FEED_URLCONF):
            assert check_csrf_endpoint_reversible() == []

    def test_auto_delivery_with_a_shared_page_is_an_error(self, tmp_path) -> None:
        with routed(_pages(tmp_path, "cache = 60\n"), urlconf=FEED_URLCONF):
            assert check_ids(check_csrf_endpoint_reversible()) == ["next.pages.E039"]

    def test_eager_delivery_needs_no_endpoint(self, tmp_path) -> None:
        with routed(
            _pages(tmp_path, "cache = 60\n"),
            urlconf=FEED_URLCONF,
            CSRF_DELIVERY="eager",
        ):
            assert check_csrf_endpoint_reversible() == []

    def test_a_routed_endpoint_is_silent(self, tmp_path) -> None:
        with routed(_pages(tmp_path, "cache = 60\n"), CSRF_DELIVERY="lazy"):
            assert check_csrf_endpoint_reversible() == []

    def test_an_unknown_mode_is_left_to_its_own_code(self, tmp_path) -> None:
        with routed(
            _pages(tmp_path, "cache = 60\n"),
            urlconf=FEED_URLCONF,
            CSRF_DELIVERY="never",
        ):
            assert check_csrf_endpoint_reversible() == []


class TestSharedPagePaths:
    """The shared pages are read once per check run."""

    def test_a_run_reads_the_page_modules_once(self, tmp_path) -> None:
        with (
            routed(_pages(tmp_path, "cache = 60\n")),
            patch.object(
                responses, "_page_modules", wraps=responses._page_modules
            ) as read,
        ):
            first = responses.shared_page_paths()
            assert responses.shared_page_paths() is first
            reset_check_caches()
            assert responses.shared_page_paths() == first
        assert read.call_count == 2


class TestNoRouteManager:
    """The checks read no page while the routers fail to build."""

    def test_no_page_is_read_and_none_is_shared(self) -> None:
        with patch.object(responses, "get_route_manager", return_value=(None, ["x"])):
            assert list(responses._page_modules()) == []
            assert responses.shared_page_paths() == ()
            assert check_page_response_declarations() == []
