import json
import re
from pathlib import Path
from unittest.mock import patch

import pytest
from django.conf import settings
from django.contrib.auth import login
from django.contrib.auth.models import User
from django.contrib.sessions.backends.db import SessionStore
from django.core.exceptions import ImproperlyConfigured
from django.http import HttpRequest, HttpResponse
from django.middleware.csrf import (
    CSRF_SESSION_KEY,
    CsrfViewMiddleware,
    get_token,
    rotate_token,
)
from django.test import Client, RequestFactory, override_settings
from django.urls import (
    NoReverseMatch,
    clear_url_caches,
    path,
    reverse,
    set_script_prefix,
)

from next.conf import next_framework_settings
from next.conf.sentinels import UNSET
from next.csrf import (
    CsrfDelivery,
    carry_token,
    csrf_delivery,
    csrf_header_name,
    csrf_payload,
    csrf_token_payload,
    csrf_view,
    defer_token,
    memoise_nonce,
    memoised_nonce,
    nonce_minted,
    require_token_contract,
    secret_changed,
    seed_secret,
    token_contract,
    token_deferred,
    token_minted,
    token_secret,
)
from next.forms.uid import ORIGIN_FIELD_NAME
from next.requests import NEXT_ATTR, next_of
from tests.support import FEED_URLCONF, routed, write_page
from tests.support.sites import mine


RUNTIME = "<html><head></head><body>{% template %}{% collect_scripts %}</body></html>"
ACTION_PAGE = """
from django.http import HttpResponse
from next.forms import action

template = '{% form "ping" %}<button>go</button>{% endform %}'
cache = {"public": True, "s_maxage": 300}


@action("ping")
def ping():
    return HttpResponse("pong")
"""
FLAG = {"HTTP_X_NEXT_REQUEST": "1"}

# A project view named `csrf`, which is not the token endpoint.
urlpatterns = [path("account/csrf/", mine, name="csrf")]
_BACKEND = "django.contrib.auth.backends.ModelBackend"
NEVER_CACHED = "max-age=0, no-cache, no-store, must-revalidate, private"


def _action_tree(tmp_path: Path, source: str = ACTION_PAGE) -> Path:
    root = tmp_path / "pages"
    root.mkdir()
    (root / "layout.djx").write_text(RUNTIME)
    write_page(root, "", source)
    return root


def _action_and_origin(html: str) -> tuple[str, str]:
    action = re.search(r'<form action="([^"]+)"', html)
    origin = re.search(rf'name="{ORIGIN_FIELD_NAME}" value="([^"]*)"', html)
    assert action is not None
    assert origin is not None
    return action.group(1), origin.group(1)


def _posts(secret: str, token: str) -> HttpResponse | None:
    """Return what the CSRF middleware answers a POST carrying `token`, `None` a pass."""
    request = RequestFactory().post("/", HTTP_X_CSRFTOKEN=token)
    request.COOKIES[settings.CSRF_COOKIE_NAME] = secret
    middleware = CsrfViewMiddleware(mine)
    middleware.process_request(request)
    return middleware.process_view(request, mine, (), {})


pytestmark = pytest.mark.usefixtures("form_registries")


