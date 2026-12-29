.. _security-actions:

Actions are public endpoints
============================

Every form action answers at ``/_next/form/<uid>/``, an address outside the page URL space that any client can POST to, whatever page renders the form.
This page states which rule an action answers to, why the posted origin cannot loosen it, and how ``manage.py check`` points at an action nothing guards.

.. contents::
   :local:
   :depth: 2

.. _security-actions-path-controls:

Path-based controls do not cover actions
----------------------------------------

An access control keyed on the URL path of a page does not reach the actions of that page.
A proxy rule such as an nginx ``location /internal/`` with ``allow`` and ``deny``, an SSO gate in front of a prefix, and a middleware that tests ``request.path.startswith("/backoffice/")`` all fence the pages under the prefix.
The forms on those pages post to ``/_next/form/<uid>/``, where only the declarations of ``page.py`` files and of the action itself decide.
A project that keeps its access in the proxy alone therefore exposes those mutations to every client that reaches the host.

A project closes the gap in one of the ways below.

- It states the access in the ``page.py`` of the section or on the action, so the dispatcher enforces it on every POST.
- It extends the proxy rule to ``/_next/form/`` as well and turns ``NEXT_FRAMEWORK["LOGIN_REQUIRED"]`` on, so the dispatcher still asks a login of every action the proxy lets through.

The owner rule
--------------

An action declared in a file of a page tree answers to the rule of the page in the directory of that file, its owner.
That rule joins the ``inherit=True`` declarations of every ``page.py`` above the directory and every declaration of its own ``page.py``, so an action in a ``page.py`` and an action in a sibling module of the same directory answer to the same rule.
A directory without a ``page.py`` contributes the inherited declarations alone.
A ``public()`` that lifts the requirements above a directory lifts them for its actions too, so an action answers exactly as the page of its directory does, see :ref:`topics-access`.
An action in a ``component.py``, in a page tree or outside every tree, also answers to what that component declares, so it refuses whom the component hides from.

.. code-block:: python
   :caption: notes/pages/notes/page.py

   from next import page

   page.login_required(inherit=True)

.. code-block:: python
   :caption: notes/pages/notes/[int:note]/delete/page.py

   from django.http import HttpResponseRedirect
   from notes.models import Note

   from next import action, context, page
   from next.deps import DObject

   page.permission_required("notes.delete_note", obj=DObject[Note])

   @context("note")
   def note(note: DObject[Note]) -> Note:
       return note

   @action("delete_note")
   def delete_note(note: DObject[Note]) -> HttpResponseRedirect:
       note.delete()
       return HttpResponseRedirect("/notes/")

``delete_note`` needs no guard of its own, because it answers to the login ``notes/page.py`` passes down and to the permission of its page.
The dispatcher runs the checks in the order below, see :ref:`topics-permissions-tree`.

#. The login of the ``Meta`` guard runs first, since it reads no row and no origin.
#. The posted origin is resolved through the URLconf.
#. The rule, the guard steps, and the ``DObject`` rows of the origin page run, an intercepting page that serves the POST standing in for the origin page.
#. The rule, the guard steps, and the ``DObject`` rows of the owner page run.
#. The model permissions of the ``Meta`` guard run next.
#. The ``check_permissions`` hook runs before the form binds.
#. A ``Meta`` permission registered in a ``permissions.py`` and then ``has_object_permission`` run on the bound row, see :ref:`topics-forms-actions-dynamic-guards`.

An anonymous POST is redirected to ``LOGIN_URL`` with the return page as ``next``, the host of the layer for a POST fired inside one and the origin path otherwise, and a broken ``page.py`` over the owner refuses the action as it closes the pages.
A refusal of the rule or of a guard step that raises ``PermissionDenied`` answers 403 and sends ``form_access_denied`` with ``layer="page"`` and ``reason="denied"``, while a response a guard step returns answers the POST and sends no signal.

A POST without the client runtime gets the redirect of a refusal as it is.
A POST the runtime sends gets it as a ``visit`` operation marked ``refused``, with the cookies of the redirect and every header that does not describe its body.
Any other response of a refusal is the same with and without the runtime.
An inline validation that is refused this way answers with no operation, so it tells an anonymous caller nothing about the form and moves no page.

Cross-site posts and repeats
----------------------------

