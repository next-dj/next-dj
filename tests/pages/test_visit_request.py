from io import BytesIO
from pathlib import Path

import pytest
from django.conf import settings
from django.contrib import messages
from django.contrib.messages.storage.cookie import CookieStorage
from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.handlers.asgi import ASGIRequest
from django.core.handlers.wsgi import WSGIRequest
from django.http import HttpRequest, HttpResponse
from django.middleware.csrf import CsrfViewMiddleware
from django.test import RequestFactory
from django.test.utils import override_script_prefix
from django.utils.datastructures import MultiValueDict

from next.conf.sentinels import UNSET
from next.csrf import memoised_nonce, nonce_minted
from next.pages import page
from next.pages.access import ADMITTED, PageRefusal
from next.pages.loaders import _load_python_module
from next.pages.responses import (
    ResponsePolicy,
    cache_control,
    cookie_varies,
    finish_response,
    personal_render,
    settle_shared_cache,
)
from next.pages.visits import Visit, hand_back, visit_request, visiting
from next.requests import NEXT_ATTR, next_of
from next.testing import NextClient, envelope_of
from tests.support.pages import write_page


_SITE_PAGES = Path(__file__).resolve().parent.parent / "site_pages"
_SHAPED_PAGE = _SITE_PAGES / "shaped" / "page.py"
_ACTION_PATH = "/_next/form/uid/"


@pytest.fixture(params=["rf", "async_rf"])
def factory(request: pytest.FixtureRequest) -> RequestFactory:
    """Return the request factory of one transport, WSGI then ASGI."""
    return request.getfixturevalue(request.param)


@pytest.fixture()
def dispatch_post(factory: RequestFactory) -> HttpRequest:
    """Return a POST to the dispatch endpoint, the shape an origin is posted with."""
    return factory.post(_ACTION_PATH, data={"note": "hi"}, QUERY_STRING="stale=1")


class TestVisitRequestPresentsTheOriginUrl:
    """`visit_request` restates a live request as a GET of the page it authorizes."""

    def test_method_becomes_get(self, dispatch_post) -> None:
        assert visit_request(dispatch_post, "/notes/?page=2").method == "GET"

    def test_query_comes_from_the_url(self, dispatch_post) -> None:
        visit = visit_request(dispatch_post, "/notes/?page=2&tag=a")
        assert visit.GET.dict() == {"page": "2", "tag": "a"}

    def test_path_comes_from_the_url(self, dispatch_post) -> None:
        visit = visit_request(dispatch_post, "/notes/?page=2")
        assert (visit.path, visit.path_info) == ("/notes/", "/notes/")

    def test_encoded_path_decodes_like_request_path(self, dispatch_post) -> None:
        visit = visit_request(dispatch_post, "/groups/a%3Fb/?q=1")
        assert (visit.path, visit.path_info) == ("/groups/a?b/", "/groups/a?b/")
        assert visit.GET.dict() == {"q": "1"}

    def test_full_path_reassembles_the_url(self, dispatch_post) -> None:
        visit = visit_request(dispatch_post, "/notes/?page=2")
        assert visit.get_full_path() == "/notes/?page=2"

    def test_post_is_empty(self, dispatch_post) -> None:
        assert visit_request(dispatch_post, "/notes/").POST.dict() == {}

    def test_the_match_of_the_endpoint_stays_behind(self, dispatch_post) -> None:
        dispatch_post.resolver_match = object()
        assert visit_request(dispatch_post, "/notes/").resolver_match is None

    def test_a_given_match_is_the_match_of_the_visit_alone(self, dispatch_post) -> None:
        own, given = object(), object()
        dispatch_post.resolver_match = own
        visit = visit_request(dispatch_post, "/notes/", given)
        assert visit.resolver_match is given
        assert dispatch_post.resolver_match is own

    def test_a_path_past_ascii_reads_as_the_handler_reads_it(
        self, dispatch_post
    ) -> None:
        visit = visit_request(dispatch_post, "/%C3%A9t%C3%A9/?q=%D1%8F")
        assert (visit.path, visit.path_info) == ("/été/", "/été/")
        assert visit.GET.dict() == {"q": "я"}

    def test_an_unescaped_query_reads_as_text(self, dispatch_post) -> None:
        visit = visit_request(dispatch_post, "/notes/?q=я")
        assert visit.GET.dict() == {"q": "я"}
        assert visit.get_full_path() == "/notes/?q=%D1%8F"

    def test_meta_restates_the_visit(self, dispatch_post) -> None:
        visit = visit_request(dispatch_post, "/notes/?page=2")
        assert visit.META["REQUEST_METHOD"] == "GET"
        assert visit.META["QUERY_STRING"] == "page=2"
        assert visit.META["PATH_INFO"] == "/notes/"

    def test_the_live_request_is_untouched(self, dispatch_post) -> None:
        visit_request(dispatch_post, "/notes/?page=2")
        assert dispatch_post.method == "POST"
        assert dispatch_post.path == _ACTION_PATH
        assert dispatch_post.META["QUERY_STRING"] == "stale=1"

    def test_session_and_user_ride_along(self, dispatch_post) -> None:
        dispatch_post.user = "carol"
        dispatch_post.session = {"k": "v"}
        visit = visit_request(dispatch_post, "/notes/")
        assert (visit.user, visit.session) == ("carol", {"k": "v"})

    def test_the_dispatch_cache_stays_with_the_live_request(
        self, dispatch_post
    ) -> None:
        cache = {"board": "origin"}
        next_of(dispatch_post).dep_cache = cache
        visit = visit_request(dispatch_post, "/boards/2/")
        assert next_of(visit).dep_cache is None
        assert next_of(dispatch_post).dep_cache is cache

    def test_the_visit_gets_a_copy_of_the_namespace(self, dispatch_post) -> None:
        live = next_of(dispatch_post)
        live.response_id = "r1"
        visit = next_of(visit_request(dispatch_post, "/notes/"))
        assert visit is not live
        assert visit.response_id == "r1"
        visit.cookie_vary = True
        assert live.cookie_vary is False

    def test_a_request_without_a_namespace_gets_the_root_of_the_visit(
        self, dispatch_post
    ) -> None:
        visit = visit_request(dispatch_post, "/notes/")
        assert vars(visit)[NEXT_ATTR].root is vars(dispatch_post)[NEXT_ATTR]


