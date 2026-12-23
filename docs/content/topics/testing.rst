.. _topics-testing:

Testing
=======

next.dj ships ``next.testing`` with a test client, registry isolation, signal capture, action helpers, HTML utilities, metadata and sitemap assertions, and realtime helpers.
Nothing re-exported from ``next.testing`` imports pytest, so every helper works under Django's ``TestCase``, stdlib ``unittest``, and pytest alike.
Pytest lives alone in the opt-in ``next.testing.plugin`` module, which a project loads from its ini file when it wants the fixtures described below.
``next.testing`` parses a sitemap through ``defusedxml``, which the ``testing`` extra installs, so a test environment adds ``next.dj[testing]`` rather than ``next.dj``.
The Django test client covers the partial responses, the streams, the deferred boundaries, and the client router navigations a page sends, so a team checks them without a browser.

.. contents::
   :local:
   :depth: 2

Choose the right helper
-----------------------

A test runs at one of the levels below, and a lower level proves less and needs less setup.

.. list-table::
   :header-rows: 1
   :widths: 15 40 45

   * - Level
     - Helpers
     - What the test proves
   * - HTTP
     - ``NextClient``, ``AsyncNextClient``, ``envelope_of``
     - The page, its admission, its actions, its zones, its navigations, and its streamed boundaries answer as the browser receives them.
   * - Render
     - ``render_page``, ``render_component_by_name``
     - A body or a component renders its context, without URL routing and without a ``render()`` function.
   * - Unit
     - ``build_form_for``, ``resolve_call``, ``make_resolution_context``, ``loaded_module``
     - A form validates, a provider fills a parameter, or a function of a ``page.py`` returns its value, with no request.

Helpers that isolate a test work at every level.
The ``override_*`` helpers swap one framework part for a block, ``SignalRecorder`` records what the framework announced, and ``reset_framework`` drops framework state after a test rewrites sources.
:ref:`ref-testing-modules` lists every submodule of ``next.testing`` with its helpers, and :doc:`/content/ref/testing` holds their signatures.

Boot the suite
--------------

The ``next.testing`` helpers assume the app registry is populated before any helper is imported.

Pytest.
   Set ``DJANGO_SETTINGS_MODULE`` in ``pytest.ini`` so ``pytest-django`` can configure Django before collecting tests.
   Run the suite with ``uv run pytest``.

   .. code-block:: ini
      :caption: pytest.ini

      [pytest]
      DJANGO_SETTINGS_MODULE = config.settings
      python_files = test_*.py

   Add ``-p next.testing.plugin`` to ``addopts`` on top of that to get the page loader, the cache isolation, and the ``next_client`` fixture, as `Pytest plugin`_ describes.

Stdlib ``unittest``.
   Call ``django.setup()`` once, then ``django.test.utils.setup_test_environment()``, before importing any ``next.testing`` helper, or run the suite through ``uv run python manage.py test`` so Django's own runner does both.
   The second call is what adds ``testserver`` to ``ALLOWED_HOSTS``, and without it the test client gets a ``DisallowedHost`` response instead of the page.
   The helpers re-exported from ``next.testing`` carry no pytest fixtures, so a ``django.test.TestCase`` drives them directly and the page import happens once in ``setUpModule``.

   .. code-block:: python
      :caption: tests/test_signals_unittest.py

      from pathlib import Path

      from django.test import TestCase

      from next.signals import page_rendered
      from next.testing import NextClient, SignalRecorder, eager_load_pages

      PROJECT_ROOT = Path(__file__).resolve().parent.parent

      def setUpModule() -> None:
          eager_load_pages(PROJECT_ROOT / "notes" / "pages")

      class IndexTest(TestCase):
          def test_index_emits_page_rendered(self) -> None:
              with SignalRecorder(page_rendered) as recorder:
                  NextClient().get("/")
              assert len(recorder.events) == 1

Pytest plugin
-------------

``next.testing.plugin`` is a pytest plugin that carries the wiring a next.dj suite would otherwise keep in its own ``conftest.py``.
A project turns it on by naming it in ``addopts``, which loads the plugin for that suite alone.
The plugin is named explicitly rather than shipped as a ``pytest11`` entry point, so it never loads into an unrelated pytest run in the same environment and never imports the framework ahead of coverage measurement.

.. code-block:: ini
   :caption: pytest.ini

   [pytest]
   DJANGO_SETTINGS_MODULE = config.settings
   pythonpath = .
   addopts = -p next.testing.plugin
   next_pages = myapp/pages
   next_clear_cache = true

That file is the recommended starting point for a new suite, and the options it sets are described below.

Ini options
~~~~~~~~~~~

The plugin registers the ini options in the table below.
Each one is inert by default, so a suite that loads the plugin and sets none of them behaves as it would without the plugin.

.. list-table::
   :header-rows: 1
   :widths: 25 15 60

   * - Option
     - Type
     - Effect
   * - ``next_pages``
     - paths
     - Imports every ``page.py`` beneath the listed directories once per session, before the first test runs.
   * - ``next_components``
     - bool
     - Imports every registered ``component.py`` once per session, through ``eager_load_components()``.
   * - ``next_clear_cache``
     - bool
     - Clears the default Django cache before each test.

``next_pages`` takes the ``paths`` ini type, so each entry resolves relative to the ini file and a project lists several page roots one per line.

.. code-block:: ini
   :caption: pytest.ini with two page roots

   [pytest]
   DJANGO_SETTINGS_MODULE = config.settings
   pythonpath = .
   addopts = -p next.testing.plugin
   next_pages =
       root_pages
       notes/pages
   next_components = true
   next_clear_cache = true

The page import happens in a session-scoped autouse fixture, before the first test runs.
The loader memoises each absolute directory, so listing the same root twice imports it once.

With the default ``LAZY_COMPONENT_MODULES = False``, ``AppConfig.ready`` imports every routed ``page.py`` and every ``component.py`` and registers the component folders of the page trees, and every ``request_started`` repeats that walk once the routes or the settings move.
``next_pages`` and ``next_components`` are therefore needed only under ``LAZY_COMPONENT_MODULES = True``, where that walk waits for the first request, or for a ``page.py`` outside a routed tree.
``next_components`` also registers the components folders the configured page trees carry, so a component beside a page resolves in a test that renders it before any request.
See :ref:`ref-settings` for the description of that flag.

