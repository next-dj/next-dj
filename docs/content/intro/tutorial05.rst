.. _intro-tutorial05:

Tutorial part 5: Testing and autoreload
=======================================

This is part 5 of the Notes tutorial, and it continues from :doc:`tutorial04`.

Goal
----

This part covers the development workflow.
It installs pytest and writes end-to-end tests against the Notes application with ``NextClient`` and ``SignalRecorder``.
It also shows how the autoreloader picks up file router changes without a server restart.

Prerequisites
-------------

The application creates, edits, and deletes the notes of a signed-in user through registered actions.
The patterns below mirror :doc:`/content/topics/testing`.
That page holds the full helper catalog.

Walkthrough
-----------

Install test dependencies
~~~~~~~~~~~~~~~~~~~~~~~~~

next.dj ships the ``next.testing`` package, and its helpers work with Django ``TestCase``, stdlib ``unittest``, and pytest alike.
This tutorial drives it with pytest and pytest-django, which install separately.
The ``testing`` extra pulls in ``defusedxml``, which ``next.testing`` needs to import.

.. code-block:: bash
   :caption: shell

   uv add --dev pytest pytest-django "next.dj[testing]"
   # or
   pip install pytest pytest-django "next.dj[testing]"

Add the pytest configuration.
It names ``next.testing.plugin`` in ``addopts``, which loads the framework plugin for this suite, and points ``next_pages`` at the page root so the actions declared there register before the tests run.
The ``next_pages`` value resolves relative to ``pytest.ini``, so a project that did not name its app ``notes`` adjusts the path accordingly.

.. code-block:: ini
   :caption: pytest.ini

   [pytest]
   DJANGO_SETTINGS_MODULE = config.settings
   python_files = tests.py test_*.py *_tests.py
   addopts = --tb=short -p next.testing.plugin
   next_pages = notes/pages

Further options exist, ``next_components = true`` imports every ``component.py`` once per session and ``next_clear_cache = true`` clears the default cache before each test, see :doc:`/content/topics/testing`.

The project needs no ``conftest.py``.
The plugin imports every ``page.py`` under ``notes/pages`` once per session and hands out a ``next_client`` fixture, a fresh ``NextClient`` per test.
That fixture is named ``next_client`` rather than ``client`` so it sits next to pytest-django's own ``client`` fixture instead of replacing it.
A test that wants Django's plain client asks for ``client`` and a test that wants the framework client asks for ``next_client``.

The forms in ``notes/forms.py`` need no wiring at all.
The ``next`` app runs form autodiscovery at startup, and pytest-django boots Django before any fixture runs, so ``CreateNoteForm``, ``EditNoteForm``, and ``DeleteNoteForm`` are already registered.
The page import is idempotent, so the session-scoped fixture behind ``next_pages`` runs the registration once.
Database access and the signed-in user come from pytest-django.
Its ``admin_user`` fixture creates an account with database access, and ``force_login`` signs the client in as that account, so no extra fixture is needed.

.. note::

   The suite needs no reset fixture.
   ``reset_framework()`` from ``next.testing`` serves a test that rewrites a source on disk or swaps ``NEXT_FRAMEWORK``, and it keeps every form registered at import.

Write the first end-to-end test
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Create ``tests/test_notes_e2e.py``.

.. code-block:: python
   :caption: tests/test_notes_e2e.py

   from notes.models import Note

   def test_index_lists_notes(next_client, admin_user) -> None:
       Note.objects.create(title="First", body="hello", owner=admin_user)
       next_client.force_login(admin_user)
       response = next_client.get("/")
       assert response.status_code == 200
       assert "First" in response.content.decode()

   def test_detail_renders_note(next_client, admin_user) -> None:
       note = Note.objects.create(title="Second", body="world", owner=admin_user)
       next_client.force_login(admin_user)
       response = next_client.get(f"/notes/{note.id}/")
       assert response.status_code == 200
       assert "Second" in response.content.decode()

   def test_note_of_another_user_is_hidden(next_client, admin_user, django_user_model) -> None:
       note = Note.objects.create(title="Private", body="", owner=admin_user)
       other = django_user_model.objects.create_user("other", password="pw")
       next_client.force_login(other)
       assert next_client.get(f"/notes/{note.id}/").status_code == 404

   def test_anonymous_visitor_is_sent_to_login(next_client, db) -> None:
       response = next_client.get("/")
       assert response.status_code == 302
       assert response["Location"].startswith("/accounts/login/")

