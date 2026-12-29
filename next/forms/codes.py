"""Check codes of the forms area."""

from typing import Final

from next.checks import CheckCode


E_FORMS_ACTION_NAME_COLLISION: Final = CheckCode("next.forms.E001")
"""A form action name is registered by more than one handler.

Handlers differ by file and qualname, so one file under two module names counts once.
"""

E_FORMS_BACKEND_WRONG_BASE: Final = CheckCode("next.forms.E003")
"""A form action backend class does not subclass `FormActionBackend`."""

E_FORMS_SHARED_ACTION_COLLISION: Final = CheckCode("next.forms.E004")
"""One shared action name is declared in two different modules.

Bare names resolve to the module imported first. Rename a class or set `Meta.scope`.
"""

E_FORMS_META_SCOPE_INVALID: Final = CheckCode("next.forms.E005")
"""A form class `Meta.scope` is set to a value other than `"page"` or `"shared"`.

The `@action` `scope` keyword carries `next.forms.E019`.
"""

E_FORMS_INSTANCE_FROM_URL_UNKNOWN_FIELD: Final = CheckCode("next.forms.E006")
"""`Meta.instance_from_url` names a field the model does not have."""

E_FORMS_INSTANCE_FROM_URL_NOT_MODEL_FORM: Final = CheckCode("next.forms.E007")
"""`Meta.instance_from_url` is set on a class that is not a `ModelForm` subclass."""

E_FORMS_WIZARD_NO_STEPS: Final = CheckCode("next.forms.E008")
"""A `FormWizard` declares no `Meta.steps` or an empty list."""

E_FORMS_WIZARD_BACKEND_NOT_DICT: Final = CheckCode("next.forms.E009")
"""`FORM_WIZARD_BACKEND` is not a dict, so the key names no backend at all.

The shape of the entry itself carries `next.forms.E016` to `next.forms.E018`.
"""

E_FORMS_ACTION_ON_CLASS: Final = CheckCode("next.forms.E011")
"""`@action` was applied to a class instead of a function."""

E_FORMS_WIZARD_URL_PARAM_MISSING: Final = CheckCode("next.forms.E012")
"""A page-scoped `FormWizard` is declared on a page whose route has no `[url_param]`.

The route lacks the `[url_param]` segment, so the wizard never leaves its first step.
"""

E_FORMS_BACKEND_ENTRY_NOT_DICT: Final = CheckCode("next.forms.E013")
"""A `FORM_ACTION_BACKENDS` entry is not a dict."""

E_FORMS_BACKEND_NOT_STRING: Final = CheckCode("next.forms.E014")
"""A `FORM_ACTION_BACKENDS` entry names no `BACKEND` or a non-string one."""

E_FORMS_BACKEND_NOT_IMPORTABLE: Final = CheckCode("next.forms.E015")
"""A `FORM_ACTION_BACKENDS` entry names a `BACKEND` path that cannot be imported."""

E_FORMS_WIZARD_BACKEND_NOT_STRING: Final = CheckCode("next.forms.E016")
"""`FORM_WIZARD_BACKEND` names no `BACKEND`, or names one that is not a string."""

E_FORMS_WIZARD_BACKEND_NOT_IMPORTABLE: Final = CheckCode("next.forms.E017")
"""The `FORM_WIZARD_BACKEND` `BACKEND` path cannot be imported."""

E_FORMS_WIZARD_BACKEND_WRONG_BASE: Final = CheckCode("next.forms.E018")
"""`FORM_WIZARD_BACKEND['BACKEND']` imports into no `FormWizardBackend` subclass."""

E_FORMS_ACTION_SCOPE_INVALID: Final = CheckCode("next.forms.E019")
"""An `@action` declares a `scope` keyword other than `"page"` or `"shared"`.

It carries its own code rather than sharing `next.forms.E005` with `Meta.scope`, so
silencing one spelling never silences the other.
"""

E_FORMS_ANCHOR_FILES_NOT_STRINGS: Final = CheckCode("next.forms.E020")
"""`FORM_ANCHOR_FILES` is a list holding something other than a string."""