``next_clear_cache`` drops the default cache in an autouse fixture that runs before every test.
A suite that memoises page context or renders through a cached backend needs that isolation, and a suite that never touches the cache leaves the option off.

Fixtures
~~~~~~~~

The plugin ships the fixtures below for a test to ask for by name.

``next_client``
   A fresh ``NextClient`` for a single test.
   The name is deliberate.
   Calling it ``client`` would shadow the ``client`` fixture pytest-django provides, so a test that wants Django's plain client keeps asking for ``client`` and a test that wants the framework client asks for ``next_client``.

``rendered_boundary_errors``
   Opens ``boundary_errors("render")`` for the whole test, so a failed boundary keeps its error UI in the response instead of re-raising, see `Testing deferred boundaries`_.

.. code-block:: python
   :caption: tests/test_index.py

   from next.testing import NextClient

   def test_index(next_client: NextClient) -> None:
       response = next_client.get("/")
       assert response.status_code == 200

The other fixtures are autouse and no test names them.
``next_pages`` reads the page and component options once per session, and ``next_cache_isolation`` clears the cache before each test.
The session fixture shares its name with the ini option it reads.

Registry state between tests
----------------------------

Action and component registrations are side effects of importing ``page.py`` and ``component.py`` modules.
With the default ``LAZY_COMPONENT_MODULES = False``, ``AppConfig.ready`` imports every routed ``page.py`` and every ``component.py`` once per process, and the registries stay as they are between tests.
``next_pages`` in ``pytest.ini`` covers a project under ``LAZY_COMPONENT_MODULES = True`` or a ``page.py`` outside a routed tree, and every project under ``examples/`` sets it.

A suite that runs outside pytest, or one that computes its page roots at runtime, calls the eager loaders from ``next.testing.loaders`` directly.

.. code-block:: python
   :caption: conftest.py, hand-rolled equivalent of ``next_pages``

   from pathlib import Path

   import pytest

   from next.testing import eager_load_pages

   PROJECT_ROOT = Path(__file__).resolve().parent

   @pytest.fixture(autouse=True, scope="session")
   def _load_pages() -> None:
       eager_load_pages(PROJECT_ROOT / "notes" / "pages")

Either route runs the ``@context`` and ``@action`` decorators before the first test dispatches a request.

.. note::

   When ``LAZY_COMPONENT_MODULES = True`` in ``NEXT_FRAMEWORK``, bulk import of ``component.py`` modules from configured component roots and of routed ``page.py`` modules is skipped during ``AppConfig.ready``.
   Set ``next_components = true`` in ``pytest.ini``, or call ``eager_load_components()`` from ``next.testing.loaders`` once per session, to import every registered ``component.py`` regardless of the flag.

With the default ``LAZY_COMPONENT_MODULES = False``, ``AppConfig.ready`` imports every routed ``page.py`` and every ``component.py`` and registers the component folders of the page trees, so a suite needs no eager loader.
``eager_load_components()`` registers those folders itself as well, so under the flag the call covers both roots and page trees and no request has to be staged by hand.
See :doc:`/content/howto/test-a-component-in-isolation` for the full recipe.
See :ref:`ref-settings` for the full description of ``LAZY_COMPONENT_MODULES``.

Resetting the framework
~~~~~~~~~~~~~~~~~~~~~~~

``reset_framework()`` is an opt-in helper for tests that mutate ``NEXT_FRAMEWORK`` or rewrite files on disk.
It puts the framework back in the state a freshly configured process holds, the backends rebuilt from the current settings, the route scan, the compiled page and component templates, the per-run check caches, and the failure logs included.

.. warning::

   A reset does not bring import-time registrations back.
   Python does not re-import a module that is already in ``sys.modules``, so ``@action`` handlers and page-tree components registered by earlier imports stay as they are.
   Do not call ``reset_framework()`` from an autouse fixture in an ordinary suite.
   Reserve it for tests that rewrite sources or verify framework state itself.

The test environment runs with ``DEBUG`` off, and the composition cache stats its sources only under ``DEBUG``, so a template rewritten inside one process still renders from the composition built before the rewrite.
Call ``reset_framework()`` after any such rewrite, of a ``.djx`` file, a ``component`` string, a ``scripts.py``, or a ``sitemap.py`` alike.
Wrapping the test in ``override_settings(DEBUG=True)`` works too for a template, because it puts the mtime check back on.
The check reaches a composition built before the override, because the mtime snapshot is recorded whether or not the process watches edits.

Tests that write ``template.djx`` or ``page.py`` files to ``tmp_path`` register fresh state on every run, so a suite dedicated to them resets around each test.

.. code-block:: python
   :caption: conftest.py for a tmp_path suite

   import pytest

   from next.testing import reset_framework

   @pytest.fixture(autouse=True)
   def _isolation():
       reset_framework()
       yield
       reset_framework()

Eager page loading
~~~~~~~~~~~~~~~~~~

``eager_load_pages(base_dir)`` imports every ``page.py`` under a given directory.
It returns the list of imported ``page.py`` paths and raises ``FileNotFoundError`` when the directory does not exist.
A repeated call returns the same paths and executes nothing, because every file goes through the module memo of the page loader.
Use it when a test suite does not go through the full request cycle and must trigger ``@context`` and ``@action`` side-effects manually.
Each file runs through the loader a request uses, so a page imported here never executes a second time as another module, and a page that fails to import raises ``PageModuleImportError`` from ``next.pages`` during setup.

``reset_loaded_pages()`` drops the loaded page modules and the page scan, so a later ``eager_load_pages`` call executes every file again.
It is intended for self-tests of the loader and for the rare case of rewritten ``page.py`` files within one session.
A normal test suite does not call it, since each pytest session starts a fresh interpreter.

.. _topics-testing-urlconf:

Switching the URLconf
~~~~~~~~~~~~~~~~~~~~~