class TestDelivery:
    """`CSRF_DELIVERY` names the mode, an unknown value refusing the read."""

    def test_the_default_is_auto(self) -> None:
        assert csrf_delivery() is CsrfDelivery.AUTO

    @pytest.mark.parametrize(
        ("value", "mode"), [("eager", CsrfDelivery.EAGER), ("lazy", CsrfDelivery.LAZY)]
    )
    def test_the_setting_is_read_once_per_reload(self, value, mode) -> None:
        with override_settings(NEXT_FRAMEWORK={"CSRF_DELIVERY": value}):
            assert csrf_delivery() == mode
            assert csrf_delivery() is csrf_delivery()
        assert csrf_delivery() is CsrfDelivery.AUTO
        assert next_framework_settings.CSRF_DELIVERY == "auto"

    @pytest.mark.parametrize("value", ["x", "Lazy", ""])
    def test_a_value_naming_no_mode_refuses_the_read(self, value: str) -> None:
        with (
            override_settings(NEXT_FRAMEWORK={"CSRF_DELIVERY": value}),
            pytest.raises(
                ImproperlyConfigured,
                match=r"CSRF_DELIVERY'\] must be 'auto', 'eager' or 'lazy'",
            ),
        ):
            csrf_delivery()

    def test_a_request_is_deferred_only_once_marked(self) -> None:
        request = RequestFactory().get("/")
        assert token_deferred(request) is False
        defer_token(request)
        assert token_deferred(request) is True
        assert next_of(request).csrf_deferred is True

    def test_reading_the_mark_makes_no_namespace(self) -> None:
        request = RequestFactory().get("/")
        assert token_deferred(request) is False
        assert NEXT_ATTR not in vars(request)


class TestHeldNonce:
    """The nonce memo of a request, where `None` is an answer and `UNSET` is none."""

    def test_a_request_without_a_namespace_holds_no_memo(self) -> None:
        request = RequestFactory().get("/")
        assert memoised_nonce(request) is UNSET
        assert not nonce_minted(request)
        assert NEXT_ATTR not in vars(request)

    @pytest.mark.parametrize("nonce", ["n1", None])
    def test_a_held_nonce_reads_back(self, nonce: str | None) -> None:
        request = RequestFactory().get("/")
        memoise_nonce(request, nonce)
        assert memoised_nonce(request) == nonce
        assert nonce_minted(request) is (nonce is not None)

    def test_a_namespace_without_a_memo_holds_none_yet(self) -> None:
        request = RequestFactory().get("/")
        defer_token(request)
        assert memoised_nonce(request) is UNSET