E_FORMS_COMPONENT_ACTION_OBJECT_PERMISSION: Final = CheckCode("next.forms.E021")
"""A component with an object permission registers an `@action`.

A `component.py` declares `component.permission_required(perm, obj="name")` and
registers an `@action`, and an action POST renders no component, so the context is never
there and the action refuses every user, a superuser included. The message names the
contexts and the actions, and the hint asks for the object check in the form the action
binds, through `has_object_permission()` or a `Meta` `permission_required` on a
permission `add_perm()` registers, or for the actions in the `page.py` of the page.
"""

E_FORMS_DECLARATION_WITHOUT_PAGE: Final = CheckCode("next.forms.E022")
"""A `page.py` with no body source declares access that guards nothing.

It declares `login_required()`, `permission_required()`, or `public()` without
`inherit=True`, and no action of its directory answers to its rule. The file routes no
URL, and only its own page and the actions declared in it or in a file beside it would
answer to such a declaration, so it protects nothing. A directory with such an action
passes, since the declaration guards that action. The hint asks for `inherit=True` to
guard the pages below, or for a `render` function, a `template` attribute, or a
`template.djx` to make the file a routed page.
"""

E_FORMS_TRANSPORT_INVALID: Final = CheckCode("next.forms.E023")
"""An `@action` or a form `Meta` declares a `transport` other than `"http"` or `"any"`.

The action is registered for HTTP alone until the value is fixed.
"""

E_FORMS_SHAPER_INVALID: Final = CheckCode("next.forms.E024")
"""The `OPTIONS["SHAPER"]` of a loaded form action backend is unusable.

It names a path that does not import, a class that cannot be built without arguments, or
one whose instances lack `shape()`, `partial()`, `validating()` or `validate()`, or a
backend's own `shaper` answers with no such object. A path that cannot be resolved
raises the same message as `ImproperlyConfigured` on every form POST as well.
"""

E_FORMS_RENDER_INVALID_PAGE_NO_UID: Final = CheckCode("next.forms.E025")
"""A loaded form action backend overrides `render_invalid_page` without a `uid` keyword.

The dispatch passes `uid` by keyword on every re-render, so an override that declares
neither a `uid` parameter nor `**kwargs` raises `TypeError` on each invalid submission.
"""

E_FORMS_INSTANCE_FROM_URL_UNSCOPED: Final = CheckCode("next.forms.E026")
"""A `Meta.instance_from_url` lookup lacks a `visible_to` or a registered `scope`.

The row loads through `visible_to(scope)` as a `DObject` does and refuses without either
half. A lookup open on purpose defines a `visible_to(scope)` that returns every row.
"""

E_FORMS_ACTION_UNKNOWN: Final = CheckCode("next.forms.E027")
"""A `{% form %}` names by a literal an action that no registered action answers.

A page template outside a component body resolves the name from its page or the page it
intercepts, any other passes once a scope registers it. A variable name is not judged.
"""

E_FORMS_BACKENDS_NOT_A_SEQUENCE: Final = CheckCode("next.forms.E028")
"""`FORM_ACTION_BACKENDS` is not a list or a tuple, so no entry can be read.

The entry shapes carry `next.forms.E013` to `next.forms.E015` and `next.forms.E003`.
"""

E_FORMS_ANCHOR_FILES_NOT_A_SEQUENCE: Final = CheckCode("next.forms.E029")
"""`FORM_ANCHOR_FILES` is neither `None`, a list nor a tuple.

A set is refused, not dropped by the merge. A non-string entry is `next.forms.E020`.
"""

W_FORMS_OUTSIDE_BASE_DIR: Final = CheckCode("next.forms.W001")
"""A form class is declared in a file outside `BASE_DIR`.

It will not be registered automatically.
"""

W_FORMS_WIDGET_COMPONENT_UNREGISTERED: Final = CheckCode("next.forms.W002")
"""A `ComponentWidget` names a component that does not resolve.

The search runs from the page of a page action or of its wizard. A shared action, a form
of a `component.py` and an abstract form render on any page, so for them the component
is missing only when nothing registered its name anywhere.
"""

