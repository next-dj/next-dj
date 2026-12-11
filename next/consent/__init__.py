"""The consent a visitor gives per category, read on the server and sent to the runtime.

It provides the mechanism, not compliance, and denies all but `necessary` by default.
"""

from . import checks, signals
from .backends import ConsentBackend, CookieConsentBackend
from .manager import consent_categories, get_consent
from .markers import NECESSARY, UNDECIDED, Consent
from .providers import ConsentProvider


__all__ = [
    "NECESSARY",
    "UNDECIDED",
    "Consent",
    "ConsentBackend",
    "ConsentProvider",
    "CookieConsentBackend",
    "checks",
    "consent_categories",
    "get_consent",
    "signals",
]