class TestPayload:
    """The `$csrf` payload carries a token, or the endpoint for a deferred render."""

    @pytest.mark.parametrize(
        ("setting", "header"),
        [
            ("HTTP_X_CSRFTOKEN", "X-Csrftoken"),
            ("HTTP_X_MY_TOKEN", "X-My-Token"),
            ("X_MY_TOKEN", None),
            ("CSRF_TOKEN_META", None),
            ("CONTENT_TYPE", None),
            ("HTTP_", None),
        ],
    )
    def test_the_header_is_the_one_django_reads_the_key_from(
        self, setting: str, header: str | None
    ) -> None:
        with override_settings(CSRF_HEADER_NAME=setting):
            assert csrf_header_name() == header

    @override_settings(CSRF_HEADER_NAME="X_MY_TOKEN")
    def test_a_key_no_header_sets_leaves_the_payload_without_a_header(
        self, tmp_path
    ) -> None:
        request = RequestFactory().get("/")
        assert set(csrf_token_payload(request)) == {"token"}
        deferred = RequestFactory().get("/")
        defer_token(deferred)
        with routed(_action_tree(tmp_path)):
            assert csrf_payload(deferred) == {
                "url": "/_next/csrf/",
                "cookie": "csrftoken",
            }

    def test_an_eager_payload_carries_a_token(self) -> None:
        request = RequestFactory().get("/")
        payload = csrf_payload(request)
        assert set(payload) == {"header", "token"}
        assert payload["header"] == csrf_header_name()
        assert payload["token"]
        assert token_minted(request) is True

    def test_one_request_masks_one_token(self) -> None:
        request = RequestFactory().get("/")
        first = csrf_payload(request)
        with patch("next.csrf.get_token") as masked:
            again = csrf_payload(request)
        assert again is first
        masked.assert_not_called()

    def test_a_rotated_secret_masks_a_new_token(self) -> None:
        request = RequestFactory().get("/")
        first = csrf_payload(request)
        rotate_token(request)
        again = csrf_payload(request)
        assert again["token"] != first["token"]
        assert csrf_payload(request) is again

    def test_a_token_read_after_a_rotation_shares_the_new_secret(self) -> None:
        request = RequestFactory().get("/")
        stale = csrf_payload(request)["token"]
        rotate_token(request)
        get_token(request)
        fresh = csrf_payload(request)["token"]
        secret = request.META["CSRF_COOKIE"]
        assert _posts(secret, fresh) is None
        assert _posts(secret, stale).status_code == 403

    @pytest.mark.django_db()
    def test_a_login_in_the_request_masks_a_new_token(self) -> None:
        request = RequestFactory().get("/")
        request.session = SessionStore()
        first = csrf_payload(request)
        login(request, User.objects.create_user("ada"), backend=_BACKEND)
        again = csrf_payload(request)
        assert again is not first
        assert _posts(request.META["CSRF_COOKIE"], again["token"]) is None
        assert _posts(request.META["CSRF_COOKIE"], first["token"]).status_code == 403

    def test_two_requests_share_no_token(self) -> None:
        first = RequestFactory().get("/")
        second = RequestFactory().get("/")
        second.META["CSRF_COOKIE"] = first.META["CSRF_COOKIE"] = "s" * 32
        assert csrf_payload(first)["token"] != csrf_payload(second)["token"]

    def test_a_deferred_payload_names_the_endpoint_and_mints_nothing(
        self, tmp_path
    ) -> None:
        request = RequestFactory().get("/")
        defer_token(request)
        with routed(_action_tree(tmp_path)):
            payload = csrf_payload(request)
        assert payload == {
            "header": csrf_header_name(),
            "url": "/_next/csrf/",
            "cookie": "csrftoken",
        }
        assert token_minted(request) is False

    @pytest.mark.parametrize(
        "setting", ["CSRF_COOKIE_HTTPONLY", "CSRF_USE_SESSIONS"], ids=str.lower
    )
    def test_a_cookie_scripts_cannot_read_goes_unnamed(
        self, tmp_path, setting: str
    ) -> None:
        request = RequestFactory().get("/")
        defer_token(request)
        with override_settings(**{setting: True}), routed(_action_tree(tmp_path)):
            payload = csrf_payload(request)
        assert "cookie" not in payload

    def test_the_endpoint_reverses_bare_under_a_root_mount(self) -> None:
        request = RequestFactory().get("/")
        defer_token(request)
        with override_settings(ROOT_URLCONF="next.urls"):
            assert csrf_payload(request)["url"] == "/_next/csrf/"

    def test_an_unrouted_endpoint_embeds_the_token_and_logs_once(self, caplog) -> None:
        with override_settings(ROOT_URLCONF=FEED_URLCONF):
            for _ in range(2):
                request = RequestFactory().get("/")
                defer_token(request)
                payload = csrf_payload(request)
                assert set(payload) == {"header", "token"}
        [record] = [r for r in caplog.records if r.name == "next.csrf"]
        assert "include('next.urls')" in record.getMessage()

    def test_an_unrouted_endpoint_raises_under_debug(self) -> None:
        request = RequestFactory().get("/")
        defer_token(request)
        with (
            override_settings(ROOT_URLCONF=FEED_URLCONF, DEBUG=True),
            pytest.raises(NoReverseMatch) as raised,
        ):
            csrf_payload(request)
        assert "include('next.urls')" in raised.value.__notes__[0]

    def test_a_project_view_named_csrf_is_not_the_endpoint(self, caplog) -> None:
        request = RequestFactory().get("/")
        defer_token(request)
        with override_settings(ROOT_URLCONF=__name__):
            payload = csrf_payload(request)
        assert set(payload) == {"header", "token"}
        assert "include('next.urls')" in caplog.text

    def test_the_endpoint_reverses_once_per_routes_version(self, tmp_path) -> None:
        request = RequestFactory().get("/")
        defer_token(request)
        with (
            routed(_action_tree(tmp_path)),
            patch("next.csrf.reverse", side_effect=reverse) as reverses,
        ):
            first = [csrf_payload(request)["url"] for _ in range(3)]
            clear_url_caches()
            again = csrf_payload(request)["url"]
        assert first == ["/_next/csrf/"] * 3
        assert again == "/_next/csrf/"
        assert reverses.call_count == 2

    def test_the_endpoint_follows_the_script_prefix(self, tmp_path) -> None:
        request = RequestFactory().get("/")
        defer_token(request)
        with routed(_action_tree(tmp_path)):
            plain = csrf_payload(request)["url"]
            set_script_prefix("/app/")
            try:
                prefixed = csrf_payload(request)["url"]
            finally:
                set_script_prefix("/")
        assert plain == "/_next/csrf/"
        assert prefixed == "/app/_next/csrf/"

    def test_the_token_payload_ignores_the_deferral(self) -> None:
        request = RequestFactory().get("/")
        defer_token(request)
        assert "token" in csrf_token_payload(request)


