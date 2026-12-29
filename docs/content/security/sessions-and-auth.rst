.. _security-sessions-and-auth:

Sessions and authentication
===========================

This page states what next.dj does with the session and the authenticated user, and where the two touch framework code.

.. contents::
   :local:
   :depth: 2

What the framework does not touch
---------------------------------

The framework ships no authenticating backend, no user model, no login view, and no session engine.
``request.user`` arrives from Django's ``AuthenticationMiddleware`` and ``request.session`` from ``SessionMiddleware``, exactly as in a project with no next.dj in it.
The dependency resolver reads both off the request and never constructs either, so a page that annotates ``request: HttpRequest`` sees the same object a plain Django view sees.

Session rotation follows from that.
The framework never calls :func:`django.contrib.auth.login` or :func:`django.contrib.auth.logout`, so the key cycling those two perform against session fixation stays in project code that calls them.
A login rendered through a form action is an ordinary handler calling the ordinary helper.

The framework reads the user itself in the access rule of the page tree and in the action guard.
A ``login_required()`` or ``permission_required()`` that a ``page.py`` declares tests ``request.user.is_authenticated`` and ``user.has_perm`` before the page, its actions, and its zones run, and it redirects an anonymous visitor to ``LOGIN_URL`` with the full path as ``next``, see :ref:`topics-permissions-tree`.
The same declaration in a ``component.py`` hides the component from a refused user, which renders it as an empty string with no redirect.
``NEXT_FRAMEWORK["LOGIN_REQUIRED"]`` or a listed ``LoginRequiredMiddleware`` asks the same login of every page, action, and zone that declares nothing, see :ref:`topics-access-default-login`.
``Meta.login_required`` and ``Meta.permission_required`` test ``request.user.is_authenticated`` and ``user.has_perms`` before any POST data reaches a handler, and an anonymous caller is sent to ``LOGIN_URL`` with the validated origin path as ``next``, see :ref:`topics-forms-actions-guards`.
Without the client runtime that answer is a 302, and under the runtime it is a ``visit`` marked ``refused``, see :doc:`/content/ref/partial-protocol`.
``manage.py check`` reports :checkcode:`next.forms.W008` when an action declares ``permission_required`` while ``django.contrib.auth`` is out of ``INSTALLED_APPS``, because the guard cannot resolve a permission without it.

Beyond those checks the framework runs project code that reads the user on its behalf.
A submission is authorized by the page its origin names and by the page that owns the action, which means the access rule and the guard steps of each run on the POST and whatever identity check they perform decides the answer, see :doc:`/content/topics/pages`.
The dynamic ``check_permissions`` and ``has_object_permission`` hooks read the user the same way, from application code the dispatcher calls.
A permission registered in a ``permissions.py`` runs its predicate on the user and the bound row, through ``ObjectPermissionBackend`` in ``AUTHENTICATION_BACKENDS``, see :doc:`/content/topics/permissions`.

Intercepting routes
-------------------

An intercepting page serves a zone of its target page under one rule, the rule of the target joined with the chain of its own file, so every requirement of the target holds in the modal.
A denial is the response, with no fallback to the target.
A form or an action posted from the modal meets the same rule before its handler runs, and a denial there writes nothing.
An action guard protects a mutation on top of that rule.
Zone names are public markup, so the rule is the protection and the name is not.
The target decides the default login, so an intercept that declares nothing over a public target stays public, see :ref:`topics-access-intercepts`.

Where the framework writes to the session
-----------------------------------------

The multi-step ``FormWizard`` and the WebSocket ticket negotiation of realtime streams write to the session.
The posted data of each step another step follows is persisted between requests so the flow can span several POSTs, and the store is a ``FormWizardBackend`` chosen through ``FORM_WIZARD_BACKEND``.
The last step is never persisted, so what it collects stays inside the request that submits it.
The dispatcher validates every step again from that data before ``done``, so a stored step never reaches ``done`` without passing its form.