The routes of ``include("next.urls")`` leave out every tree a served URLconf places through ``pages()``, and they are cached until the routers reload.
:func:`~django.test.override_settings` with ``ROOT_URLCONF`` sends ``setting_changed``, which reloads the routers on entry and again on exit, so the test sees the routes of the URLconf it names.

pytest-django's ``@pytest.mark.urls`` assigns ``ROOT_URLCONF`` without that signal, before the test and again after it.
``next.urls`` then keeps the routes built for the previous URLconf.
A tree the previous URLconf placed through ``pages()`` stays out of ``next.urls`` and answers nowhere, and a tree the new URLconf places answers under its new prefix and under its old route as well.
A test that switches to a URLconf with ``pages()`` includes, or away from one, therefore uses ``override_settings``.

.. code-block:: python
   :caption: tests/test_staff.py

   from django.test import override_settings

   from next.testing import NextClient

   @override_settings(ROOT_URLCONF="tests.staff_urls")
   def test_staff_log(next_client: NextClient) -> None:
       assert next_client.get("/staff/log/").status_code == 200

Code that assigns ``ROOT_URLCONF`` directly calls ``route_manager.reload()`` from ``next.urls`` after each assignment, the one that restores the old value included.

.. _topics-testing-hosts:

Testing a host with its own URLconf
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A project whose middleware sets ``request.urlconf`` by host needs no switched setting in a test.
The client sends the ``Host`` header, the middleware picks the URLconf, and ``URLCONFS`` already names it, see :ref:`topics-file-router-urlconfs`.

.. code-block:: python
   :caption: tests/test_blog.py

   from next.testing import NextClient

   def test_post_answers_on_the_blog_host_alone() -> None:
       blog = NextClient(headers={"host": "blog.example.com"})

       assert blog.get("/posts/launch-day/").status_code == 200
       assert NextClient().get("/posts/launch-day/").status_code == 404

The header has to name a host of ``ALLOWED_HOSTS``, and a client without it sends ``testserver``, which the middleware leaves to ``ROOT_URLCONF``.
A test that declares a URLconf of its own overrides ``NEXT_FRAMEWORK`` with ``URLCONFS`` through ``override_settings``, which reloads the routers as ``ROOT_URLCONF`` does.
The helpers that work out an address without a request, ``get_action_url``, ``resolve_action_url``, ``boundary_token``, and ``get_boundary``, take the URLconf as a ``urlconf`` keyword, since no middleware has run for them.
``post_action`` posts to the address under ``ROOT_URLCONF``.
A host that includes ``next.urls`` under another prefix takes a plain ``post`` to the address of ``get_action_url`` instead.

.. code-block:: python
   :caption: tests/test_blog.py

   from next.testing import NextClient

   def test_comment_is_saved_on_the_blog_host() -> None:
       blog = NextClient(headers={"host": "blog.example.com"})
       url = blog.get_action_url("add_comment", urlconf="config.blog_urls")

       response = blog.post(url, {"_next_form_origin": "/posts/launch-day/", "body": "Nice"})

       assert response.status_code == 302

NextClient
----------

``NextClient`` subclasses Django's ``Client`` and adds ``post_action``, ``get_action_url``, ``get_zones``, ``navigate``, ``get_stream``, and the boundary helpers ``boundary_token``, ``get_boundary``, ``follow_boundary``, and ``reload_boundary``.
Every request it sends holds the failures its boundaries contain and re-raises the first one once the response is complete, so a broken component fails its test.
``AsyncNextClient`` does the same over :class:`~django.test.AsyncClient`, with awaitable methods, for an async test.
``post_action`` and ``get_action_url`` resolve an action name through ``resolve_action_url`` before delegating to the underlying client.

.. code-block:: python
   :caption: tests/test_index.py

   from next.testing.client import NextClient

   def test_index() -> None:
       response = NextClient().get("/")
       assert response.status_code == 200

Every inherited method behaves as documented for :class:`django.test.Client`, including ``follow=True``.

The request the view served stays on ``response.wsgi_request``, so a test reads why the page rendered from ``request.next.purpose``.

.. code-block:: python
   :caption: tests/test_index.py

   from next.requests import Purpose
   from next.testing.client import NextClient

   def test_index_is_a_document() -> None:
       response = NextClient().get("/")
       assert response.wsgi_request.next.purpose is Purpose.DOCUMENT

Posting to actions
~~~~~~~~~~~~~~~~~~

``NextClient.post_action`` resolves an action name to its URL and posts the data in one call.
Its required ``origin`` keyword names the page that renders the form.

.. code-block:: python
   :caption: tests/test_create_action.py

   from next.testing.client import NextClient

   def test_create_note(db) -> None:
       response = NextClient().post_action(
           "create_note", {"title": "Test", "body": ""}, origin="/"
       )
       assert response.status_code == 302

The ``origin`` keyword fills the hidden ``_next_form_origin`` field the ``{% form %}`` tag emits in the browser.
The dispatcher resolves that URL on every action POST, for the URL kwargs, the authorization of the page, and the re-render on a validation failure, and answers HTTP 400 without it.

.. code-block:: python
   :caption: tests/test_create_action.py

   from next.testing.client import NextClient

   def test_blank_title_rerenders(db) -> None:
       response = NextClient().post_action("create_note", {"title": ""}, origin="/")
       assert response.status_code == 200

A value already present in ``data`` under ``_next_form_origin`` wins over the keyword, so protocol-level tests can drive the raw field directly.
A test that asserts the HTTP 400 rejection of a POST without the field posts to ``get_action_url`` through the inherited ``post`` instead.

``NextClient.get_action_url`` returns the dispatch URL without posting, for tests that need the URL itself.
Both methods resolve the name through ``resolve_action_url`` from ``next.testing.actions``.
An unknown name raises ``FormActionNotFoundError`` from ``next.forms``.

An action declared in a ``page.py`` belongs to that page, so a create page and an edit page may both name theirs ``wallet_form``.
The ``page`` keyword of both methods names the ``page.py`` the test means, or the directory that holds it.

.. code-block:: python
   :caption: tests/test_wallet_edit.py

   from next.testing import NextClient

   EDIT = "budget/pages/wallets/[int:wallet]/edit"

   def test_rename(db, wallet) -> None:
       response = NextClient().post_action(
           "wallet_form",
           {"name": "Cash"},
           origin=f"/wallets/{wallet.pk}/edit/",
           page=EDIT,
       )
       assert response.status_code == 302

