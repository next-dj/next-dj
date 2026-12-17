from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

from django.utils.http import MAX_URL_LENGTH

from next.forms.uid import MAX_ORIGIN_LENGTH
from tests.partial.urls_origin import CAFE_PAGE


# RAISE makes the hook raise PermissionDenied, BAD_TYPE makes it return a bad type.
PERMISSION_HOOK_RAISE = object()
PERMISSION_HOOK_BAD_TYPE = object()


@dataclass(frozen=True, slots=True)
class PermissionHookCase:
    """One row for the dynamic permission-hook return-contract matrix."""

    id: str
    hook_return: object
    expected_status: int | None
    expected_redirect: str | None = None
    raises_permission_denied: bool = False
    raises_type_error: bool = False


PERMISSION_OUTCOME_CASES: tuple[PermissionHookCase, ...] = (
    PermissionHookCase("none_allows", None, 302, expected_redirect="/"),
    PermissionHookCase("true_allows", True, 302, expected_redirect="/"),
    PermissionHookCase("false_denies", False, None, raises_permission_denied=True),
    PermissionHookCase(
        "redirect_short_circuits", "redirect", 302, expected_redirect="/paywall/"
    ),
    PermissionHookCase("response_403_verbatim", "response_403", 403),
    PermissionHookCase(
        "raised_propagates", PERMISSION_HOOK_RAISE, None, raises_permission_denied=True
    ),
    PermissionHookCase(
        "bad_type_raises_type_error",
        PERMISSION_HOOK_BAD_TYPE,
        None,
        raises_type_error=True,
    ),
)

FORM_PAGE = "/items/7/?q=x"
LAYER_HOST = "/board/3/?tab=a"
OFFSITE = "https://evil.example.com/"
PAST_CAP = "/" + "a" * MAX_ORIGIN_LENGTH
SITE_PAGES = Path(__file__).resolve().parents[2] / "site_pages"


@dataclass(frozen=True, slots=True)
class ReturnCase:
    """A request by method, `X-Next-Origin` and posted origin, and where it returns."""

    id: str
    method: str
    host: str | None
    page: str | None
    expected: str | None


RETURN_PATH_CASES: tuple[ReturnCase, ...] = (
    ReturnCase("layer-host", "POST", LAYER_HOST, FORM_PAGE, LAYER_HOST),
    ReturnCase("no-header", "POST", None, FORM_PAGE, FORM_PAGE),
    ReturnCase("offsite", "POST", OFFSITE, FORM_PAGE, FORM_PAGE),
    ReturnCase("no-scheme", "POST", "//evil/", FORM_PAGE, FORM_PAGE),
    ReturnCase("past-the-cap", "POST", PAST_CAP, FORM_PAGE, FORM_PAGE),
    ReturnCase("nothing-posted", "POST", None, None, None),
    ReturnCase("get", "GET", LAYER_HOST, FORM_PAGE, None),
)

_LONG_PAGE = "/items/?q=" + "x" * MAX_URL_LENGTH

REDIRECT_BACK_CASES: tuple[ReturnCase, ...] = (
    ReturnCase("form-page", "POST", None, FORM_PAGE, FORM_PAGE),
    ReturnCase("layer-host", "POST", LAYER_HOST, FORM_PAGE, LAYER_HOST),
    ReturnCase("offsite", "POST", None, "//evil.example.com/", "/safe/"),
    ReturnCase("get", "GET", LAYER_HOST, FORM_PAGE, "/safe/"),
    ReturnCase("past-the-url-length-cap", "POST", None, _LONG_PAGE, _LONG_PAGE),
)


@dataclass(frozen=True, slots=True)
class UrlMatchCase:
    """A posted URL, the URLconf it resolves under, and the page and kwargs it names."""

    id: str
    url: str
    urlconf: str | None
    page_path: Path
    url_kwargs: dict[str, object]


URL_MATCH_CASES: tuple[UrlMatchCase, ...] = (
    UrlMatchCase(
        "encoded-kwarg",
        "/groups/a%20b/",
        None,
        SITE_PAGES / "groups" / "[name]" / "page.py",
        {"name": "a b"},
    ),
    UrlMatchCase(
        "non-ascii-static-route",
        quote("/café/"),
        "tests.partial.urls_origin",
        CAFE_PAGE,
        {},
    ),
    UrlMatchCase(
        "encoded-query", "/zoned/?q=a%20b", None, SITE_PAGES / "zoned" / "page.py", {}
    ),
)
