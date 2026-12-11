import django
import pytest
from csp.middleware import CSPMiddleware
from django.http import HttpResponse
from django.middleware.clickjacking import XFrameOptionsMiddleware
from django.test import RequestFactory, override_settings
from django.utils.module_loading import import_string

from next.pages.frames import CSP_HEADER, allow_framing, frame_problems, frame_sources


DJANGO_6 = django.VERSION >= (6, 0)
_SITES = ("'self'", "https://blog.example")


def _framed(sources: tuple[str, ...], response: HttpResponse | None = None):
    """Return a response framed for `sources`, then passed through the middleware."""
    sent = HttpResponse("ok") if response is None else response
    request = RequestFactory().get("/")
    allow_framing(sent, request, sources)
    return XFrameOptionsMiddleware(lambda _request: sent)(request)


class TestFrameProblems:
    """`frame_problems` accepts a list of CSP source expressions and nothing else."""

    @pytest.mark.parametrize(
        "value", [None, [], ("'self'",), ["'self'", "https://blog.example", "*.cdn"]]
    )
    def test_a_source_list_passes(self, value) -> None:
        assert frame_problems(value) == []

    @pytest.mark.parametrize("value", ["'self'", {"'self'": True}, 3])
    def test_a_non_list_is_refused(self, value) -> None:
        assert frame_problems(value) == [
            "expected a list of frame-ancestors sources such as \"'self'\""
        ]

    @pytest.mark.parametrize(
        "source", ["a b", "https://a;script-src *", "a,b", "", "я", 3]
    )
    def test_a_bad_source_is_named(self, source) -> None:
        assert frame_problems(["'self'", source]) == [
            f"{source!r} is not a frame-ancestors source"
        ]


class TestFrameSources:
    """`frame_sources` reads a valid declaration and drops any other."""

    def test_a_list_reads_as_a_tuple(self) -> None:
        assert frame_sources(list(_SITES)) == _SITES

    @pytest.mark.parametrize("value", [None, "'self'", ["a b"]])
    def test_anything_else_reads_as_none(self, value) -> None:
        assert frame_sources(value) is None


class TestFramingWithoutACspMiddleware:
    """Without a CSP middleware the page carries the directive in its own header."""

    def test_the_sites_frame_it_and_x_frame_options_stays_off(self) -> None:
        response = _framed(_SITES)
        assert response[CSP_HEADER] == "frame-ancestors 'self' https://blog.example"
        assert "X-Frame-Options" not in response

    def test_no_site_reads_as_none(self) -> None:
        assert _framed(())[CSP_HEADER] == "frame-ancestors 'none'"

    def test_a_policy_the_response_carries_stays(self) -> None:
        held = HttpResponse("ok", headers={CSP_HEADER: "default-src 'self'"})
        assert _framed(_SITES, held)[CSP_HEADER] == "default-src 'self'"


class TestFramingUnderDjangoCsp:
    """django-csp builds one header holding the site policy and the page directive."""

    def test_the_directive_joins_the_site_policy(self) -> None:
        with override_settings(
            MIDDLEWARE=["csp.middleware.CSPMiddleware"],
            CONTENT_SECURITY_POLICY={"DIRECTIVES": {"default-src": ["'self'"]}},
        ):
            request = RequestFactory().get("/")
            response = HttpResponse("ok")
            allow_framing(response, request, _SITES)
            sent = CSPMiddleware(lambda _request: response)(request)
        assert set(sent[CSP_HEADER].split("; ")) == {
            "default-src 'self'",
            "frame-ancestors 'self' https://blog.example",
        }


@pytest.mark.skipif(not DJANGO_6, reason="django.middleware.csp is Django 6.0+")
class TestFramingUnderDjangoOwnCsp:
    """Django's CSP middleware builds the site policy with the page directive in it."""

    def test_the_directive_joins_the_site_policy(self) -> None:
        middleware = "django.middleware.csp.ContentSecurityPolicyMiddleware"
        with override_settings(
            MIDDLEWARE=[middleware], SECURE_CSP={"default-src": ["'self'"]}
        ):
            request = RequestFactory().get("/")
            response = HttpResponse("ok")
            allow_framing(response, request, _SITES)
            csp = import_string(middleware)
            sent = csp(lambda _request: response)(request)
        assert sent[CSP_HEADER] == (
            "default-src 'self'; frame-ancestors 'self' https://blog.example"
        )