Without ``page`` a name that several files declare raises ``LookupError`` listing each of them, rather than posting to whichever page was imported first.
Only a page-scoped name is checked this way, since a shared name is one per project.
A relative path resolves against ``BASE_DIR``, the root ``manage.py routes`` and ``manage.py permissions`` print their paths from, so a path copied from either table works as is.
An absolute path is used as is, and without ``BASE_DIR`` a relative path resolves against the working directory.

Partial requests
~~~~~~~~~~~~~~~~

The client stamps the partial switch, the zone list, and the client asset version for you.
Pass ``partial=True`` to ``post_action`` to turn the POST into a patch request, or pass the zone names to scope it to them.
``partial`` accepts one name or a tuple of names.

.. code-block:: python
   :caption: tests/test_partial_action.py

   from next.testing.client import NextClient, envelope_of

   def test_partial_morph(db) -> None:
       response = NextClient().post_action(
           "create_note",
           {"title": "hi"},
           origin="/",
           partial="notes",
       )
       envelope = envelope_of(response)
       assert "notes" in envelope.zone_targets()

``NextClient.get_zones(url, zones)`` GETs a URL as a partial request for the named zones.
``zones`` is one name or a tuple of names.
Both ``post_action`` and ``get_zones`` accept a ``version=`` keyword that stamps the ``X-Next-Version`` header so tests can drive the version-sync branch.

.. code-block:: python
   :caption: tests/test_partial_get.py

   from next.testing.client import NextClient, envelope_of

   def test_zone_get() -> None:
       response = NextClient().get_zones("/notes/", "notes")
       envelope = envelope_of(response)
       assert envelope.zone_targets() == ["notes"]

Both methods forward any extra keyword argument to the underlying request as a WSGI META key, so the remaining protocol headers reach the server unchanged.
Pass ``HTTP_X_NEXT_VALIDATE="title"`` to drive the validate-only branch, ``HTTP_X_NEXT_MERGE="append"`` to drive a paginating merge, and ``HTTP_X_NEXT_ORIGIN`` to name the host page.

``envelope_of(response)`` decodes a patch response into a ``PartialEnvelope``.
It raises ``AssertionError`` when the response is not a patch envelope, so a navigation fallback never passes a structural assertion.
Its accessors read the ops, the zone targets, and the toasts of the envelope without parsing HTML, see :ref:`ref-testing-client`.
See :doc:`/content/topics/partial-rendering/index` for the zone and patch model these helpers exercise.

Client router navigation
~~~~~~~~~~~~~~~~~~~~~~~~

``NextClient.navigate(path, origin=...)`` sends the request the client router sends for a link from the ``origin`` page to ``path``, with the layouts that origin shows declared.
It returns a ``Navigation`` that holds the ``response``, the parsed ``envelope``, and the cut the page view chose, as ``kind`` and the ``kept`` layouts.
``declared_layouts(document)`` reads the declaration out of a rendered document, so a test that already holds the origin response passes it as ``layouts=`` and skips the extra load of the origin.
``Navigation.layouts`` carries the declaration for the next step, so one navigation chains into the next.
See :doc:`/content/ref/testing` for every argument and field and a full example.

Render a page
-------------

Use ``next.testing.rendering`` to render a page without an HTTP round trip.

.. code-block:: python
   :caption: tests/test_render.py

   from next.testing.rendering import render_page

   def test_index_body() -> None:
       html = render_page("notes/pages/page.py")
       assert "Notes" in html

``render_page`` reads the static body source, the ``template`` attribute or a registered file template such as ``template.djx``, then runs context functions and the asset collector.
It does not invoke a ``render()`` function declared in ``page.py``.
Use ``NextClient`` for pages whose body is built by ``render()``.
Use it for snapshot tests and template assertion tests that do not need URL routing.

Pass an ``HttpRequest`` as the second positional argument to supply a custom request.
When omitted the helper synthesises one through ``RequestFactory().get("/")`` so context functions and the asset collector see a real request object.
Extra keyword arguments are forwarded to the underlying ``page.render`` call as URL kwargs, which feeds them into ``DUrl`` markers and other URL-scoped providers.

.. code-block:: python
   :caption: tests/test_render.py

   from django.test import RequestFactory

   from next.testing.rendering import render_page

   def test_index_with_request() -> None:
       request = RequestFactory().get("/?debug=1")
       html = render_page("notes/pages/page.py", request)
       assert "Notes" in html

``render_component_by_name`` renders one component the same way.
It takes ``at``, the template path the component is referenced from, which is what drives which components are visible.
The same path is seeded as the ambient template path of the body, so a nested ``{% component %}`` resolves from it too, and a ``context`` entry naming that key wins over the seed.
Pass ``collector=`` an ``AssetCollector`` to capture the co-located assets of the component and of anything it nests.

Capture signals
---------------

``SignalRecorder`` subscribes to one or more signals on enter and unsubscribes on exit.

.. code-block:: python
   :caption: tests/test_signals.py

   from next.signals import action_dispatched
   from next.testing.capture import SignalRecorder
   from next.testing.client import NextClient

   def test_emits(db, django_capture_on_commit_callbacks) -> None:
       with SignalRecorder(action_dispatched) as recorder:
           with django_capture_on_commit_callbacks(execute=True):
               NextClient().post_action("create_note", {"title": "hi"}, origin="/")
       assert len(recorder.events) == 1
       event = recorder.events[0]
       assert event.kwargs["action_name"] == "create_note"

``action_dispatched`` waits for the commit of the action, so the test runs the commit callbacks, see `Effects that wait for the commit`_.
The recorder holds a list of ``SignalEvent`` instances with ``signal``, ``sender``, and ``kwargs`` attributes.
``SignalRecorder`` accepts one or more signals and raises ``ValueError`` when constructed with none.
``events`` carries every capture in emission order, ``events_for``, ``first_for``, and ``last_for`` narrow that list to one signal, ``clear`` empties it without disconnecting, and the recorder is iterable and supports ``len()``.
See :doc:`/content/ref/testing` for the signatures.