def _upload_post(factory: RequestFactory) -> HttpRequest:
    upload = SimpleUploadedFile("note.txt", b"secret")
    return factory.post(_ACTION_PATH, data={"note": "hi", "file": upload})


@pytest.fixture()
def upload_post(factory: RequestFactory) -> HttpRequest:
    """Return a multipart POST to the dispatch endpoint, WSGI and ASGI, with a file."""
    return _upload_post(factory)


class TestVisitRequestCarriesNoBody:
    """A visit presents none of the payload of the POST it was built from."""

    def test_the_body_is_empty(self, upload_post) -> None:
        assert visit_request(upload_post, "/notes/").body == b""

    def test_the_stream_is_empty(self, upload_post) -> None:
        assert visit_request(upload_post, "/notes/").read() == b""

    def test_the_files_are_empty(self, upload_post) -> None:
        assert not visit_request(upload_post, "/notes/").FILES

    def test_a_read_body_stays_off_the_visit(self, upload_post) -> None:
        assert b"secret" in upload_post.body
        assert visit_request(upload_post, "/notes/").body == b""

    def test_the_files_of_a_plain_request_are_empty(self) -> None:
        request = HttpRequest()
        request.method = "POST"
        request.FILES = MultiValueDict({"file": [SimpleUploadedFile("a", b"x")]})
        visit = visit_request(request, "/notes/")
        assert not visit.FILES
        assert list(request.FILES) == ["file"]

    def test_the_live_request_keeps_its_payload(self, upload_post) -> None:
        visit = visit_request(upload_post, "/notes/")
        assert visit.read() == b""
        assert upload_post.POST["note"] == "hi"
        assert upload_post.FILES["file"].read() == b"secret"

    def test_no_content_header_describes_a_body(self, upload_post) -> None:
        visit = visit_request(upload_post, "/notes/")
        assert "CONTENT_TYPE" not in visit.META
        assert "CONTENT_LENGTH" not in visit.META
        assert (visit.content_type, visit.content_params) == ("", {})

    def test_headers_read_before_the_visit_are_not_shared(self, upload_post) -> None:
        assert "Content-Type" in upload_post.headers
        visit = visit_request(upload_post, "/notes/")
        assert "Content-Type" not in visit.headers
        assert "Content-Length" not in visit.headers

    def test_the_live_request_keeps_its_content_headers(self, upload_post) -> None:
        visit_request(upload_post, "/notes/")
        assert upload_post.content_type == "multipart/form-data"
        assert "boundary" in upload_post.content_params
        assert int(upload_post.META["CONTENT_LENGTH"]) > 0
        assert "Content-Type" in upload_post.headers

    def test_the_upload_handlers_are_the_visits_own(self, upload_post) -> None:
        live = upload_post.upload_handlers
        visit = visit_request(upload_post, "/notes/")
        handlers = visit.upload_handlers
        assert handlers is not live
        assert not set(map(id, handlers)) & set(map(id, live))
        handlers.clear()
        assert upload_post.upload_handlers


