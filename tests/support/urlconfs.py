from __future__ import annotations

import json
import os
import subprocess
import sys
import uuid
from collections.abc import Sequence
from contextlib import contextmanager
from typing import TYPE_CHECKING, Final

from django.conf import settings

from next.testing import find_form, form_action, hidden_fields
from tests.django_setup import PROJECT_ROOT
from tests.support.apps import installed_apps, write_urlconf
from tests.support.pages import write_page


if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterable, Mapping
    from pathlib import Path

    from django.http import HttpRequest, HttpResponse
    from django.http.response import HttpResponseBase
    from django.test import Client
    from django.urls import URLPattern, URLResolver


MAIN_HOST: Final = "testserver"
SUB_HOST: Final = "sub.example.com"

_HOST_MIDDLEWARE: Final = f"{__name__}.HostUrlconfMiddleware"
_LOCALE_MIDDLEWARE: Final = "django.middleware.locale.LocaleMiddleware"
_ENGLISH_AND_FRENCH: Final = {
    "LANGUAGES": [("en", "English"), ("fr", "French")],
    "LANGUAGE_CODE": "en",
    "USE_I18N": True,
}

_ASK: Final = """
from django import forms
from django.http import HttpResponseRedirect

from next.forms import Form, action
from next.pages import page

page.public()


class AskForm(Form):
    name = forms.CharField()

    class Meta:
        abstract = True


@action("ask_name", form_class=AskForm)
def ask_name(form: AskForm) -> HttpResponseRedirect:
    return HttpResponseRedirect("/done/")
"""
_ASK_BODY: Final = '{% form "ask_name" %}{{ form.as_p }}{% endform %}'

_COLD_SETTINGS: Final = (
    "ALLOWED_HOSTS",
    "BASE_DIR",
    "HOST_URLCONFS",
    "INSTALLED_APPS",
    "MIDDLEWARE",
    "NEXT_FRAMEWORK",
    "ROOT_URLCONF",
)
_COLD_SETUP: Final = """
import json
import os

import django
from django.conf import settings

from tests.django_setup import build_test_settings

held = json.loads(os.environ["NEXT_COLD_SETTINGS"])
sent = json.loads(os.environ["NEXT_COLD_SENT"])
settings.configure(**{**build_test_settings(), **held})
django.setup()
"""


class HostUrlconfMiddleware:
    """Answer each host `HOST_URLCONFS` names from the URLconf it maps to."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponseBase]) -> None:
        """Keep the next handler."""
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponseBase:
        urlconf = settings.HOST_URLCONFS.get(request.get_host())
        if urlconf is not None:
            request.urlconf = urlconf
        return self.get_response(request)


@contextmanager
def two_hosts(
    root: Path,
    *names: str,
    main: str,
    sub: str,
    declared: Iterable[str] | None = None,
    framework: Mapping[str, object] | None = None,
) -> Generator[None, None, None]:
    """Answer `MAIN_HOST` from the URLconf `main` and `SUB_HOST` from the URLconf `sub`.

    `URLCONFS` lists `sub` alone unless `declared` names what it lists instead.
    """
    listed = [sub] if declared is None else list(declared)
    with installed_apps(
        root,
        *names,
        urlconf=main,
        framework={"URLCONFS": listed, **(framework or {})},
        ALLOWED_HOSTS=["*"],
        BASE_DIR=root,
        HOST_URLCONFS={SUB_HOST: sub},
        MIDDLEWARE=[_HOST_MIDDLEWARE, *settings.MIDDLEWARE],
    ):
        yield


@contextmanager
def two_languages(
    root: Path, *names: str, urlconf: str, framework: Mapping[str, object] | None = None
) -> Generator[None, None, None]:
    """Answer in English and French behind `LocaleMiddleware`, English by default."""
    with installed_apps(
        root,
        *names,
        urlconf=urlconf,
        framework=framework,
        MIDDLEWARE=[_LOCALE_MIDDLEWARE, *settings.MIDDLEWARE],
        **_ENGLISH_AND_FRENCH,
    ):
        yield


def write_language_urlconf(root: Path, *entries: str) -> str:
    """Write a URLconf that prefixes `entries` with the language and return its name.

    The name is new per call, as Django holds by name whether a URLconf has a prefix.
    """
    name = f"language_urls_{uuid.uuid4().hex}"
    body = "".join(f"    {entry},\n" for entry in entries)
    (root / f"{name}.py").write_text(
        "from django.conf.urls.i18n import i18n_patterns\n"
        "from django.contrib import admin\n"
        "from django.urls import include, path\n\n\n"
        f"urlpatterns = i18n_patterns(\n{body})\n"
    )
    return name


class LazyPatterns(Sequence):
    """A pattern sequence a project builds on demand, neither a list nor a tuple."""

    def __init__(self, *patterns: URLPattern | URLResolver) -> None:
        """Keep the patterns to hand out."""
        self._patterns = patterns

    def __getitem__(self, index: int) -> URLPattern | URLResolver:
        """Return the pattern at `index`."""
        return self._patterns[index]

    def __len__(self) -> int:
        """Return how many patterns there are."""
        return len(self._patterns)


def write_lazy_urlconf(root: Path, name: str, *entries: str) -> str:
    """Write a URLconf that includes `entries` through `LazyPatterns`, return its name."""
    listed = ", ".join(entries)
    return write_urlconf(
        root,
        name,
        f'path("", include(LazyPatterns({listed})))',
        imports=(f"from {__name__} import LazyPatterns",),
    )


def write_ask_page(tree: Path, trail: str) -> Path:
    """Write a public page whose form asks for a `name` and redirects to `/done/`."""
    return write_page(tree, trail, _ASK, body=_ASK_BODY)


def submitted(
    client: Client, url: str, name: str = "z", *, host: str = MAIN_HOST
) -> HttpResponse:
    """Load the page at `url`, fill its form with `name` and post it where it points."""
    page = client.get(url, HTTP_HOST=host)
    form = find_form(page.content.decode())
    return client.post(
        form_action(form), {**hidden_fields(form), "name": name}, HTTP_HOST=host
    )


def run_cold(
    root: Path, script: str, sent: object = None
) -> subprocess.CompletedProcess[str]:
    """Run `script` in a fresh process set up with the settings now in force.

    The script reads the JSON value `sent` under that name.
    """
    held = {name: getattr(settings, name) for name in _COLD_SETTINGS}
    return subprocess.run(
        [sys.executable, "-"],
        cwd=PROJECT_ROOT,
        input=f"{_COLD_SETUP}{script}",
        env={
            **os.environ,
            "NEXT_COLD_SENT": json.dumps(sent),
            "NEXT_COLD_SETTINGS": json.dumps(held, default=str),
            "PYTHONPATH": os.pathsep.join([str(root), str(PROJECT_ROOT)]),
        },
        capture_output=True,
        text=True,
        check=False,
    )
