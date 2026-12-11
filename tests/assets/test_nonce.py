import sys
from collections.abc import Iterator
from types import ModuleType

import pytest
from csp.middleware import CheckableLazyObject
from django.conf import settings
from django.http import HttpRequest
from django.test import RequestFactory, override_settings
from django.utils.functional import SimpleLazyObject

from next.assets.nonce import (
    CSP_MIDDLEWARE,
    nonce_active,
    nonce_enabled,
    nonce_minted,
    request_nonce,
    resolve_nonce,
)
from next.csrf import django_nonce_getter
from next.requests import next_of
from next.testing import override_next_settings
from tests.support import build_mock_http_request


def _from_django(request: HttpRequest) -> object:
    return "from-django"


@pytest.fixture()
def django_csp(monkeypatch: pytest.MonkeyPatch) -> Iterator[ModuleType]:
    """Stand in for `django.middleware.csp`, on every Django the matrix runs."""
    module = ModuleType("django.middleware.csp")
    module.get_nonce = _from_django
    monkeypatch.setitem(sys.modules, "django.middleware.csp", module)
    django_nonce_getter.cache_clear()
    yield module
    django_nonce_getter.cache_clear()


@pytest.fixture()
def no_django_csp(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Make `django.middleware.csp` fail to import, as it does before Django 6.0."""
    monkeypatch.setitem(sys.modules, "django.middleware.csp", None)
    django_nonce_getter.cache_clear()
    yield
    django_nonce_getter.cache_clear()


class TestDjangoNonceGetter:
    """Django's own `get_nonce` is used where the installed Django ships it."""

    def test_a_django_shipping_it_answers_it(self, django_csp: ModuleType) -> None:
        assert django_nonce_getter() is _from_django

    @pytest.mark.usefixtures("no_django_csp")
    def test_a_django_without_it_answers_none(self) -> None:
        assert django_nonce_getter() is None


class TestRequestNonce:
    """The default resolver reads django-csp, then Django's CSP middleware."""

    def test_django_csp_sets_it_on_the_request(self) -> None:
        request = RequestFactory().get("/")
        request.csp_nonce = SimpleLazyObject(lambda: "from-csp")
        assert request_nonce(request) == "from-csp"

    @pytest.mark.usefixtures("django_csp")
    def test_django_middleware_mints_it(self) -> None:
        assert request_nonce(RequestFactory().get("/")) == "from-django"

    @pytest.mark.usefixtures("no_django_csp")
    def test_no_middleware_answers_none(self) -> None:
        assert request_nonce(RequestFactory().get("/")) is None

    def test_an_empty_nonce_answers_none(self) -> None:
        request = RequestFactory().get("/")
        request.csp_nonce = ""
        assert request_nonce(request) is None


class TestResolveNonce:
    """`CSP_NONCE` switches the nonce on, read once per request."""

    def test_the_nonce_is_on_by_default(self) -> None:
        assert nonce_enabled() is True

    def test_the_request_nonce_is_read_once_per_request(self) -> None:
        request = RequestFactory().get("/")
        request.csp_nonce = "n1"
        assert resolve_nonce(request) == "n1"
        request.csp_nonce = "n2"
        assert resolve_nonce(request) == "n1"
        assert next_of(request).nonce == "n1"

    def test_false_turns_the_nonce_off(self) -> None:
        request = RequestFactory().get("/")
        request.csp_nonce = "n1"
        with override_next_settings(CSP_NONCE=False):
            assert nonce_enabled() is False
            assert resolve_nonce(request) is None

    @pytest.mark.usefixtures("no_django_csp")
    def test_a_request_without_a_nonce_is_held_as_none(self) -> None:
        request = RequestFactory().get("/")
        assert resolve_nonce(request) is None
        assert resolve_nonce(request) is None
        assert next_of(request).nonce is None


class TestNonceMinted:
    """A nonce counts once something read it, whichever middleware holds it."""

    @pytest.mark.usefixtures("no_django_csp")
    def test_a_nonce_a_tag_read_counts_as_minted(self) -> None:
        request = RequestFactory().get("/")
        request.csp_nonce = CheckableLazyObject(lambda: "n1")
        assert not nonce_minted(request)
        resolve_nonce(request)
        assert nonce_minted(request)

    @pytest.mark.usefixtures("no_django_csp")
    def test_no_nonce_leaves_the_render_shareable(self) -> None:
        request = RequestFactory().get("/")
        request.csp_nonce = CheckableLazyObject(lambda: "n1")
        with override_next_settings(CSP_NONCE=False):
            resolve_nonce(request)
        assert not nonce_minted(request)

    @pytest.mark.usefixtures("no_django_csp")
    def test_a_nonce_django_csp_handed_out_counts_as_minted(self) -> None:
        request = RequestFactory().get("/")
        request.csp_nonce = CheckableLazyObject(lambda: "n1")
        assert str(request.csp_nonce) == "n1"
        assert nonce_minted(request)

    @pytest.mark.parametrize(("evaluated", "minted"), [(False, False), (True, True)])
    def test_the_lazy_nonce_of_django_counts_once_evaluated(
        self, django_csp: ModuleType, *, evaluated: bool, minted: bool
    ) -> None:
        nonce = CheckableLazyObject(lambda: "n1")
        if evaluated:
            str(nonce)
        django_csp.get_nonce = lambda _request: nonce
        assert nonce_minted(RequestFactory().get("/")) is minted

    def test_only_a_request_is_asked(self) -> None:
        request = build_mock_http_request()
        request.csp_nonce = "n0"
        assert resolve_nonce(request) == "n0"
        assert resolve_nonce(None) is None
        assert resolve_nonce(object()) is None


class TestNonceActive:
    """A nonce reaches the tags only with `CSP_NONCE` on and a minting middleware."""

    @pytest.mark.parametrize("middleware", CSP_MIDDLEWARE)
    def test_either_middleware_activates_it(self, middleware) -> None:
        with override_settings(MIDDLEWARE=[*settings.MIDDLEWARE, middleware]):
            assert nonce_active() is True
            with override_next_settings(CSP_NONCE=False):
                assert nonce_active() is False

    def test_no_middleware_leaves_it_off(self) -> None:
        assert nonce_active() is False
        with override_settings(MIDDLEWARE=None):
            assert nonce_active() is False