The third test proves the scope, a note of another user answers 404 as a missing one does.
The fourth proves the access rule of the root ``page.py``.

``NextClient`` extends Django's test client with helpers for form actions, zone requests, streamed pages, boundary reloads, and client navigation, see :doc:`/content/topics/testing`.
This part uses three of them, two for form actions and one for zone requests.
``post_action`` resolves an action name to its URL and POSTs in one call, and its required ``origin`` keyword fills the hidden ``_next_form_origin`` field the ``{% form %}`` tag emits in the browser.
``get_action_url`` returns that URL without dispatching.
``get_zones`` sends a GET as a partial request for the named zones, which :doc:`tutorial06` puts to work.

The router itself is built lazily through Django's URL resolver, exactly as in production.
The familiar ``client.get`` and ``client.post`` calls work unchanged.

Run the tests.

.. code-block:: bash
   :caption: shell

   uv run pytest

Test the create action
~~~~~~~~~~~~~~~~~~~~~~

The framework gives each action a stable URL.

.. code-block:: python
   :caption: tests/test_notes_actions.py

   from notes.models import Note

   def test_create_note_action(next_client, admin_user) -> None:
       next_client.force_login(admin_user)
       response = next_client.post_action(
           "create_note_form", {"title": "From test", "body": "body"}, origin="/"
       )
       assert response.status_code == 302
       assert Note.objects.filter(title="From test", owner=admin_user).exists()
       assert response["Location"] == "/"

``post_action`` looks the action name up through ``resolve_action_url`` and posts the data to the dispatch endpoint.
``origin`` names the page that renders the form, as above.
The action name ``create_note_form`` is derived automatically from the class name ``CreateNoteForm``.
The redirect target is ``"/"`` because the default ``on_valid`` of :doc:`tutorial04` redirects back to the origin page, the page that rendered the form.

Capture action signals
~~~~~~~~~~~~~~~~~~~~~~

Every successful dispatch fires the ``action_dispatched`` signal.
A validation failure fires ``form_validation_failed`` instead and never reaches ``action_dispatched``.
``SignalRecorder`` collects events so the test can assert what happened.

.. code-block:: python
   :caption: tests/test_notes_signals.py

   from next.signals import action_dispatched
   from next.testing.capture import SignalRecorder

   def test_create_emits_action_dispatched(next_client, admin_user) -> None:
       next_client.force_login(admin_user)
       with SignalRecorder(action_dispatched) as recorder:
           next_client.post_action(
               "create_note_form", {"title": "Signal", "body": ""}, origin="/"
           )

       assert len(recorder) == 1
       event = recorder.first_for(action_dispatched)
       assert event.kwargs["action_name"] == "create_note_form"
       assert event.kwargs["form"].cleaned_data["title"] == "Signal"

``action_dispatched`` is re-exported from ``next.signals`` and also lives on its owning module ``next.forms.signals``.
``SignalRecorder`` is a context manager that subscribes to the signal on entry and unsubscribes on exit.
It accepts several signals at once and exposes ``first_for``, ``last_for``, and ``events_for`` to query the captured events per signal.
Each captured event is a ``SignalEvent`` with ``signal``, ``sender``, and ``kwargs`` attributes.
The ``action_dispatched`` payload carries ``action_name``, ``uid``, ``request``, ``form``, ``url_kwargs``, ``duration_ms``, ``response_status``, and ``dep_cache``.

Test validation failure
~~~~~~~~~~~~~~~~~~~~~~~

