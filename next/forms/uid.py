"""The uid an action goes by, its dispatch URL, and the origin a POST returns to."""

import hashlib
import os
from pathlib import Path, PurePath
from typing import Final

from django.http import HttpRequest, HttpResponseRedirect
from django.urls import reverse
from django.urls.exceptions import NoReverseMatch
from django.utils.encoding import escape_uri_path

from next.caches import DEFAULT_CACHE_SIZE, BoundedCache, pure_cache
from next.utils import app_holding, redirect_or_fallback, resolve_base_dir


URL_NAME_FORM_ACTION = "form_action"
FORM_ACTION_REVERSE_NAME = "next:form_action"

SCOPE_DIGEST_LENGTH: Final = 12
"""How many hex digits of an action uid name the scope that declares it."""


@pure_cache(DEFAULT_CACHE_SIZE)
def scope_digest(scope_key: str) -> str:
    """Return the digest of a scope key that opens the uid of each of its actions.

    Memoised, as every action a file declares shares its scope key and so this digest.
    """
    raw = f"next:form:{scope_key}".encode()
    return hashlib.sha256(raw).hexdigest()[:SCOPE_DIGEST_LENGTH]


def reverse_form_action(uid: str) -> str:
    """Return the dispatch URL for a form action uid.

    The route reverses as `next:form_action` under the namespace, bare as `form_action`.
    """
    try:
        return reverse(FORM_ACTION_REVERSE_NAME, kwargs={"uid": uid})
    except NoReverseMatch:
        return reverse(URL_NAME_FORM_ACTION, kwargs={"uid": uid})


# Memoised by raw path because both hit a syscall per registration and scoped lookup.
_resolved_path_cache: BoundedCache[str, str] = BoundedCache(depends=())
_dotted_module_cache: BoundedCache[str, str] = BoundedCache(depends=())


def resolved_path(file_path: str) -> str:
    """Return the resolved absolute path string, memoised by raw path."""
    resolved = _resolved_path_cache.get(file_path)
    if resolved is None:
        resolved = str(Path(file_path).resolve())
        _resolved_path_cache[file_path] = resolved
    return resolved


def file_to_dotted_module(file_path: str) -> str:
    """Return a dotted module name by walking up while __init__.py exists."""
    cached = _dotted_module_cache.get(file_path)
    if cached is not None:
        return cached
    p = Path(resolved_path(file_path))
    parts: list[str] = [p.stem]
    directory = p.parent
    while (directory / "__init__.py").exists():
        parts.append(directory.name)
        directory = directory.parent
    parts.reverse()
    dotted = ".".join(parts)
    _dotted_module_cache[file_path] = dotted
    return dotted


def _tree_relative_key(resolved: str) -> str | None:
    """Return `<app label>:<path>` or `:<path>` under BASE_DIR, None outside both.

    The deepest installed app wins, as its label survives a move of the whole checkout.
    """
    held = app_holding(resolved, resolved=True)
    if held is not None:
        return f"{held[0]}:{held[1]}"
    base_dir = resolve_base_dir()
    if base_dir is None:
        return None
    root = resolved_path(str(base_dir)).rstrip(os.sep) + os.sep
    if not resolved.startswith(root):
        return None
    return f":{PurePath(resolved[len(root) :]).as_posix()}"


def action_keys(file_path: str, scope: str) -> tuple[str, str]:
    """Return the registry key a page lookup carries and the scope key, from one path.

    A page keys the registry by its absolute path, a shared action by its module.
    """
    if scope != "page":
        dotted = file_to_dotted_module(file_path)
        return dotted, dotted
    resolved = resolved_path(file_path)
    return resolved, _tree_relative_key(resolved) or resolved


def scope_key_for(file_path: str, scope: str) -> str:
    """Return the scope key the action uid and wizard storage hash, stable across hosts.

    A page file outside every app and BASE_DIR keeps its absolute path.
    """
    return action_keys(file_path, scope)[1]


_NAME_DIGEST_LENGTH: Final = 8


def make_action_uid(scope_key: str, name: str) -> str:
    """Return the uid of an action, its scope digest ahead of its name digest."""
    named = hashlib.sha256(f"next:form:{scope_key}:{name}".encode()).hexdigest()
    return scope_digest(scope_key) + named[:_NAME_DIGEST_LENGTH]


ORIGIN_FIELD_NAME = "_next_form_origin"

ORIGIN_HEADER = "X-Next-Origin"

# Render-context key set on a wizard advance to override the form's _next_form_origin.
FORM_ORIGIN_OVERRIDE_KEY = "form_origin_override"

# Django's redirect Location cap, pinned because Django before 5.2.9 has no constant.
MAX_ORIGIN_LENGTH = 16384


def current_origin_path(request: HttpRequest) -> str:
    """Return the URL of `request` with its query string.

    Percent-encoded like `get_full_path`, so a `?` inside a segment stays in its path.
    """
    query = request.META.get("QUERY_STRING", "")
    encoded = escape_uri_path(request.path)
    return f"{encoded}?{query}" if query else encoded


def is_path_only(candidate: str) -> bool:
    """Whether a browser resolves `candidate` against the current origin as a path.

    A backslash or a dropped code point would hide a protocol-relative target.
    """
    if not candidate.startswith("/") or candidate.startswith(("//", "/\\")):
        return False
    return not ("\t" in candidate or "\n" in candidate or "\r" in candidate)


def validated_origin_path(raw: object) -> str | None:
    """Return `raw` as a same-site path no longer than `MAX_ORIGIN_LENGTH`, or `None`.

    The length is read before the strip, so a megabyte value is refused without a scan.
    """
    if not isinstance(raw, str) or len(raw) > MAX_ORIGIN_LENGTH:
        return None
    candidate = raw.strip()
    return candidate if is_path_only(candidate) else None


def posted_origin_path(request: HttpRequest) -> str | None:
    """Return the validated origin a POST carries, or `None` for any other request."""
    if request.method != "POST":
        return None
    return validated_origin_path(request.POST.get(ORIGIN_FIELD_NAME))


def redirect_to_origin(
    request: HttpRequest, fallback: str = "/"
) -> HttpResponseRedirect:
    """Redirect back to the page that rendered the form, or to `fallback`."""
    return redirect_or_fallback(posted_origin_path(request) or fallback, fallback)


__all__ = [
    "FORM_ACTION_REVERSE_NAME",
    "FORM_ORIGIN_OVERRIDE_KEY",
    "MAX_ORIGIN_LENGTH",
    "ORIGIN_FIELD_NAME",
    "ORIGIN_HEADER",
    "SCOPE_DIGEST_LENGTH",
    "URL_NAME_FORM_ACTION",
    "action_keys",
    "current_origin_path",
    "file_to_dotted_module",
    "is_path_only",
    "make_action_uid",
    "posted_origin_path",
    "redirect_to_origin",
    "resolved_path",
    "reverse_form_action",
    "scope_digest",
    "scope_key_for",
    "validated_origin_path",
]