@pytest.fixture()
def latin_post(factory: RequestFactory) -> HttpRequest:
    """Return a POST whose body names its own charset, with a cookie and a query."""
    return factory.post(
        _ACTION_PATH,
        data="note=hi",
        content_type="text/plain; charset=latin-1",
        QUERY_STRING="stale=1",
        headers={"cookie": "flavour=plain"},
    )


class TestVisitIsBuiltAnew:
    """A visit is a request of its own class over state of its own."""

    def test_the_visit_is_of_the_class_of_the_request(self, dispatch_post) -> None:
        assert type(visit_request(dispatch_post, "/notes/")) is type(dispatch_post)

    def test_a_subclass_of_the_handler_request_is_kept(self, rf) -> None:
        class Tenanted(WSGIRequest):
            pass

        request = Tenanted(rf.post(_ACTION_PATH).environ)
        assert type(visit_request(request, "/notes/")) is Tenanted

    def test_the_body_charset_stays_with_the_post(self, latin_post) -> None:
        visit = visit_request(latin_post, "/notes/")
        assert visit.encoding is None
        assert latin_post.encoding == "latin-1"

    def test_a_new_encoding_rereads_the_query_of_the_visit(self, latin_post) -> None:
        visit = visit_request(latin_post, "/notes/?page=2")
        visit.encoding = "utf-8"
        assert visit.GET.dict() == {"page": "2"}

    def test_cookies_are_read_again_from_the_same_header(self, latin_post) -> None:
        live = latin_post.COOKIES
        read = visit_request(latin_post, "/notes/").COOKIES
        assert "flavour" in read
        assert read == live
        assert read is not live

    def test_a_cookie_set_on_the_visit_stays_on_it(self, latin_post) -> None:
        visit_request(latin_post, "/notes/").COOKIES["seen"] = "1"
        assert list(latin_post.COOKIES) == ["flavour"]

    def test_the_scheme_and_host_ride_along(self, dispatch_post) -> None:
        visit = visit_request(dispatch_post, "/notes/?page=2")
        assert visit.build_absolute_uri() == "http://testserver/notes/?page=2"

    def test_what_a_used_request_derived_stays_behind(
        self, factory: RequestFactory
    ) -> None:
        used = _upload_post(factory)
        used.encoding = "utf-8"
        assert used.body
        assert used.POST
        assert used.FILES
        assert used.GET is not None
        assert used.COOKIES is not None
        assert used.headers
        assert used.accepted_types
        assert used.upload_handlers
        assert used.build_absolute_uri()
        used.tenant = "acme"
        pristine = visit_request(_upload_post(factory), "/notes/")
        assert set(vars(visit_request(used, "/notes/"))) - set(vars(pristine)) == {
            "tenant"
        }