The dispatch view of the bundled backend is wrapped in :func:`~django.views.decorators.csrf.csrf_protect`, so a post without a valid CSRF token is refused even in a project whose ``MIDDLEWARE`` drops ``CsrfViewMiddleware``.
``manage.py check`` reports a form action route that no CSRF check guards as :checkcode:`next.forms.E030`.
A form that arrives twice runs its action once, see :ref:`topics-forms-actions-repeats`.
That guard protects a visitor from an accident and is no access control.
The number in ``_next_form_number`` comes from the client, who sends a new one, or none, to run the action again.
An action that must not repeat for a hostile client checks for it in the database, and a form that draws floods is throttled, see :doc:`/content/howto/rate-limit-form-actions`.

.. _security-actions-run-store:

What the store of the repeats holds
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The store keeps the answer of each action a form ran, for ``TIMEOUT`` seconds, 86400 by default.
The bundled ``CacheFormRunBackend`` writes it to the cache its ``CACHE_ALIAS`` names, ``default`` unless set.

- A redirect is stored as its address, and an action that returned ``None`` as a note without the page.
- A string or another response is stored with its body, so the cache holds what the visitor saw.
- The visitor and the posted fields are stored as digests keyed with ``SECRET_KEY``, so the store does not yield them.
- The key of a session the action gave the visitor is stored as it is, because a repeat sets its cookie.
  That is the session of a visitor who came without one or with an expired one, or whose key the action changed.
  Whoever reads the store can take over that session, which holds no user as the action ends, since a login is never kept.
  A session of the ``signed_cookies`` engine is never stored.

Each entry sits under a SHA-256 digest of the action UID and the number of the form, or of the storage id of a wizard and its pass.
The answer goes back only to the session, the user, or the browser with the CSRF cookie that sent the form first.
Anyone else who posts the number learns that the form was submitted and nothing more.
A repeat of a redirect or of a stored body of a form answers before the page and the guards are asked again, since the first press may have taken the right away.
A wizard asks the page rule, the guards, and ``check_permissions`` before any repeat, see :ref:`topics-forms-wizard-once`.
A repeat of ``None`` renders the page anew and asks them.

Django unpickles a cache entry when it reads it, so whoever can write to that cache can run code in the worker.
The stored values are plain JSON, so a ``RedisCache`` with a JSON serializer holds them without pickle, see :ref:`deployment-checklist-form-claims`.

Point ``CACHE_ALIAS`` at a cache whose readers and writers are trusted like those of the session cache.
Return a redirect rather than a body that carries data of the visitor, or lower ``TIMEOUT``, see :ref:`ref-settings`.

Over the WebSocket tunnel
-------------------------

An action that declares ``transport="any"`` can also be posted through an open WebSocket, see :ref:`topics-forms-actions-transport`.
The tunneled request runs the same owner rule, origin rule, and guards as an HTTP post.
An action that stayed on ``"http"`` answers a tunneled request with 421 before any rule runs, so nothing executes.

A forged origin lifts nothing
-----------------------------

The submission names its origin page in the hidden ``_next_form_origin`` field, and a client can replace it with the path of any routed page.
A POST without the field, with a value that does not resolve through the URLconf, or with the address of a page outside the protocol raises :exc:`~django.core.exceptions.BadRequest`, so the project :data:`~django.conf.urls.handler400` answers it with HTTP 400.
An origin page that answers the visitor with ``Http404``, from its rule, a guard step, or a ``DObject`` row, gives the same 400, so the origin of a POST never tells a hidden page from a missing address.
A refusal of an intercepting page over such an origin gives it too, whatever the rule of the intercepting page answers.
The 400 carries ``Vary: Cookie`` when the request has a session.

The origin of a hand-written Django view resolves to a route with no page, so it does not answer like a missing address, and a public action lets a client learn which such routes exist.
The rule of the origin page joins the owner rule for that request and removes none of its requirements.
Posting ``delete_note`` with the origin of a public page therefore still meets the login of ``notes/page.py`` and the permission of the note page.
A page-scoped action runs only under a URLconf its page has an address in, so a host that does not serve the page answers its action with HTTP 403, see :ref:`ref-urls-served`.

The guard steps of the owner page hold as well, the ``@context(..., guard=True)`` callables of its ``page.py``, and so do the ``DObject`` rows its admission loads.
When the ``page.py`` that declares a page-scoped action runs a guard step or loads a row, the dispatcher refuses a POST whose origin lies outside the directory of that page with HTTP 403 before the handler runs.
An origin that resolves to a route with no page, such as a hand-written Django view, lies outside every page directory and gets the same 403 and the same ``form_access_denied`` with ``reason="denied"``.
The owner of an action in a ``component.py`` under ``_components/<name>/`` takes the guard steps its directory inherits, and the directory an origin must lie in is the one that holds ``_components``, so every page that sees the component posts its actions and a page outside that directory gets the 403.
A ``scope="shared"`` action posts from any page, so it answers to the rule of its owner page and to no guard step of it.
An origin below that directory runs the guard steps of the owner with the URL kwargs of the origin, against a GET visit of the origin URL, and a 403, a 404, or a 400 they raise or a response they return answers the POST.
The guard steps of the origin page run the same way and ahead of those of the owner, and the 404 they raise is the one answer that differs from a visit, since it becomes the 400 above.

