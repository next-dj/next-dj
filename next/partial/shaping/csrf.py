"""Detection of a rotated CSRF token and the new payload a patch carries for it."""

from typing import TYPE_CHECKING

from next.csrf import csrf_token_payload, token_minted


if TYPE_CHECKING:
    from django.http import HttpRequest

    from next.partial.patches import Patches


def _csrf_rotated(request: "HttpRequest") -> bool:
    """Whether the request rotated its CSRF token, read before a render makes one."""
    return token_minted(request)


def _stamp_csrf(request: "HttpRequest", patches: "Patches", *, rotated: bool) -> None:
    """Attach the rotated CSRF payload when the request rotated its token."""
    if rotated:
        patches.set_csrf(csrf_token_payload(request))