class TestVisitEnvironIsItsOwn:
    """A WSGI visit reads an environ no write of which reaches the live request."""

    def test_the_environ_is_the_meta_of_the_visit(self, rf) -> None:
        live = rf.post(_ACTION_PATH)
        visit = visit_request(live, "/notes/")
        assert visit.environ is visit.META
        assert visit.environ is not live.environ

    def test_a_write_to_the_visit_stays_on_it(self, rf) -> None:
        live = rf.post(_ACTION_PATH)
        visit_request(live, "/notes/").environ["HTTP_X_MARK"] = "1"
        assert "HTTP_X_MARK" not in live.environ
        assert live.environ["REQUEST_METHOD"] == "POST"

    def test_a_write_to_the_live_request_stays_on_it(self, rf) -> None:
        live = rf.post(_ACTION_PATH)
        visit = visit_request(live, "/notes/")
        live.environ["HTTP_X_MARK"] = "1"
        assert "HTTP_X_MARK" not in visit.environ

    def test_the_input_of_the_post_is_not_the_visits(self, rf) -> None:
        live = rf.post(_ACTION_PATH, data={"note": "hi"})
        visit = visit_request(live, "/notes/")
        assert visit.environ["wsgi.input"] is not live.environ["wsgi.input"]

    def test_a_rewritten_url_of_the_endpoint_is_dropped(self, rf) -> None:
        live = rf.post(_ACTION_PATH, SCRIPT_URL=_ACTION_PATH)
        visit = visit_request(live, "/notes/")
        assert "SCRIPT_URL" not in visit.environ
        assert (visit.path, visit.path_info) == ("/notes/", "/notes/")


class TestVisitScopeIsItsOwn:
    """An ASGI visit reads a scope that restates the request line and drops the body."""

    def test_the_scope_restates_the_visit(self, async_rf) -> None:
        visit = visit_request(async_rf.post(_ACTION_PATH), "/notes/?page=2")
        scope = visit.scope
        assert (scope["method"], scope["path"]) == ("GET", "/notes/")
        assert scope["query_string"] == b"page=2"

    def test_the_scope_carries_no_body_header(self, async_rf) -> None:
        live = async_rf.post(_ACTION_PATH, data={"note": "hi"})
        names = {
            name for name, _value in visit_request(live, "/notes/").scope["headers"]
        }
        assert b"host" in names
        assert not names & {b"content-type", b"content-length"}

    def test_the_raw_path_of_the_endpoint_is_dropped(self, async_rf) -> None:
        live = async_rf.post(_ACTION_PATH)
        live.scope["raw_path"] = _ACTION_PATH.encode()
        assert "raw_path" not in visit_request(live, "/notes/").scope

    def test_the_live_scope_is_untouched(self, async_rf) -> None:
        live = async_rf.post(_ACTION_PATH, data={"note": "hi"})
        visit_request(live, "/notes/").scope["mark"] = "1"
        assert "mark" not in live.scope
        assert (live.scope["method"], live.scope["path"]) == ("POST", _ACTION_PATH)

    def test_the_mount_of_the_scope_splits_the_path(self, async_rf) -> None:
        scope = {**async_rf.post("/app/x/").scope, "root_path": "/app"}
        visit = visit_request(ASGIRequest(scope, BytesIO()), "/app/notes/")
        assert (visit.path, visit.path_info) == ("/app/notes/", "/notes/")


class TestVisitCarriesWhatMiddlewareSet:
    """What a middleware attached to the live request reaches the visit by reference."""

    @pytest.mark.parametrize(
        "name", ["session", "user", "_messages", "urlconf", "site", "tenant"]
    )
    def test_an_attribute_rides_as_the_same_object(self, dispatch_post, name) -> None:
        value = object()
        setattr(dispatch_post, name, value)
        assert getattr(visit_request(dispatch_post, "/notes/"), name) is value

    def test_a_message_of_the_visit_lands_in_the_live_storage(
        self, dispatch_post
    ) -> None:
        dispatch_post._messages = CookieStorage(dispatch_post)
        messages.info(visit_request(dispatch_post, "/notes/"), "Saved")
        assert [str(message) for message in dispatch_post._messages] == ["Saved"]

    def test_a_method_patched_on_the_request_rides(self, dispatch_post) -> None:
        dispatch_post.get_host = lambda: "tenant.example"
        assert visit_request(dispatch_post, "/notes/").get_host() == "tenant.example"

    def test_a_key_written_into_meta_rides(self, dispatch_post) -> None:
        dispatch_post.META["CSRF_COOKIE"] = "secret"
        assert visit_request(dispatch_post, "/notes/").META["CSRF_COOKIE"] == "secret"

    def test_a_key_rewritten_in_meta_keeps_its_new_value(self, dispatch_post) -> None:
        dispatch_post.META["REMOTE_ADDR"] = "203.0.113.9"
        visit = visit_request(dispatch_post, "/notes/")
        assert visit.META["REMOTE_ADDR"] == "203.0.113.9"