A failed validation does not produce a redirect.
The pipeline re-renders the origin page with the bound form, so the field errors appear in the response.
The ``origin="/"`` tells the dispatcher which page to re-render.
Append the failure test to ``tests/test_notes_actions.py``.

.. code-block:: python
   :caption: tests/test_notes_actions.py, the failure test

   def test_create_with_blank_title_rerenders(next_client, admin_user) -> None:
       next_client.force_login(admin_user)
       response = next_client.post_action("create_note_form", {"title": "", "body": "x"}, origin="/")
       assert response.status_code == 200
       assert b"This field is required" in response.content

The response status is ``200`` because the index page rendered.
This time the failing form replaces the unbound one in the template context.
A failing POST without a resolvable ``origin`` returns HTTP 400 instead, because the dispatcher has no page to re-render.

Use the autoreloader
~~~~~~~~~~~~~~~~~~~~

The development server already reloads on Python file changes.
The file router has its own reloader for new pages.
Run the server and create a new page in a separate terminal.

.. code-block:: bash
   :caption: shell, terminal 1

   uv run python manage.py runserver

.. code-block:: bash
   :caption: shell, terminal 2

   mkdir -p notes/pages/about

Add the two page files.

.. code-block:: python
   :caption: notes/pages/about/page.py

   from next import context

   @context("body")
   def about_body() -> str:
       return "Hello from a new page."

.. code-block:: jinja
   :caption: notes/pages/about/template.djx

   <p>{{ body }}</p>

Within a second the server picks up the change.
Open ``http://127.0.0.1:8000/about/`` while signed in and confirm that the new page is served without a manual restart.
The page inherits the login rule of the root ``page.py``, so an anonymous visitor lands on the login page instead.

.. note::

   The framework emits ``action_dispatched`` after a successful handler run, recorded above through ``SignalRecorder``.
   The route manager emits a companion ``routes_reloaded`` signal each time it rebuilds its backends, for example on a settings reload.
   A test that swaps ``NEXT_FRAMEWORK`` backends can subscribe to it the same way.
   See :doc:`/content/howto/observe-framework-signals` for the full subscriber pattern.

Checkpoint
----------

The suite covers the index, the detail page, the hidden note of another user, the login redirect, the create action, its validation failure, and the ``action_dispatched`` signal.
The development server picks up a new page without a manual restart.
A directory the tree shows without its files keeps them as an earlier part left them.

.. code-block:: text
   :caption: project tree

   notes-site/
     manage.py
     pytest.ini
     config/
       settings.py
       urls.py
     notes/
       deps.py
       forms.py
       models.py
       migrations/
       templates/
         registration/
           login.html
       pages/
         layout.djx
         page.py
         template.djx
         _components/
           note_card/
         about/
           page.py
           template.djx
         notes/
           layout.djx
           [int:id]/
             page.py
             template.djx
             edit/
               page.py
               template.djx
     tests/
       test_notes_actions.py
       test_notes_e2e.py
       test_notes_signals.py

The files this part created read as follows, and ``uv add --dev`` recorded the test dependencies in ``pyproject.toml``.

.. dropdown:: pytest.ini

   .. code-block:: ini
      :caption: pytest.ini

      [pytest]
      DJANGO_SETTINGS_MODULE = config.settings
      python_files = tests.py test_*.py *_tests.py
      addopts = --tb=short -p next.testing.plugin
      next_pages = notes/pages

.. dropdown:: notes/pages/about/page.py

   .. code-block:: python
      :caption: notes/pages/about/page.py

      from next import context

      @context("body")
      def about_body() -> str:
          return "Hello from a new page."

.. dropdown:: notes/pages/about/template.djx

   .. code-block:: jinja
      :caption: notes/pages/about/template.djx

      <p>{{ body }}</p>