SECRET = "s" * 32


class TestTokenState:
    """Only `next.csrf` reads and writes the token state Django keeps in `META`."""

    def test_a_request_that_read_no_token_holds_none(self) -> None:
        request = RequestFactory().get("/")
        assert (token_secret(request), token_minted(request)) == (None, False)

    def test_a_read_token_leaves_its_secret_and_the_mark(self) -> None:
        request = RequestFactory().get("/")
        get_token(request)
        assert token_secret(request) == request.META["CSRF_COOKIE"]
        assert token_minted(request) is True

    def test_the_mark_outlives_the_middleware_that_sent_the_cookie(self) -> None:
        request = RequestFactory().get("/")
        get_token(request)
        response = CsrfViewMiddleware(lambda _request: HttpResponse()).process_response(
            request, HttpResponse()
        )
        assert settings.CSRF_COOKIE_NAME in response.cookies
        assert token_minted(request) is True

    def test_a_seeded_secret_asks_for_no_cookie(self) -> None:
        request = RequestFactory().get("/")
        seed_secret(request)
        response = CsrfViewMiddleware(lambda _request: HttpResponse()).process_response(
            request, HttpResponse()
        )
        assert token_secret(request)
        assert token_minted(request) is False
        assert not response.cookies

    def test_a_seed_keeps_the_secret_and_the_mark_already_there(self) -> None:
        request = RequestFactory().get("/")
        get_token(request)
        secret = token_secret(request)
        seed_secret(request)
        assert (token_secret(request), token_minted(request)) == (secret, True)

    def test_a_token_read_after_the_seed_asks_for_the_cookie(self) -> None:
        request = RequestFactory().get("/")
        seed_secret(request)
        secret = token_secret(request)
        get_token(request)
        assert (token_secret(request), token_minted(request)) == (secret, True)

    def test_the_state_of_a_visit_is_carried_onto_the_live_request(self) -> None:
        visit, live = RequestFactory().get("/a/"), RequestFactory().get("/b/")
        get_token(visit)
        carry_token(visit, live)
        assert token_secret(live) == token_secret(visit)
        assert token_minted(live) is True

    def test_a_visit_that_read_no_token_carries_nothing(self) -> None:
        visit, live = RequestFactory().get("/a/"), RequestFactory().get("/b/")
        carry_token(visit, live)
        assert (token_secret(live), token_minted(live)) == (None, False)


def _renamed(request: HttpRequest) -> str:
    request.META["CSRF_SECRET"] = SECRET
    return SECRET


class TestTokenContract:
    """`get_token` must set the two `META` keys, or nothing tells a tokened page."""

    @pytest.fixture(autouse=True)
    def _probe_again(self):
        token_contract.cache_clear()
        yield
        token_contract.cache_clear()

    def test_the_installed_django_keeps_it(self) -> None:
        assert token_contract() is None
        require_token_contract()

    def test_a_django_that_renamed_a_key_is_refused(self) -> None:
        with patch("next.csrf.get_token", _renamed):
            problem = token_contract()
            assert problem is not None
            assert "CSRF_COOKIE_NEEDS_UPDATE" in problem
            with pytest.raises(ImproperlyConfigured, match="shared cache"):
                require_token_contract()

    def test_the_probe_runs_once(self) -> None:
        with patch("next.csrf.get_token", wraps=get_token) as probed:
            token_contract()
            token_contract()
        assert probed.call_count == 1


