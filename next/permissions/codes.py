"""Check codes of the permissions area."""

from typing import Final

from next.checks import CheckCode


E_PERMISSIONS_PREDICATE_SIGNATURE: Final = CheckCode("next.permissions.E001")
"""A registered permission is checked by a callable the predicate cannot call.

The callable takes `*args`, requires a keyword-only parameter, takes more than two
positional parameters, or has no signature Python can read. The message names the
permission, the callable, and the reason, and the hint restates the rule, `()`,
`(user)`, or `(user, obj)` with `**kwargs` allowed.
"""

E_PERMISSIONS_BACKEND_MISSING: Final = CheckCode("next.permissions.E002")
"""Object permissions are registered but no `ObjectPermissionBackend` is listed.

`AUTHENTICATION_BACKENDS` lists no `ObjectPermissionBackend` or subclass of it, so
`user.has_perm()` never consults their predicates. The message names
`"next.permissions.ObjectPermissionBackend"` to add next to `ModelBackend`, and the hint
names the `backend` argument `login()` needs once two backends are listed.
"""

W_PERMISSIONS_UNKNOWN_NAME: Final = CheckCode("next.permissions.W001")
"""A guard names a permission that no model defines and no `add_perm()` registers.

The name is written in the guard of a form action, as a literal of a `{% has_perm %}` in
a composed page or a component template, or in a `permission_required()` of a `page.py`
or a `component.py`, so every user but a superuser is refused it. One message per name
and place, which the message names, the first page reaching a `{% has_perm %}` name or
else its component template, and a name a variable carries is not read. A
`{% has_perm %}` name and a declared name are judged in every project, while the guard
of a form or an `@action` is judged only in a project that declares access, as for
`next.forms.W018`. A permission django-rules registers counts as known while
`rules.permissions.ObjectPermissionBackend` is listed in `AUTHENTICATION_BACKENDS`.
Silent while `django.contrib.auth` is not installed, which `next.forms.W008` reports for
a form action. A model permission counts as known when a model class declares it,
through `default_permissions` or `Meta.permissions`, so a `Permission` row created only
by a data migration or through the admin draws the warning, and declaring it in
`Meta.permissions` or listing the code in `SILENCED_SYSTEM_CHECKS` quiets it.
"""

W_PERMISSIONS_LOGIN_REQUIRED_OFF_MIDDLEWARE: Final = CheckCode("next.permissions.W002")
"""`LOGIN_REQUIRED` is `False` while `LoginRequiredMiddleware` is installed.

`NEXT_FRAMEWORK["LOGIN_REQUIRED"]` is set to `False` while `LoginRequiredMiddleware` or
a subclass sits in `MIDDLEWARE`, which asks the login anyway, so the setting turns
nothing off. Leaving the key out beside the middleware draws no warning.
"""

W_PERMISSIONS_LOGIN_REQUIRED_WITHOUT_AUTH: Final = CheckCode("next.permissions.W003")
"""`LOGIN_REQUIRED` is `True` but no request can carry a signed-in user.

`LOGIN_REQUIRED` is `True` while `django.contrib.auth` is not installed or `MIDDLEWARE`
lists no `AuthenticationMiddleware` or a subclass. No request carries a signed-in user,
so every page and action that declares no access sends each visitor to the login.
"""

__all__ = [
    "E_PERMISSIONS_BACKEND_MISSING",
    "E_PERMISSIONS_PREDICATE_SIGNATURE",
    "W_PERMISSIONS_LOGIN_REQUIRED_OFF_MIDDLEWARE",
    "W_PERMISSIONS_LOGIN_REQUIRED_WITHOUT_AUTH",
    "W_PERMISSIONS_UNKNOWN_NAME",
]
