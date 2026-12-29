import logging
import re
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import copy_context
from pathlib import Path
from unittest.mock import patch

import django
import pytest
from csp.middleware import CheckableLazyObject
from django.conf import settings
from django.contrib.auth.models import Group
from django.contrib.sessions.backends.db import SessionStore
from django.core.cache import cache as site_cache
from django.core.exceptions import ImproperlyConfigured
from django.http import (
    HttpRequest,
    HttpResponse,
    HttpResponseNotModified,
    StreamingHttpResponse,
)
from django.middleware.csrf import get_token
from django.template import engines
from django.template.response import SimpleTemplateResponse
from django.test import Client, RequestFactory, override_settings
from django.urls import ResolverMatch

from next.compression.manager import MIDDLEWARE, OPT_OUT
from next.csrf import memoise_nonce, token_deferred
from next.defer.response.partial import CACHE_CONTROL
from next.deps.objects import SCOPE_DEPENDENCY
from next.diagnostics import QUIET_PERIOD, mark_degraded, watch_degraded
from next.pages import CacheDict, HeadersDict, page
from next.pages.errors import PageMetadataShapeError
from next.pages.frames import CSP_HEADER
from next.pages.loaders import load_page_module, module_generation, reset_module_memo
from next.pages.metadata import Metadata
from next.pages.metadata.resolve import publish_metadata, resolve_metadata
from next.pages.responses import (
    NO_STORE,
    SHARED_CACHE_GUARD,
    CacheControl,
    ResponsePolicy,
    cache_control,
    cache_problems,
    cookie_varies,
    finish_response,
    finish_zone_response,
    frame_page_response,
    headers_problems,
    mark_fresh_render,
    mark_personal_render,
    never_store,
    personal_render,
    prepare_page_render,
    response_policy,
    reused_render,
    robots_tag,
    settle_shared_cache,
    unshare,
    vary_on_cookie,
    zone_policy,
)
from next.partial.headers import VARY_HEADERS
from next.testing import ManualClock, NextClient, override_next_settings
from tests.support import (
    CLOSED_SITE,
    bound_dependency,
    build_page_request,
    consent_request,
    routed,
    touch_later,
    unified_view,
    write_page,
    write_page_chain,
)
from tests.support.access import CONTEXT_CALLS, client_as
from tests.support.logs import count_logged


UNSENDABLE = "must be ASCII text on one line, with no control character"


HEAD = "<html><head>{% metadata %}</head><body>{% template %}</body></html>"
RUNTIME = "<html><head></head><body>{% template %}{% collect_scripts %}</body></html>"
PARTIAL_VARY = ", ".join(VARY_HEADERS)
SHARED: CacheDict = {"public": True, "max_age": 60}
SHARED_CACHE = f"cache = {SHARED}\n"
SHARED_PAGE = f"template = 'x'\n{SHARED_CACHE}"
LAZY_PAGE = (
    "from django.contrib import messages\n"
    "from django.http import HttpRequest\n"
    "from django.template import engines\n"
    "from django.template.response import TemplateResponse\n\n"
    "cache = {cache}\n\n"
    "def render(request: HttpRequest):\n"
    "    {before}\n"
    "    template = engines['templates'].from_string({source!r})\n"
    "    return TemplateResponse(request, template)\n"
)
SSE_PAGE = """
from next.partial import Patches, PatchEventStream


def render(request):
    return PatchEventStream(request, iter([Patches(request).event("tick")]))
"""


STATIC_COUNTED = """
from next.deps import Depends
from next.pages import page

template = "<p>{{ seen }}</p>"


@page.context("seen")
def seen(counter=Depends("counter")):
    return counter


def cache(counter=Depends("counter")):
    return {"public": True, "max_age": 60}
"""
CACHING_HEADERS = (
    "CDN-Cache-Control",
    "Cloudflare-CDN-Cache-Control",
    "Surrogate-Control",
    "Expires",
    "Age",
)
NONCE_MIDDLEWARE = [*settings.MIDDLEWARE, f"{__name__}.csp_nonce"]
UNGUARDED = [name for name in settings.MIDDLEWARE if name != SHARED_CACHE_GUARD]
PAGE_FILE = Path("pages/page.py")
ACCOUNT = {"X-Account": "7"}
GATES = {
    "login": "from next.pages import page\n\npage.login_required()\n",
    "permission": (
        "from next.pages import page\n\npage.permission_required('auth.view_user')\n"
    ),
    "guard": """
from django.core.exceptions import PermissionDenied
from django.http import HttpRequest

from next.pages import context


@context("gate", guard=True)
def gate(request: HttpRequest):
    if request.headers.get("X-Account") != "7":
        raise PermissionDenied


""",
    "row": """
from django.contrib.auth.models import Group

from next.deps import DObject
from next.pages import context


@context("row")
def row(group: DObject[Group]):
    return group


""",
}
GATED_CACHES = {
    "": "private",
    "cache = 60\n": "private, max-age=60",
    "cache = {'max_age': 60}\n": "private, max-age=60",
    SHARED_CACHE: "private, max-age=60",
    f"cache = lambda: {SHARED}\n": "private, max-age=60",
    "cache = lambda: None\n": "private",
}


def csp_nonce(get_response):
    """Hand out the nonce the way django-csp does, minted once something reads it."""

    def middleware(request):
        request.csp_nonce = CheckableLazyObject(lambda: "abc123")
        return get_response(request)

    return middleware


def lazy_csp_nonce(get_response):
    """Hand out a nonce only a template reads, the framework tags reading none."""

    def middleware(request):
        request.csp_nonce = CheckableLazyObject(lambda: "lazy123")
        return get_response(request)

    return middleware


def _tree(tmp_path: Path, *pages: tuple[str, str], layout: str = HEAD) -> Path:
    root = tmp_path / "pages"
    root.mkdir()
    (root / "layout.djx").write_text(layout)
    for trail, source in pages:
        write_page(root, trail, source, body="<p>x</p>")
    return root


def _get(root: Path, path: str = "/", **framework: object):
    with routed(root, **framework):
        return Client().get(path)


def _offered(
    tmp_path: Path, cache: object = SHARED, response: HttpResponse | None = None
) -> tuple[HttpRequest, HttpResponse]:
    """Finish a page response under a shared `cache`, as its view would."""
    file_path = write_page(tmp_path, "", "template = 'x'\n")
    request = RequestFactory().get("/")
    answer = HttpResponse("x") if response is None else response
    finish_response(answer, ResponsePolicy(cache_control(cache)), request, file_path)
    return request, answer


@contextmanager
def _site_cache() -> Iterator[None]:
    """Run a block behind the cache of the site, empty before and after it."""
    middleware = [
        "django.middleware.cache.UpdateCacheMiddleware",
        *settings.MIDDLEWARE,
        "django.middleware.cache.FetchFromCacheMiddleware",
    ]
    site_cache.clear()
    try:
        with override_settings(MIDDLEWARE=middleware):
            yield
    finally:
        site_cache.clear()


class TestCacheControl:
    """A `cache` value normalises to directives, a wrong shape to nothing."""

    def test_a_vary_name_no_header_carries_is_dropped(self) -> None:
        control = cache_control({"max_age": 60, "vary": ["Cookie\nX", "Accept", 3]})
        assert control is not None
        assert control.vary == ("Accept",)

    @pytest.mark.parametrize(
        ("value", "header"),
        [
            (60, "max-age=60"),
            (0, "max-age=0"),
            (False, "private, no-store"),
            (
                {
                    "public": True,
                    "max_age": 60,
                    "s_maxage": 300,
                    "stale_while_revalidate": 600,
                },
                "public, max-age=60, s-maxage=300, stale-while-revalidate=600",
            ),
            (
                {"immutable": True, "max_age": 31536000, "stale_if_error": 60},
                "immutable, max-age=31536000, stale-if-error=60",
            ),
            ({"public": True, "no_store": True, "s_maxage": 60}, "no-store"),
            (
                {"no_cache": True, "must_revalidate": True, "public": False},
                "no-cache, must-revalidate",
            ),
        ],
    )
    def test_each_form_sets_its_directives(self, value, header) -> None:
        control = cache_control(value)
        assert control is not None
        response = HttpResponse()
        control.apply(response)
        assert response["Cache-Control"] == header

    @pytest.mark.parametrize("age", [0, 60])
    def test_an_int_is_the_age_of_the_dict_form(self, age: int) -> None:
        assert cache_control(age) == cache_control({"max_age": age})

    @pytest.mark.parametrize(
        "value", [None, True, -1, "60", 1.5, {}, {"max_age": -1, "vary": "Accept"}]
    )
    def test_a_wrong_shape_reads_as_no_declaration(self, value) -> None:
        assert cache_control(value) is None

    def test_a_declaration_naming_only_vary_sets_no_cache_control(self) -> None:
        control = cache_control({"vary": ["Accept"]})
        assert control is not None
        response = HttpResponse()
        control.apply(response)
        assert "Cache-Control" not in response
        assert response["Vary"] == "Accept"

    def test_vary_names_join_the_vary_header(self) -> None:
        control = cache_control({"max_age": 5, "vary": ["Accept", 3, "X-Tenant"]})
        assert control == CacheControl((("max_age", 5),), ("Accept", "X-Tenant"))
        response = HttpResponse()
        control.apply(response)
        assert response["Vary"] == "Accept, X-Tenant"

    @pytest.mark.parametrize(
        ("value", "shared", "seconds"),
        [
            (60, False, 60),
            (SHARED, True, 60),
            ({"s_maxage": 300}, True, 300),
            ({"max_age": 60, "s_maxage": 300}, True, 60),
            ({"max_age": 60}, False, 60),
            (False, False, None),
        ],
    )
    def test_shared_and_seconds(self, value, shared, seconds) -> None:
        control = cache_control(value)
        assert control is not None
        assert (control.shared, control.seconds) == (shared, seconds)
        assert control.stores is (value is not False)

    def test_private_drops_every_shared_permission(self) -> None:
        control = cache_control({"public": True, "max_age": 60, "s_maxage": 300})
        assert control is not None
        private = control.private()
        assert private == CacheControl((("private", True), ("max_age", 60)))
        assert not private.shared
        assert NO_STORE.private() == NO_STORE

    def test_the_input_dicts_are_importable_from_the_pages_package(self) -> None:
        cache: CacheDict = {"public": True, "max_age": 60}
        headers: HeadersDict = {"X-Team": "web", "X-Old": None}
        assert cache_control(cache) is not None
        assert headers_problems(headers) == []


class TestProblems:
    """The checks read what keeps a declaration from being sent as written."""

    @pytest.mark.parametrize(
        "value",
        [None, False, 0, 60, {"public": True, "max_age": 60, "vary": ["Accept"]}],
    )
    def test_a_valid_cache_has_no_problem(self, value) -> None:
        assert cache_problems(value) == []

    def test_a_callable_is_valid_only_where_a_request_calls_it(self) -> None:
        assert cache_problems(lambda: 60) == []
        [problem] = cache_problems(lambda: 60, callable_allowed=False)
        assert problem.startswith("expected seconds as an int")

    @pytest.mark.parametrize(
        ("value", "problems"),
        [
            (-5, ["the age is negative"]),
            (True, ["expected seconds as an int, False, a CacheDict or a callable"]),
            ({"maxage": 1, "public": True}, ["unknown keys maxage"]),
            ({"public": "yes"}, ["public must be a bool"]),
            ({"max_age": -1}, ["max_age must be seconds as an int of 0 or more"]),
            ({"s_maxage": True}, ["s_maxage must be seconds as an int of 0 or more"]),
            ({"vary": "Accept"}, ["vary must be a list of header names"]),
            ({"vary": ["Bad Name"]}, ["vary must be a list of header names"]),
            ({"public": True, "no_store": True}, ["public contradicts no_store"]),
        ],
    )
    def test_each_cache_problem_is_named(self, value, problems) -> None:
        found = cache_problems(value)
        assert len(found) == len(problems)
        for text, expected in zip(found, problems, strict=True):
            assert text.startswith(expected)

    def test_valid_headers_have_no_problem(self) -> None:
        assert headers_problems(None) == []
        coop = {"Cross-Origin-Opener-Policy": "same-origin", "X-Gone": None}
        assert headers_problems(coop) == []

    @pytest.mark.parametrize(
        ("value", "problem"),
        [
            (["X-A"], "expected a mapping of header names to text or None"),
            ({"Bad Name": "x"}, "'Bad Name' is not a valid header name"),
            ({3: "x"}, "3 is not a valid header name"),
            ({"set-cookie": "a=b"}, "set-cookie is set by the framework"),
            ({"X-Robots-Tag": "noindex"}, "X-Robots-Tag is set by the framework"),
            (
                {"CDN-Cache-Control": "max-age=60"},
                "CDN-Cache-Control is set by cache, so declare the caching there",
            ),
            ({"expires": "0"}, "expires is set by cache, so declare the caching there"),
            (
                {"Content-Security-Policy": "frame-ancestors 'none'"},
                (
                    "Content-Security-Policy would replace the site policy, so "
                    "declare it through the CSP middleware, or the framing through "
                    "frame_ancestors"
                ),
            ),
            ({"X-A": "a\r\nb"}, f"the value of 'X-A' {UNSENDABLE}"),
            ({"X-A": "a\x00b"}, f"the value of 'X-A' {UNSENDABLE}"),
            ({"X-A": "x\u00e9"}, f"the value of 'X-A' {UNSENDABLE}"),
            ({"X-A": 3}, f"the value of 'X-A' {UNSENDABLE}"),
        ],
    )
    def test_each_header_problem_is_named(self, value, problem) -> None:
        assert headers_problems(value) == [problem]