``start()`` connects its receivers without a weak reference, and ``stop()`` is what disconnects them, so a recorder driven by hand rather than by a ``with`` statement needs its ``stop()`` call.
That holds for a plain ``SignalRecorder`` and for every wrapper below, and a recorder left running keeps appending events for the rest of the session.

The convenience wrappers below cover the common multi-signal cases.

``capture_signals(*signals)`` returns a started ``SignalRecorder`` and reads well in ``with`` statements.

.. code-block:: python
   :caption: tests/test_signals.py

   from next.signals import action_dispatched, page_rendered
   from next.testing.capture import capture_signals
   from next.testing.client import NextClient

   def test_dispatch_and_render(db, django_capture_on_commit_callbacks) -> None:
       with capture_signals(action_dispatched, page_rendered) as recorder:
           with django_capture_on_commit_callbacks(execute=True):
               NextClient().post_action("create_note", {"title": "hi"}, origin="/")
       assert len(recorder.events_for(action_dispatched)) == 1
       dispatch = recorder.first_for(action_dispatched)
       assert dispatch.kwargs["action_name"] == "create_note"

A signal fires for every request and stream in the process, so a count can pick up emissions of work the test does not own, such as a thread it started or a response finalized late.
``where=`` takes a callable on each ``SignalEvent`` and records only the events it accepts, so ``events``, ``len()``, ``first_for``, and ``last_for`` all see the scoped list.
``of_request(request)`` keeps the events whose ``request`` argument is that request, which covers the SSE, page stream, and boundary signals.
``of_connection(stream)`` keeps the ``stream_subscribed`` and ``stream_unsubscribed`` events whose ``connection`` argument is that stream.
``SignalRecorder`` accepts the same ``where=`` keyword.

.. code-block:: python
   :caption: tests/test_signals.py

   from django.test import RequestFactory

   from next.partial import PatchEventStream
   from next.signals import sse_stream_closed
   from next.testing.capture import capture_signals, of_request

   def test_closes_once() -> None:
       request = RequestFactory().get("/")
       with capture_signals(sse_stream_closed, where=of_request(request)) as recorder:
           list(PatchEventStream(request, []).streaming_content)
       assert len(recorder) == 1

``capture_framework_signals()`` attaches to every name in ``next.signals.__all__``, which helps integration tests assert ordering without listing signals by hand.
It returns an already started recorder.

.. code-block:: python
   :caption: tests/test_signals.py

   from next.signals import form_validation_failed, page_rendered
   from next.testing.capture import capture_framework_signals
   from next.testing.client import NextClient

   def test_failure_signals_before_rerender(db) -> None:
       with capture_framework_signals() as recorder:
           NextClient().post_action("create_note", {"title": ""}, origin="/")
       order = [event.signal for event in recorder]
       assert order.index(form_validation_failed) < order.index(page_rendered)

.. _topics-testing-on-commit:

Effects that wait for the commit
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

``action_dispatched``, ``wizard_step_submitted``, ``wizard_completed``, the success flash of an action, and the clearing of a finished wizard draft run once every transaction around the action commits.
pytest-django wraps a ``db`` test in a transaction that never commits, and so does Django's ``TestCase``, so those effects stay queued unless the test runs the callbacks.
Wrap the post in ``django_capture_on_commit_callbacks(execute=True)``, the pytest-django fixture, or in ``self.captureOnCommitCallbacks(execute=True)`` of ``TestCase``.

The ``SignalRecorder`` and ``capture_signals`` examples above wrap their post that way.
A test under ``django_db(transaction=True)`` or a ``TransactionTestCase`` commits for real and needs neither.

Action helpers
--------------

``next.testing.actions`` exposes ``resolve_action_url`` and ``build_form_for``.
``resolve_action_url`` turns an action name into its dispatch URL.
``build_form_for`` builds a bound form for an action so a unit test can assert validation without HTTP.
Both raise ``FormActionNotFoundError`` from ``next.forms`` for an unknown action name, with the closest registered names rendered into the message.
``build_form_for`` raises ``LookupError`` for an action registered without a form class, which covers a handler-only action and a wizard alike, and the message points at posting to ``resolve_action_url`` with the test client instead.

It constructs the class with ``data`` and the extra keywords alone, so the dispatcher hooks ``get_initial``, ``get_form_kwargs``, and ``Meta.instance_from_url`` do not run, and an edit test passes ``instance=`` itself.
Unlike ``resolve_action_url`` it takes no ``page`` keyword and imports no pages, so load the pages first through ``next_pages`` or ``eager_load_pages``.

.. code-block:: python
   :caption: tests/test_action_helpers.py

   from next.testing.actions import build_form_for, resolve_action_url

   def test_form_validates(db) -> None:
       assert resolve_action_url("create_note").startswith("/_next/form/")
       form = build_form_for("create_note", {"title": "Direct", "body": ""})
       assert form.is_valid()

Testing a guard
---------------

``login_required`` and ``permission_required`` are enforced by the dispatcher rather than by the page that rendered the form, so the assertion belongs on a POST to the dispatch endpoint.
An untested guard is an absent guard, and the two refusals differ enough that each one earns its own test.

An anonymous caller is redirected to ``settings.LOGIN_URL`` with the validated posted origin in the ``next`` parameter.

.. code-block:: python
   :caption: tests/test_guards.py

   from django.conf import settings

   from next.testing.client import NextClient

   def test_anonymous_is_redirected_to_login(db) -> None:
       response = NextClient().post_action("delete_note", {"id": "1"}, origin="/notes/")
       assert response.status_code == 302
       assert response["Location"].startswith(settings.LOGIN_URL)
       assert "next=/notes/" in response["Location"]

An authenticated caller missing one of the declared permissions raises ``PermissionDenied``, which Django renders as a 403.

.. code-block:: python
   :caption: tests/test_guards.py

   from django.contrib.auth import get_user_model

   from next.testing.client import NextClient

   def test_permission_is_enforced(db) -> None:
       user = get_user_model().objects.create_user("reader", password="secret")
       client = NextClient()
       client.force_login(user)
       response = client.post_action("delete_note", {"id": "1"}, origin="/notes/")
       assert response.status_code == 403