.. dropdown:: tests/test_notes_actions.py

   .. code-block:: python
      :caption: tests/test_notes_actions.py

      from notes.models import Note

      def test_create_note_action(next_client, admin_user) -> None:
          next_client.force_login(admin_user)
          response = next_client.post_action(
              "create_note_form", {"title": "From test", "body": "body"}, origin="/"
          )
          assert response.status_code == 302
          assert Note.objects.filter(title="From test", owner=admin_user).exists()
          assert response["Location"] == "/"

      def test_create_with_blank_title_rerenders(next_client, admin_user) -> None:
          next_client.force_login(admin_user)
          response = next_client.post_action("create_note_form", {"title": "", "body": "x"}, origin="/")
          assert response.status_code == 200
          assert b"This field is required" in response.content

.. dropdown:: tests/test_notes_e2e.py

   .. code-block:: python
      :caption: tests/test_notes_e2e.py

      from notes.models import Note

      def test_index_lists_notes(next_client, admin_user) -> None:
          Note.objects.create(title="First", body="hello", owner=admin_user)
          next_client.force_login(admin_user)
          response = next_client.get("/")
          assert response.status_code == 200
          assert "First" in response.content.decode()

      def test_detail_renders_note(next_client, admin_user) -> None:
          note = Note.objects.create(title="Second", body="world", owner=admin_user)
          next_client.force_login(admin_user)
          response = next_client.get(f"/notes/{note.id}/")
          assert response.status_code == 200
          assert "Second" in response.content.decode()

      def test_note_of_another_user_is_hidden(next_client, admin_user, django_user_model) -> None:
          note = Note.objects.create(title="Private", body="", owner=admin_user)
          other = django_user_model.objects.create_user("other", password="pw")
          next_client.force_login(other)
          assert next_client.get(f"/notes/{note.id}/").status_code == 404

      def test_anonymous_visitor_is_sent_to_login(next_client, db) -> None:
          response = next_client.get("/")
          assert response.status_code == 302
          assert response["Location"].startswith("/accounts/login/")

.. dropdown:: tests/test_notes_signals.py

   .. code-block:: python
      :caption: tests/test_notes_signals.py

      from next.signals import action_dispatched
      from next.testing.capture import SignalRecorder

      def test_create_emits_action_dispatched(next_client, admin_user) -> None:
          next_client.force_login(admin_user)
          with SignalRecorder(action_dispatched) as recorder:
              next_client.post_action(
                  "create_note_form", {"title": "Signal", "body": ""}, origin="/"
              )

          assert len(recorder) == 1
          event = recorder.first_for(action_dispatched)
          assert event.kwargs["action_name"] == "create_note_form"
          assert event.kwargs["form"].cleaned_data["title"] == "Signal"

Common pitfalls
---------------

``post_action`` raises ``FormActionNotFoundError``.
   A form class registers only when its module is imported.
   The ``next`` application imports the ``forms.py`` of every installed application outside Django and next.dj from ``AppConfig.ready()``, so ``notes/forms.py`` needs no wiring at all.
   A form or an ``@action`` handler declared inside the page tree registers with the ``page.py`` that holds it, so check that ``next_pages`` names the page root.
   The one case that needs a manual import is a project that sets ``FORM_AUTODISCOVER`` to ``False``, which turns the ``forms.py`` sweep off for every installed application.

Tests that rewrite page files on disk see stale handlers.
   The page loader memoises each module it has executed.
   Call ``reset_loaded_pages()`` from ``next.testing`` to drop the loaded modules when a test edits ``page.py`` files between runs.

Autoreloader does not pick up a change.
   Confirm that the changed file lives under one of the watched roots.
   The reloader watches ``page.py`` files under the page roots and ``component.py`` files under the component roots, so files elsewhere do not trigger a router reload.

Next steps
----------

The Notes application works and is tested.
The next part makes the index live with partial rendering, without leaving the patterns this tutorial already built.

.. seealso::

   :doc:`tutorial06` wraps the list in a zone and updates it in place, with a no-JavaScript fallback.
   :doc:`whatsnext` lists where to go next, by topic.
   :doc:`/content/topics/testing` covers the full testing surface.
   :doc:`/content/internals/autoreload` explains how the reloader watches the filesystem.
   :doc:`/content/deployment/index` covers production setup once the application is feature complete.