class TestRobotsTag:
    """The header repeats the robots meta only where it keeps the page out."""

    @pytest.mark.parametrize(
        ("robots", "googlebot", "tag"),
        [
            (None, None, None),
            ("index, follow", None, None),
            ("noindex, follow", None, "noindex, follow"),
            ("NONE", "noindex", "NONE"),
            ("index, nofollow", None, "index, nofollow"),
            ("index", "noindex", "googlebot: noindex"),
        ],
    )
    def test_the_tag_follows_the_blocking_directives(
        self, robots, googlebot, tag
    ) -> None:
        assert robots_tag(robots, googlebot) == tag


class TestPageCache:
    """A page `cache` sets `Cache-Control` on its own response only."""

    @pytest.mark.parametrize(
        ("cache", "header"),
        [
            ("", "private"),
            ("cache = 60\n", "private, max-age=60"),
            (SHARED_CACHE, "public, max-age=60"),
        ],
        ids=["undeclared", "seconds", "public"],
    )
    def test_only_a_named_shared_cache_makes_a_page_public(
        self, tmp_path, cache, header
    ) -> None:
        response = _get(_tree(tmp_path, ("", "template = 'x'\n" + cache)))
        assert response["Cache-Control"] == header
        assert response["Vary"] == PARTIAL_VARY
        assert not response.cookies

    def test_the_landing_example_reads_whole(self, tmp_path) -> None:
        source = (
            'template = "x"\n'
            "cache = {'public': True, 'max_age': 60, 's_maxage': 300, "
            "'stale_while_revalidate': 600}\n"
            "headers = {'Cross-Origin-Opener-Policy': 'same-origin', "
            "'Content-Security-Policy': \"frame-ancestors 'none'\"}\n"
        )
        response = _get(_tree(tmp_path, ("", source)))
        assert response["Cache-Control"] == (
            "public, max-age=60, s-maxage=300, stale-while-revalidate=600"
        )
        assert response["Cross-Origin-Opener-Policy"] == "same-origin"
        assert "Content-Security-Policy" not in response

    def test_a_degraded_render_keeps_every_cache_away(self, tmp_path) -> None:
        # The failing callable may have held a noindex, so the page must not be cached.
        source = (
            "from next.pages import page\n"
            f"{SHARED_PAGE}"
            "@page.metadata\n"
            "def broken():\n"
            "    raise KeyError(0)\n"
        )
        response = _get(_tree(tmp_path, ("", source)))
        assert response.status_code == 200
        assert response["Cache-Control"] == "private, no-store"

    def test_false_keeps_every_cache_away(self, tmp_path) -> None:
        response = _get(_tree(tmp_path, ("", 'template = "x"\ncache = False\n')))
        assert response["Cache-Control"] == "private, no-store"

    def test_the_cache_is_not_inherited(self, tmp_path) -> None:
        root = _tree(tmp_path, ("", SHARED_PAGE), ("child", 'template = "y"\n'))
        assert _get(root, "/child/")["Cache-Control"] == "private"

    def test_a_callable_answers_per_request(self, tmp_path) -> None:
        source = (
            "from django.http import HttpRequest\n\n"
            'template = "x"\n\n'
            "def cache(request: HttpRequest):\n"
            f"    answers = {{'public': {SHARED}, 'age': 60, 'none': None}}\n"
            "    return answers.get(request.GET.get('answer'), False)\n"
        )
        root = _tree(tmp_path, ("", source))
        with routed(root):
            sent = {
                answer: Client().get(f"/?answer={answer}")["Cache-Control"]
                for answer in ("public", "age", "none", "off")
            }
        assert sent == {
            "public": "public, max-age=60",
            "age": "private, max-age=60",
            "none": "private",
            "off": "private, no-store",
        }

    def test_a_callable_reads_the_url_kwargs(self, tmp_path) -> None:
        source = (
            "from next.urls import DUrl\n\n"
            'template = "x"\n\n'
            "def cache(slug: DUrl[str]):\n"
            "    return {'s_maxage': 300} if slug.startswith('paid') else None\n"
        )
        root = _tree(tmp_path, ("[slug]", source))
        with routed(root):
            paid = Client().get("/paid-fb/")
            plain = Client().get("/organic/")
        assert paid["Cache-Control"] == "s-maxage=300"
        assert plain["Cache-Control"] == "private"

    @pytest.mark.parametrize(
        ("body", "fragment"),
        [
            ("raise RuntimeError('boom')", "raised"),
            ("return 'an hour'", "returned 'an hour'"),
            ("return {'max_age': -1}", "max_age must be seconds"),
        ],
        ids=["raises", "wrong_type", "wrong_value"],
    )
    def test_a_broken_callable_sends_no_store_and_logs_once(
        self, tmp_path, caplog, body, fragment
    ) -> None:
        source = f'template = "x"\n\ndef cache():\n    {body}\n'
        root = _tree(tmp_path, ("", source))
        with routed(root):
            responses = [Client().get("/") for _ in range(2)]
        assert [r.status_code for r in responses] == [200, 200]
        assert {r["Cache-Control"] for r in responses} == {"private, no-store"}
        [record] = [r for r in caplog.records if r.name == "next.pages.responses"]
        assert fragment in record.getMessage()
        assert "page.py" in record.getMessage()

    def test_a_raising_callable_raises_under_debug(self, tmp_path) -> None:
        source = 'template = "x"\n\ndef cache():\n    raise RuntimeError("boom")\n'
        root = _tree(tmp_path, ("", source))
        with (
            routed(root),
            override_settings(DEBUG=True),
            pytest.raises(RuntimeError) as raised,
        ):
            Client(raise_request_exception=True).get("/")
        assert "page.py raised" in raised.value.__notes__[0]

    def test_a_misshapen_answer_raises_under_debug(self, tmp_path) -> None:
        source = 'template = "x"\n\ndef cache():\n    return "soon"\n'
        root = _tree(tmp_path, ("", source))
        with (
            routed(root),
            override_settings(DEBUG=True),
            pytest.raises(ImproperlyConfigured, match=r"page\.py returned 'soon'"),
        ):
            Client(raise_request_exception=True).get("/")

    def test_an_intended_404_passes_through(self, tmp_path) -> None:
        source = (
            "from django.http import Http404\n\n"
            'template = "x"\n\n'
            "def cache():\n    raise Http404\n"
        )
        root = _tree(tmp_path, ("", source))
        assert _get(root).status_code == 404


RAISING_CACHE = "\ndef cache():\n    raise RuntimeError('cache ran')\n"


class TestCallableCacheAfterTheBody:
    """A callable `cache` runs after `render()`, only for a response that carries it."""

    @pytest.mark.parametrize(
        "answer",
        [
            "HttpResponseRedirect('/elsewhere/')",
            "HttpResponse('x', headers={'Cache-Control': 'no-cache'})",
        ],
        ids=["redirect", "own_cache_control"],
    )
    def test_a_response_without_the_cache_never_runs_it(
        self, tmp_path, caplog, answer
    ) -> None:
        source = (
            "from django.http import HttpResponse, HttpResponseRedirect\n\n"
            f"def render():\n    return {answer}\n" + RAISING_CACHE
        )
        with caplog.at_level(logging.ERROR, logger="next.pages.responses"):
            response = _get(_tree(tmp_path, ("", source)))
        assert response.status_code in {200, 302}
        assert "callable cache" not in caplog.text

    def test_the_page_guard_wins_over_a_404_from_the_cache(self, tmp_path) -> None:
        source = (
            "from django.core.exceptions import PermissionDenied\n"
            "from django.http import Http404\n\n"
            "def render():\n    raise PermissionDenied\n\n"
            "def cache():\n    raise Http404\n"
        )
        assert _get(_tree(tmp_path, ("", source))).status_code == 403

    def test_a_successful_render_response_carries_it(self, tmp_path) -> None:
        source = (
            "from django.http import HttpResponse\n\n"
            "def render():\n    return HttpResponse('x')\n\n"
            f"def cache():\n    return {SHARED}\n"
        )
        assert (
            _get(_tree(tmp_path, ("", source)))["Cache-Control"] == "public, max-age=60"
        )

    def test_a_zone_policy_carries_no_robots(self, tmp_path) -> None:
        file_path = write_page(
            tmp_path, "", "template = 'x'\nmetadata = {'robots': 'noindex'}\n"
        )
        assert zone_policy(page, file_path).robots is None


class TestPageHeaders:
    """`headers` flow down the tree by name, the nearest page winning."""

    def test_headers_merge_by_name_without_regard_to_case(self, tmp_path) -> None:
        root = _tree(
            tmp_path,
            ("", "template = 'x'\nheaders = {'X-Team': 'web', 'X-Old': 'yes'}\n"),
            (
                "child",
                (
                    "template = 'y'\n"
                    "headers = {'x-team': 'child', 'x-old': None, 'X-New': 'on'}\n"
                ),
            ),
        )
        with routed(root):
            parent = Client().get("/")
            child = Client().get("/child/")
        assert (parent["X-Team"], parent["X-Old"]) == ("web", "yes")
        assert child["X-Team"] == "child"
        assert child["X-New"] == "on"
        assert "X-Old" not in child

    def test_a_forbidden_or_broken_header_is_left_out(self, tmp_path) -> None:
        source = (
            "template = 'x'\n"
            "headers = {'Set-Cookie': 'a=b', 'Bad Name': 'x', 'X-A': 'a\\nb', "
            "'X-Ok': 'yes'}\n"
        )
        response = _get(_tree(tmp_path, ("", source)))
        assert response["X-Ok"] == "yes"
        assert "X-A" not in response
        assert "a" not in response.cookies

    def test_a_caching_header_is_left_to_cache(self, tmp_path) -> None:
        declared = ", ".join(f"{name!r}: '600'" for name in CACHING_HEADERS)
        source = f"{SHARED_PAGE}headers = {{{declared}, 'X-Ok': 'y'}}\n"
        response = _get(_tree(tmp_path, ("", source)))
        assert response["Cache-Control"] == "public, max-age=60"
        assert response["X-Ok"] == "y"
        for name in CACHING_HEADERS:
            assert name not in response

    def test_a_header_mapping_of_the_wrong_shape_is_ignored(self, tmp_path) -> None:
        response = _get(_tree(tmp_path, ("", "template = 'x'\nheaders = ['X-A']\n")))
        assert response.status_code == 200
        assert "X-A" not in response