A POST from the modal of an intercepting route names the target as its origin and the zone of the intercepting page, so the intercepting page serves it.
Its joined rule, which holds the rule of the target, is asked in place of the origin admission before the handler runs, and a refusal leaves nothing written, see :ref:`topics-access-intercepts`.
An action declared in the ``page.py`` of an intercepting page reaches the directory of its target, so its modal posts it with the origin of the target.

A ``render()`` takes no part in this.
It runs only when its own page is visited, so a redirect or a refusal it returns never answers a POST, and ``manage.py check`` reports a refusing ``render()`` on a page that hosts an action and declares no guard step with :checkcode:`next.pages.E060`, whatever access rule the page declares and whatever rows its admission loads.
A guard step that returns the response instead answers every entry, the POST included, and one that returns an ``HttpResponseForbidden`` refuses as surely as one that raises, though only the raised ``PermissionDenied`` sends ``form_access_denied``.

The owner rule binds only an action declared inside a page tree, and `Actions outside every page tree`_ covers the rest.
A form that a ``page.py`` builds while it loads, through a factory in a helper module or ``modelform_factory``, is declared by that page and answers to its rule like a class written there, see :ref:`topics-forms-actions-owner`.

Under the default login
-----------------------

The action endpoint is marked with :func:`~django.contrib.auth.decorators.login_not_required`, because :class:`~django.contrib.auth.middleware.LoginRequiredMiddleware` cannot tell which page an action serves.
The dispatcher applies the default login itself, under ``NEXT_FRAMEWORK["LOGIN_REQUIRED"]`` and under the middleware alike, so an owner rule that declares nothing and is not public requires a login, whatever origin the submission names, see :ref:`topics-access-default-login`.
An origin page that declares nothing and is not public requires the login as well, so the origin can close an action and never opens one.
An action whose owner rule is public, through a ``page.public()`` of its directory or a ``page.public(inherit=True)`` above it, stays open to anonymous users when posted from a public origin, such as the login form of the site.
An anonymous user meeting a login of the default or of a guard is redirected to the login page with the origin as ``next``, and an origin so long that the login URL would exceed the length Django allows in a ``Location`` sends the user to plain ``LOGIN_URL``.

An action stated public, with ``Meta.public = True`` on the class or ``@action(public=True)`` on the handler, means what ``page.public()`` means for a page.
The dispatcher lifts the default login of its owner for it, wherever its file sits, while a requirement the owner page declares and the admission of the origin page still bind.

The public action warning
-------------------------

``manage.py check`` warns with :checkcode:`next.forms.W018` about a file of a page tree whose actions nothing guards, no declaration of its page, no ``inherit=True`` declaration of a ``page.py`` above it, no ``Meta`` guard, and no default login.
One message covers every such action of the file, and its hint names the declarations that close them.
The warning runs only in a project that declares access and keeps the default login off, because a project without any access declaration keeps every action open by design.
A project declares access once it holds a ``login_required()``, ``permission_required()``, or ``public()`` in a ``page.py`` or a ``component.py``, or a permission registered through ``add_perm``.
A ``public()`` states that the actions under it are open on purpose, so they draw no warning.

.. _security-actions-outside-tree:

Actions outside every page tree
-------------------------------

An action declared outside every page tree, such as a shared form in an ``app/forms.py``, has no owner page.
The dispatcher refuses every POST to it with a 403 and sends ``form_access_denied`` until it states its access, at any origin and with or without the default login.
A guard, ``login_required`` or ``permission_required`` on its ``Meta`` or its ``@action``, or ``Meta.public = True`` or ``@action(public=True)`` states it, and a ``component.py`` outside every tree states it with ``component.login_required()`` or ``component.permission_required()``.
:checkcode:`next.forms.W019` reports such an action in every project, the default login included.
The heir of an abstract base in an ``app/forms.py`` is such an action, see :ref:`topics-forms-actions-abstract`.

See also
--------

.. seealso::

   :ref:`topics-permissions-tree` for the declarations and the order of the check.
   :doc:`/content/internals/action-dispatch` for where the check sits in the dispatch pipeline.
   :doc:`di-and-untrusted-input` for the other values the posted origin feeds.
   :doc:`overview` for the rest of the access control surface.