W_FORMS_WIDGET_FIELD_TYPE: Final = CheckCode("next.forms.W003")
"""A component widget does not bind the kind of value its field takes.

A file field takes a file widget, a multiple choice field a widget of many values, and a
text, choice or `NullBooleanField` a widget of one value. A `BooleanField` takes a
checkbox or one choice, and a `MultiValueField` no component widget. The check reads the
forms of actions, the steps in `Meta.steps` and abstract forms. It skips a widget whose
`value_from_datadict` comes from outside Django and next.dj, since that widget answers
for its own binding, and on a `BooleanField` one with its own `field_context` as well.
"""

W_FORMS_WIZARD_SESSIONS_MISSING: Final = CheckCode("next.forms.W004")
"""Wizards are registered but `django.contrib.sessions` is not installed.

The configured wizard backend needs Django sessions to store steps.
"""

W_FORMS_WIZARD_STEP_IS_ACTION: Final = CheckCode("next.forms.W005")
"""A static `Meta.steps` form class is registered as a standalone form action."""

W_FORMS_PERMISSION_WITHOUT_AUTH: Final = CheckCode("next.forms.W008")
"""An action declares `permission_required` without `django.contrib.auth` installed."""

W_FORMS_SUCCESS_MESSAGE_WITHOUT_MESSAGES: Final = CheckCode("next.forms.W009")
"""A form action declares `Meta.success_message` without the messages framework.

The messages framework is not fully installed, so a valid POST raises `MessageFailure`.
"""

W_FORMS_CSRF_EAGER_SHARED_PAGE: Final = CheckCode("next.forms.W010")
"""A page a CDN may hold renders a `{% form %}` or the runtime under eager CSRF.

`CSRF_DELIVERY` is `"eager"`, so every response sets the CSRF cookie and is sent with
`Cache-Control: private`, which keeps the page out of the shared cache.
"""

W_FORMS_CSRF_FIELD_DEFERRED: Final = CheckCode("next.forms.W011")
"""A cacheable or lazy page renders a `{% form %}` without a CSRF field.

The page is one a shared cache may hold, or any page under `CSRF_DELIVERY="lazy"`, so a
browser without JavaScript gets 403 on submit. A form naming by a literal an action that
declares `requires_runtime` does not count, while one naming its action through a
variable or naming no registered action still does.
"""

W_FORMS_EMPTY_BRANCH: Final = CheckCode("next.forms.W012")
"""A directory of a routed page tree holds no page and no action at any depth.

The message names what it holds in vain, a `page.py` whose `inherit=True` access guards
no page, or opens none for a `public(inherit=True)`, or whose `inherit_context=True`
context reaches no page, else a `layout.djx` that wraps no page, else nothing that
routes. A page is a `page.py` with a body, a broken one, or a lone `template.djx`, and a
private `_name/` directory or the `COMPONENTS_DIR` folder is neither content nor a
branch of its own. A directory with no visible file outside `__pycache__` at any depth
counts as absent, so what a removed page leaves draws no warning. One message names the
outermost such directory, the tree root when no page sits in the whole tree, unless the
root holds the `layout.djx` of a `DIRS` tree, which wraps the pages of every tree. A
branch holding a file or a directory that `next.pages.E003`, `next.pages.E005`,
`next.pages.E006`, or `next.forms.E022` already reports is left to that error and draws
no warning here.
"""

W_FORMS_TUNNELED_COOKIE_MESSAGES: Final = CheckCode("next.forms.W014")
"""A form action admits `transport="any"` while messages are kept in a cookie.

`MESSAGE_STORAGE` is `CookieStorage`, the default `FallbackStorage`, or a subclass of
either. A message flashed over the WebSocket tunnel sets a cookie the socket cannot
deliver, so the reply turns into `http_only` after the action ran. It runs only with
`django.contrib.messages` in `INSTALLED_APPS`. Setting `MESSAGE_STORAGE` to
`django.contrib.messages.storage.session.SessionStorage` clears it.
"""