class TestRenderResponse:
    """A response `render()` built keeps what it set, the page filling the gaps."""

    def _render(self, tmp_path: Path, body: str, extra: str = "") -> Path:
        source = (
            "from django.http import HttpResponse, HttpResponsePermanentRedirect\n\n"
            f"{SHARED_CACHE}"
            "headers = {'X-Team': 'web', 'X-Unit': 'pages'}\n"
            f"{extra}\n"
            "def render():\n"
            f"    {body}\n"
        )
        return _tree(tmp_path, ("", source))

    def test_headers_fill_only_the_gaps(self, tmp_path) -> None:
        root = self._render(
            tmp_path,
            "response = HttpResponse('x')\n"
            "    response['X-Team'] = 'mine'\n"
            "    return response",
        )
        response = _get(root)
        assert response["X-Team"] == "mine"
        assert response["X-Unit"] == "pages"
        assert response["Cache-Control"] == "public, max-age=60"

    def test_its_own_cache_control_wins(self, tmp_path) -> None:
        root = self._render(
            tmp_path,
            "response = HttpResponse('x')\n"
            "    response['Cache-Control'] = 'no-cache'\n"
            "    return response",
        )
        assert _get(root)["Cache-Control"] == "no-cache"

    @pytest.mark.parametrize(
        ("answer", "status"),
        [
            ("HttpResponse('x', status=404)", 404),
            ("HttpResponse('x', status=403)", 403),
            ("HttpResponsePermanentRedirect('/elsewhere/')", 301),
        ],
        ids=["404", "403", "301"],
    )
    def test_any_status_but_a_success_is_private_alone(
        self, tmp_path, answer, status: int
    ) -> None:
        response = _get(self._render(tmp_path, f"return {answer}"))
        assert response.status_code == status
        assert response["Cache-Control"] == "private"

    @pytest.mark.parametrize(
        ("cache", "own", "before", "after", "header"),
        [
            (SHARED, None, 200, 404, "private"),
            (SHARED, None, 404, 200, "private"),
            (60, None, 200, 404, "private"),
            (60, None, 200, 200, "private, max-age=60"),
            (False, "private, no-store", 200, 404, "private, no-store"),
        ],
        ids=["shared", "recovered", "age", "success", "own"],
    )
    def test_a_lazy_response_keeps_no_age_past_a_failed_status(
        self, tmp_path, cache, own, before: int, after: int, header
    ) -> None:
        sent = {} if own is None else {"Cache-Control": own}
        source = (
            "from django.template.response import SimpleTemplateResponse\n\n"
            f"cache = {cache}\n\n"
            "class Late(SimpleTemplateResponse):\n"
            "    @property\n"
            "    def rendered_content(self):\n"
            f"        self.status_code = {after}\n"
            "        return 'late'\n\n"
            "def render():\n"
            f"    return Late(None, status={before}, headers={sent})\n"
        )
        response = _get(_tree(tmp_path, ("", source)))
        assert (response.status_code, response["Cache-Control"]) == (after, header)

    def test_a_cookie_it_set_takes_the_shared_cache_back(
        self, tmp_path, caplog
    ) -> None:
        root = self._render(
            tmp_path,
            "response = HttpResponse('x')\n"
            "    response.set_cookie('seen', '1')\n"
            "    return response",
        )
        with caplog.at_level(logging.WARNING, logger="next.pages.responses"):
            response = _get(root)
        assert response["Cache-Control"] == "private, max-age=60"
        assert "is sent with Cache-Control: private" in caplog.text

    def test_a_stream_keeps_its_cache_and_gets_the_site_robots(self, tmp_path) -> None:
        root = _tree(tmp_path, ("", SHARED_CACHE + SSE_PAGE))
        response = _get(root, **CLOSED_SITE)
        assert response["Cache-Control"] == "no-cache, no-transform"
        assert response["X-Robots-Tag"] == "noindex, nofollow"
        body = b"".join(response.streaming_content).decode()
        assert body.startswith("retry: ")
        assert '"ops":[{"op":"event","name":"tick","detail":{}}]' in body


class TestSharedDowngrade:
    """A shared page whose response is personal is sent private, never public."""

    def test_a_session_read_goes_private(self, tmp_path, caplog) -> None:
        source = (
            "from django.http import HttpRequest\n"
            "from next.pages import context\n\n"
            "template = '{{ who }}'\n"
            "cache = {'public': True, 's_maxage': 300}\n\n"
            "@context('who')\n"
            "def who(request: HttpRequest):\n"
            "    return request.session.get('name', 'anon')\n"
        )
        with caplog.at_level(logging.WARNING, logger="next.pages.responses"):
            response = _get(_tree(tmp_path, ("", source)))
        assert response["Cache-Control"] == "private"
        assert "Cookie" in response["Vary"]
        assert "is sent with Cache-Control: private" in caplog.text

    @pytest.mark.django_db()
    def test_a_session_write_sets_its_cookie_on_a_private_page(self, tmp_path) -> None:
        source = (
            "from django.http import HttpRequest\n"
            "from next.pages import context\n\n"
            f"{SHARED_PAGE}\n"
            "@context('visit')\n"
            "def visit(request: HttpRequest):\n"
            "    request.session['seen'] = True\n"
            "    return 1\n"
        )
        response = _get(_tree(tmp_path, ("", source)))
        assert response.cookies["sessionid"].value
        assert response["Cache-Control"] == "private, max-age=60"

    def test_a_minted_csrf_token_goes_private(self, tmp_path) -> None:
        root = _tree(tmp_path, ("", SHARED_PAGE), layout=RUNTIME)
        response = _get(root, CSRF_DELIVERY="eager")
        assert response["Cache-Control"] == "private, max-age=60"
        assert response.cookies["csrftoken"].value

    def test_a_page_showing_the_token_goes_private(self, tmp_path) -> None:
        source = "template = '{% csrf_token %}'\n" + SHARED_CACHE
        response = _get(_tree(tmp_path, ("", source)))
        assert 'name="csrfmiddlewaretoken"' in response.content.decode()
        assert response["Cache-Control"] == "private, max-age=60"
        assert response.cookies["csrftoken"].value

    def test_the_warning_is_logged_once_per_page(self, tmp_path, caplog) -> None:
        root = _tree(tmp_path, ("", SHARED_PAGE), layout=RUNTIME)
        with (
            routed(root, CSRF_DELIVERY="eager"),
            caplog.at_level(logging.WARNING, logger="next.pages.responses"),
        ):
            Client().get("/")
            Client().get("/")
        assert (
            count_logged(
                caplog, "next.pages.responses", "is sent with Cache-Control: private"
            )
            == 1
        )

    def test_a_request_with_credentials_goes_private(self, tmp_path) -> None:
        root = _tree(tmp_path, ("", SHARED_PAGE))
        with routed(root):
            anonymous = Client().get("/")
            signed = Client().get("/", HTTP_AUTHORIZATION="Bearer t0ken")
        assert anonymous["Cache-Control"] == "public, max-age=60"
        assert signed["Cache-Control"] == "private, max-age=60"

    def test_a_render_carrying_a_csp_nonce_goes_private(self, tmp_path, client) -> None:
        root = _tree(tmp_path, ("", SHARED_PAGE), layout=RUNTIME)
        with routed(root), override_settings(MIDDLEWARE=NONCE_MIDDLEWARE):
            response = client.get("/")
        assert 'nonce="abc123"' in response.content.decode()
        assert response["Cache-Control"] == "private, max-age=60"

    def test_a_render_without_a_nonce_stays_shared(self, tmp_path, client) -> None:
        root = _tree(tmp_path, ("", SHARED_PAGE), layout=RUNTIME)
        with (
            routed(root, CSP_NONCE=False),
            override_settings(MIDDLEWARE=NONCE_MIDDLEWARE),
        ):
            response = client.get("/")
        assert "nonce=" not in response.content.decode()
        assert response["Cache-Control"] == "public, max-age=60"

    def test_a_template_reading_the_nonce_goes_private(self, tmp_path, client) -> None:
        source = "template = '<i>{{ request.csp_nonce }}</i>'\n" + SHARED_CACHE
        root = _tree(tmp_path, ("", source))
        middleware = [*settings.MIDDLEWARE, f"{__name__}.lazy_csp_nonce"]
        with routed(root, CSP_NONCE=False), override_settings(MIDDLEWARE=middleware):
            response = client.get("/")
        assert "<i>lazy123</i>" in response.content.decode()
        assert response["Cache-Control"] == "private, max-age=60"

    def test_a_private_page_ignores_its_cookies(self, tmp_path) -> None:
        response = HttpResponse("x")
        response.set_cookie("a", "1")
        _request, answer = _offered(tmp_path, {"max_age": 60}, response)
        assert answer["Cache-Control"] == "private, max-age=60"
        assert answer.cookies["a"].value == "1"


class TestLateCookies:
    """A lazily rendered `render()` response is judged by what its render left behind."""

    def _root(self, tmp_path: Path, source: str, *, before: str = "pass") -> Path:
        page_source = LAZY_PAGE.format(cache=SHARED, before=before, source=source)
        return _tree(tmp_path, ("", page_source))

    def test_a_token_minted_while_the_template_renders_goes_private(
        self, tmp_path
    ) -> None:
        root = self._root(tmp_path, "{% csrf_token %}")
        response = _get(root)
        assert response.cookies["csrftoken"].value
        assert response["Cache-Control"] == "private, max-age=60"

    def test_a_message_cookie_set_by_middleware_goes_private(self, tmp_path) -> None:
        root = self._root(tmp_path, "x", before="messages.info(request, 'hi')")
        response = _get(root)
        assert response.cookies["messages"].value
        assert response["Cache-Control"] == "private, max-age=60"

    def test_a_session_read_while_the_template_renders_goes_private(
        self, tmp_path, caplog
    ) -> None:
        root = self._root(tmp_path, "{{ request.session.name }}")
        with caplog.at_level(logging.WARNING, logger="next.pages.responses"):
            response = _get(root)
        assert response["Cache-Control"] == "private, max-age=60"
        assert "is sent with Cache-Control: private" in caplog.text

    def test_a_degrade_while_the_template_renders_keeps_caches_away(
        self, tmp_path
    ) -> None:
        # Contained after the cache is set, so the post-render hook replaces the cache.
        before = (
            "import next.diagnostics as d; "
            "request.boom = type('B', (), {'__str__': lambda s: d.mark_degraded() or ''})()"
        )
        response = _get(self._root(tmp_path, "{{ request.boom }}", before=before))
        assert response["Cache-Control"] == "private, no-store"

    def test_a_template_of_nobody_in_particular_stays_public(self, tmp_path) -> None:
        response = _get(self._root(tmp_path, "<p>{{ 1 }}</p>"))
        assert response["Cache-Control"] == "public, max-age=60"
        assert not response.cookies

    def test_a_lazy_private_page_varies_on_consent_after_its_render(
        self, tmp_path, rf: RequestFactory
    ) -> None:
        file_path = write_page(tmp_path, "", "template = 'x'\n")
        request = rf.get("/")
        response = SimpleTemplateResponse(engines["templates"].from_string("x"))
        finish_response(response, ResponsePolicy(), request, file_path)
        vary_on_cookie(request)
        response.render()
        assert response["Vary"] == "Cookie"
        assert response["Cache-Control"] == "private"

    def test_a_lazy_page_of_nobody_in_particular_is_granted_after_its_render(
        self, tmp_path
    ) -> None:
        lazy = SimpleTemplateResponse(engines["templates"].from_string("x"))
        request, response = _offered(tmp_path, response=lazy)
        response.render()
        settle_shared_cache(request, response)
        assert response["Cache-Control"] == "public, max-age=60"

    @pytest.mark.parametrize("lazy", [False, True], ids=["rendered", "lazy"])
    def test_a_page_of_what_a_press_changes_keeps_no_age(
        self, tmp_path, rf: RequestFactory, *, lazy: bool
    ) -> None:
        file_path = write_page(tmp_path, "", "template = 'x'\n")
        request = rf.get("/")
        ages = {"max_age": 60, "stale_while_revalidate": 30, "stale_if_error": 30}
        control = cache_control({**ages, "immutable": True, "must_revalidate": True})
        response = SimpleTemplateResponse(engines["templates"].from_string("x"))
        if not lazy:
            response.render()
            mark_fresh_render(request)
        finish_response(response, ResponsePolicy(control), request, file_path)
        if lazy:
            mark_fresh_render(request)
            response.render()
        assert response["Cache-Control"] == "private, must-revalidate"

    def test_a_lazy_page_that_read_the_visitor_is_not(self, tmp_path) -> None:
        lazy = SimpleTemplateResponse(engines["templates"].from_string("x"))
        request, response = _offered(tmp_path, response=lazy)
        vary_on_cookie(request)
        response.render()
        settle_shared_cache(request, response)
        assert response["Cache-Control"] == "private, max-age=60"
        assert response["Vary"] == "Cookie"


def _set_cookie(request: HttpRequest, response: HttpResponse) -> None:
    response.set_cookie("sid", "1")


def _delete_cookie(request: HttpRequest, response: HttpResponse) -> None:
    response.delete_cookie("old")


def _raw_cookie(request: HttpRequest, response: HttpResponse) -> None:
    response["Set-Cookie"] = "sid=1"