class _SecureRequest(HttpRequest):
    def _get_scheme(self) -> str:
        return "https"


class TestVisitOfARequestNoHandlerBuilt:
    """A request built by hand is visited as a WSGI request over its `META`."""

    def test_the_visit_is_a_wsgi_request(self) -> None:
        assert type(visit_request(HttpRequest(), "/notes/?page=2")) is WSGIRequest

    def test_the_visit_reads_the_url(self) -> None:
        visit = visit_request(HttpRequest(), "/notes/?page=2")
        assert (visit.method, visit.path) == ("GET", "/notes/")
        assert visit.GET.dict() == {"page": "2"}

    def test_the_scheme_of_the_request_rides(self) -> None:
        assert visit_request(_SecureRequest(), "/notes/").scheme == "https"

    def test_what_was_attached_rides(self) -> None:
        request = HttpRequest()
        request.tenant = "acme"
        assert visit_request(request, "/notes/").tenant == "acme"


class TestVisitRequestWithoutAUrl:
    """A caller that knows no URL still asks the page as a GET."""

    def test_method_becomes_get(self, dispatch_post) -> None:
        assert visit_request(dispatch_post, None).method == "GET"

    def test_query_is_emptied(self, dispatch_post) -> None:
        assert visit_request(dispatch_post, None).GET.dict() == {}

    def test_path_is_left_alone(self, dispatch_post) -> None:
        assert visit_request(dispatch_post, None).path == _ACTION_PATH


class TestVisitRequestUnderAScriptPrefix:
    """A sub-path deployment strips its mount point from `path_info`."""

    def test_path_info_drops_the_prefix(self, rf) -> None:
        with override_script_prefix("/app/"):
            visit = visit_request(rf.post("/app/x/"), "/app/notes/")
        assert (visit.path, visit.path_info) == ("/app/notes/", "/notes/")
        assert visit.META["SCRIPT_NAME"] == "/app/"

    def test_a_path_outside_the_mount_is_left_whole(self, rf) -> None:
        with override_script_prefix("/app/"):
            visit = visit_request(rf.post("/app/x/"), "/other/")
        assert (visit.path, visit.path_info) == ("/other/", "/other/")


@pytest.fixture()
def shaped_client() -> NextClient:
    """Register the shape-guarded page's form and return a client for its action."""
    _load_python_module(_SHAPED_PAGE)
    return NextClient(enforce_csrf_checks=False)


def _post_note(client: NextClient, origin: str, **kwargs) -> HttpResponse:
    return client.post_action(
        "shaped_note_form", {"note": "x" * 20}, origin=origin, **kwargs
    )


@pytest.mark.django_db()
class TestShapeGuardedOriginAnswersAsOnAVisit:
    """A guard step reading the request shape sees the origin page, not the endpoint."""

    def test_the_open_origin_is_served(self, shaped_client: NextClient) -> None:
        response = _post_note(shaped_client, "/shaped/?token=open")
        assert response.status_code == 200
        assert response["X-Next-Form"] == "invalid"

    def test_the_re_render_takes_the_answer_of_the_visit(
        self, shaped_client: NextClient
    ) -> None:
        assert b"classified" in _post_note(shaped_client, "/shaped/?token=open").content

    def test_the_open_origin_morphs_its_zone(self, shaped_client: NextClient) -> None:
        response = _post_note(
            shaped_client, "/shaped/?token=open", partial="shaped-zone"
        )
        assert response.status_code == 200
        assert envelope_of(response).zone_targets() == ["shaped-zone"]

    def test_the_closed_origin_is_refused(self, shaped_client: NextClient) -> None:
        assert _post_note(shaped_client, "/shaped/").status_code == 403

    def test_the_closed_origin_leaks_no_page_context(
        self, shaped_client: NextClient
    ) -> None:
        assert b"classified" not in _post_note(shaped_client, "/shaped/").content


_MARKING_GUARD = """
from django.core.exceptions import PermissionDenied
from django.http import HttpRequest
from django.middleware.csrf import get_token

from next.csrf import memoise_nonce
from next.pages import context
from next.pages.responses import mark_bound_render, vary_on_cookie

template = "marked"


@context("mark", guard=True)
def mark(request: HttpRequest) -> str:
    get_token(request)
    vary_on_cookie(request)
    mark_bound_render(request)
    memoise_nonce(request, "visit-nonce")
    raise PermissionDenied
"""