Granting that permission to the same user and asserting the handler runs is the third case, which is what proves the guard admits as well as refuses.
The ``check_permissions`` and ``has_object_permission`` hooks are enforced on the same endpoint and are tested the same way, except that a hook returning an ``HttpResponse`` surfaces as that response instead of a 403.
A wizard guard is enforced on every step submission, so the same two tests apply to each step URL.
See :doc:`/content/topics/forms/actions` for the declarations themselves.

HTML utilities
--------------

``next.testing.html`` provides assertions for inspecting rendered HTML fragments.

.. code-block:: python
   :caption: tests/test_html.py

   from next.testing.client import NextClient
   from next.testing.html import assert_has_class, find_anchor
   from next.testing.rendering import render_component_by_name

   def test_index_links_to_note() -> None:
       html = NextClient().get("/").content.decode()
       anchor = find_anchor(html, text="First")
       assert "First" in anchor

   def test_card_class() -> None:
       html = render_component_by_name(
           "note_card",
           at="notes/pages/template.djx",
           props={"note": {"title": "First"}},
       )
       assert_has_class(html, "note-card")

See :doc:`/content/howto/test-a-component-in-isolation` for the full component recipe.
``find_anchor`` returns the matching anchor tag and raises ``LookupError`` when no anchor matches the filters, see :func:`next.testing.html.find_anchor` for the accepted keywords.
``assert_has_class`` and ``assert_missing_class`` check the class list of the first start tag in the fragment.

``find_form`` picks a form out of a rendered page by its ``action``, by a substring the block must hold, or by one it must not hold.
``form_action`` reads the ``action`` attribute of the fragment's first tag, ``form_fields`` returns every named input as a name to value mapping, and ``hidden_fields`` narrows that to the hidden inputs the dispatcher expects echoed back on submit.

.. code-block:: python
   :caption: tests/test_form_markup.py

   from next.testing.actions import resolve_action_url
   from next.testing.client import NextClient
   from next.testing.html import find_form, form_action, form_fields, hidden_fields

   def test_create_form_carries_its_origin() -> None:
       html = NextClient().get("/").content.decode()
       form = find_form(html, action=resolve_action_url("create_note"))
       assert form_action(form) == resolve_action_url("create_note")
       assert hidden_fields(form)["_next_form_origin"] == "/"
       assert "title" in form_fields(form)

The ``_next_form_origin`` value read back here is the same field ``NextClient.post_action`` fills through its ``origin`` keyword, so a test can assert that the page renders the origin the dispatcher later re-renders.

``init_payload`` decodes the ``Next._init(...)`` bootstrap object the asset manager writes into every rendered page, which is where the client runtime reads the CSRF header name and token.

.. code-block:: python
   :caption: tests/test_bootstrap.py

   from next.testing.client import NextClient
   from next.testing.html import init_payload

   def test_page_bootstraps_csrf() -> None:
       html = NextClient().get("/").content.decode()
       payload = init_payload(html)
       assert payload["$csrf"]["header"] == "X-CSRFToken"

``find_form`` and ``find_anchor`` span from the start tag to the first matching end tag, so an element written without its closing tag is never found.
Neither finder matches inside a comment or a script body.

Patching
--------

``next.testing.patching`` provides context managers that swap one framework part for the duration of a block, and :ref:`ref-testing-patching` lists them.

An ``AssetCollectorProxy`` is yielded by ``patch_asset_collector()``.
Its ``.collector`` attribute holds the collector most recently built inside the block, so a page that renders twice leaves the second one, and a test can assert on the emitted styles and scripts without parsing HTML.
Pass ``factory=`` to swap the collector implementation entirely.
The callable runs in place of the default ``create_collector`` and returns a custom ``AssetCollector`` for the duration of the block.

Use ``patch_asset_collector()`` to inspect which assets a page emits.

.. code-block:: python
   :caption: tests/test_asset_capture.py

   from next.testing.client import NextClient
   from next.testing.patching import patch_asset_collector

   def test_collects_styles() -> None:
       with patch_asset_collector() as proxy:
           NextClient().get("/")
       assert proxy.collector is not None
       styles = proxy.collector.assets_in_slot("styles")
       assert len(styles) > 0

.. code-block:: python
   :caption: tests/test_settings.py

   from next.testing.client import NextClient
   from next.testing.patching import override_next_settings

   def test_with_strict_context() -> None:
       with override_next_settings(STRICT_CONTEXT=True):
           response = NextClient().get("/")
       assert response.status_code == 200

The patch reverts on exit, so the next test sees the original configuration.
The merge is shallow.
A key supplied as a keyword replaces the whole value under that name, so overriding one entry of a nested mapping drops its siblings for the block.
The helper wraps Django's ``override_settings``, so the ``settings_reloaded`` chain fires and the framework managers rebuild against the patched configuration inside the block.

``override_dependency`` binds a stub value to a ``Depends("name")`` registration for the block, and restores the previous registration on exit.

.. code-block:: python
   :caption: tests/test_theme.py

   from next.testing.client import NextClient
   from next.testing.patching import override_dependency

   def test_stubbed_theme() -> None:
       with override_dependency("layout_theme", {"name": "Stub"}):
           response = NextClient().get("/")
       assert b"Stub" in response.content

``override_provider`` prepends a provider instance to the resolver's provider list for the block.
The prepended provider wins over every auto-registered provider that would otherwise claim the same parameter.
Implement the ``ParameterProvider`` protocol on a plain class for the stub, because subclassing ``RegisteredParameterProvider`` registers the provider globally.
The protocol asks for ``static_can_handle`` beside ``can_handle`` and ``resolve``, and returning ``None`` from it keeps the stub a runtime candidate for every parameter.
The method is mandatory, and a stub that omits it is refused with a ``TypeError`` naming the class as ``override_provider`` hands it to the resolver.
``compile_resolve`` stays optional and lives on the separate ``CompilingParameterProvider`` protocol, so a stub that defines none still satisfies ``ParameterProvider`` and is asked for its ``resolve`` on every replay.