def _credentials(request: HttpRequest, response: HttpResponse) -> None:
    request.META["HTTP_AUTHORIZATION"] = "Bearer t0ken"


def _token(request: HttpRequest, response: HttpResponse) -> None:
    get_token(request)


def _personal_html(request: HttpRequest, response: HttpResponse) -> None:
    mark_personal_render(request)


def _cookie_html(request: HttpRequest, response: HttpResponse) -> None:
    vary_on_cookie(request)


def _nonce(request: HttpRequest, response: HttpResponse) -> None:
    memoise_nonce(request, "abc123")


def _session_read(request: HttpRequest, response: HttpResponse) -> None:
    request.session = SessionStore()
    request.session.accessed = True


class TestSharedOffer:
    """A page only offers its shared cache, and the last seam grants it or does not."""

    def test_a_finished_page_stays_private_until_the_last_seam(self, tmp_path) -> None:
        request, response = _offered(tmp_path)
        assert response["Cache-Control"] == "private, max-age=60"
        settle_shared_cache(request, response)
        assert response["Cache-Control"] == "public, max-age=60"

    @pytest.mark.parametrize(
        ("cache", "stamp", "granted"),
        [
            ({"public": True, "s_maxage": 60}, "private", "public, s-maxage=60"),
            (
                {"s_maxage": 300, "max_age": 5, "stale_while_revalidate": 30},
                "private, max-age=5, stale-while-revalidate=30",
                "max-age=5, s-maxage=300, stale-while-revalidate=30",
            ),
            (
                {"public": True, "no_cache": True},
                "private, no-cache",
                "public, no-cache",
            ),
        ],
        ids=["s_maxage", "ages", "no_cache"],
    )
    def test_the_grant_is_the_declared_cache(
        self, tmp_path, cache, stamp, granted
    ) -> None:
        request, response = _offered(tmp_path, cache)
        assert response["Cache-Control"] == stamp
        settle_shared_cache(request, response)
        assert response["Cache-Control"] == granted

    def test_the_declared_vary_is_set_once(self, tmp_path) -> None:
        cache = {"public": True, "max_age": 5, "vary": ["Accept-Language"]}
        request, response = _offered(tmp_path, cache)
        settle_shared_cache(request, response)
        assert response["Vary"] == "Accept-Language"

    @pytest.mark.parametrize(
        "follow",
        [
            _set_cookie,
            _delete_cookie,
            _raw_cookie,
            _credentials,
            _token,
            _personal_html,
            _cookie_html,
            _nonce,
            _session_read,
        ],
    )
    def test_a_response_that_follows_the_visitor_is_never_granted(
        self, tmp_path, caplog, follow
    ) -> None:
        request, response = _offered(tmp_path)
        follow(request, response)
        with (
            override_next_settings(),
            caplog.at_level(logging.WARNING, logger="next.pages.responses"),
        ):
            settle_shared_cache(request, response)
        assert response["Cache-Control"] == "private, max-age=60"
        assert "is sent with Cache-Control: private" in caplog.text

    def test_the_304_that_copies_the_page_is_granted_too(self, tmp_path) -> None:
        request, response = _offered(tmp_path)
        answer = HttpResponseNotModified()
        answer["Cache-Control"] = response["Cache-Control"]
        settle_shared_cache(request, answer)
        assert answer["Cache-Control"] == "public, max-age=60"

    def test_a_cookie_on_the_304_keeps_it_private(self, tmp_path) -> None:
        request, response = _offered(tmp_path)
        answer = HttpResponseNotModified()
        answer["Cache-Control"] = response["Cache-Control"]
        answer.cookies = response.cookies
        answer.set_cookie("sid", "1")
        settle_shared_cache(request, answer)
        assert answer["Cache-Control"] == "private, max-age=60"

    def test_an_error_that_kept_the_headers_is_not_granted(self, tmp_path) -> None:
        request, response = _offered(tmp_path)
        response.status_code = 503
        settle_shared_cache(request, response)
        assert response["Cache-Control"] == "private, max-age=60"

    def test_a_response_with_another_cache_control_is_left_alone(
        self, tmp_path
    ) -> None:
        request, _response = _offered(tmp_path)
        answer = HttpResponse("maintenance")
        answer["Cache-Control"] = "no-cache"
        settle_shared_cache(request, answer)
        assert answer["Cache-Control"] == "no-cache"

    def test_a_response_never_stored_drops_the_offer(self, tmp_path) -> None:
        request, response = _offered(tmp_path)
        never_store(response)
        settle_shared_cache(request, response)
        assert response["Cache-Control"] == "private, no-store"

    def test_an_unshared_request_is_never_granted(self, tmp_path) -> None:
        request, response = _offered(tmp_path, {"public": True, "no_cache": True})
        unshare(request)
        settle_shared_cache(request, response)
        assert response["Cache-Control"] == "private, no-cache"

    def test_a_page_with_a_private_cache_offers_nothing(self, tmp_path) -> None:
        request, response = _offered(tmp_path, {"max_age": 60, "must_revalidate": True})
        settle_shared_cache(request, response)
        assert response["Cache-Control"] == "private, must-revalidate, max-age=60"

    def test_without_the_guard_the_page_stays_private_and_says_so(
        self, tmp_path, caplog
    ) -> None:
        root = _tree(tmp_path, ("", SHARED_PAGE))
        with (
            override_settings(MIDDLEWARE=UNGUARDED),
            caplog.at_level(logging.WARNING, logger="next.pages.responses"),
        ):
            response = _get(root)
        assert response["Cache-Control"] == "private, max-age=60"
        assert f"does not list {SHARED_CACHE_GUARD}" in caplog.text


class TestPrivateUnlessShared:
    """A page is private when a gate closes it or its `cache` names no shared cache."""

    @pytest.mark.parametrize(
        ("cache", "opened", "gated"),
        [
            (None, *["private"] * 2),
            ({"vary": ["Accept-Language"]}, *["private"] * 2),
            (SHARED, "public, max-age=60", "private, max-age=60"),
            ({"public": True}, "public", "private"),
            ({"public": True, "no_store": True}, *["private, no-store"] * 2),
            ({"s_maxage": 60}, "s-maxage=60", "private"),
            (60, *["private, max-age=60"] * 2),
            (0, *["private, max-age=0"] * 2),
            ({"max_age": 60}, *["private, max-age=60"] * 2),
            ({"must_revalidate": True}, *["private, must-revalidate"] * 2),
            ({"immutable": True}, *["private, immutable"] * 2),
            ({"no_cache": True}, *["private, no-cache"] * 2),
            (
                {"stale_while_revalidate": 60},
                *["private, stale-while-revalidate=60"] * 2,
            ),
            ({"no_store": True}, *["private, no-store"] * 2),
            (False, *["private, no-store"] * 2),
        ],
    )
    @pytest.mark.parametrize("answer", [HttpResponse, HttpResponseNotModified])
    def test_the_header_that_leaves(
        self, cache, opened, gated, answer, rf: RequestFactory
    ) -> None:
        control = cache_control(cache)
        for personal, header in ((False, opened), (True, gated)):
            request = rf.get("/")
            policy = ResponsePolicy(control, personal=personal)
            response = finish_response(answer(), policy, request, PAGE_FILE)
            settle_shared_cache(request, response)
            assert response["Cache-Control"] == header

    @pytest.mark.parametrize("status", [301, 403, 404, 500])
    @pytest.mark.parametrize("personal", [False, True], ids=["open", "gated"])
    @pytest.mark.parametrize(
        ("cache", "header"),
        [
            pytest.param(None, "private", id="undeclared"),
            pytest.param(60, "private", id="seconds"),
            pytest.param(SHARED, "private", id="public"),
            pytest.param({"s_maxage": 60}, "private", id="s_maxage"),
            pytest.param({"vary": ["Accept-Language"]}, "private", id="vary"),
            pytest.param(False, "private, no-store", id="false"),
            pytest.param(
                {"no_store": True, "max_age": 60}, "private, no-store", id="no_store"
            ),
        ],
    )
    def test_any_status_but_a_success_keeps_no_age(
        self, cache, header, personal, status: int, rf: RequestFactory
    ) -> None:
        request = rf.get("/")
        policy = ResponsePolicy(cache_control(cache), personal=personal)
        response = HttpResponse(status=status, headers={CACHING_HEADERS[0]: "public"})
        finish_response(response, policy, request, PAGE_FILE)
        settle_shared_cache(request, response)
        assert response["Cache-Control"] == header
        assert CACHING_HEADERS[0] not in response

    @pytest.mark.parametrize("status", [200, 404])
    @pytest.mark.parametrize("own", ["no-cache", "public, max-age=9"])
    @pytest.mark.parametrize("personal", [False, True], ids=["open", "gated"])
    def test_a_response_naming_its_own_cache_is_left_alone(
        self, personal, own, status: int, rf: RequestFactory
    ) -> None:
        request = rf.get("/")
        policy = ResponsePolicy(cache_control(SHARED), personal=personal)
        response = HttpResponse(status=status, headers={"Cache-Control": own})
        finish_response(response, policy, request, PAGE_FILE)
        settle_shared_cache(request, response)
        assert response["Cache-Control"] == own

    @pytest.mark.parametrize("cache", [60, {}], ids=["age", "vary_only"])
    @pytest.mark.parametrize("personal", [False, True], ids=["open", "gated"])
    def test_the_declared_vary_is_sent_either_way(
        self, personal, cache, rf: RequestFactory
    ) -> None:
        ages = {"max_age": cache} if cache else {}
        control = cache_control({**ages, "vary": ["Accept-Language"]})
        policy = ResponsePolicy(control, personal=personal)
        response = finish_response(HttpResponse("x"), policy, rf.get("/"), PAGE_FILE)
        assert response["Vary"] == "Accept-Language"

    @pytest.mark.parametrize("cache", list(GATED_CACHES))
    @pytest.mark.parametrize("gate", list(GATES))
    @pytest.mark.django_db()
    def test_a_gated_page_is_private_whatever_it_declares(
        self, tmp_path, scoped_models, gate, cache
    ) -> None:
        group = Group.objects.create(name="t:ada")
        root = _tree(tmp_path)
        write_page(root, "p/[int:group]", GATES[gate] + cache, body="<p>x</p>")
        with routed(root), bound_dependency(SCOPE_DEPENDENCY, lambda: "t"):
            response = client_as("holder").get(f"/p/{group.pk}/", headers=ACCOUNT)
        assert response.status_code == 200
        assert response["Cache-Control"] == GATED_CACHES[cache]

    @pytest.mark.parametrize("cache", list(GATED_CACHES))
    def test_the_cache_of_the_site_never_hands_a_gated_page_to_a_stranger(
        self, tmp_path, cache
    ) -> None:
        root = _tree(tmp_path, ("", GATES["guard"] + cache))
        with routed(root), _site_cache():
            holder = Client().get("/", headers=ACCOUNT)
            stranger = Client().get("/")
        assert (holder.status_code, stranger.status_code) == (200, 403)

    @pytest.mark.parametrize(
        ("cache", "renders"),
        [
            ("", 2),
            ("cache = 60\n", 2),
            ("cache = {'max_age': 60}\n", 2),
            (SHARED_CACHE, 1),
        ],
        ids=["undeclared", "seconds", "age", "public"],
    )
    def test_the_cache_of_the_site_keeps_only_a_page_that_names_a_shared_one(
        self, tmp_path, cache, renders
    ) -> None:
        source = (
            "from next.pages import context\n"
            "from tests.support.access import note_call\n\n\n"
            "@context('seen')\n"
            "def seen():\n"
            "    return note_call('open')\n\n\n"
        )
        CONTEXT_CALLS.clear()
        with routed(_tree(tmp_path, ("", source + cache))), _site_cache():
            for _ in range(2):
                assert Client().get("/").status_code == 200
        assert len(CONTEXT_CALLS) == renders

    @pytest.mark.parametrize(
        ("source", "header"),
        [
            ("", "private"),
            ("cache = 60\n", "private, max-age=60"),
            (GATES["guard"], "private"),
        ],
        ids=["undeclared", "age", "gated"],
    )
    def test_the_304_is_as_private_as_its_200(self, tmp_path, source, header) -> None:
        middleware = [
            *settings.MIDDLEWARE,
            "django.middleware.http.ConditionalGetMiddleware",
        ]
        root = _tree(tmp_path, ("", source))
        with routed(root), override_settings(MIDDLEWARE=middleware):
            first = Client().get("/", headers=ACCOUNT)
            again = Client().get(
                "/", headers={**ACCOUNT, "If-None-Match": first["ETag"]}
            )
        assert (first.status_code, again.status_code) == (200, 304)
        assert first["Cache-Control"] == again["Cache-Control"] == header