def _returning() -> RequestFactory:
    factory = RequestFactory()
    factory.cookies[settings.CSRF_COOKIE_NAME] = SECRET
    return factory


class TestSecretChanged:
    """A response names a new secret only when it differs from the one brought."""

    def _visit(self, factory: RequestFactory):
        request = factory.get("/")
        CsrfViewMiddleware(lambda _request: HttpResponse()).process_request(request)
        return request

    def test_an_unread_token_changes_nothing(self) -> None:
        assert secret_changed(self._visit(_returning())) is False

    def test_reading_the_token_of_the_cookie_changes_nothing(self) -> None:
        request = self._visit(_returning())
        get_token(request)
        assert token_minted(request) is True
        assert secret_changed(request) is False

    def test_a_rotation_is_a_change(self) -> None:
        request = self._visit(_returning())
        rotate_token(request)
        assert secret_changed(request) is True

    def test_the_first_token_of_a_visitor_is_a_change(self) -> None:
        request = self._visit(RequestFactory())
        get_token(request)
        assert secret_changed(request) is True

    @override_settings(CSRF_USE_SESSIONS=True)
    def test_the_secret_of_a_session_is_compared_the_same_way(self) -> None:
        request = RequestFactory().get("/")
        request.session = SessionStore()
        request.session[CSRF_SESSION_KEY] = SECRET
        CsrfViewMiddleware(lambda _request: HttpResponse()).process_request(request)
        get_token(request)
        kept = secret_changed(request)
        rotate_token(request)
        assert (kept, secret_changed(request)) == (False, True)


class TestEndpoint:
    """`/_next/csrf/` hands a fresh masked token to the runtime of the same site."""

    def test_a_token_answers_with_every_guarding_header(self, tmp_path, client) -> None:
        with routed(_action_tree(tmp_path)):
            response = client.get("/_next/csrf/", **FLAG)
        assert response.status_code == 200
        assert response["Content-Type"] == "application/json"
        assert set(json.loads(response.content)) == {"header", "token"}
        assert response["Cache-Control"] == NEVER_CACHED
        assert response["Vary"] == "Cookie"
        assert response["X-Content-Type-Options"] == "nosniff"
        assert response["Cross-Origin-Resource-Policy"] == "same-origin"
        assert response["X-Robots-Tag"] == "noindex"
        assert response.cookies["csrftoken"].value

    def test_the_mask_changes_on_every_request(self, tmp_path, client) -> None:
        with routed(_action_tree(tmp_path)):
            first = json.loads(client.get("/_next/csrf/", **FLAG).content)
            second = json.loads(client.get("/_next/csrf/", **FLAG).content)
        assert first["token"] != second["token"]

    @pytest.mark.parametrize(
        ("method", "headers", "status"),
        [
            ("get", {}, 400),
            ("get", {"HTTP_X_NEXT_REQUEST": "true"}, 400),
            ("get", {"HTTP_X_NEXT_REQUEST": "0"}, 400),
            ("get", {**FLAG, "HTTP_SEC_FETCH_SITE": "cross-site"}, 403),
            ("get", {**FLAG, "HTTP_SEC_FETCH_SITE": "same-site"}, 403),
            ("get", {**FLAG, "HTTP_SEC_FETCH_SITE": "none"}, 403),
            ("get", {**FLAG, "HTTP_SEC_FETCH_SITE": "same-origin"}, 200),
            ("head", FLAG, 200),
            ("post", FLAG, 405),
            ("put", FLAG, 405),
            ("patch", FLAG, 405),
            ("delete", FLAG, 405),
            ("options", FLAG, 405),
        ],
    )
    def test_only_a_flagged_same_origin_read_gets_a_token(
        self, tmp_path, method, headers, status, client
    ) -> None:
        with routed(_action_tree(tmp_path)):
            response = getattr(client, method)("/_next/csrf/", **headers)
        assert response.status_code == status
        assert response["Cache-Control"] == NEVER_CACHED
        assert response["Vary"] == "Cookie"
        if status != 200:
            assert response["Content-Type"] != "application/json"
            assert "csrftoken" not in response.cookies
        if status == 405:
            assert response["Allow"] == "GET, HEAD"

    def test_a_refusal_hands_out_no_cookie(self) -> None:
        response = csrf_view(RequestFactory().get("/_next/csrf/"))
        assert response.status_code == 400
        assert not response.cookies

    @pytest.mark.parametrize(("site", "status"), [("cross-site", 403), (None, 200)])
    def test_the_gate_reads_meta_alone(self, site: str | None, status: int) -> None:
        headers = FLAG if site is None else {**FLAG, "HTTP_SEC_FETCH_SITE": site}
        request = RequestFactory().get("/_next/csrf/", **headers)
        assert csrf_view(request).status_code == status
        assert "headers" not in vars(request)