.. code-block:: python
   :caption: tests/test_providers.py

   from next.testing.deps import resolve_call
   from next.testing.patching import override_provider

   class EveryIntIsSeven:
       def can_handle(self, param, context) -> bool:
           return param.annotation is int

       def resolve(self, param, context) -> int:
           return 7

       def static_can_handle(self, param) -> bool | None:
           return None

   def count_notes(limit: int) -> int:
       return limit

   def test_provider_wins() -> None:
       with override_provider(EveryIntIsSeven()):
           kwargs = resolve_call(count_notes)
       assert kwargs == {"limit": 7}

``override_form_action`` registers a handler under an action name for the block.
It snapshots the action registry and the registration diagnostics on entry and restores both on exit, so an action the project already registered under that name survives the block and no false :checkcode:`next.forms.E001` collision outlives it.
The override is a shared action with no guard that answers over HTTP alone, so a guard or a tunnel test registers its action through a page module instead.
The override claims the name binding, which means it wins name lookup even when such an action exists.
Pass ``form_class=`` to give the override a form, which is what ``build_form_for`` and a bound dispatch need.

.. code-block:: python
   :caption: tests/test_stub_action.py

   from django import forms

   from next.testing.client import NextClient
   from next.testing.patching import override_form_action

   class TitleForm(forms.Form):
       title = forms.CharField()

   def test_stub_action_receives_post() -> None:
       seen: list[str] = []

       def handler(form: TitleForm) -> None:
           seen.append(form.cleaned_data["title"])

       with override_form_action("create_note", handler, form_class=TitleForm):
           NextClient().post_action("create_note", {"title": "Stub"}, origin="/")
       assert seen == ["Stub"]

``override_component_backends`` takes backend config dicts positionally and replaces ``COMPONENT_BACKENDS`` for the block.
It reads the manager's backends on entry, so the swap takes effect immediately rather than on the next render.
The example below points a temporary root at ``tmp_path / "_components"``, the folder that directly holds the ``info_card/`` component directory, because the scanner reads only the immediate children of a ``DIRS`` root.

.. code-block:: python
   :caption: tests/test_components.py

   from next.testing.patching import override_component_backends
   from next.testing.rendering import render_component_by_name

   def test_component_from_temporary_root(tmp_path) -> None:
       config = {
           "BACKEND": "next.components.FileComponentsBackend",
           "DIRS": [str(tmp_path / "_components")],
       }
       with override_component_backends(config):
           html = render_component_by_name("info_card", at=tmp_path / "template.djx")
       assert "info-card" in html

Resolution context doubles
--------------------------

``next.testing.deps.make_resolution_context`` builds a ``ResolutionContext`` for unit tests on providers.
``next.testing.deps.resolve_call`` resolves a callable's dependencies and returns the kwargs mapping.
Both accept ``request``, ``form``, ``url_kwargs``, and ``context_data``, and ``make_resolution_context`` also takes ``cleaned_data`` together with a prepared ``cache`` and ``stack`` when a test wants to read either afterwards.

.. code-block:: python
   :caption: tests/test_providers.py

   from next.testing.deps import make_resolution_context

   def test_context_carries_url_kwargs() -> None:
       context = make_resolution_context(url_kwargs={"id": 7})
       assert context.url_kwargs["id"] == 7

Pass ``resolve_call`` a callable whose annotated parameters a provider can fill, then assert on the returned mapping.
Use these helpers for testing custom providers without booting the router.

.. _topics-testing-boundaries:

Testing deferred boundaries
---------------------------

``NextClient.get_stream(url)`` reads a page with ``stream`` boundaries as a threaded server streams it, and returns a ``StreamedPage`` with the ``shell`` that carries the loading UI, the ``chunks`` that settle each boundary, and ``final_html()``, the page with every chunk applied.
``StreamedPage.boundary(name)`` returns the chunk of one boundary by its component name or the path a page boundary is named by.
``NextClient.get_boundary(url, name)`` reloads a client-trip component the way the browser does, and ``NextClient.reload_boundary(url, token)`` sends a token as it is and returns the raw response, so a test reads the refusal that a token minted for another client earns.
A boundary that fails re-raises in the test unless the block runs under ``boundary_errors("render")``, and ``recorded_failures()`` collects every failure a boundary contains inside the block.
``boundary_gate(component=...)`` holds a job until the test releases it, ``gated(name)`` does the same for a component name without checking that a source holds it, and ``parallel_boundaries()`` runs the jobs of the block on the pool.
The recipe with every helper is :doc:`/content/howto/test-a-page-with-deferred-boundaries`.

.. _topics-testing-realtime:

Testing realtime
----------------

``next.testing.realtime`` covers the realtime transports and the broker between them.
``memory_broker()`` serves realtime from a fresh ``MemoryBroker`` for a block, so wrap every test that publishes in it and no message or sequence number leaks into the next test.
``capture_published(*topics)`` records what ``publish`` and ``apublish`` send, and ``SseReader`` parses a streaming SSE response into ``SseEvent`` values.

``WebSocketCommunicator`` drives an ASGI application through one WebSocket connection.
``issue_socket_ticket`` issues a ticket through the configured binding, and ``override_websocket_mount()`` hands back the process-wide ``ws`` flag that building the socket application sets.
The full SSE and WebSocket examples live in the Realtime section of :ref:`ref-testing`.

A replay log, a presence record, an access recheck, and a socket deadline expire by the bound clock, so a test moves a ``ManualClock`` rather than waiting.
Bind the clock before the broker or the socket is built, since both keep instants of the clock they were built under.
A ``RedisBroker`` expires its keys by the time of the Redis server instead, see :ref:`ref-ports-clock` for the waits no test clock moves.

.. code-block:: python
   :caption: rooms/tests/test_presence.py

   from next.testing import ManualClock, memory_broker

   def test_a_silent_tab_leaves_the_room() -> None:
       with ManualClock() as clock, memory_broker() as broker:
           broker.join("room:42", "tab", None, 30)
           assert broker.presence("room:42").count == 1
           clock.advance(30)
           assert broker.presence("room:42").count == 0

WebSocket handshakes, access rechecks, session reads, ``identify``, and transforms run on the ``REALTIME["WORKER_POOL"]`` threads, each with database connections of its own.
Those connections never see the rows of a test transaction that has not committed, so a test of a signed-in stream runs under ``django_db(transaction=True)`` or in a ``TransactionTestCase``.