_QUIET_GUARD = """
from next.pages import context

template = "open"


@context("mark", guard=True)
def mark() -> str:
    return "open"
"""


def _fail_a_visit(request: HttpRequest) -> None:
    with visiting(request, Visit("/notes/")) as visit:
        visit.META["CSRF_COOKIE_NEEDS_UPDATE"] = True
        raise LookupError


def _refused(file_path: Path, request: HttpRequest) -> HttpResponse:
    outcome = page.admits(file_path, request, {}, {}, visit=Visit("/marked/"))
    assert isinstance(outcome, PageRefusal)
    assert isinstance(outcome.error, PermissionDenied)
    return HttpResponse("refused", status=403)


class TestVisitHandsBackWhatItsGuardMarked:
    """A flag a guard step of a visit sets reaches the response of the live request."""

    def test_every_render_flag_reaches_the_live_request(
        self, tmp_path: Path, dispatch_post: HttpRequest
    ) -> None:
        _refused(write_page(tmp_path, "", _MARKING_GUARD), dispatch_post)
        live = next_of(dispatch_post)
        assert (live.personal_render, live.bound_render, live.cookie_vary) == (
            True,
            True,
            True,
        )
        assert personal_render(dispatch_post)
        assert cookie_varies(dispatch_post)

    def test_the_minted_nonce_reaches_the_live_request(
        self, tmp_path: Path, dispatch_post: HttpRequest
    ) -> None:
        _refused(write_page(tmp_path, "", _MARKING_GUARD), dispatch_post)
        assert memoised_nonce(dispatch_post) == "visit-nonce"
        assert nonce_minted(dispatch_post)

    def test_a_read_token_sets_the_cookie_of_the_live_response(
        self, tmp_path: Path, dispatch_post: HttpRequest
    ) -> None:
        file_path = write_page(tmp_path, "", _MARKING_GUARD)
        middleware = CsrfViewMiddleware(lambda request: _refused(file_path, request))
        response = middleware(dispatch_post)
        assert settings.CSRF_COOKIE_NAME in response.cookies
        assert "Cookie" in response["Vary"]

    def test_a_shared_cache_of_the_live_response_turns_private(
        self, tmp_path: Path, dispatch_post: HttpRequest
    ) -> None:
        file_path = write_page(tmp_path, "", _MARKING_GUARD)
        _refused(file_path, dispatch_post)
        policy = ResponsePolicy(cache=cache_control({"public": True, "max_age": 60}))
        response = finish_response(HttpResponse("x"), policy, dispatch_post, file_path)
        settle_shared_cache(dispatch_post, response)
        assert "private" in response["Cache-Control"]
        assert "Cookie" in response["Vary"]

    def test_a_guard_that_marks_nothing_leaves_the_live_request_alone(
        self, tmp_path: Path, dispatch_post: HttpRequest
    ) -> None:
        file_path = write_page(tmp_path, "", _QUIET_GUARD)
        visit = Visit("/marked/")
        outcome = page.admits(file_path, dispatch_post, {}, {}, visit=visit)
        assert outcome is ADMITTED
        live = next_of(dispatch_post)
        assert (live.personal_render, live.bound_render, live.cookie_vary) == (
            False,
            False,
            False,
        )
        assert memoised_nonce(dispatch_post) is UNSET
        assert "CSRF_COOKIE_NEEDS_UPDATE" not in dispatch_post.META

    def test_what_belongs_to_the_visit_stays_on_it(
        self, dispatch_post: HttpRequest
    ) -> None:
        visit = visit_request(dispatch_post, "/notes/")
        next_of(visit).metadata = object()
        hand_back(visit, dispatch_post)
        assert next_of(dispatch_post).metadata is None
        assert dispatch_post.method == "POST"

    def test_a_failing_render_still_hands_back(
        self, dispatch_post: HttpRequest
    ) -> None:
        with pytest.raises(LookupError):
            _fail_a_visit(dispatch_post)
        assert dispatch_post.META["CSRF_COOKIE_NEEDS_UPDATE"] is True
