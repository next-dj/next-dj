"""Where the client puts a boundary token and where the server reads it from.

The client runtime knows these places alone, so `CARRIER` names one of them.
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import ClassVar, Final, override

from django.http import HttpRequest

from next.partial.headers import BOUNDARY
from next.utils import request_header
from next.wire import PLACE_BODY, PLACE_HEADER


FIELD: Final = "_nb"
"""The form field the `body` carrier holds a token in."""


@dataclass(frozen=True, slots=True)
class CarrierPlace:
    """How a carrier tells the client where a token goes, `place` and `name`."""

    place: str
    name: str

    @property
    def attribute(self) -> str:
        """Return the value of the wrapper attribute that names the carrier."""
        return f"{self.place}:{self.name}"

    def as_dict(self) -> dict[str, str]:
        """Return the descriptor as the mapping a JSON payload carries."""
        return {"place": self.place, "name": self.name}


class TokenCarrier(ABC):
    """Read a token from a request and describe its place to the client."""

    place: ClassVar[str]
    name: ClassVar[str]
    methods: ClassVar[tuple[str, ...]] = ("GET", "HEAD")
    """The methods a reload carrying the token in this place is sent with."""

    @abstractmethod
    def extract(self, request: HttpRequest) -> str | None:
        """Return the token the request carries, `None` when it carries none."""

    def describe(self) -> CarrierPlace:
        """Return the descriptor the wrapper markup carries."""
        return CarrierPlace(self.place, self.name)


class HeaderCarrier(TokenCarrier):
    """Carry the token in `X-Next-Boundary`, off access logs and `Referer`."""

    place = PLACE_HEADER
    name = BOUNDARY

    @override
    def extract(self, request: HttpRequest) -> str | None:
        return request_header(request, self.name) or None


class BodyCarrier(TokenCarrier):
    """Carry the token in the `_nb` field of a form body, which has no size limit."""

    place = PLACE_BODY
    name = FIELD
    methods = ("GET", "HEAD", "POST")

    @override
    def extract(self, request: HttpRequest) -> str | None:
        """Return the field, one sent twice joined by a comma no token parses with."""
        values = request.POST.getlist(self.name)
        return ",".join(values) if values else None


CARRIERS: Final[dict[str, TokenCarrier]] = {
    carrier.place: carrier for carrier in (HeaderCarrier(), BodyCarrier())
}
"""The carriers `TOKENS["OPTIONS"]["CARRIER"]` names, by the place they use."""


__all__ = [
    "CARRIERS",
    "FIELD",
    "BodyCarrier",
    "CarrierPlace",
    "HeaderCarrier",
    "TokenCarrier",
]
