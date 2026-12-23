.. _howto-require-login-on-pages:

Require login on file-routed pages
==================================

Problem
-------

Every page under the file router must be visible only to authenticated users, and anonymous visitors should land on the login page.
A few pages, the login page first among them, stay open to everyone.

Solution
--------

Set ``NEXT_FRAMEWORK["LOGIN_REQUIRED"]`` to ``True``, or list Django's :class:`~django.contrib.auth.middleware.LoginRequiredMiddleware` in ``MIDDLEWARE``.
Either one closes every page, action, and zone request whose rule declares nothing.
A page that anyone may visit declares ``page.public()``, and a section that stays closed whatever the settings say declares ``page.login_required(inherit=True)`` in the ``page.py`` of its directory.

Walkthrough
-----------

Turn the default login on
~~~~~~~~~~~~~~~~~~~~~~~~~

A project whose pages all live in page trees turns on the key.

.. code-block:: python
   :caption: config/settings.py, the added keys

   NEXT_FRAMEWORK = {
       "LOGIN_REQUIRED": True,
   }

   LOGIN_URL = "/login/"

The key closes the page trees and nothing else.
A project that also routes Django views of its own lists the middleware instead, after :class:`~django.contrib.auth.middleware.AuthenticationMiddleware`, so ``request.user`` exists when it runs and the views outside the trees close as well.

.. code-block:: python
   :caption: config/settings.py, the MIDDLEWARE list

   MIDDLEWARE = [
       "django.middleware.security.SecurityMiddleware",
       "django.contrib.sessions.middleware.SessionMiddleware",
       "django.middleware.common.CommonMiddleware",
       "django.middleware.csrf.CsrfViewMiddleware",
       "django.contrib.auth.middleware.AuthenticationMiddleware",
       "django.contrib.messages.middleware.MessageMiddleware",
       "django.contrib.auth.middleware.LoginRequiredMiddleware",
       "django.middleware.clickjacking.XFrameOptionsMiddleware",
   ]

The pages answer alike in both modes.
An anonymous request for any page is redirected to ``LOGIN_URL`` with the full path as ``next``, or to the URL and the field a listed subclass of the middleware names.
A zone request travels the URL of its page, so it meets the same redirect, see `When the session ends on an open page`_.
Under the key alone a view of the project closes with :func:`~django.contrib.auth.decorators.login_required` on the view, see :ref:`topics-access-default-login`.

The action endpoint ``/_next/form/<uid>/``, the CSRF endpoint ``/_next/csrf/``, ``sitemap.xml``, and ``robots.txt`` are exempt from the middleware.
An action still asks a login, because the dispatcher requires one unless the action is public, through the page of its directory or its own ``Meta.public``, and its origin page is public as well.
An action outside every page tree that states no access answers 403 whatever the settings say, see `Actions declared outside the tree`_.
A project middleware or a proxy rule keyed on a path prefix does not reach the action endpoint either, see :ref:`security-actions-path-controls`.

Open the public pages
~~~~~~~~~~~~~~~~~~~~~

A page that anyone may visit declares ``page.public()`` at module level of its ``page.py``.

.. code-block:: python
   :caption: notes/pages/about/page.py

   from next import page

   page.public()

The framework asks no login of that page under the key.
The actions of the same ``page.py`` posted from it stay open as well, so a login page built as a page of the tree declares ``page.public()`` and its form keeps working for anonymous visitors.
``page.public(inherit=True)`` opens every page below the directory the same way, such as a whole ``auth/`` section of sign-in, sign-up, and password-reset pages.
Keep ``LOGIN_URL`` on a public page or on Django's :class:`~django.contrib.auth.views.LoginView`, which Django marks public itself, since a closed login page redirects to itself forever.
``page.public()`` also lifts what every ``page.py`` above requires, and ``manage.py permissions`` names the file of such a lift, see :ref:`topics-access`.

A directory that holds no page of its own, such as ``auth/`` with a ``layout.djx`` and the pages in its subdirectories, takes a ``page.py`` with the declaration alone.
It routes no URL and binds the pages below it, see :ref:`topics-access-declaring-page`.

.. code-block:: python
   :caption: accounts/pages/auth/page.py

   from next import page

   page.public(inherit=True)

Close a section in code
~~~~~~~~~~~~~~~~~~~~~~~

A ``page.py`` closes its directory and every page below it with ``inherit=True``, independent of the settings.

.. code-block:: python
   :caption: notes/pages/notes/page.py

   from next import page

   page.login_required(inherit=True)
   page.permission_required("notes.view_note", inherit=True)

Every page under ``notes/``, every action declared there, and every zone request of those pages now requires a logged-in user who holds ``notes.view_note``.
An anonymous visitor is redirected to ``LOGIN_URL``, and a user without the permission gets HTTP 403.
A branded 403 page needs a ``403.html`` template or a ``handler403`` in the root URLconf, see :doc:`/content/howto/customize-error-pages`.
A tree that a ``pages()`` include places under a prefix of this one inherits nothing of it, so it declares its own, see :ref:`topics-access-tree-boundary`.

Split the site with route groups
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Route groups put the closed pages and the open ones in directories of their own without a segment in the URL, see :ref:`topics-file-router-route-groups`.
The ``page.py`` of each group declares the rule of its side.