The bundled ``SessionFormWizardBackend`` writes one ``_next_wizard`` key into ``request.session``, a table of the visitor's drafts by storage id, capped at ``MAX_DRAFTS`` and pruned of drafts older than ``SESSION_COOKIE_AGE`` on every write.
The bundled ``CacheFormWizardBackend`` writes the same table to the Django cache instead, under ``next.wizard.`` and the SHA-256 digest of the session key, so a reader of the cache learns no session key.
It creates a session for a visitor without one, so it depends on the session even though the bytes live elsewhere.
Each needs ``django.contrib.sessions`` installed, and ``manage.py check`` reports :checkcode:`next.forms.W004` when a wizard is registered without it.

Consequences follow for a wizard that collects anything sensitive.
Partially entered data sits in the store from the first step until the flow finishes, so it outlives the request that entered it and inherits the retention of whatever store holds it, the session cookie or table for one backend and the cache timeout for the other.
The dispatcher clears the draft once ``done`` returns and its transaction commits, and a flow the visitor abandons is cleared by session or cache expiry alone, so set ``SESSION_COOKIE_AGE`` or the cache ``TIMEOUT`` to a window the data deserves.

A cookie-backed session engine is the sharpest edge here, because a signed cookie session carries every step's posted data to the browser and back on every request.
Use a server-side engine for a wizard that gathers data the visitor should not hold, see :doc:`/content/topics/forms/wizard-backend`.

A WebSocket ticket negotiation under the default ``SessionBinding`` creates a session for a visitor without a live one and sets its cookie.
``SessionBinding.issue`` calls ``session.create()`` for that visitor, so anonymous traffic that negotiates a socket on a stream page adds session rows to the store.
``SignedCookieBinding`` stores nothing on the server and sets a signed ``next_visitor`` cookie instead, see :ref:`topics-realtime-signed-cookie` and the session paragraph of :doc:`/content/topics/realtime`.

Where the CSRF token ends up in HTML
------------------------------------

On a page no shared cache may keep, the token reaches the HTML twice.
Every ``{% form %}`` block emits the standard ``<input type="hidden" name="csrfmiddlewaretoken">``, and the page's inline ``Next._init`` payload carries a ``$csrf`` entry holding the header name and the token, which is how the client runtime signs an unsafe request without touching the cookie.
A page whose ``cache`` lets a CDN keep it defers the token under ``CSRF_DELIVERY="auto"``, so its forms carry no hidden input and ``$csrf`` holds the URL of ``/_next/csrf/`` in place of the token, see :doc:`/content/topics/caching`.

Wherever the token lands in the document, any script running on the page can read it.
``CSRF_COOKIE_HTTPONLY`` therefore protects the cookie against theft by something outside the page, and it does not put the token out of reach of page scripts, see :doc:`csrf-and-forms` for the full cookie discussion.
A page under XSS has already lost the token whatever that flag says, which is the reason the XSS entry in :doc:`overview` ranks above this one.

Settings a deployment sets
--------------------------

Every one of these is a stock Django setting, and ``manage.py check --deploy`` reports the unsafe values.

- ``SESSION_COOKIE_SECURE = True`` sends the session cookie over HTTPS only.
- ``SESSION_COOKIE_HTTPONLY = True`` keeps the session cookie out of reach of page scripts, and it is the Django default.
- ``SESSION_COOKIE_SAMESITE`` decides whether a cross-site navigation carries the session, with ``"Lax"`` as the Django default and ``"Strict"`` as the tighter option.
- ``SESSION_COOKIE_AGE`` and ``SESSION_EXPIRE_AT_BROWSER_CLOSE`` bound how long a session and any wizard draft inside it survive.
- ``SESSION_ENGINE`` selects where the session lives, and a wizard argues for a server-side engine as described above.
- ``LOGIN_URL`` is where a guarded page or action redirects an anonymous caller, so it points at a real view, and under the default login that view is public.

See Django's :doc:`session documentation <django:topics/http/sessions>` for the engines and :doc:`its deployment checklist <django:howto/deployment/checklist>` for the values a production run expects.

See also
--------

.. seealso::

   :doc:`csrf-and-forms` for the token flow and the cookie flags.
   :doc:`/content/topics/forms/wizard-backend` for the draft-persistence contract.
   :doc:`/content/howto/require-login-on-pages` for a project-wide login requirement.
   :doc:`actions` for the rule a form action answers to.
   :doc:`overview` for the broader security picture.