W_FORMS_WIZARD_FIELD_COLLISION: Final = CheckCode("next.forms.W017")
"""Two static wizard steps declare the same field name.

`get_all_cleaned_data()` keeps only the last value. A field the wizard names in
`Meta.shared_fields` is shared on purpose and draws no warning.
"""

W_FORMS_ACTION_ACCESS_UNDECLARED: Final = CheckCode("next.forms.W018")
"""A page tree file declares actions that no access declaration covers.

The file is a `page.py` or another file of a page tree. No declaration of its page, no
`inherit=True` declaration of a `page.py` above it, no `Meta` guard, and no default
login guard covers them, so anyone may post to them. An action declared outside every
page tree is `next.forms.W019`. Silent while the default login is on, through
`NEXT_FRAMEWORK["LOGIN_REQUIRED"]` or a listed `LoginRequiredMiddleware`, and silent
until the project declares access. A project declares access once it holds a
`login_required()`, `permission_required()`, or `public()` in a `page.py` or a
`component.py`, or a permission registered through `add_perm`. A `public()` is such a
declaration and states that the actions under it are open on purpose, as `public` on one
action states for that action, so they draw no warning here.
"""

W_FORMS_OUTSIDE_ACTION_UNDECLARED: Final = CheckCode("next.forms.W019")
"""A file outside every page tree declares actions that state no access.

No page rule covers such a file, and neither a guard, `login_required` or
`permission_required` on the form `Meta` or the `@action`, nor `public` there, nor a
`component.login_required()` or `component.permission_required()` states who may post,
so dispatch refuses every POST with a 403 and announces it through `form_access_denied`.
It fires whatever the project declares, the default login included. The heir of an
abstract base that registers itself is such an action as well, and a form used only in
a view of its own sets `Meta.abstract = True`.
"""

E_FORMS_ACTION_ROUTE_CSRF_EXEMPT: Final = CheckCode("next.forms.E030")
"""A form action backend serves a route that no CSRF check guards.

The view of a route `generate_urls()` returns carries `csrf_exempt`, or it neither
enforces CSRF itself, as the view `csrf_enforced` wraps does, nor sits behind
`django.middleware.csrf.CsrfViewMiddleware` in `MIDDLEWARE`. A cross-site page could
then post to the action on behalf of a signed-in visitor.
"""

E_FORMS_CACHE_MISSING: Final = CheckCode("next.forms.E031")
"""A `CACHE_ALIAS` of the forms names an alias `CACHES` does not configure.

The `OPTIONS` of `FORM_RUN_BACKEND` are read when it names `CacheFormRunBackend` or a
subclass, and those of `FORM_WIZARD_BACKEND` when it names `CacheFormWizardBackend` or a
subclass. With the first every submitted form and every last step of a wizard raises
`InvalidCacheBackendError`. With the second every submitted step of a wizard raises it,
and so does a wizard page of a visitor with a session.
"""

E_FORMS_PAGE_OUTSIDE_PROTOCOL: Final = CheckCode("next.forms.E032")
"""A page outside the protocol owns a form action or renders a `{% form %}`.

`page.protocol(enabled=False)` of the page or of the nearest `page.py` above it that
calls `page.protocol()` applies. Dispatch takes the address of such a page for no
origin, so every POST its form sends answers 400 and the action never runs. The page
owns each page-scoped action its directory declares, since only its own form names one,
and a shared action is not counted. A `{% form %}` counts in the page template and in
every layout around it, and one inside a component template is not found. A page with a
`render()` is judged by its actions alone, as it may answer without a layout. Moving the
form and its action to a page in the protocol clears it, and so does cutting the layout
away with `{% layout root %}` or a `page.protocol(enabled=True)` of the page.
"""

