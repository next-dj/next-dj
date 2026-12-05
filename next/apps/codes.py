"""Check codes of the apps area."""

from typing import Final

from next.checks import CheckCode


W_APPS_DJANGO_TEMPLATES_MISSING: Final = CheckCode("next.apps.W001")
"""No `DjangoTemplates` engine is configured.

The framework `{% %}` tags cannot install.
"""

W_APPS_BUILTIN_TAG_LIBRARY_UNLISTED: Final = CheckCode("next.apps.W002")
"""A tag library under `next.templatetags` is not listed as a builtin.

Its tags never install.
"""

W_APPS_SILENCED_CHECK_UNKNOWN: Final = CheckCode("next.apps.W003")
"""`SILENCED_SYSTEM_CHECKS` lists a `CheckCode` or a `next.` id no check declares.

Django matches an entry to a message id as a string, so the entry silences nothing.
"""

__all__ = [
    "W_APPS_BUILTIN_TAG_LIBRARY_UNLISTED",
    "W_APPS_DJANGO_TEMPLATES_MISSING",
    "W_APPS_SILENCED_CHECK_UNKNOWN",
]
