from __future__ import annotations

import inspect
import os
import tempfile
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING
from unittest.mock import MagicMock

from django.http import HttpRequest
from django.test import RequestFactory

from next.conf import NextFrameworkSettings
from next.deps import DependencyResolver
from next.forms.markers import FormProvider
from next.urls import FilePageBackend, HttpRequestProvider, UrlKwargsProvider


if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterable

    from django.core.checks import CheckMessage


def build_mock_http_request(*, path: str | None = "/test/", **attrs) -> MagicMock:
    """Return ``MagicMock(spec=HttpRequest)`` with optional ``path`` and attributes."""
    m = MagicMock(spec=HttpRequest)
    m.META = {}
    if path is not None:
        m.path = path
    for key, val in attrs.items():
        setattr(m, key, val)
    return m


def build_http_request(
    *, method: str = "GET", path: str = "/test/", **attrs: object
) -> HttpRequest:
    """Return a `RequestFactory` request posting `POST` and `FILES`, then `attrs` set."""
    factory = RequestFactory()
    post = attrs.pop("POST", None)
    files = attrs.pop("FILES", None)
    if method == "POST":
        data: dict[str, object] = {}
        for source in (post, files):
            if source is not None:
                data.update(source.lists())
        request = factory.post(path, data)
    else:
        request = factory.generic(method, path)
    for key, val in attrs.items():
        setattr(request, key, val)
    return request


def inspect_parameter(
    name: str,
    annotation: object = inspect.Parameter.empty,
    *,
    default: object = inspect.Parameter.empty,
) -> inspect.Parameter:
    """Build a positional-or-keyword parameter for provider unit tests."""
    return inspect.Parameter(
        name,
        inspect.Parameter.POSITIONAL_OR_KEYWORD,
        default=default,
        annotation=annotation,
    )


class SignalSender:
    """Stand-in sender whose identity a signal test can assert on.

    A cached signal weak-references its sender, which a bare ``object()`` cannot be.
    """


def next_framework_settings_stand_in(**overrides: object) -> SimpleNamespace:
    """Stand in for ``next_framework_settings``, defaulting every key a test skips."""
    values: dict[str, object] = {
        key: list(value) if isinstance(value, list) else value
        for key, value in NextFrameworkSettings.DEFAULTS.items()
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _ctx(
    *,
    request=None,
    form=None,
    url_kwargs=None,
    context_data=None,
    cache=None,
    stack=None,
    resolver_inst=None,
    _context_data=None,
    **kwargs,
) -> SimpleNamespace:
    """Build dynamic context (SimpleNamespace) for provider tests."""
    if url_kwargs is None:
        reserved = {
            "request",
            "form",
            "context_data",
            "cache",
            "stack",
            "resolver",
            "_context_data",
        }
        url_kwargs = {k: v for k, v in kwargs.items() if k not in reserved}
    return SimpleNamespace(
        request=request,
        form=form,
        url_kwargs=url_kwargs or {},
        context_data=context_data or _context_data or {},
        cache=cache,
        stack=stack,
        resolver=resolver_inst,
    )


def _minimal_resolver() -> DependencyResolver:
    """Return a resolver with the request and URL providers only."""
    return DependencyResolver(HttpRequestProvider(), UrlKwargsProvider())


def _resolver_with_form() -> DependencyResolver:
    """Return a resolver with the request, URL, and form providers only."""
    return DependencyResolver(
        HttpRequestProvider(), UrlKwargsProvider(), FormProvider()
    )


@contextmanager
def named_temp_py(content: str, *, suffix: str = ".py") -> Generator[Path, None, None]:
    """Write ``content`` to a named temp file and delete it after the block."""
    with tempfile.NamedTemporaryFile(mode="w", suffix=suffix, delete=False) as f:
        f.write(content)
        path = Path(f.name)
    try:
        yield path
    finally:
        path.unlink(missing_ok=True)


ROUTER_OFF = {"ENABLED": False}


def file_router_config_entry(
    *,
    pages_dir: Path | str | None = None,
    pages_dir_name: str = "pages",
    app_dirs: bool = False,
    dirs: list[object] | None = None,
    options: dict[str, object] | None = None,
) -> dict[str, object]:
    """One ``PAGE_BACKENDS`` entry for ``FilePageBackend`` in page/layout tests."""
    opts = dict(options or {})
    dirs_list: list[object] = list(dirs) if dirs is not None else []
    if pages_dir is not None and not app_dirs:
        dirs_list = [pages_dir, *dirs_list]
    return {
        "BACKEND": "next.urls.FilePageBackend",
        "PAGES_DIR": pages_dir_name,
        "APP_DIRS": app_dirs,
        "DIRS": dirs_list,
        "OPTIONS": opts,
    }


def default_page_router_config(pages_dir: Path | str) -> list[dict[str, object]]:
    """Return one router naming ``pages_dir`` in ``DIRS``, ``APP_DIRS`` off."""
    return [file_router_config_entry(pages_dir=pages_dir)]


def file_router(
    *,
    pages_dir: str = "pages",
    app_dirs: bool = True,
    dirs: list[object] | None = None,
    options: dict[str, object] | None = None,
) -> FilePageBackend:
    """Build a ``FilePageBackend`` from a complete ``PAGE_BACKENDS`` entry."""
    return FilePageBackend(
        file_router_config_entry(
            pages_dir_name=pages_dir, app_dirs=app_dirs, dirs=dirs, options=options
        )
    )


def counting_provider(calls: list[str], name: str) -> Callable[[], str]:
    """Return a context provider appending `name` to `calls` on every call."""

    def provider() -> str:
        calls.append(name)
        return f"{name}-value"

    return provider


def check_ids(messages: Iterable[CheckMessage]) -> list[str]:
    """Return the ids of system check `messages` in order."""
    return [message.id for message in messages]


def touch_later(path: Path, source: str | None = None) -> None:
    """Rewrite `path` with `source` when given, stamped ten seconds past its old mtime.

    A rewrite inside one mtime tick reads as unchanged, so a staleness test pins it.
    """
    stamp = path.stat().st_mtime_ns + 10 * 10**9
    if source is not None:
        path.write_text(source)
    os.utime(path, ns=(stamp, stamp))


TICK_NS = 1_700_000_000 * 10**9


def rewrite_in_tick(
    path: Path, source: str | None = None, *, folder: bool = False
) -> None:
    """Rewrite `path` with `source` when given, then stamp it with `TICK_NS`.

    With `folder` its folder is stamped too, as a file created in that tick leaves it.
    """
    if source is not None:
        path.write_text(source)
    for stamped in (path, path.parent) if folder else (path,):
        os.utime(stamped, ns=(TICK_NS, TICK_NS))


def cookie_request(path: str = "/", **cookies: str | None) -> HttpRequest:
    """Return a GET for `path` carrying every named cookie given a value."""
    request = RequestFactory().get(path)
    request.COOKIES.update(
        {name: value for name, value in cookies.items() if value is not None}
    )
    return request


def consent_request(cookie: str | None = None) -> HttpRequest:
    """Return a GET carrying `cookie` as the consent cookie when one is given."""
    return cookie_request(next_consent=cookie)
