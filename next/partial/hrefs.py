"""The rules an href passes before a patch or a layer takes it as this site's."""

from typing import TYPE_CHECKING, Final
from urllib.parse import urljoin, urlsplit

from django.utils.http import url_has_allowed_host_and_scheme

from next.forms.uid import validated_origin_path


if TYPE_CHECKING:
    from django.http import HttpRequest


_WEB_SCHEMES: Final = frozenset({"", "http", "https"})


def same_site(href: str, request: "HttpRequest") -> bool:
    """Whether `href` targets the host and scheme of `request`.

    A path the origin rule admits is same-site past Django's 2048-character URL cap.
    """
    if validated_origin_path(href) is not None:
        return True
    return url_has_allowed_host_and_scheme(
        href, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    )


def local_path(href: str, request: "HttpRequest") -> str | None:
    """Return the path a same-site `href` names from the page of `request`."""
    if not same_site(href, request):
        return None
    return urlsplit(urljoin(request.path, href)).path


def web(href: str) -> bool:
    """Whether `href` parses as an http or https URL that names its host."""
    try:
        parts = urlsplit(href)
    except ValueError:
        return False
    return parts.scheme in _WEB_SCHEMES and bool(parts.netloc)


__all__ = ["local_path", "same_site", "web"]
