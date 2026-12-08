from typing import Any

from django.contrib.auth import login
from django.contrib.auth.forms import AuthenticationForm
from django.http import HttpRequest, HttpResponseRedirect
from django.utils.http import url_has_allowed_host_and_scheme

from next import action, context, page
from next.pages import MetadataDict
from next.urls import page_reverse


metadata: MetadataDict = {"title": "Sign in", "robots": {"index": False}}

page.public()


def sign_in_form(
    request: HttpRequest,
) -> tuple[type[AuthenticationForm], dict[str, Any]]:
    """Bind Django's `AuthenticationForm`, which takes the request as a keyword."""
    return AuthenticationForm, {"request": request}


def _target(request: HttpRequest, candidate: str | None) -> str:
    """Return `candidate` when it stays on this host, the welcome page otherwise."""
    if candidate and url_has_allowed_host_and_scheme(
        candidate, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return candidate
    return page_reverse()


@context("next_url")
def next_url(request: HttpRequest) -> str:
    """Return the vetted page the visitor lands on after signing in."""
    return _target(request, request.GET.get("next"))


@action("sign_in", form_class=sign_in_form)
def sign_in(request: HttpRequest, form: AuthenticationForm) -> HttpResponseRedirect:
    """Sign the validated user in and redirect to a target on this host."""
    login(request, form.get_user())
    return HttpResponseRedirect(_target(request, request.POST.get("next")))
