from typing import Any

from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.forms import AuthenticationForm
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from shadcn_admin import utils

from next import action, context


def admin_login_form_factory(
    request: HttpRequest,
) -> tuple[type[AuthenticationForm], dict[str, Any]]:
    """Bind Django's `AuthenticationForm` with the current request kwarg."""
    return AuthenticationForm, {"request": request}


@context("login_state")
def login_state(request: HttpRequest) -> dict[str, Any]:
    """Provide an unbound login form and the vetted post-login target."""
    return {
        "form": AuthenticationForm(request),
        "next_url": utils.safe_next_url(request, request.GET.get("next")),
    }


@action("admin:login", form_class=admin_login_form_factory)
def admin_login(request: HttpRequest, form: AuthenticationForm) -> HttpResponse:
    """Sign the validated user in and redirect to a target on this host."""
    user = form.get_user()
    login(request, user)
    messages.success(request, f"Welcome, {user.get_username()}.")
    return HttpResponseRedirect(utils.safe_next_url(request, request.POST.get("next")))
