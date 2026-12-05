"""Check codes of the transactions area."""

from typing import Final

from next.checks import CheckCode


E_TRANSACTION_DECLARES_NOTHING: Final = CheckCode("next.transactions.E001")
"""A `page.transaction()` call or an action `atomic` value declares no transaction.

The call sits outside a `page.py`, or an `@action(atomic=...)` or a form `Meta.atomic`
is none of `True`, `False`, `'writes'`, `None` or an `AtomicOverride` of those. Such an
action follows the method rule of `TRANSACTIONS` until the value is fixed. A misshapen
`atomic` or `aliases` of `page.transaction()` raises `ImproperlyConfigured`, and a call
inside a function raises `DeclarationOutsideModuleError` when the module runs.
"""

W_ATOMIC_REQUESTS_IGNORED: Final = CheckCode("next.transactions.W001")
"""A database alias sets `ATOMIC_REQUESTS` while `TRANSACTIONS` overrides the choice.

`NEXT_FRAMEWORK['TRANSACTIONS']` sets `SAFE` or `UNSAFE` to anything but `"auto"`, or
sets `RULE`. Page views, zone requests, and form action dispatch are marked with
`non_atomic_requests` and open the transactions that choice asks for, while plain Django
views keep `ATOMIC_REQUESTS`. Leaving `SAFE` and `UNSAFE` at `"auto"` and `RULE` at
`None` clears it, or list the code in `SILENCED_SYSTEM_CHECKS` if the choice is meant.
"""

W_ALIAS_UNDECLARED: Final = CheckCode("next.transactions.W002")
"""`TRANSACTIONS['ALIASES']` names an alias `DATABASES` does not declare.

The setting is `NEXT_FRAMEWORK['TRANSACTIONS']['ALIASES']`. The transaction rule skips
such an alias, so next.dj views open no transaction on it.
"""

__all__ = [
    "E_TRANSACTION_DECLARES_NOTHING",
    "W_ALIAS_UNDECLARED",
    "W_ATOMIC_REQUESTS_IGNORED",
]