E_FORMS_WIZARD_STEP_IS_FORMSET: Final = CheckCode("next.forms.E033")
"""A static `Meta.steps` entry of a `FormWizard` is a formset class.

A wizard merges the cleaned data of its steps as dicts and a formset cleans a list, so
the step fails once it validates. Only `Meta.steps` is read, never what `get_steps`
returns. Serve the formset as an action of its own, or build it inside the step form.
"""

E_FORMS_RUN_BACKEND_NOT_DICT: Final = CheckCode("next.forms.E037")
"""`FORM_RUN_BACKEND` is not a dict, so the key names no backend at all.

The shape of the entry itself carries `next.forms.E038` to `next.forms.E040`.
"""

E_FORMS_RUN_BACKEND_NOT_STRING: Final = CheckCode("next.forms.E038")
"""`FORM_RUN_BACKEND` names no `BACKEND`, or names one that is not a string."""

E_FORMS_RUN_BACKEND_NOT_IMPORTABLE: Final = CheckCode("next.forms.E039")
"""The `FORM_RUN_BACKEND` `BACKEND` path cannot be imported."""

E_FORMS_RUN_BACKEND_WRONG_BASE: Final = CheckCode("next.forms.E040")
"""`FORM_RUN_BACKEND['BACKEND']` imports into no `FormRunBackend` subclass."""

E_FORMS_BACKEND_NOT_BUILT: Final = CheckCode("next.forms.E041")
"""`FORM_RUN_BACKEND` or `FORM_WIZARD_BACKEND` names a class that builds no backend.

The class leaves an abstract method open, or its constructor raises for the entry as the
settings hold it. The check builds the backend as the first request does, so the message
carries the methods or the exception. A bundled backend reports a misfit of its
`OPTIONS` as `next.conf.E005` instead.
"""

W_FORMS_CACHE_DUMMY: Final = CheckCode("next.forms.W020")
"""A `CACHE_ALIAS` of the forms names a `DummyCache`, which keeps nothing.

The `OPTIONS` of `FORM_RUN_BACKEND` are read when it names `CacheFormRunBackend` or a
subclass, and those of `FORM_WIZARD_BACKEND` when it names `CacheFormWizardBackend` or a
subclass. With the first a form submitted twice runs its action twice and a wizard can
finish twice. With the second a wizard of several steps never reaches `done`.
"""

W_FORMS_WIZARD_STORED_STEP_FILE_FIELD: Final = CheckCode("next.forms.W021")
"""A static `Meta.steps` form before the last declares a `FileField` or `ImageField`.

The draft stores the posted data of every step another step follows and no upload, so
the file never reaches `done`. The last step is never stored, and `done` receives its
uploads through its `form`. Only `Meta.steps` is read, never what `get_steps` returns.
"""

W_FORMS_CACHE_NOT_SHARED: Final = CheckCode("next.forms.W024")
"""A `CACHE_ALIAS` of the forms names a cache that can hand one claim to two requests.

The cache is a `LocMemCache`, which lives inside one process, or a `FileBasedCache`,
whose `add` looks for a key and then writes it. The `OPTIONS` of `FORM_RUN_BACKEND` are
read when it names `CacheFormRunBackend` or a subclass, and those of
`FORM_WIZARD_BACKEND` when it names `CacheFormWizardBackend` or a subclass. With several
workers a form submitted twice can run its action twice, a wizard can finish twice, and
a stored step can be missing. The check carries `deploy=True` and needs a registered
action. A Redis, Memcached or database cache clears it, and so does a `FileBasedCache`
subclass with its own `add`. A single process lists it in `SILENCED_SYSTEM_CHECKS`.
"""

W_FORMS_CACHE_SMALL: Final = CheckCode("next.forms.W025")
"""The cache of the form runs keeps no more than 300 entries.

It is a `DatabaseCache`, a `FileBasedCache` or a `LocMemCache` whose `MAX_ENTRIES` is
left at the default of Django or set no higher. Past that count it drops live entries,
the claim of a form among them, so a form submitted twice can run its action twice. The
`OPTIONS` of `FORM_RUN_BACKEND` are read when it names `CacheFormRunBackend` or a
subclass. The check carries `deploy=True` and needs a registered action. A larger
`MAX_ENTRIES` clears it, and so does Redis or Memcached.
"""