class TestNonceOnASharedPage:
    """A page naming a shared cache stays private once its render read a nonce."""

    @pytest.mark.parametrize(
        "middleware",
        [
            pytest.param("csp.middleware.CSPMiddleware", id="django-csp"),
            pytest.param(
                "django.middleware.csp.ContentSecurityPolicyMiddleware",
                id="django",
                marks=pytest.mark.skipif(
                    django.VERSION < (6, 0), reason="django.middleware.csp is 6.0+"
                ),
            ),
        ],
    )
    @pytest.mark.parametrize(
        ("carried", "header"),
        [(True, "private, max-age=60"), (False, "public, max-age=60")],
        ids=["on", "off"],
    )
    def test_a_nonce_of_either_middleware_counts(
        self, tmp_path, middleware, carried, header
    ) -> None:
        root = _tree(tmp_path, ("", SHARED_PAGE), layout=RUNTIME)
        with (
            routed(root, CSP_NONCE=carried),
            override_settings(MIDDLEWARE=[*settings.MIDDLEWARE, middleware]),
        ):
            response = Client().get("/")
        assert (' nonce="' in response.content.decode()) is carried
        assert response["Cache-Control"] == header

    @pytest.mark.parametrize(
        "source",
        [
            f"template = '<i>{{{{ request.csp_nonce }}}}</i>'\n{SHARED_CACHE}",
            LAZY_PAGE.format(
                cache=SHARED, before="pass", source="<i>{{ request.csp_nonce }}</i>"
            ),
        ],
        ids=["page", "lazy_response"],
    )
    def test_a_template_reading_it_counts_where_django_ships_no_csp(
        self, tmp_path, source
    ) -> None:
        with (
            patch("next.csrf.django_nonce_getter", return_value=None),
            override_settings(MIDDLEWARE=NONCE_MIDDLEWARE),
        ):
            response = _get(_tree(tmp_path, ("", source)), CSP_NONCE=False)
        assert "<i>abc123</i>" in response.content.decode()
        assert response["Cache-Control"] == "private, max-age=60"


def _foreign(
    cache_control: str | None, *, cookie: bool = True, cdn: bool = True
) -> HttpResponse:
    """Build a response no page finished, with the caching headers a view may set."""
    response = HttpResponse("x")
    if cache_control is not None:
        response["Cache-Control"] = cache_control
    if cdn:
        response["CDN-Cache-Control"] = "max-age=600"
        response["Surrogate-Control"] = "max-age=600"
    if cookie:
        response.set_cookie(
            "sessionid", "abc", secure=True, httponly=True, samesite="Lax"
        )
    return response