class TestLazyRoundTrip:
    """A shared page sets no cookie, the runtime fetches a token and posts with it."""

    def _post(self, client: Client, html: str, **headers: str) -> HttpResponse:
        action, origin = _action_and_origin(html)
        return client.post(action, {ORIGIN_FIELD_NAME: origin}, **headers)

    @pytest.mark.django_db()
    def test_a_shared_page_posts_after_fetching_its_token(self, tmp_path) -> None:
        client = Client(enforce_csrf_checks=True)
        with routed(_action_tree(tmp_path)):
            page = client.get("/")
            html = page.content.decode()
            refused = self._post(client, html)
            token = json.loads(client.get("/_next/csrf/", **FLAG).content)["token"]
            accepted = self._post(client, html, HTTP_X_CSRFTOKEN=token)
        assert not page.cookies
        assert page["Cache-Control"] == "public, s-maxage=300"
        assert "csrfmiddlewaretoken" not in html
        assert '"url":"/_next/csrf/"' in html
        assert refused.status_code == 403
        assert accepted.status_code == 200
        assert accepted.content == b"pong"

    @pytest.mark.django_db()
    def test_eager_delivery_embeds_the_token_and_goes_private(self, tmp_path) -> None:
        client = Client(enforce_csrf_checks=True)
        with routed(_action_tree(tmp_path), CSRF_DELIVERY="eager"):
            page = client.get("/")
            html = page.content.decode()
            token = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', html)
            assert token is not None
            accepted = self._post(client, html, HTTP_X_CSRFTOKEN=token.group(1))
        assert page.cookies["csrftoken"].value
        assert page["Cache-Control"] == "private"
        assert accepted.status_code == 200

    def test_lazy_delivery_defers_a_private_page_too(self, tmp_path, client) -> None:
        source = ACTION_PAGE.replace('cache = {"public": True, "s_maxage": 300}\n', "")
        with routed(_action_tree(tmp_path, source), CSRF_DELIVERY="lazy"):
            page = client.get("/")
        html = page.content.decode()
        assert not page.cookies
        assert "Cache-Control" not in page
        assert "csrfmiddlewaretoken" not in html
        assert f'name="{ORIGIN_FIELD_NAME}"' in html

    @pytest.mark.django_db()
    def test_the_token_round_trip_holds_with_session_storage(self, tmp_path) -> None:
        client = Client(enforce_csrf_checks=True)
        with routed(_action_tree(tmp_path)), override_settings(CSRF_USE_SESSIONS=True):
            html = client.get("/").content.decode()
            fetched = client.get("/_next/csrf/", **FLAG)
            token = json.loads(fetched.content)["token"]
            accepted = self._post(client, html, HTTP_X_CSRFTOKEN=token)
        assert "csrftoken" not in fetched.cookies
        assert fetched.cookies["sessionid"].value
        assert accepted.status_code == 200
