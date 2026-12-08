"""The opt-in endpoint a WebSocket gateway outside Python calls to check a ticket."""

import json
import logging
from typing import Any

from django.contrib.auth.decorators import login_not_required
from django.http import HttpRequest, JsonResponse, parse_cookie
from django.utils.cache import add_never_cache_headers
from django.utils.crypto import constant_time_compare
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.csrf import csrf_exempt

from next.conf.scopes import scope_setting
from next.conf.shapes import optional_text

from .binding import ticket_binding
from .errors import InvalidTicketError
from .tickets import TicketClaims, resolve_claims, resolve_identify, verify_ticket


logger = logging.getLogger(__name__)

_DENIED = {"error": "denied"}
_INVALID = {"error": "invalid"}


def _answer(body: dict[str, Any], status: int) -> JsonResponse:
    """Return a JSON body no cache may keep."""
    response = JsonResponse(body, status=status)
    add_never_cache_headers(response)
    return response


def _fields(request: HttpRequest) -> tuple[str, str] | None:
    """Read the ticket and the forwarded Cookie header from a JSON body."""
    try:
        body = json.loads(request.body)
    except (ValueError, RecursionError):
        return None
    match body:
        case {"ticket": str() as ticket, "cookie": str() as cookie}:
            return ticket, cookie
        case _:
            return None


@method_decorator(csrf_exempt, name="dispatch")
@method_decorator(login_not_required, name="dispatch")
class TicketIntrospectionView(View):
    """Verify a WebSocket ticket for a gateway and return the grant it may serve.

    A malformed body answers 400 after the bearer check, any refusal one 403 body.
    """

    http_method_names = ("post",)

    def authorize(self, request: HttpRequest) -> bool:
        """Accept the `REALTIME['GATEWAY_TOKEN']` bearer, compared in constant time."""
        token = scope_setting(
            "REALTIME", "GATEWAY_TOKEN", optional_text, "a non-empty string or None"
        )
        if token is None:
            return False
        scheme, _, supplied = request.headers.get("Authorization", "").partition(" ")
        return scheme.lower() == "bearer" and constant_time_compare(
            supplied.strip(), token
        )

    def grant(
        self, claims: TicketClaims, user: object, expires_in: int | None
    ) -> dict[str, Any]:
        """Return the body of an accepted ticket, never the session key or its data.

        `expires_in` is left out when the store keeps no deadline, `presence` off it.
        """
        signed_in = getattr(user, "is_authenticated", False) is True
        pk = getattr(user, "pk", None) if signed_in else None
        body: dict[str, Any] = {
            "topics": list(claims.topics),
            "user": None if pk is None else str(pk),
        }
        if expires_in is not None:
            body["expires_in"] = expires_in
        if isinstance(claims.presence, str):
            body["presence"] = "members"
        elif claims.presence:
            body["presence"] = "count"
        return body

    def grant_transformed(
        self, claims: TicketClaims, user: object, expires_in: int | None
    ) -> dict[str, Any] | None:
        """Return the body of an accepted ticket naming a transform, or None to refuse.

        A gateway outside Python cannot run the transform, so the default refuses.
        """
        del claims, user, expires_in
        return None

    def post(self, request: HttpRequest) -> JsonResponse:
        """Answer the grant of a live ticket, or the one refusal for anything else."""
        if not self.authorize(request):
            return _refuse("The caller is not authorized.")
        fields = _fields(request)
        if fields is None:
            return _answer(_INVALID, 400)
        ticket, cookie = fields
        credential = ticket_binding().credential(parse_cookie(cookie)) or ""
        try:
            claims, user, expires_in = _vouch(ticket, credential)
        except InvalidTicketError as exc:
            return _refuse(str(exc))
        if claims.transform_ref is None:
            return _answer(self.grant(claims, user, expires_in), 200)
        body = self.grant_transformed(claims, user, expires_in)
        if body is None:
            return _refuse("The ticket names a transform the view does not serve.")
        return _answer(body, 200)


def _vouch(ticket: str, credential: str) -> tuple[TicketClaims, object, int | None]:
    """Verify a ticket against its live binding and the authorizer it names."""
    claims = verify_ticket(ticket, credential)
    _transform, authorizer = resolve_claims(claims)
    resolve_identify(claims)
    live = ticket_binding().live(credential)
    if live is None:
        msg = "The ticket's session is gone."
        raise InvalidTicketError(msg)
    user, expires_in = live
    if any(authorizer(user, topic) is not True for topic in claims.topics):
        msg = "The topic authorizer denies the ticket."
        raise InvalidTicketError(msg)
    return claims, user, expires_in


def _refuse(reason: str) -> JsonResponse:
    """Log why a request was refused and answer the uniform denial."""
    logger.info("Refused a ticket introspection request. %s", reason)
    return _answer(_DENIED, 403)


__all__ = ["TicketIntrospectionView"]