def _taken_back(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [record for record in caplog.records if "set a cookie" in record.message]


class TestCookieUnderASharedCache:
    """A response no page offered goes private when it sets a cookie a cache stores."""

    @pytest.fixture(autouse=True)
    def _rearmed(self):
        with override_next_settings():
            yield

    @pytest.mark.parametrize(
        ("before", "after"),
        [
            ("public, max-age=60", "private, max-age=60"),
            (
                "s-maxage=300, stale-while-revalidate=30",
                "private, stale-while-revalidate=30",
            ),
            ("Public, S-MAXAGE=300, private", "private"),
        ],
        ids=["public", "s_maxage", "mixed_case"],
    )
    def test_a_shared_cache_with_a_cookie_goes_private(self, before, after) -> None:
        response = _foreign(before)
        settle_shared_cache(RequestFactory().get("/a/"), response)
        assert response["Cache-Control"] == after
        assert "CDN-Cache-Control" not in response
        assert "Surrogate-Control" not in response
        assert response["Vary"] == "Cookie"

    @pytest.mark.parametrize(
        ("before", "after"),
        [
            ("private, max-age=60", "private, max-age=60"),
            (None, "private"),
            ("max-age=600", "private, max-age=600"),
        ],
        ids=["private_beside_a_cdn_header", "cdn_header_alone", "bare_max_age"],
    )
    def test_any_lifetime_a_shared_cache_reads_goes_private(
        self, before, after
    ) -> None:
        response = _foreign(before, cdn=before != "max-age=600")
        settle_shared_cache(RequestFactory().get("/"), response)
        assert response["Cache-Control"] == after
        assert "CDN-Cache-Control" not in response
        assert "Surrogate-Control" not in response

    def test_an_expires_header_counts_as_a_lifetime(self) -> None:
        response = _foreign(None, cdn=False)
        response["Expires"] = "Thu, 01 Jan 2099 00:00:00 GMT"
        settle_shared_cache(RequestFactory().get("/"), response)
        assert response["Cache-Control"] == "private"

    def test_a_cookie_in_a_raw_header_counts(self) -> None:
        response = _foreign("public, max-age=60", cookie=False, cdn=False)
        response["Set-Cookie"] = "sid=1"
        settle_shared_cache(RequestFactory().get("/"), response)
        assert response["Cache-Control"] == "private, max-age=60"

    @pytest.mark.parametrize(
        ("cache_control", "cookie", "cdn"),
        [
            ("public, max-age=60", False, True),
            ("private, max-age=60", True, False),
            ("no-store, max-age=60", True, False),
            (None, True, False),
        ],
        ids=["no_cookie", "private", "no_store", "no_lifetime"],
    )
    def test_anything_else_passes_untouched(self, cache_control, cookie, cdn) -> None:
        response = _foreign(cache_control, cookie=cookie, cdn=cdn)
        settle_shared_cache(RequestFactory().get("/"), response)
        assert response.get("Cache-Control") == cache_control
        assert ("CDN-Cache-Control" in response) is cdn
        assert "Vary" not in response

    def test_unresolved_requests_share_one_key(self, caplog) -> None:
        """A path is request data, so it never becomes a key of its own."""
        for path in ("/a/", "/b/"):
            settle_shared_cache(RequestFactory().get(path), _foreign("public"))
        assert [record.args for record in _taken_back(caplog)] == [("/a/",)]

    def test_each_route_name_is_reported_once_whatever_its_path(self, caplog) -> None:
        for path, name in (("/posts/1/", "post"), ("/posts/2/", "post"), ("/", "home")):
            request = RequestFactory().get(path)
            request.resolver_match = ResolverMatch(_foreign, (), {}, url_name=name)
            settle_shared_cache(request, _foreign("public"))
        records = _taken_back(caplog)
        assert [record.args for record in records] == [("/posts/1/",), ("/",)]

    def test_a_reconfigure_reports_a_path_again(self, caplog) -> None:
        settle_shared_cache(RequestFactory().get("/a/"), _foreign("public"))
        with override_next_settings(CSP_NONCE=False):
            settle_shared_cache(RequestFactory().get("/a/"), _foreign("public"))
        assert len(_taken_back(caplog)) == 2

    def test_a_route_is_reported_again_after_the_quiet_period(self, caplog) -> None:
        with ManualClock() as clock:
            for _ in range(3):
                settle_shared_cache(RequestFactory().get("/a/"), _foreign("public"))
            clock.advance(QUIET_PERIOD)
            settle_shared_cache(RequestFactory().get("/a/"), _foreign("public"))
        assert [record.suppressed for record in _taken_back(caplog)] == [0, 2]


class TestCacheMethods:
    """Only a `GET` or a `HEAD` carries the cache a page declares."""

    def _root(self, tmp_path: Path) -> Path:
        source = (
            "from django.http import HttpResponse\n\n"
            "cache = {'public': True}\n\n"
            "def render():\n"
            "    return HttpResponse('x')\n"
        )
        return _tree(tmp_path, ("", source))

    def test_a_head_is_public(self, tmp_path, client) -> None:
        with routed(self._root(tmp_path)):
            response = client.head("/")
        assert response["Cache-Control"] == "public"

    @pytest.mark.django_db()
    def test_a_post_is_private(self, tmp_path, client) -> None:
        with routed(self._root(tmp_path)):
            response = client.post("/")
        assert response.status_code == 200
        assert response["Cache-Control"] == "private"

    @pytest.mark.parametrize("method", ["get", "head"])
    def test_a_safe_method_on_a_static_page_is_public(
        self, tmp_path, method, client
    ) -> None:
        with routed(_tree(tmp_path, ("", SHARED_PAGE))):
            response = getattr(client, method)("/")
        assert response["Cache-Control"] == "public, max-age=60"
        assert "Cookie" not in response["Vary"]
        assert "csrftoken" not in response.cookies

    @pytest.mark.django_db()
    @pytest.mark.parametrize("method", ["post", "put", "patch", "delete", "options"])
    def test_any_other_method_on_a_static_page_is_private(
        self, tmp_path, method, client
    ) -> None:
        with routed(_tree(tmp_path, ("", SHARED_PAGE))):
            response = getattr(client, method)("/")
        assert response.status_code == 200
        assert response["Cache-Control"] == "private"
        assert "csrftoken" not in response.cookies

    def test_a_post_never_defers_the_token_or_marks_a_shared_render(
        self, tmp_path, rf: RequestFactory
    ) -> None:
        file_path = write_page(tmp_path, "", SHARED_PAGE)
        request = rf.post("/")
        policy = response_policy(page, file_path, request, url_kwargs={})
        assert policy.cache == CacheControl((("private", True),))
        assert not policy.shared


class TestZoneAndPatchResponses:
    """A zone envelope is never stored, whatever the page declares."""

    def test_a_zone_get_of_a_shared_page_is_private_no_store(self, tmp_path) -> None:
        source = "template = '{% zone \"box\" %}<p>x</p>{% endzone %}'\n"
        root = _tree(tmp_path, ("", source + SHARED_CACHE))
        with routed(root, **CLOSED_SITE):
            response = NextClient().get_zones("/", "box")
        assert response.status_code == 200
        assert response["Cache-Control"] == "private, no-store"
        assert response["X-Robots-Tag"] == "noindex, nofollow"

    def test_a_refused_zone_get_carries_no_site_robots(self, tmp_path) -> None:
        root = _tree(tmp_path, ("", "def render():\n    return '<p>x</p>'\n"))
        with routed(root, **CLOSED_SITE):
            response = NextClient().get_zones("/", "box")
        assert response.status_code == 400
        assert "X-Robots-Tag" not in response

    def test_a_zone_answer_carries_the_page_headers(self, tmp_path) -> None:
        source = (
            "template = '{% zone \"box\" %}<p>x</p>{% endzone %}'\n"
            f"{SHARED_CACHE}"
            "headers = {'X-Team': 'web'}\n"
        )
        with routed(_tree(tmp_path, ("", source))):
            response = NextClient().get_zones("/", "box")
        assert response.status_code == 200
        assert response["Cache-Control"] == "private, no-store"
        assert response["X-Team"] == "web"

    @pytest.mark.parametrize(
        "sent",
        [
            pytest.param("{}", id="bare"),
            pytest.param("{'Cache-Control': 'public, max-age=60'}", id="shared"),
            pytest.param("{'Vary': 'Accept-Language'}", id="varied"),
        ],
    )
    def test_a_render_response_to_a_zone_get_is_never_stored(
        self, tmp_path, sent: str
    ) -> None:
        source = (
            "from django.http import HttpResponse\n\n"
            f"{SHARED_CACHE}"
            "headers = {'X-Team': 'web'}\n\n"
            "def render():\n"
            f"    return HttpResponse('x', headers={sent})\n"
        )
        with routed(_tree(tmp_path, ("", source))):
            response = NextClient().get_zones("/", "box")
        varied = {name.strip() for name in response["Vary"].split(",")}
        assert response.status_code == 200
        assert response["Cache-Control"] == "private, no-store"
        assert response["X-Team"] == "web"
        assert varied >= set(VARY_HEADERS)

    def test_a_refused_zone_of_a_shared_page_is_never_stored(self, tmp_path) -> None:
        source = (
            f"{SHARED_CACHE}"
            "headers = {'X-Team': 'web'}\n\n"
            "def render():\n"
            "    return '<p>x</p>'\n"
        )
        with routed(_tree(tmp_path, ("", source))):
            response = NextClient().get_zones("/", "box")
        assert response.status_code == 400
        assert response["Cache-Control"] == "private, no-store"
        assert response["X-Team"] == "web"


_FRAMED = (
    "template = '{% zone \"box\" %}<p>x</p>{% endzone %}'\n"
    "frame_ancestors = [\"'self'\", 'https://blog.example']\n"
)


class TestFrameAncestors:
    """`frame_ancestors` lets the named sites frame every response of its own page."""

    def test_the_page_and_its_zone_answer_carry_the_directive(self, tmp_path) -> None:
        root = _tree(tmp_path, ("", _FRAMED))
        with routed(root):
            client = NextClient()
            full, zone = client.get("/"), client.get_zones("/", "box")
        for response in (full, zone):
            assert response["Content-Security-Policy"] == (
                "frame-ancestors 'self' https://blog.example"
            )
            assert "X-Frame-Options" not in response

    def test_a_page_below_keeps_the_site_framing(self, tmp_path) -> None:
        response = _get(_tree(tmp_path, ("", _FRAMED), ("below", "")), "/below/")
        assert response["X-Frame-Options"] == "DENY"
        assert "Content-Security-Policy" not in response

    def test_an_undeclared_page_keeps_the_site_framing(self, tmp_path) -> None:
        response = _get(_tree(tmp_path, ("", "template = 'x'\n")))
        assert response["X-Frame-Options"] == "DENY"

    def test_a_malformed_declaration_frames_nothing(self, tmp_path) -> None:
        source = "template = 'x'\nframe_ancestors = 'https://blog.example'\n"
        response = _get(_tree(tmp_path, ("", source)))
        assert response["X-Frame-Options"] == "DENY"

    @pytest.mark.parametrize(
        ("source", "framed"),
        [(_FRAMED, True), ("template = 'x'\n", False)],
        ids=["framed", "unframed"],
    )
    def test_an_action_re_render_takes_the_framing_of_its_page(
        self, tmp_path, source: str, framed
    ) -> None:
        page_file = write_page(tmp_path, "", source)
        response = HttpResponse("x")
        frame_page_response(page, page_file, RequestFactory().post("/"), response)
        assert (CSP_HEADER in response) is framed
        assert getattr(response, "xframe_options_exempt", False) is framed

    def test_headers_never_set_x_frame_options(self, tmp_path) -> None:
        source = "template = 'x'\nheaders = {'X-Frame-Options': 'SAMEORIGIN'}\n"
        assert _get(_tree(tmp_path, ("", source)))["X-Frame-Options"] == "DENY"
        assert headers_problems({"X-Frame-Options": "SAMEORIGIN"}) == [
            "X-Frame-Options is lifted by frame_ancestors, so declare it there"
        ]


class TestCompressOptOut:
    """`page.compress(enabled=False)` marks the page and its zone answers uncompressed."""

    SOURCE = (
        "from next.pages import page\n\n"
        "page.compress(enabled=False)\n\n"
        "template = '{% zone \"box\" %}<p>x</p>{% endzone %}'\n"
    )

    def test_the_page_and_its_zone_carry_the_opt_out(self, tmp_path) -> None:
        with routed(_tree(tmp_path, ("", self.SOURCE))):
            client = NextClient()
            full = client.get("/")
            zone = client.get_zones("/", "box")
        assert getattr(full, OPT_OUT) is False
        assert getattr(zone, OPT_OUT) is False

    def test_the_middleware_leaves_an_opted_out_page_plain(self, tmp_path) -> None:
        source = self.SOURCE.replace("<p>x</p>", "<p>x</p>" * 400)
        middleware = [MIDDLEWARE, *settings.MIDDLEWARE]
        with (
            routed(_tree(tmp_path, ("", source))),
            override_settings(MIDDLEWARE=middleware),
        ):
            response = NextClient().get("/", headers={"Accept-Encoding": "gzip"})
        assert "Content-Encoding" not in response

    def test_a_page_without_the_call_keeps_compression(self, tmp_path) -> None:
        policy = ResponsePolicy()
        response = finish_response(
            HttpResponse("x"), policy, build_page_request(), tmp_path / "page.py"
        )
        assert policy.compress is True
        assert getattr(response, OPT_OUT, True) is True


class TestOneDependencyCache:
    """A static page resolves its `cache` and its render through one cache."""

    def test_a_dependency_runs_once_for_the_cache_and_the_render(
        self, tmp_path
    ) -> None:
        (leaf,) = write_page_chain(tmp_path, [("leaf", STATIC_COUNTED)])
        calls: list[int] = []

        def counter() -> int:
            calls.append(1)
            return len(calls)

        request = build_page_request()
        with bound_dependency("counter", counter):
            response = unified_view(page, leaf)(request)
        assert calls == [1]
        settle_shared_cache(request, response)
        assert response["Cache-Control"] == "public, max-age=60"
        assert "<p>1</p>" in response.content.decode()


class TestRobotsHeader:
    """`X-Robots-Tag` repeats a blocking robots meta, the site rule on top."""

    def test_the_rendered_head_is_repeated(self, tmp_path) -> None:
        source = (
            "template = 'x'\nmetadata = {'robots': {'index': False, 'follow': True}}\n"
        )
        response = _get(_tree(tmp_path, ("", source)))
        assert response["X-Robots-Tag"] == "noindex, follow"

    def test_a_page_without_a_head_falls_back_to_its_static_metadata(
        self, tmp_path
    ) -> None:
        source = "template = 'x'\nmetadata = {'robots': 'none'}\n"
        response = _get(_tree(tmp_path, ("", source), layout="{% template %}"))
        assert response["X-Robots-Tag"] == "none"

    def test_googlebot_alone_is_prefixed(self, tmp_path) -> None:
        source = (
            "template = 'x'\n"
            "metadata = {'robots': {'index': True, 'googlebot': 'noindex'}}\n"
        )
        response = _get(_tree(tmp_path, ("", source)))
        assert response["X-Robots-Tag"] == "googlebot: noindex"

    def test_an_indexable_page_carries_none(self, tmp_path) -> None:
        response = _get(_tree(tmp_path, ("", "template = 'x'\n")))
        assert "X-Robots-Tag" not in response

    def test_a_render_response_keeps_its_own_tag(self, tmp_path) -> None:
        source = (
            "from django.http import HttpResponse\n\n"
            "metadata = {'robots': 'noindex'}\n\n"
            "def render():\n"
            "    response = HttpResponse('x')\n"
            "    response['X-Robots-Tag'] = 'noarchive, noindex'\n"
            "    return response\n"
        )
        response = _get(_tree(tmp_path, ("", source)))
        assert response["X-Robots-Tag"] == "noarchive, noindex"

    def test_a_render_response_without_a_tag_gets_the_static_one(
        self, tmp_path
    ) -> None:
        source = (
            "from django.http import HttpResponse\n\n"
            "metadata = {'robots': 'noindex'}\n\n"
            "def render():\n"
            "    return HttpResponse('x')\n"
        )
        response = _get(_tree(tmp_path, ("", source)))
        assert response["X-Robots-Tag"] == "noindex"

    def test_a_closed_site_overrides_every_page(self, tmp_path) -> None:
        source = (
            "from django.http import HttpResponse\n\n"
            "def render():\n"
            "    response = HttpResponse('x')\n"
            "    response['X-Robots-Tag'] = 'all'\n"
            "    return response\n"
        )
        root = _tree(tmp_path, ("", "template = 'x'\n"), ("raw", source))
        with routed(root, **CLOSED_SITE):
            html = Client().get("/")
            raw = Client().get("/raw/")
        assert html["X-Robots-Tag"] == raw["X-Robots-Tag"] == "noindex, nofollow"

    @pytest.mark.parametrize(
        ("status", "marked"),
        [(200, True), (399, True), (400, False), (404, False), (500, False)],
    )
    @pytest.mark.parametrize(
        ("site", "tag"),
        [
            pytest.param({}, "noindex", id="open"),
            pytest.param(CLOSED_SITE, "noindex, nofollow", id="closed"),
        ],
    )
    def test_only_a_status_below_400_carries_directives(
        self, tmp_path, site, tag: str, status: int, marked
    ) -> None:
        source = (
            "from django.http import HttpResponse\n\n"
            "metadata = {'robots': 'noindex'}\n\n"
            "def render():\n"
            f"    return HttpResponse('x', status={status})\n"
        )
        response = _get(_tree(tmp_path, ("", source)), **site)
        assert response.status_code == status
        assert response.get("X-Robots-Tag") == (tag if marked else None)

    @pytest.mark.parametrize(("before", "after"), [(200, 404), (404, 200)])
    @pytest.mark.parametrize("site", [{}, CLOSED_SITE], ids=["open", "closed"])
    def test_a_lazy_response_is_judged_by_the_status_it_rendered_to(
        self, tmp_path, site, before: int, after: int
    ) -> None:
        source = (
            "from django.template.response import SimpleTemplateResponse\n\n"
            "metadata = {'robots': 'noindex'}\n\n"
            "class Late(SimpleTemplateResponse):\n"
            "    @property\n"
            "    def rendered_content(self):\n"
            f"        self.status_code = {after}\n"
            "        return 'late'\n\n"
            "def render():\n"
            f"    return Late(None, status={before})\n"
        )
        response = _get(_tree(tmp_path, ("", source)), **site)
        assert (response.status_code, response.content) == (after, b"late")
        assert ("X-Robots-Tag" in response) is (after == 200)


class RaisingRenderer:
    """A metadata renderer whose `render` raises."""

    def render(self, resolved: object) -> str:
        """Raise as a broken custom renderer would."""
        raise TypeError(resolved)


UNKNOWN_KEY = "headline"
REFUSED = f"{SHARED_PAGE}metadata = {{'{UNKNOWN_KEY}': 'Refused'}}\n"


class TestRefusedMetadata:
    """A chain the schema refuses renders under noindex and is never shared."""

    @pytest.mark.parametrize("layout", [HEAD, "{% template %}"], ids=["head", "bare"])
    def test_every_response_is_private_and_noindex(
        self, tmp_path, caplog, layout
    ) -> None:
        root = _tree(tmp_path, ("", REFUSED), layout=layout)
        with routed(root):
            responses = [Client().get("/") for _ in range(2)]
        assert [r.status_code for r in responses] == [200, 200]
        assert {r["Cache-Control"] for r in responses} == {"private, no-store"}
        assert {r["X-Robots-Tag"] for r in responses} == {"noindex"}
        refused = [r for r in caplog.records if "is refused" in r.getMessage()]
        assert len(refused) == 1

    def test_the_head_renders_noindex(self, tmp_path) -> None:
        response = _get(_tree(tmp_path, ("", REFUSED)))
        assert '<meta name="robots" content="noindex">' in response.content.decode()

    def test_a_raising_renderer_empties_the_head_and_is_never_shared(
        self, tmp_path, client
    ) -> None:
        source = SHARED_PAGE + "metadata = {'title': 'T'}\n"
        root = _tree(tmp_path, ("", source))
        with (
            patch("next.pages.metadata.nodes.metadata_renderer", RaisingRenderer),
            routed(root),
        ):
            response = client.get("/")
        assert response.status_code == 200
        assert response["Cache-Control"] == "private, no-store"
        assert "<title>" not in response.content.decode()

    @pytest.mark.parametrize("layout", [HEAD, "{% template %}"], ids=["head", "bare"])
    def test_a_refused_defaults_tier_is_private_and_noindex(
        self, tmp_path, caplog, layout
    ) -> None:
        source = SHARED_PAGE + "metadata = {'title': 'T'}\n"
        root = _tree(tmp_path, ("", source), layout=layout)
        defaults = {UNKNOWN_KEY: "Refused", "robots": "index"}
        with routed(root, METADATA={"DEFAULTS": defaults}):
            responses = [Client().get("/") for _ in range(2)]
        assert [r.status_code for r in responses] == [200, 200]
        assert [r["Cache-Control"] for r in responses] == ["private, no-store"] * 2
        assert [r["X-Robots-Tag"] for r in responses] == ["noindex"] * 2
        refused = [r for r in caplog.records if "renders under noindex" in r.message]
        assert len(refused) == 1

    def test_a_refusal_raises_under_debug(self, tmp_path) -> None:
        root = _tree(tmp_path, ("", REFUSED))
        with (
            routed(root),
            override_settings(DEBUG=True),
            pytest.raises(PageMetadataShapeError) as raised,
        ):
            Client(raise_request_exception=True).get("/")
        assert "Run manage.py check" in raised.value.__notes__[0]


_READS_TOKEN = """
from django.http import HttpRequest
from django.middleware.csrf import get_token

from next import context


@context("token")
def token(request: HttpRequest) -> str:
    return get_token(request)
"""


class TestCsrfDeferral:
    """A shared page keeps the CSRF token out of its HTML in `auto`."""

    @pytest.mark.parametrize(
        ("delivery", "cache", "deferred"),
        [
            ("auto", SHARED, True),
            ("auto", None, False),
            ("auto", 60, False),
            ("eager", SHARED, False),
            ("lazy", None, True),
        ],
    )
    def test_the_mode_and_the_policy_decide(
        self, delivery, cache, deferred, rf: RequestFactory
    ) -> None:
        request = rf.get("/")
        policy = ResponsePolicy(cache_control(cache))
        with override_settings(NEXT_FRAMEWORK={"CSRF_DELIVERY": delivery}):
            prepare_page_render(policy, request)
        assert token_deferred(request) is deferred

    @pytest.mark.parametrize(
        ("cache", "personal", "reused"),
        [
            (None, False, False),
            (False, False, False),
            (0, False, False),
            (60, False, True),
            (60, True, True),
            (SHARED, False, True),
            ({"public": True, "s_maxage": 60}, False, False),
            ({"max_age": 0, "stale_while_revalidate": 30}, False, True),
            ({"max_age": 0, "stale_if_error": 30}, False, True),
            ({"max_age": 60, "no_cache": True}, False, False),
            ({"max_age": 60, "no_store": True}, False, False),
        ],
        ids=str,
    )
    def test_a_page_the_browser_may_show_again_is_flagged(
        self, cache, personal, reused, rf: RequestFactory
    ) -> None:
        request = rf.get("/")
        policy = ResponsePolicy(cache_control(cache), personal=personal)
        prepare_page_render(policy, request)
        assert reused_render(request) is reused

    def test_a_shared_page_ships_the_endpoint_and_sets_no_cookie(
        self, tmp_path
    ) -> None:
        root = _tree(tmp_path, ("", SHARED_PAGE), layout=RUNTIME)
        response = _get(root)
        body = response.content.decode()
        assert (
            '"$csrf":{"header":"X-Csrftoken","url":"/_next/csrf/","cookie":"csrftoken"}'
            in body
        )
        assert response["Cache-Control"] == "public, max-age=60"
        assert not response.cookies

    def test_a_private_page_without_a_token_names_the_endpoint_in_auto(
        self, tmp_path
    ) -> None:
        root = _tree(tmp_path, ("", "template = 'x'\n"), layout=RUNTIME)
        response = _get(root)
        body = response.content.decode()
        assert (
            '"$csrf":{"header":"X-Csrftoken","url":"/_next/csrf/","cookie":"csrftoken"}'
            in body
        )
        assert "csrftoken" not in response.cookies
        assert "Cookie" not in response["Vary"]

    @pytest.mark.parametrize(
        "settings",
        [
            pytest.param({}, id="cookie"),
            pytest.param({"CSRF_COOKIE_HTTPONLY": True}, id="httponly"),
            pytest.param({"CSRF_USE_SESSIONS": True}, id="sessions"),
        ],
    )
    @pytest.mark.django_db()
    def test_a_private_page_that_reads_a_token_embeds_it_in_auto(
        self, tmp_path, settings
    ) -> None:
        root = _tree(tmp_path, layout=RUNTIME)
        write_page(root, "", _READS_TOKEN, body='<input value="{{ token }}">')
        with override_settings(**settings):
            response = _get(root)
        body = response.content.decode()
        token = re.search(r'"\$csrf":\{"header":"X-Csrftoken","token":"(\w+)"', body)
        assert token is not None
        assert re.search(r'<input value="\w{64}">', body) is not None
        sessions = settings.get("CSRF_USE_SESSIONS", False)
        assert ("csrftoken" in response.cookies) is not sessions

    @pytest.mark.parametrize(
        "settings",
        [
            pytest.param({"CSRF_COOKIE_HTTPONLY": True}, id="httponly"),
            pytest.param({"CSRF_USE_SESSIONS": True}, id="sessions"),
        ],
    )
    @pytest.mark.django_db()
    def test_the_endpoint_answers_a_page_that_named_it(
        self, tmp_path, settings
    ) -> None:
        root = _tree(tmp_path, ("", "template = 'x'\n"), layout=RUNTIME)
        client = Client(enforce_csrf_checks=True)
        headers = {"X-Next-Request": "1", "Sec-Fetch-Site": "same-origin"}
        with override_settings(**settings), routed(root):
            page_body = client.get("/").content.decode()
            minted = client.get("/_next/csrf/", headers=headers).json()
            posted = client.post("/", headers={"X-CSRFToken": minted["token"]})
            refused = client.post("/")
        assert '"url":"/_next/csrf/"' in page_body
        assert posted.status_code == 200
        assert refused.status_code == 403


class TestPolicyMemo:
    """The static part of a policy is read once per module load."""

    def test_the_policy_is_memoised_until_a_module_reload(
        self, tmp_path, rf: RequestFactory
    ) -> None:
        root = _tree(tmp_path, ("", SHARED_PAGE))
        file_path = root / "page.py"
        request = rf.get("/")
        with routed(root):
            first = response_policy(page, file_path, request, url_kwargs={})
            assert response_policy(page, file_path, request, url_kwargs={}) is first
            reset_module_memo()
            assert response_policy(page, file_path, request, url_kwargs={}) == first
            assert response_policy(page, file_path, request, url_kwargs={}) is not first

    def test_a_load_elsewhere_keeps_the_policy_and_skips_the_stamps_after(
        self, tmp_path, rf: RequestFactory
    ) -> None:
        root = _tree(tmp_path, ("", SHARED_PAGE), ("other", "template = 'y'\n"))
        file_path = root / "page.py"
        request = rf.get("/")
        with routed(root):
            first = response_policy(page, file_path, request, url_kwargs={})
            generation = module_generation()
            load_page_module(root / "other" / "page.py")
            assert module_generation() != generation
            assert response_policy(page, file_path, request, url_kwargs={}) is first
            with patch("next.pages.loaders.module_stamps", side_effect=AssertionError):
                assert response_policy(page, file_path, request, url_kwargs={}) is first

    def test_an_edit_loaded_elsewhere_rebuilds_the_policy(
        self, tmp_path, rf: RequestFactory
    ) -> None:
        root = _tree(tmp_path, ("", SHARED_PAGE))
        file_path = root / "page.py"
        request = rf.get("/")
        with routed(root):
            assert response_policy(page, file_path, request, url_kwargs={}).shared
            file_path.write_text("template = 'x'\ncache = False\n")
            touch_later(file_path)
            load_page_module(file_path)
            policy = response_policy(page, file_path, request, url_kwargs={})
        assert policy.cache == NO_STORE

    def test_a_load_landing_mid_read_is_not_vouched_for(
        self, tmp_path, rf: RequestFactory
    ) -> None:
        root = _tree(tmp_path, ("", SHARED_PAGE))
        file_path = root / "page.py"
        request = rf.get("/")
        edits: list[Path] = []

        def edited_mid_read(value: object) -> CacheControl | None:
            if not edits:
                edits.append(file_path)
                touch_later(file_path, "template = 'x'\ncache = False\n")
                load_page_module(file_path)
            return cache_control(value)

        with routed(root):
            with patch("next.pages.responses.cache_control", edited_mid_read):
                assert response_policy(page, file_path, request, url_kwargs={}).shared
            policy = response_policy(page, file_path, request, url_kwargs={})
        assert policy.cache == NO_STORE

    def test_a_watched_tree_reads_an_edit_at_once(
        self, tmp_path, rf: RequestFactory
    ) -> None:
        root = _tree(tmp_path, ("", SHARED_PAGE))
        file_path = root / "page.py"
        request = rf.get("/")
        with routed(root), override_settings(DEBUG=True):
            assert response_policy(page, file_path, request, url_kwargs={}).shared
            file_path.write_text("template = 'x'\ncache = False\n")
            touch_later(file_path)
            policy = response_policy(page, file_path, request, url_kwargs={})
        assert policy.cache == NO_STORE

    def test_a_page_without_a_module_has_an_empty_policy(
        self, tmp_path, rf: RequestFactory
    ) -> None:
        root = tmp_path / "pages"
        (root / "about").mkdir(parents=True)
        (root / "about" / "template.djx").write_text("x")
        request = rf.get("/")
        with routed(root):
            policy = response_policy(
                page, root / "about" / "page.py", request, url_kwargs={}
            )
        assert policy == ResponsePolicy()
        assert not policy.shared


class TestPersonalPolicy:
    """A page its access or a guard step gates is never offered a shared cache."""

    def test_a_ruled_page_keeps_only_the_private_part(
        self, tmp_path, rf: RequestFactory
    ) -> None:
        source = (
            "from next.pages import page\n\npage.login_required()\n"
            "template = 'x'\ncache = {'public': True, 'max_age': 60, 's_maxage': 600}\n"
        )
        root = _tree(tmp_path, ("", source))
        with routed(root):
            policy = response_policy(page, root / "page.py", rf.get("/"), url_kwargs={})
        assert policy.personal is True
        assert not policy.shared
        assert policy.cache == CacheControl((("private", True), ("max_age", 60)))

    def test_a_callable_cache_of_a_guarded_page_stays_private(
        self, tmp_path, rf: RequestFactory
    ) -> None:
        source = (
            "from next.pages import context\n\ntemplate = 'x'\n\n\n"
            "def cache():\n    return {'public': True, 's_maxage': 60}\n\n\n"
            "@context('gate', guard=True)\ndef gate():\n    return 'open'\n"
        )
        root = _tree(tmp_path, ("", source))
        with routed(root):
            policy = response_policy(page, root / "page.py", rf.get("/"), url_kwargs={})
        assert not policy.shared
        assert policy.cache == CacheControl((("private", True),))

    def test_a_registration_after_the_read_reads_the_chain_again(
        self, tmp_path, rf: RequestFactory
    ) -> None:
        root = _tree(tmp_path, ("", SHARED_PAGE))
        file_path = root / "page.py"
        request = rf.get("/")
        with routed(root):
            first = response_policy(page, file_path, request, url_kwargs={})
            assert first.shared
            page.contexts.register_context(file_path, "late", lambda: "v", guard=True)
            policy = response_policy(page, file_path, request, url_kwargs={})
        assert policy is not first
        assert not policy.shared


class TestVary:
    """A render whose HTML follows the cookie marks its request."""

    def test_a_marked_request_varies(self) -> None:
        request = consent_request()
        assert not cookie_varies(request)
        vary_on_cookie(request)
        assert cookie_varies(request)

    def test_no_request_marks_nothing(self) -> None:
        vary_on_cookie(None)
        assert not cookie_varies(None)

    def test_an_unmarked_request_never_varies(self) -> None:
        assert not cookie_varies(RequestFactory().get("/"))


class TestPersonalRender:
    """A render that put one visitor into its HTML marks its request."""

    def test_a_marked_request_is_personal(self) -> None:
        request = consent_request()
        assert not personal_render(request)
        mark_personal_render(request)
        assert personal_render(request)

    def test_no_request_marks_nothing(self) -> None:
        mark_personal_render(None)
        assert not personal_render(None)


def raising_indexable(request: object) -> bool:
    """Fail the way a broken `SITE["INDEXABLE"]` callable would."""
    raise RuntimeError(request)


BROKEN_INDEXABLE = {"SITE": {"INDEXABLE": raising_indexable}}
RENDER_RESPONSE = (
    "from django.http import HttpResponse\n\n"
    f"{SHARED_CACHE}\n"
    "def render():\n"
    "    response = HttpResponse('x')\n"
    "    response['CDN-Cache-Control'] = 'max-age=600'\n"
    "    return response\n"
)
COUNTED_CACHE = (
    f"CALLS = []\n\ndef cache():\n    CALLS.append(1)\n    return {SHARED}\n"
)


class TestFinishing:
    """The degraded check runs after every stamp, on eager and lazy responses alike."""

    @pytest.mark.parametrize(
        ("source", "layout"),
        [
            (SHARED_PAGE, "{% template %}"),
            (RENDER_RESPONSE, HEAD),
            (LAZY_PAGE.format(cache=SHARED, before="pass", source="x"), HEAD),
        ],
        ids=["page_without_a_head", "render_response", "lazy_render_response"],
    )
    def test_a_raising_indexable_keeps_every_cache_away(
        self, tmp_path, source, layout, client
    ) -> None:
        root = _tree(tmp_path, ("", source), layout=layout)
        with routed(root, **BROKEN_INDEXABLE):
            response = client.get("/")
        assert response.status_code == 200
        assert response["Cache-Control"] == "private, no-store"
        assert response["X-Robots-Tag"] == "noindex, nofollow"
        assert "CDN-Cache-Control" not in response

    def test_a_head_resolved_while_the_template_renders_reaches_the_header(
        self, tmp_path, rf: RequestFactory
    ) -> None:
        file_path = write_page(tmp_path, "", "template = 'x'\n")
        request = rf.get("/")
        resolved = resolve_metadata(Metadata(robots="noindex"), request=request)

        def head() -> str:
            publish_metadata(request, resolved)
            return ""

        template = engines["templates"].from_string("{{ head }}")
        response = SimpleTemplateResponse(template, {"head": head})
        finish_response(response, ResponsePolicy(), request, file_path)
        assert "X-Robots-Tag" not in response
        response.render()
        assert response["X-Robots-Tag"] == "noindex"

    def test_a_lazy_render_response_keeps_its_static_noindex(self, tmp_path) -> None:
        source = (
            LAZY_PAGE.format(cache=None, before="pass", source="x")
            + "metadata = {'robots': 'noindex'}\n"
        )
        assert _get(_tree(tmp_path, ("", source)))["X-Robots-Tag"] == "noindex"


class TestCdnHeaders:
    """A response made private or no-store loses every header a CDN reads first."""

    def test_a_personal_render_response_drops_them(self, tmp_path) -> None:
        source = RENDER_RESPONSE.replace(
            "    return response\n",
            "    response.set_cookie('seen', '1')\n    return response\n",
        )
        response = _get(_tree(tmp_path, ("", source)))
        assert response["Cache-Control"] == "private, max-age=60"
        assert "CDN-Cache-Control" not in response

    def test_a_shared_render_response_keeps_them(self, tmp_path) -> None:
        response = _get(_tree(tmp_path, ("", RENDER_RESPONSE)))
        assert response["Cache-Control"] == "public, max-age=60"
        assert response["CDN-Cache-Control"] == "max-age=600"

    @pytest.mark.parametrize("name", CACHING_HEADERS[:3])
    def test_the_offer_holds_them_until_the_grant(self, tmp_path, name) -> None:
        built = HttpResponse("x")
        built[name] = "max-age=600"
        request, response = _offered(tmp_path, response=built)
        assert name not in response
        settle_shared_cache(request, response)
        assert response[name] == "max-age=600"

    @pytest.mark.parametrize("name", CACHING_HEADERS[:3])
    def test_a_late_cookie_drops_them(self, tmp_path, name) -> None:
        built = HttpResponse("x")
        built[name] = "max-age=600"
        request, response = _offered(tmp_path, response=built)
        response.cookies["sid"] = "1"
        settle_shared_cache(request, response)
        assert response["Cache-Control"] == "private, max-age=60"
        assert name not in response

    @pytest.mark.parametrize("name", CACHING_HEADERS[:3])
    @pytest.mark.parametrize(
        "policy",
        [
            ResponsePolicy(),
            ResponsePolicy(cache_control({"vary": ["Accept"]})),
            ResponsePolicy(cache_control(60)),
            ResponsePolicy(NO_STORE),
            ResponsePolicy(personal=True),
            ResponsePolicy(cache_control(SHARED), personal=True),
        ],
        ids=["undeclared", "vary", "age", "no_store", "gated", "gated_shared"],
    )
    def test_a_page_sent_private_drops_them(
        self, name, policy, rf: RequestFactory
    ) -> None:
        response = HttpResponse("x", headers={name: "max-age=600"})
        finish_response(response, policy, rf.get("/"), PAGE_FILE)
        assert name not in response
        assert "private" in response["Cache-Control"]

    @pytest.mark.parametrize("name", CACHING_HEADERS[:3])
    def test_a_nonce_drops_them(self, name, rf: RequestFactory) -> None:
        request = rf.get("/")
        memoise_nonce(request, "abc123")
        response = HttpResponse("x", headers={name: "max-age=600"})
        policy = ResponsePolicy(cache_control(SHARED))
        finish_response(response, policy, request, PAGE_FILE)
        settle_shared_cache(request, response)
        assert response["Cache-Control"] == "private, max-age=60"
        assert name not in response

    def test_a_response_naming_its_own_cache_control_keeps_both(
        self, rf: RequestFactory
    ) -> None:
        request = rf.get("/")
        memoise_nonce(request, "abc123")
        own = {"Cache-Control": "public, max-age=9", "CDN-Cache-Control": "max-age=600"}
        response = HttpResponse("x", headers=own)
        finish_response(response, ResponsePolicy(personal=True), request, PAGE_FILE)
        settle_shared_cache(request, response)
        assert {name: response[name] for name in own} == own


class TestNeverStore:
    """A response kept from every cache loses each grant to store and nothing else."""

    @pytest.mark.parametrize(
        ("before", "after"),
        [
            (None, "private, no-store"),
            ("public, max-age=60, s-maxage=30", "private, no-store"),
            (
                "stale-while-revalidate=5, stale-if-error=9, immutable",
                "private, no-store",
            ),
            (CACHE_CONTROL, "private, no-cache, no-store, no-transform"),
            (
                "no-transform, must-revalidate",
                "no-transform, must-revalidate, private, no-store",
            ),
        ],
        ids=["bare", "shared", "stale", "stream", "restrictive"],
    )
    def test_the_directives_left(self, before, after) -> None:
        response = HttpResponse("x")
        if before is not None:
            response["Cache-Control"] = before
        response["CDN-Cache-Control"] = "max-age=600"
        never_store(response)
        assert response["Cache-Control"] == after
        assert "CDN-Cache-Control" not in response

    def test_a_degraded_stream_keeps_its_no_transform(self, rf: RequestFactory) -> None:
        response = StreamingHttpResponse(iter([b""]))
        response["Cache-Control"] = CACHE_CONTROL

        def finish() -> None:
            watch_degraded()
            mark_degraded()
            finish_zone_response(response, ResponsePolicy(), rf.get("/"))

        copy_context().run(finish)
        assert response["Cache-Control"] == CACHE_CONTROL


class TestRenderResponseVary:
    """A successful `render()` response a browser may store varies like a page."""

    @pytest.mark.parametrize(
        ("cache", "status", "vary"),
        [
            (SHARED_CACHE, 200, PARTIAL_VARY),
            ("", 200, PARTIAL_VARY),
            (SHARED_CACHE, 404, None),
        ],
        ids=["shared", "undeclared", "error_status"],
    )
    def test_a_success_varies_on_the_partial_headers(
        self, tmp_path, cache, status: int, vary
    ) -> None:
        source = (
            f"from django.http import HttpResponse\n\n{cache}\n"
            f"def render():\n    return HttpResponse('x', status={status})\n"
        )
        response = _get(_tree(tmp_path, ("", source)))
        assert response.get("Vary") == vary

    @pytest.mark.parametrize(
        "cache",
        [
            "",
            "cache = 60\n",
            SHARED_CACHE,
            'cache = {"max_age": 60, "vary": ["Accept-Language"]}\n',
            "def cache():\n    return {'public': True, 'max_age': 60}\n",
            "cache = False\n",
        ],
        ids=["undeclared", "age", "shared", "vary", "callable", "false"],
    )
    def test_a_304_carries_every_header_of_the_page_it_confirms(
        self, tmp_path, cache
    ) -> None:
        source = (
            "from django.http import HttpRequest, HttpResponse, "
            "HttpResponseNotModified\n\n"
            f"headers = {{'X-Site': 'docs'}}\n{cache}\n"
            "def render(request: HttpRequest):\n"
            "    known = 'HTTP_IF_NONE_MATCH' in request.META\n"
            "    return HttpResponseNotModified() if known else HttpResponse()\n"
        )
        root = _tree(tmp_path, ("", source))
        with routed(root):
            full = Client().get("/")
            confirmed = Client().get("/", headers={"If-None-Match": '"a"'})

        assert (full.status_code, confirmed.status_code) == (200, 304)
        assert "X-Next-Zone" in confirmed["Vary"]
        for response in (full, confirmed):
            for name in ("Content-Type", "Content-Length"):
                response.headers.pop(name, None)
        assert dict(full.headers) == dict(confirmed.headers)


class TestZoneSkipsTheCallableCache:
    """A zone response is never stored, so the callable `cache` is not called."""

    @pytest.mark.parametrize(
        "body",
        [
            "template = '{% zone \"box\" %}<p>x</p>{% endzone %}'\n",
            (
                "from django.http import HttpResponse\n\n"
                "def render():\n    return HttpResponse('x')\n"
            ),
        ],
        ids=["static", "render_response"],
    )
    def test_a_zone_get_does_not_call_it(self, tmp_path, body, client) -> None:
        root = _tree(tmp_path, ("", body + COUNTED_CACHE))
        with routed(root):
            zone = NextClient().get_zones("/", "box")
            full = client.get("/")
        module, _error = load_page_module(root / "page.py")
        assert zone["Cache-Control"] == "private, no-store"
        assert full["Cache-Control"] == "public, max-age=60"
        assert module.CALLS == [1]

    def test_a_method_without_a_cache_reads_one_policy(
        self, tmp_path, rf: RequestFactory
    ) -> None:
        file_path = write_page(tmp_path, "", SHARED_PAGE)
        request = rf.post("/")
        first = response_policy(page, file_path, request, url_kwargs={})
        assert response_policy(page, file_path, request, url_kwargs={}) is first


DEGRADED_ZONE_RESPONSE = (
    "from django.http import HttpResponse\n"
    "from next.diagnostics import mark_degraded\n\n"
    "def render():\n"
    "    mark_degraded()\n"
    "    response = HttpResponse('x')\n"
    "    response['Cache-Control'] = 'public, max-age=60'\n"
    "    return response\n"
)
FAILING_CONSENT = {
    "CONSENT": {"BACKEND": "tests.consent.test_manager.RaisingConfigBackend"}
}


class TestDegradedZoneResponse:
    """A zone response whose render contained a failure is never stored."""

    @override_settings(DEBUG=False)
    def test_its_own_shared_cache_is_replaced(self, tmp_path) -> None:
        with routed(_tree(tmp_path, ("", DEGRADED_ZONE_RESPONSE))):
            response = NextClient().get_zones("/", "box")
        assert response.status_code == 200
        assert response["Cache-Control"] == "private, no-store"


class TestMemoisedConsentFailure:
    """Every page that reuses a memoised consent failure is kept out of shared caches."""

    @override_settings(DEBUG=False)
    def test_every_render_after_the_failure_is_private(self, tmp_path) -> None:
        root = _tree(tmp_path, ("", SHARED_PAGE), layout=RUNTIME)
        with routed(root, **FAILING_CONSENT):
            responses = [Client().get("/") for _ in range(2)]
        assert [r["Cache-Control"] for r in responses] == ["private, no-store"] * 2


A_DAY = 86400.0


class TestPrivateWarningRate:
    """A page made private on every request is logged again after each quiet period."""

    def test_the_warning_returns_with_the_count(self, tmp_path, caplog) -> None:
        root = _tree(tmp_path, ("", SHARED_PAGE), layout=RUNTIME)
        with (
            ManualClock() as clock,
            routed(root, CSRF_DELIVERY="eager"),
            caplog.at_level(logging.WARNING, logger="next.pages.responses"),
        ):
            Client().get("/")
            Client().get("/")
            clock.advance(A_DAY)
            Client().get("/")
        records = [r for r in caplog.records if "Cache-Control: private" in r.message]
        assert [record.suppressed for record in records] == [0, 1]


class TestBoundRender:
    """A shared page whose lazy render minted a token or a nonce is never granted."""

    @pytest.mark.parametrize("mark", [_personal_html, _nonce, _session_read])
    def test_a_lazy_render_that_mints_stays_private_after_it(
        self, tmp_path, mark
    ) -> None:
        lazy = SimpleTemplateResponse(engines["templates"].from_string("x"))
        request, response = _offered(tmp_path, response=lazy)
        lazy.add_post_render_callback(lambda rendered: mark(request, rendered))
        response.render()
        settle_shared_cache(request, response)
        assert response["Cache-Control"] == "private, max-age=60"
