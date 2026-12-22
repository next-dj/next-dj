"""The startup wiring of the transaction policy."""

from next.manifest import Manifest

from . import checks, codes
from .lifecycle import TransactionsParticipant


manifest = Manifest(
    "transactions",
    participants=(TransactionsParticipant(),),
    checks=checks,
    codes=codes,
)


__all__ = ["manifest"]