.. _topics-testing-custom-backend:

Testing a custom backend
------------------------

``next.testing`` ships no contract suite for a ``PageBackend``, so the suite of a backend asserts these invariants itself.
The URL checks walk only the page trees ``page_roots()`` reports, so a pattern a backend builds from rows reaches no conflict or name check.

1. The constructor takes its ``PAGE_BACKENDS`` entry as the one argument.
2. ``generate_urls()`` answers while its source is unreadable, such as a table before its migration, rather than failing the URLconf.
3. Every reverse name is unique within the ``next`` namespace, and no two patterns share a path with each other or with a file route.
4. A pattern that serves a page reuses the callback of a page view, which carries ``next_page_path``, or the backend answers ``serves_page()`` for it, so the client router needs no probe.
5. A change of the source reaches the routes through ``route_manager.reload()``.

The module below asserts each invariant for the ``LandingPageBackend`` of :doc:`/content/howto/write-a-page-backend`, one test per item.
A backend of another source swaps the entry, the model, and the patched read.

.. code-block:: python
   :caption: landings/tests/test_backend_contract.py

   from collections.abc import Callable
   from unittest import mock

   import pytest
   from django.db.utils import DatabaseError
   from django.urls import URLPattern, reverse
   from landings.backends import LandingPageBackend
   from landings.models import Landing

   from next.testing import override_next_settings

   ENTRY = {
       "BACKEND": "landings.backends.LandingPageBackend",
       "APP_DIRS": True,
       "DIRS": [],
       "PAGES_DIR": "pages",
   }

   def patterns_of(backend: LandingPageBackend) -> list[URLPattern]:
       return [url for url in backend.generate_urls() if isinstance(url, URLPattern)]

   def test_constructor_takes_its_entry() -> None:
       assert isinstance(LandingPageBackend(ENTRY), LandingPageBackend)

   def test_unreadable_source_keeps_the_urlconf() -> None:
       backend = LandingPageBackend(ENTRY)
       with mock.patch.object(Landing.objects, "values_list", side_effect=DatabaseError):
           assert isinstance(backend.generate_urls(), list)

   @pytest.mark.django_db
   @pytest.mark.parametrize(
       "key",
       [lambda url: url.name, lambda url: str(url.pattern)],
       ids=["name", "path"],
   )
   def test_no_two_patterns_share(key: Callable[[URLPattern], object]) -> None:
       Landing.objects.create(slug="spring", vanity_path="spring-sale/")
       values = [key(url) for url in patterns_of(LandingPageBackend(ENTRY))]
       values = [value for value in values if value is not None]
       assert len(values) == len(set(values))

   @pytest.mark.django_db
   def test_row_patterns_serve_a_page() -> None:
       Landing.objects.create(slug="spring", vanity_path="spring-sale/")
       backend = LandingPageBackend(ENTRY)
       rows = [url for url in patterns_of(backend) if url.name == "landing_vanity_spring"]
       assert rows
       assert all(backend.serves_page(url) for url in rows)

   @pytest.mark.django_db
   def test_new_row_reaches_the_routes() -> None:
       with override_next_settings(PAGE_BACKENDS=[ENTRY]):
           Landing.objects.create(slug="summer", vanity_path="summer-sale/")
           assert reverse("next:landing_vanity_summer") == "/summer-sale/"

A test builds the backend under ``override_next_settings(PAGE_BACKENDS=[...])`` and asserts on the patterns ``generate_urls()`` returns, the way :ref:`topics-extending-testing` loads a form action backend.
:doc:`/content/howto/write-a-page-backend` tests a reload of such a backend with ``SignalRecorder``.

System checks
-------------

Pytest can run ``manage.py check`` as part of the suite.

.. code-block:: python
   :caption: tests/test_checks.py

   from django.core.management import call_command

   def test_no_check_warnings() -> None:
       call_command("check", fail_level="WARNING", verbosity=0)

``call_command("check")`` on its own raises only when a check reports an error, so a framework warning such as a shadowed component name passes silently.
A suite that wants the warnings gated too passes ``fail_level="WARNING"``.
A test that rewrites the page or component tree in place and runs the checks again calls ``reset_framework()`` from ``next.testing`` first, because the per-run check caches otherwise keep the tree the first run scanned.

That run already reports :checkcode:`next.pages.E007` for a ``page.py`` that raises on import, :checkcode:`next.components.E013` for a ``component.py`` that does, and :checkcode:`next.partial.E007` for a composed page template that does not compile.
The framework checks registered with ``deploy=True`` stay out of it, because each describes a deployment rather than a development checkout.
A second call turns them on.

.. code-block:: python
   :caption: tests/test_checks.py

   from django.core.management import call_command

   def test_deploy_checks_pass() -> None:
       call_command("check", deploy=True, fail_level="WARNING", verbosity=0)

That run adds :checkcode:`next.defer.E003`, :checkcode:`next.defer.W015`, :checkcode:`next.partial.W006`, :checkcode:`next.assets.W011`, :checkcode:`next.site.W001`, :checkcode:`next.seo.W015`, :checkcode:`next.scripts.W003`, :checkcode:`next.consent.W001`, :checkcode:`next.site.W002`, :checkcode:`next.realtime.W007`, and whatever the ``check_deployment`` hook of the configured broker returns, see :doc:`/content/deployment/checklist` for what each one reports.
A suite that gates on ``fail_level="WARNING"`` runs against settings that name ``SITE["URL"]``, see :doc:`seo/auditing`.
The same suite selects a shared realtime broker, or lists :checkcode:`next.realtime.W007` in ``SILENCED_SYSTEM_CHECKS`` for a single-process deployment, because the default ``MemoryBroker`` keeps topics inside one process.
See :ref:`ref-system-checks` for the full catalog.

See also
--------

.. seealso::

   :doc:`/content/howto/test-a-page-with-actions` for a full end to end flow, a form validation failure, and a signal emission assertion with working code.
   :doc:`/content/ref/testing` for the public API.
   :doc:`/content/topics/signals` for the signal catalog.