__all__ = [
    "E_FORMS_ACTION_NAME_COLLISION",
    "E_FORMS_ACTION_ON_CLASS",
    "E_FORMS_ACTION_ROUTE_CSRF_EXEMPT",
    "E_FORMS_ACTION_SCOPE_INVALID",
    "E_FORMS_ACTION_UNKNOWN",
    "E_FORMS_ANCHOR_FILES_NOT_A_SEQUENCE",
    "E_FORMS_ANCHOR_FILES_NOT_STRINGS",
    "E_FORMS_BACKENDS_NOT_A_SEQUENCE",
    "E_FORMS_BACKEND_ENTRY_NOT_DICT",
    "E_FORMS_BACKEND_NOT_BUILT",
    "E_FORMS_BACKEND_NOT_IMPORTABLE",
    "E_FORMS_BACKEND_NOT_STRING",
    "E_FORMS_BACKEND_WRONG_BASE",
    "E_FORMS_CACHE_MISSING",
    "E_FORMS_COMPONENT_ACTION_OBJECT_PERMISSION",
    "E_FORMS_DECLARATION_WITHOUT_PAGE",
    "E_FORMS_INSTANCE_FROM_URL_NOT_MODEL_FORM",
    "E_FORMS_INSTANCE_FROM_URL_UNKNOWN_FIELD",
    "E_FORMS_INSTANCE_FROM_URL_UNSCOPED",
    "E_FORMS_META_SCOPE_INVALID",
    "E_FORMS_PAGE_OUTSIDE_PROTOCOL",
    "E_FORMS_RENDER_INVALID_PAGE_NO_UID",
    "E_FORMS_RUN_BACKEND_NOT_DICT",
    "E_FORMS_RUN_BACKEND_NOT_IMPORTABLE",
    "E_FORMS_RUN_BACKEND_NOT_STRING",
    "E_FORMS_RUN_BACKEND_WRONG_BASE",
    "E_FORMS_SHAPER_INVALID",
    "E_FORMS_SHARED_ACTION_COLLISION",
    "E_FORMS_TRANSPORT_INVALID",
    "E_FORMS_WIZARD_BACKEND_NOT_DICT",
    "E_FORMS_WIZARD_BACKEND_NOT_IMPORTABLE",
    "E_FORMS_WIZARD_BACKEND_NOT_STRING",
    "E_FORMS_WIZARD_BACKEND_WRONG_BASE",
    "E_FORMS_WIZARD_NO_STEPS",
    "E_FORMS_WIZARD_STEP_IS_FORMSET",
    "E_FORMS_WIZARD_URL_PARAM_MISSING",
    "W_FORMS_ACTION_ACCESS_UNDECLARED",
    "W_FORMS_CACHE_DUMMY",
    "W_FORMS_CACHE_NOT_SHARED",
    "W_FORMS_CACHE_SMALL",
    "W_FORMS_CSRF_EAGER_SHARED_PAGE",
    "W_FORMS_CSRF_FIELD_DEFERRED",
    "W_FORMS_EMPTY_BRANCH",
    "W_FORMS_OUTSIDE_ACTION_UNDECLARED",
    "W_FORMS_OUTSIDE_BASE_DIR",
    "W_FORMS_PERMISSION_WITHOUT_AUTH",
    "W_FORMS_SUCCESS_MESSAGE_WITHOUT_MESSAGES",
    "W_FORMS_TUNNELED_COOKIE_MESSAGES",
    "W_FORMS_WIDGET_COMPONENT_UNREGISTERED",
    "W_FORMS_WIDGET_FIELD_TYPE",
    "W_FORMS_WIZARD_FIELD_COLLISION",
    "W_FORMS_WIZARD_SESSIONS_MISSING",
    "W_FORMS_WIZARD_STEP_IS_ACTION",
    "W_FORMS_WIZARD_STORED_STEP_FILE_FIELD",
]