.. code-block:: text
   :caption: accounts/pages/

   (app)/
     page.py
     notes/
       page.py
   (auth)/
     page.py
     login/
       page.py

.. code-block:: python
   :caption: accounts/pages/(app)/page.py

   from next import page

   page.login_required(inherit=True)

.. code-block:: python
   :caption: accounts/pages/(auth)/page.py

   from next import page

   page.public(inherit=True)

``/notes/`` requires a login and ``/login/`` stays open, and neither URL carries the group.
Neither ``page.py`` has a body, so they route nothing and only bind the pages below them.
Without ``inherit=True`` such a rule protects nothing, and :checkcode:`next.forms.E022` reports it, see :ref:`ref-system-checks`.

Wire the login route
~~~~~~~~~~~~~~~~~~~~

Mount Django's :doc:`auth views <django:topics/auth/default>` before the file router include so ``/login/`` resolves before the router claims the path, or route the login through a public page as shown above.

.. code-block:: python
   :caption: config/urls.py

   from django.contrib.auth import views as auth_views
   from django.urls import include, path

   urlpatterns = [
       path("login/", auth_views.LoginView.as_view(), name="login"),
       path("logout/", auth_views.LogoutView.as_view(), name="logout"),
       path("", include("next.urls")),
   ]

Use :func:`~next.urls.reverse.page_reverse` instead of a hard-coded path when ``LOGIN_URL`` names a file-routed page, see :doc:`/content/topics/url-reversing`.

Read the user in a page
~~~~~~~~~~~~~~~~~~~~~~~

Past the default login every request to a closed page carries an authenticated user.
A ``@context`` callable asks for the request by annotation and reads ``request.user``.

.. code-block:: python
   :caption: notes/pages/page.py

   from django.http import HttpRequest

   from next import context

   @context("greeting")
   def greeting(request: HttpRequest) -> str:
       return f"Signed in as {request.user.get_username()}"

Actions declared outside the tree
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

An action declared in a ``page.py`` or in another file of a page tree answers to the access of the page in its directory and then to the access of the origin page the submission names, so a forged origin adds a check and lifts none.
A shared form in an ``app/forms.py`` belongs to no tree and answers no page rule, so the dispatcher refuses it with a 403 at any origin until its ``Meta`` states a guard or ``public = True``.

.. code-block:: python
   :caption: notes/forms.py

   from notes.models import Note

   from next.forms import ModelForm

   class AdminNoteForm(ModelForm):
       class Meta:
           model = Note
           fields = ["title"]
           login_required = True
           permission_required = "notes.change_note"

An anonymous POST sends the visitor to ``LOGIN_URL`` with ``next`` set to the origin page, and an authenticated user missing the permission gets HTTP 403.
See :doc:`/content/security/actions` for the owner rule and :ref:`topics-forms-actions-guards` for the guard semantics.
For owner-only edits, register the rule as a predicate in ``permissions.py`` and name it in ``Meta.permission_required``, see :doc:`/content/howto/enforce-object-level-permissions`.

When the session ends on an open page
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A page can stay open in a tab after its session has expired, and its next request then meets the login redirect.

A poll or another zone request
   The client runtime opens the login page the redirect names.

A deferred boundary
   The client runtime does not follow the redirect and loads the page again, and that load meets the login redirect itself.

A form or an action
   The handler does not run, and the client runtime opens the login page.

None of them needs code, and none replaces a page the visitor asked for in the meantime, see :ref:`topics-router-browser-leads`.

A page that shows deferred boundaries, polls, or is prefetched runs its guard steps on requests the visitor never made.
A guard step therefore changes no state on a ``GET``.
A guard that spends a one-time token, for example, spends it on the request of a boundary, and the page that loads next finds the token gone.
An action handler spends the token instead, since a prefetch, a poll, and a boundary never run one.

Verification
------------

List the access of every page, then request a closed page while signed out.

.. code-block:: bash
   :caption: shell

   uv run python manage.py permissions
   uv run python manage.py runserver

The table shows ``login (default)`` for a page the default login closes, with ``LOGIN_REQUIRED`` or the class name of the middleware as the source, ``public`` for the login page, and the requirements of ``notes/pages/notes/page.py`` with that file as their source for every page below it.
Its ``view`` rows list the Django views of the URLconf, ``public`` for each one marked :func:`~django.contrib.auth.decorators.login_not_required`, ``login (middleware)`` for one the middleware closes, and ``per action`` for the action endpoint, whose rule the ``action`` rows show, so the table also answers which views an anonymous user reaches.
Visiting ``/notes/`` while anonymous redirects to ``/login/?next=/notes/``, and after signing in the same path renders the page and the greeting names the user.

See also
--------

.. seealso::

   :ref:`topics-permissions-tree` for the declarations and the order of the check.
   :doc:`/content/topics/access` for the ``page.py`` chain, ``inherit=True``, and the lift of ``public()``.
   :doc:`/content/topics/dependency-injection` for reading the request in callables.
   :doc:`/content/howto/integrate-django-admin` for mounting Django views beside the router.
   :doc:`/content/howto/customize-error-pages` for a custom ``403`` template.
