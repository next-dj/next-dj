"""Check codes of the consent area."""

from typing import Final

from next.checks import CheckCode


E_CONSENT_CATEGORIES_INVALID: Final = CheckCode("next.consent.E001")
"""`CONSENT["CATEGORIES"]` is no list of names or lacks `necessary`.

While it fires, `next.scripts.E005` stays silent, since the list is fixed first.
"""

E_CONSENT_BACKEND_INVALID: Final = CheckCode("next.consent.E002")
"""`CONSENT["BACKEND"]` does not import or is no `ConsentBackend` subclass.

Pages still render with every visitor undecided and every category but `necessary`
denied. Name a subclass by dotted path, or remove `BACKEND` to read the runtime cookie.
"""

E_CONSENT_SERVER_RENDER_INVALID: Final = CheckCode("next.consent.E003")
"""`CONSENT["SERVER_RENDER"]` is outside `"auto"`, `True`, and `False`."""

E_CONSENT_CATEGORY_NAME_UNSAFE: Final = CheckCode("next.consent.E004")
"""A `CONSENT["CATEGORIES"]` name holds a character the consent cookie cannot carry.

The allowed characters are letters, digits, `_`, `-`, and `.`, because the consent
cookie `2:<a>|<b>:<seconds>` carries nothing else.
"""

E_CONSENT_SAMESITE_INVALID: Final = CheckCode("next.consent.E005")
"""The consent cookie `samesite` option is not `"Lax"`, `"Strict"`, or `"None"`.

Any letter case is accepted. The browser ignores another value and the cookie takes its
default policy. Only a `CookieConsentBackend` or a subclass of it is checked.
"""

E_CONSENT_MAX_AGE_INVALID: Final = CheckCode("next.consent.E006")
"""The consent cookie's `max_age` option is not a positive int.

A value that is not an int is replaced by the default age, and zero or less makes the
browser drop the cookie at once, so the choice is not kept.
"""

W_CONSENT_COOKIE_NOT_SECURE: Final = CheckCode("next.consent.W001")
"""The consent cookie's `secure` option is `False` while `SESSION_COOKIE_SECURE` is on.

The check carries `deploy=True`.
"""

W_CONSENT_SAMESITE_NONE_NOT_SECURE: Final = CheckCode("next.consent.W002")
"""The consent cookie `samesite` option is `"None"` while `secure` is not `True`.

A browser rejects the cookie on a page that is not served over https.
"""

__all__ = [
    "E_CONSENT_BACKEND_INVALID",
    "E_CONSENT_CATEGORIES_INVALID",
    "E_CONSENT_CATEGORY_NAME_UNSAFE",
    "E_CONSENT_MAX_AGE_INVALID",
    "E_CONSENT_SAMESITE_INVALID",
    "E_CONSENT_SERVER_RENDER_INVALID",
    "W_CONSENT_COOKIE_NOT_SECURE",
    "W_CONSENT_SAMESITE_NONE_NOT_SECURE",
]
