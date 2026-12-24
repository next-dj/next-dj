"""Reverse helpers for file-router page URLs."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from django.urls import reverse
from django.utils.functional import Promise, lazy

from next.conf import next_framework_settings
from next.utils import text_of

from .manager import app_name
from .parser import default_url_parser
from .urlconf import qualified


if TYPE_CHECKING:
    from collections.abc import Mapping

    from next.urlconfs import Urlconf


def page_reverse(
    path_template: str = "", /, *, namespace: str = app_name, **kwargs: object
) -> str:
    """Reverse a file-router page URL from its directory-tree template."""
    return _reverse(namespace, path_template, kwargs)


def page_reverse_in(
    namespace: str,
    path_template: str,
    kwargs: Mapping[str, Any],
    urlconf: Urlconf | None = None,
) -> str:
    """Reverse a page URL in `namespace` of `urlconf`, by default the active one."""
    return _reverse(namespace, path_template, dict(kwargs), urlconf)


def _reverse(
    namespace: str,
    path_template: str,
    kwargs: dict[str, Any],
    urlconf: Urlconf | None = None,
) -> str:
    """Reverse `path_template` in `namespace` with `kwargs` passed on uncopied."""
    clean_name = default_url_parser.prepare_url_name(path_template)
    full_name = next_framework_settings.URL_NAME_TEMPLATE.format(name=clean_name)
    return reverse(qualified(namespace, full_name), urlconf, kwargs=kwargs)


# Lazy variant for values read before the URLconf is ready, like `Meta.success_url`.
page_reverse_lazy = lazy(page_reverse, str)


def with_query(base: str | Promise, **overrides: object) -> str:
    """Return `base` with its query string updated by `overrides`.

    A `None` or empty list drops its key and a non-empty one sets a multi-value key.
    """
    url = text_of(base)
    if url is None:
        msg = f"with_query() takes a URL as text, not {type(base).__name__}."
        raise TypeError(msg)
    parts = urlsplit(url)
    params = parse_qsl(parts.query, keep_blank_values=True)
    for key in overrides:
        params = [(k, v) for (k, v) in params if k != key]
    pairs: list[tuple[str, str]] = list(params)
    for key, value in overrides.items():
        if value is None:
            continue
        if isinstance(value, (list, tuple)):
            pairs.extend((key, str(v)) for v in value)
        else:
            pairs.append((key, str(value)))
    new_query = urlencode(pairs, doseq=False)
    return urlunsplit(
        (parts.scheme, parts.netloc, parts.path, new_query, parts.fragment)
    )


__all__ = ["page_reverse", "page_reverse_in", "page_reverse_lazy", "with_query"]
