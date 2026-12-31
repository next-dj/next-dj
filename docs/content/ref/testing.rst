.. _ref-testing:

Testing reference
=================

.. _ref-testing-modules:

Module summary
--------------

``next.testing`` exposes a test client, partial envelope decoding, signal recorder, registry isolation, action helpers, HTML utilities, rendering helpers, loaders, patching helpers, dependency context builders, metadata and sitemap assertions, a check on the numbering of an application's check codes, and realtime helpers for the broker, the SSE stream, and the WebSocket.
``next.testing.plugin`` sits apart from that surface as an opt-in pytest plugin and is the only module in the package that imports pytest.
The package imports ``defusedxml`` for ``parse_sitemap``, so it needs the ``testing`` extra, ``next.dj[testing]``.

``next.testing`` groups its helpers into submodules, one per testing job.
Every helper in the table is importable from the ``next.testing`` package as well as from its own submodule, except ``recorded_failures``, ``HeldFailures``, and ``gated``, which only ``next.testing.boundaries`` holds, and the plugin options and fixtures, which pytest supplies once the plugin is loaded.

.. list-table::
   :header-rows: 1
   :widths: 15 45 40

   * - Submodule
     - Helpers
     - Use it for
   * - ``client``
     - ``NextClient``, ``AsyncNextClient``, ``envelope_of``, ``PartialEnvelope``, ``ReloadedBoundary``, ``Navigation``, ``declared_layouts``
     - HTTP against a page or an action, from a sync or an async test, partial zone requests, client router navigations, and structural assertions on a patch envelope.
   * - ``rendering``
     - ``render_page``, ``render_component_by_name``
     - Rendering a page body or a single component without an HTTP round trip.
   * - ``html``
     - ``find_anchor``, ``find_form``, ``form_action``, ``form_fields``, ``hidden_fields``, ``init_payload``, ``assert_has_class``, ``assert_missing_class``
     - Asserting on rendered markup, on a form's target and fields, and on the bootstrap payload.
   * - ``capture``
     - ``SignalRecorder``, ``capture_signals``, ``capture_framework_signals``, ``SignalEvent``, ``of_request``, ``of_connection``
     - Recording signal emissions, scoped to the request or stream a test owns, and reading their payloads.
   * - ``actions``
     - ``build_form_for``, ``resolve_action_url``
     - Validating a form or resolving a dispatch URL without posting.
   * - ``patching``
     - ``override_next_settings``, ``override_dependency``, ``override_provider``, ``override_form_action``, ``override_component_backends``, ``patch_asset_collector``, ``AssetCollectorProxy``
     - Swapping settings, a dependency, a provider, an action, the component backends, or the asset collector for one block.
   * - ``deps``
     - ``resolve_call``, ``make_resolution_context``
     - Unit-testing a custom provider or resolver path.
   * - ``clock``
     - ``ManualClock``
     - Moving the clock every deadline and timer reads by hand, so no test waits on real time, see `Clock`_.
   * - ``loaders``
     - ``eager_load_pages``, ``eager_load_components``, ``reset_loaded_pages``, ``loaded_module``
     - Force-importing pages and components in a suite that skips the request cycle, and reading the module a page or component runs as.
   * - ``isolation``
     - ``reset_framework``
     - Dropping every backend, memo, and compiled template after mutating settings or files on disk.
   * - ``metadata``
     - ``assert_metadata``
     - Asserting the head tags a page renders, with ``None`` for a tag that must be absent.
   * - ``seo``
     - ``parse_sitemap``, ``SitemapUrl``
     - Reading the URLs a sitemap or a sitemap index response lists.
   * - ``streaming``, ``boundaries``, ``tokens``
     - ``read_stream``, ``aread_stream``, ``StreamedPage``, ``StreamedChunk``, ``boundary_errors``, ``boundary_gate``, ``parallel_boundaries``, ``issue_boundary_token``, ``freeze_token_clock``, ``FrozenClock``, ``NoSeal``, ``expire_boundary_token``
     - Reading a streamed page, holding a deferred job, rendering the error UI of a boundary, and minting tokens, see :ref:`topics-testing-boundaries`.
   * - ``boundaries`` alone, imported as ``next.testing.boundaries``
     - ``recorded_failures``, ``HeldFailures``, ``gated``
     - Recording the failures boundaries contain and holding the jobs of a component by name, see :ref:`topics-testing-boundaries`.
   * - ``realtime``
     - ``memory_broker``, ``capture_published``, ``PublishedMessages``, ``SseReader``, ``SseEvent``, ``sse_events``, ``WebSocketCommunicator``, ``MemoryPort``, ``issue_socket_ticket``, ``aissue_socket_ticket``, ``SocketTicket``, ``override_websocket_mount``
     - Isolating the broker, recording publications, and driving an SSE stream or a WebSocket, see :ref:`topics-testing-realtime`.
   * - ``ids``
     - ``code_problems``
     - Asserting that the check codes an application declares are numbered and named by the rules of its label.
   * - ``plugin``
     - ``next_pages``, ``next_components``, ``next_clear_cache``, ``next_client``, ``manual_clock``, ``rendered_boundary_errors``
     - The pytest ini options, the client fixture, the fixture that binds a ``ManualClock``, and the fixture that renders the error UI of a failed boundary, once the plugin is loaded.

Public API
----------

.. automodule:: next.testing
   :members:
   :no-index:

Pytest plugin
~~~~~~~~~~~~~

``next.testing.plugin`` registers the ``next_pages``, ``next_components``, and ``next_clear_cache`` ini options, the autouse ``next_pages`` and ``next_cache_isolation`` fixtures, and the ``next_client``, ``manual_clock`` and ``rendered_boundary_errors`` fixtures, once a project adds ``-p next.testing.plugin`` to its pytest ``addopts``.

.. automodule:: next.testing.plugin
   :members:

.. _ref-testing-client:

Client
~~~~~~

``NextClient`` extends Django's test client with form-action shortcuts and ``get_zones`` for end to end HTTP tests.
``AsyncNextClient`` extends :class:`~django.test.AsyncClient` with the same shortcuts, and holds and re-raises contained failures the same way.
Every shortcut is awaited except ``get_action_url``, and ``get_stream`` reads through ``aread_stream``.
The module also ships ``envelope_of`` and ``PartialEnvelope`` for decoding patch responses.
The helpers read strict JSON, so a body no browser parses, such as one with a ``NaN``, raises ``ValueError``.
``PartialEnvelope`` wraps a raw mapping, or envelope objects through ``PartialEnvelope.from_envelope(envelope)`` or the keyword form ``PartialEnvelope(envelope=envelope)``, and exposes ``version``, ``ops``, and ``assets``, plus ``op_verbs``, ``targets``, ``zone_targets``, ``form_targets``, ``form_meta``, ``toasts``, and ``html_for_zone`` for asserting on the server contract without parsing HTML.
For a view built from objects, ``data`` serializes once and returns the same mapping on every read.
``zone_targets`` lists the zone of every op that addresses one, the ``zone`` a ``refresh`` names on itself included, so a published ``Patches(None).refresh(zone="results")`` reads as ``["results"]``.
``html_for_zone`` raises ``AssertionError`` when no op targets the named zone.
A list with ``{% more %}`` links comes with their zones, so ``get_zones("/feed/", "feed")`` answers one ``morph`` for ``feed`` and one for ``feed-more``.
The reply of an action that renders a zone or writes markup carries the time of that in ``rendered``, so a test that compares two such envelopes whole freezes the clock around both.

``NextClient.navigate(path, *, origin=None, layouts=None, prefetch=False, headers=None, **extra)`` sends the request the client router sends for a link from ``origin`` to ``path``, with ``X-Next-Request``, ``X-Next-Navigate``, ``X-Next-Layouts``, ``X-Next-Origin``, and ``Sec-Fetch-Site: same-origin``, and ``X-Next-Prefetch`` when ``prefetch`` is set.
Without ``layouts`` it loads ``origin`` as a document first and declares the layouts that document shows, and without ``origin`` either it declares none.
That first load is a real ``GET``, so it consumes one-shot state such as flash messages, and a test that already holds the origin response passes ``layouts=declared_layouts(document)`` instead.
``declared_layouts(document)`` reads that declaration out of the layouts block of a rendered document, trimmed to the 32 layouts and the size the client router sends, and raises ``LookupError`` for a document rendered with the router off.
``headers`` and any other keyword pass through to the request, so ``headers={"X-Next-Prefetch": "full"}`` asks for the page a press asks for, ``request.next.depth`` then being ``PrefetchDepth.FULL``, and an ``Accept`` header of ``next.partial.headers.STREAM_ACCEPT`` with ``wsgi.multithread=True``, as a threaded worker serves it, asks for a streamed navigation.

``navigate`` returns a ``Navigation``, which holds the ``response``, the parsed ``envelope``, and the cut the page view chose.
An answer that is no envelope, such as the 404 of a raised ``Http404``, leaves ``envelope`` and ``kind`` as ``None``.
``kind`` is the ``CutKind``, ``slot``, ``body``, or ``visit``, ``kept`` the ids of the layouts the cut keeps on screen, and ``diverged`` and ``reason`` the first layout that did not match and why.
The cut comes from the ``navigation_rendered`` signal, so it needs no ``DEBUG`` header, a hard load answered before any render reads as ``visit`` from the envelope, and an answer with no cut, such as a refused prefetch, leaves ``kind`` as ``None``.
A streamed navigation also fills ``stream`` with the ``StreamedPage`` read to its end, whose opening frame is the ``envelope``.
``layouts`` is the declaration the client sends on the next navigation, so one navigation chains into the next through ``navigate(..., layouts=previous.layouts)``.

.. code-block:: python
   :caption: tests/test_navigation.py

   from next.router import CutKind
   from next.testing import NextClient, declared_layouts

   def test_the_root_layout_stays_on_screen() -> None:
       client = NextClient()
       root = declared_layouts(client.get("/a/").content.decode()).split(".")[0]
       navigation = client.navigate("/b/", origin="/a/")
       assert navigation.kind is CutKind.SLOT
       assert navigation.kept[0] == root

``NextClient.get_boundary(url, name, *, urlconf=None, **props)`` mints a token for the component ``name`` with ``props`` and reloads it, so it reads the session and the user of the client inside the call.
``NextClient.follow_boundary(source, key)`` reloads a client-trip boundary the client already received instead, with the token that source rendered.
The ``source`` is a document response, a zone-refresh response, a ``PartialEnvelope``, or a ``ReloadedBoundary``, whose ops are searched for the wrapper, so a boundary that a reload or a refresh brought in is followed the same way.
It must come from a test client, since the reload reuses the URL of the request behind it, and any other value raises ``TypeError``.
``key`` is the wire id of the wrapper, its stable ``data-next-boundary-key``, or the component name, which is read from each token through the ``open`` of the token backend.
The request is the one the runtime sends, the source URL with its query, ``X-Next-Request``, the wrapper id in ``X-Next-Zone``, and the token in the place the wrapper's ``data-next-carrier`` names.
Both return a ``ReloadedBoundary``, the boundary as the reload settled it, and a missing boundary raises ``LookupError``.
Its ``id`` is the wire id of the wrapper, ``state`` is ``ready`` or ``error``, ``kind`` the ``ErrorKind`` of a failure or ``None``, ``html`` the content that fills the wrapper, ``retry`` the token a failed reload offers to try again with or ``None``, and ``envelope`` and ``response`` what carried it.
``NextClient.boundary_token(url, name, *, urlconf=None, **props)`` mints the token the page at ``url`` gives the component ``name``, bound to the session and the user of the client, and sends no request.
Both resolve ``url`` in ``urlconf`` to mint the token, the active URLconf by default, because no middleware picks one at that point, and ``urlconf`` is therefore no prop of the component, see :ref:`topics-testing-hosts`.
``NextClient.reload_boundary(url, token)`` sends a token as the runtime does, in the configured carrier, and returns the response as is, so a test sends a token another client minted and reads the refusal.
A ``PartialEnvelope`` keeps the ``response`` that carried it, ``None`` for a view built by hand, so ``envelope_of``, ``get_boundary``, and ``follow_boundary`` answers chain into the next ``follow_boundary``.
A lookup by id or key opens no token, and a lookup by name opens one without settling its binding, so it reads neither the session nor the user, and a ``django_assert_num_queries`` block around the call counts only what the reload does.

.. code-block:: python
   :caption: tests/test_shop.py

   from next.testing import NextClient

   def test_the_card_reloads_in_two_queries(django_assert_num_queries) -> None:
       client = NextClient()
       document = client.get("/shop/")
       with django_assert_num_queries(2):
           card = client.follow_boundary(document, "card")
       assert card.state == "ready"

A token bound to its user, under ``BINDING="user"``, is refused for any other account.

.. code-block:: python
   :caption: tests/test_orders.py

   from django.contrib.auth.models import User

   from next.testing import NextClient

   def signed_in(name: str) -> NextClient:
       client = NextClient()
       client.force_login(User.objects.create_user(name))
       return client

   def test_the_owners_token_is_refused_for_another_account(db) -> None:
       owner, intruder = signed_in("owner"), signed_in("intruder")
       token = owner.boundary_token("/orders/", "order-list")
       response = intruder.reload_boundary("/orders/", token)
       assert response.status_code == 403
       assert response["X-Next-Reload"] == "refused"

.. automodule:: next.testing.client
   :members:

Signal capture
~~~~~~~~~~~~~~

``SignalRecorder`` and the ``capture_signals`` wrappers capture framework signal payloads inside a context manager.
They live in ``next.testing.capture``, which leaves the name ``signals`` to the framework signal modules the recorder connects to.

.. automodule:: next.testing.capture
   :members:

.. _ref-testing-clock:

Clock
~~~~~

``ManualClock(start=0.0)`` is a ``Clock`` that stands at ``start`` until ``advance(seconds)`` moves it, so nothing expires before the test says so, see :ref:`ref-ports-clock`.
Entering it binds it to ``clock_slot``, and leaving it binds the clock it replaced, so ``with ManualClock() as clock:`` scopes it to one block.
The ``manual_clock`` fixture of the plugin does the same for one test.

An advance fires every wait and timer that fell due, earliest first.
A thread blocked in ``wait`` or ``take`` returns, and a loop timer is handed to its loop with ``call_soon_threadsafe``, so it runs on the next turn of that loop and never inside ``advance``.
A wait or timer armed at an instant already past fires at once, so a test may advance before or after the code under test starts waiting.
``armed`` answers the instants of the waits and timers still owed, which a test polls to advance only once the code under test waits.
A driver of one response keeps the clock it read when the response started, so a test binds the clock before it opens the response.

.. code-block:: python
   :caption: tests/test_deadline.py

   from next.bridge.deadline import deadline, remaining
   from next.testing import ManualClock

   def test_the_job_sees_the_time_left() -> None:
       with ManualClock() as clock, deadline(30.0):
           clock.advance(10.0)
           assert remaining() == 20.0

.. automodule:: next.testing.clock
   :members:

Isolation
~~~~~~~~~

``reset_framework`` puts the framework back in the state a freshly configured process holds.
It moves the ``FRAMEWORK`` and ``ROUTES`` sources of ``next.caches`` and the ``CHECK_RUN`` source of ``next.checks.common``, so every backend, settings memo, route scan, discovered ``scripts.py`` and SEO source, failure log, and per-run check cache attached to them is dropped.
It also drops the compiled page and component templates, the page registrations, and the asset kinds, placeholders, and stems a test added, and registers the default ones again.
Registrations a module makes on import stay, since nothing imports that module again.
A test calls it after rewriting a source on disk, after running checks against a tree it changed in place, or before asserting on a failure log that an earlier test already wrote, see :doc:`system-checks`.

.. automodule:: next.testing.isolation
   :members:

Check codes
~~~~~~~~~~~

``code_problems`` lists the faults of a module of ``CheckCode`` constants, for a project to assert in its own suite that its codes keep one label and one constant per id, see :doc:`/content/howto/declare-your-own-check-codes`.
It lives in ``next.testing.ids`` and, like the rest of the package, needs the ``testing`` extra.

.. automodule:: next.testing.ids
   :members:

Actions
~~~~~~~

``resolve_action_url`` and ``build_form_for`` exercise a registered action without crafting POST bodies.
A bare name makes ``resolve_action_url``, and through it ``NextClient.post_action``, import every routed ``page.py`` once before it answers, and a lookup with ``page`` does so on a miss.
A test therefore needs no visit of the page first, and a name still missing raises ``FormActionNotFoundError``.
The ``page`` keyword names the ``page.py``, or its directory, whose action the name means, and without it a name declared in several files raises ``LookupError`` listing them.
Only a name that pages scope to themselves is checked, since a shared name is one per project.
A ``page`` without the action raises ``FormActionNotFoundError`` naming the files that declare it.
A relative ``page`` resolves against ``BASE_DIR``, or against the working directory when the setting is absent.
The ``urlconf`` keyword names the URLconf the address reverses in, the active one by default, see :ref:`topics-testing-hosts`.

.. automodule:: next.testing.actions
   :members:

.. _ref-testing-action-transactions:

A form action answers ``POST``, which the default ``TRANSACTIONS["UNSAFE"] = "auto"`` wraps in ``transaction.atomic`` from its first line, so an ``on_commit`` hook waits for the commit, see :doc:`settings`.
A test that posts an action therefore needs database access even when the action touches no table, the ``db`` fixture or ``@pytest.mark.django_db`` under pytest-django, which otherwise refuses the ``BEGIN`` with ``Database access not allowed``.
An action declared with ``@action(atomic="writes")`` or ``Meta.atomic = "writes"`` opens its transaction right before its first write, so a test of an action that touches no table needs no database.
An action that never reaches the database opts out with ``@action(atomic=False)`` or ``Meta.atomic = False`` on its form.
A test opts every action of a block out by setting ``TRANSACTIONS["UNSAFE"]`` to ``False`` or ``"writes"`` through ``override_next_settings``, as the example below does.
The signals, the success flash, and the draft clearing an action owes run once its transaction commits, so a test inside the transaction of the ``db`` fixture runs them through ``django_capture_on_commit_callbacks(execute=True)``, see :ref:`topics-testing-on-commit`.

.. code-block:: python
   :caption: tests/test_preview.py

   from next.testing import NextClient, override_next_settings

   def test_a_preview_reads_no_table() -> None:
       with override_next_settings(TRANSACTIONS={"UNSAFE": False}):
           response = NextClient().post_action("preview", {"text": "hi"}, origin="/")
       assert response.status_code == 200

Rendering
~~~~~~~~~

``render_page`` and ``render_component_by_name`` render a single page or component without an HTTP round trip.
``at`` drives visibility and seeds the ambient path the body composes from, so a nested ``{% component %}`` resolves from it as well, the way a field component does under :ref:`topics-forms-field-components-composition`.
The ``collector`` keyword takes an ``AssetCollector`` that catches the co-located assets of the component itself and of anything it nests, which is the one ambient value ``context`` cannot state without naming a private key.
The ``page_module_path`` keyword names the ``page.py`` a page-scoped ``{% form %}`` or ``{% action_url %}`` in the body resolves against.
A ``context`` entry naming a seeded key wins over the seed, so a test that wants a different ambient value states it there.

.. automodule:: next.testing.rendering
   :members:

Loaders
~~~~~~~

``eager_load_components`` and ``eager_load_pages`` force-import the ``component.py`` and ``page.py`` modules of a test project, and ``reset_loaded_pages`` drops the loaded page modules.
``eager_load_pages`` runs each ``page.py`` through the loader a request uses, so a page never executes as a second module that registers its actions again, a repeat call executes nothing, and a broken page raises ``PageModuleImportError`` with the original exception as its cause.
``reset_loaded_pages`` drops the loaded page modules with the page scan, so the next call executes the files afresh.

``loaded_module(path)`` returns the module the framework runs for a ``page.py`` or a ``component.py``, so a unit test calls the functions of the module a request uses instead of executing the file a second time under another name with ``importlib``.
A ``page.py`` comes from the page loader and a ``component.py`` from the module loader of the component render, each executed once and reused on the next call.
A file that fails to import raises ``PageModuleImportError`` or ``ComponentModuleImportError`` with the original exception as its cause, a missing file raises ``FileNotFoundError``, and any other file name raises ``ValueError``.

.. code-block:: python
   :caption: tests/test_card.py

   from pathlib import Path

   from next.testing import loaded_module

   CARD = Path(__file__).parent.parent / "shop" / "pages" / "_components" / "card" / "component.py"

   def test_the_card_formats_the_price():
       card = loaded_module(CARD)
       assert card.price_label(1250) == "12.50"

.. automodule:: next.testing.loaders
   :members:

HTML utilities
~~~~~~~~~~~~~~

``find_anchor``, ``find_form``, ``assert_has_class``, and ``assert_missing_class`` inspect rendered HTML fragments, while ``form_action``, ``form_fields``, ``hidden_fields``, and ``init_payload`` pull submit targets, input values, and the ``Next._init`` bootstrap payload out of a rendered page.
``find_anchor`` and ``find_form`` locate the element with the standard library HTML parser and return its verbatim source span, so an element needs its end tag to be found and markup inside a comment or a script body is never matched.

.. automodule:: next.testing.html
   :members:

.. _ref-testing-patching:

Patching
~~~~~~~~

The ``override_*`` context managers and ``patch_asset_collector`` swap framework wiring for the duration of a block.

.. list-table::
   :header-rows: 1
   :widths: 40 60

   * - Helper
     - Effect
   * - ``override_next_settings``
     - Temporarily override ``NEXT_FRAMEWORK`` keys.
   * - ``override_dependency``
     - Temporarily replace a named dependency value.
   * - ``override_provider``
     - Temporarily register a parameter provider.
   * - ``override_form_action``
     - Temporarily register a form action.
   * - ``override_component_backends``
     - Temporarily swap the component backend configs.
   * - ``patch_asset_collector``
     - Temporarily swap the asset collector implementation.
   * - ``AssetCollectorProxy``
     - Handle exposing the collector most recently built inside the patch.


.. automodule:: next.testing.patching
   :members:

Metadata and SEO
~~~~~~~~~~~~~~~~

``assert_metadata(response, **expected)`` parses the head of a response or an HTML string and compares the tags it names, ``title``, ``description``, ``keywords``, ``viewport``, ``robots``, ``googlebot``, ``canonical``, ``alternates``, ``jsonld``, ``og``, and ``twitter``.
``None`` expects a tag to be absent, ``og`` and ``twitter`` take a dict of property suffixes, and ``jsonld`` lists every node, the members of the ``@graph`` flattened in.
``og=None`` and ``twitter=None`` expect no tag of that block at all.
An unknown key raises ``TypeError``, and every mismatch is reported in one ``AssertionError``.

The head is read by ``head_tags(html)`` of ``next.testing.metadata`` into a ``HeadTags`` value, and parsing stops at ``</head>``, so a tag in the body never counts.
The read is strict, so a single-valued tag rendered twice, a second ``<title>`` or canonical link among them, and a JSON-LD script that holds no JSON raise ``HeadParseError``, a ``ValueError``, rather than reading the first value.
A response is decoded with its own charset and a streaming one is read to its end, the same way ``parse_sitemap`` reads one.

``parse_sitemap`` answers the ``SitemapUrl`` values of a sitemap or an index response, each with ``loc``, ``lastmod``, and ``alternates``, both exported from ``next.testing``.
A body that is no well-formed XML raises ``xml.etree.ElementTree.ParseError``, so a malformed sitemap fails the test rather than reading as empty.
A robots file is plain text, so a test reads ``response.content`` directly.

.. automodule:: next.testing.metadata
   :members:

.. automodule:: next.testing.seo
   :members:
   :exclude-members: SitemapUrl

Realtime
~~~~~~~~

The realtime helpers cover both transports and the broker between them.

``memory_broker(**options)`` serves realtime from a fresh ``MemoryBroker`` for a block and yields it.
``options`` are its ``OPTIONS``, the other keys of the ``REALTIME`` mapping stay as configured, and the configured broker is built anew on its first use after the block.
Wrap every test that publishes in it, so no message or sequence number leaks from one test into the next.

``capture_published(*topics)`` records the messages that ``message_published`` reports, in publish order, and returns a ``PublishedMessages``.
It is a context manager, ``messages`` lists the recorded ``Message`` objects of the requested topics, ``recorder`` is the ``SignalRecorder`` of ``message_published`` underneath, and it is iterable and sized.
Without topics it records every topic.
It rides the signal, so it sees what ``publish`` and ``apublish`` send, a deferred ``on_commit`` publication after its commit, and the presence snapshots, on any broker and from sync or async code.
A direct ``broker.publish()`` does not send the signal and stays invisible to it.

``SseReader(response)`` parses the body of a ``TopicStream`` or any streaming SSE response into ``SseEvent`` values with ``event``, ``data``, ``id``, and ``json()``.
It iterates with ``for`` and ``next`` over a WSGI response and with ``async for`` and ``anext`` over an ASGI one.
Heartbeat comments, ``retry:`` lines, and blocks without ``data`` are not events, and the last ``retry:`` value is ``SseReader.retry``.
``SseReader.heartbeat`` is the seconds of the ``X-Next-Heartbeat`` header of the response, and ``None`` without it.
``cursor_headers(last_seq)`` returns the headers of a request that resumes from a cursor, passed as ``client.get(url, headers=cursor_headers({"poll:1": {"epoch": epoch, "seq": 7}}))``.
``sse_events(text)`` parses a whole SSE body held as text into the same ``SseEvent`` values, with the same rules for comments and ``retry:``, and answers beside them whether the text stops inside an event.

``close()`` and ``aclose()`` end the stream the way a disconnecting browser does, so the broker subscription is released and ``stream_unsubscribed`` goes out with the reason ``client``.
``aclose()`` on a response that was never read starts nothing and sends no signal, and a cancellation of the caller propagates out of it.
The reader is a context manager of both kinds.

.. code-block:: python
   :caption: polls/tests/test_stream.py

   import pytest
   from django.test import Client

   from next.partial import Patches
   from next.realtime import publish
   from next.testing import SseReader, capture_published, memory_broker

   @pytest.mark.django_db
   def test_stream_delivers_a_refresh(client: Client) -> None:
       with memory_broker(), capture_published("poll:1") as published:
           response = client.get("/polls/1/stream/")
           with SseReader(response) as events:
               assert next(events).event == "next-hello"
               publish("poll:1", Patches(None).refresh(zone="results"), on_commit=False)
               patches = next(events)
       assert patches.event == "next-patches"
       assert patches.json()["topic"] == "poll:1"
       assert len(published) == 1

``WebSocketCommunicator(app, path, headers=(), subprotocols=(), *, timeout=10)`` drives any ASGI application through one WebSocket connection.
The ``timeout`` in seconds belongs to the constructor and bounds every receive and every wait below, because a receive that times out ends the application.
``subscribe(ticket, last_seq=None)`` sends the ``sub`` frame of a ``SocketTicket`` and returns the ``hello`` frame as a dict.
``send_up(topic, name, data=None)`` sends an ``up`` event with a fresh id and returns ``None`` once the handler ran, or the ``UpstreamError`` its ``ack`` names.
An ``ack`` that names no known error raises ``AssertionError``.
``ping()`` sends a ``ping`` frame and returns once the ``pong`` arrives.

``request(method, path, *, headers=None, body="")`` tunnels one HTTP request over the socket and returns a ``Reply`` with ``status``, ``headers``, and ``body``, or a ``Refusal``.
Frames that arrive while a call waits for its own answer are held and handed out by the next ``receive_json_from``, so a ``patches`` frame published before the ``hello`` is not lost.
A close that arrives during such a wait is held too, a failed call leaves it for ``receive_close()``, and a repeated wait fails at once instead of timing out.

``disconnect(code=1000)`` closes the socket and waits for the application to exit within the constructor ``timeout``.
An application still running past it is cancelled, and ``disconnect()`` raises ``AssertionError``.
An error the application exits with is raised from ``disconnect()``.
``Reply``, ``Refusal``, and ``UpstreamError`` live in ``next.realtime.frames``.

``issue_socket_ticket(topics, *, authorizer_ref, transform_ref=None, presence=False, session=None, cookies: Mapping[str, str] | None = None)`` issues a ticket through the negotiation path of the configured ``TICKET_BINDING``.
Without a ``session`` it builds one from ``SESSION_ENGINE``, so a test that signs a user in passes the session it prepared.
The optional ``cookies`` mapping of names to values is placed on the request before the binding runs and is carried in the cookie header of the returned ticket.
The returned ``SocketTicket`` holds the ``grant``, the ``session``, the ``cookies`` the browser would present, and the ``credential`` the binding reads from them.
Its ``cookie`` property is the ready ``cookie`` header pair for the handshake.
``subscribe_frame()`` builds the ``sub`` frame.
The ``credential`` is what a ``Handshake`` for the ticket carries.

``aissue_socket_ticket`` takes the same arguments and awaits the session work on a worker thread, so an async test issues a ticket inside its scenario without ``SynchronousOnlyOperation``, under ``django_db(transaction=True)`` as the socket itself needs.
Under the default binding the credential is the session key, and under ``SignedCookieBinding`` it is the ``user:`` or ``visitor:`` credential of the binding.

The example below is an async test run by `pytest-asyncio <https://pytest-asyncio.readthedocs.io/>`_ in its ``auto`` mode.
Its fixture enters ``override_websocket_mount()`` and ``memory_broker()`` before the event loop of the test starts and leaves them after the loop ends.

.. code-block:: python
   :caption: rooms/tests/test_upstream.py

   from collections.abc import Iterator

   import pytest
   from django.core.asgi import get_asgi_application

   from next.realtime import application
   from next.testing import (
       WebSocketCommunicator,
       aissue_socket_ticket,
       capture_published,
       memory_broker,
       override_websocket_mount,
   )

   @pytest.fixture()
   def mounted() -> Iterator[None]:
       with override_websocket_mount(), memory_broker():
           yield

   @pytest.mark.django_db(transaction=True)
   @pytest.mark.usefixtures("mounted")
   async def test_typing_event_is_published_to_the_room() -> None:
       ticket = await aissue_socket_ticket(("room:42",), authorizer_ref="rooms.access.can_watch")
       headers = [
           (b"origin", b"http://testserver"),
           (b"host", b"testserver"),
           ticket.cookie,
       ]
       app = application(get_asgi_application())
       communicator = WebSocketCommunicator(app, "/_next/ws/", headers, timeout=5)
       with capture_published("room:42") as sent:
           connected, _ = await communicator.connect()
           assert connected
           assert (await communicator.subscribe(ticket))["type"] == "hello"
           assert await communicator.send_up("room:42", "typing") is None
           await communicator.disconnect()
       assert len(sent) == 1

The handler under test is the ``typing`` handler of :doc:`/content/topics/realtime`, which publishes through ``apublish`` and so shows up in ``capture_published``.
A test of the socket without an ASGI application builds a ``TopicSocket`` over a ``MemoryPort``, which records the frames the socket sends in ``sent`` and ``close_code``.
``push`` and ``push_json`` queue client frames, ``receive`` and ``receive_json`` wait for the next server frame, ``disconnect`` leaves as the client, and ``inbound()`` is the frame source that ``TopicSocket.serve`` reads.

Creating a ``WebSocketApp`` marks the whole process as serving ``ws``, so a test session that starts an ASGI server in process would keep offering ``ws`` to every later WSGI test.
Wrap such a server in ``override_websocket_mount()``, which hands the flag back on exit, or pass ``mounted=True`` to offer ``ws`` without building the app.

.. code-block:: python
   :caption: tests/e2e/test_websocket.py

   from collections.abc import Iterator

   import pytest

   from next.testing import override_websocket_mount

   @pytest.fixture()
   def websocket_mount() -> Iterator[None]:
       with override_websocket_mount():
           yield

.. automodule:: next.testing.realtime
   :members:

Dependencies
~~~~~~~~~~~~

``make_resolution_context`` and ``resolve_call`` build dependency-injection test doubles for provider unit tests.

.. automodule:: next.testing.deps
   :members:

Boundaries
~~~~~~~~~~

``NextClient`` records every failure an error boundary contains while it serves a request and keeps them on ``response.boundary_failures``, a tuple of ``RecordedFailure`` values in document order.
A ``RecordedFailure`` of ``next.testing.boundaries`` carries the ``id`` of the failed wrapper, the ``name`` and the ``addressing``, ``component`` or ``page``, of its boundary, the ``kind`` as an ``ErrorKind``, the ``digest``, and the ``exception`` itself, as ``boundary_failed`` announced them, the ``name`` of a page boundary being the path of its ``loading.djx``, or of its ``error.djx`` when it has none, as :doc:`signals` describes.
Once the response, or the stream of a streamed one, is complete, the client re-raises the first recorded failure, so a broken component fails its test rather than hiding behind its error UI.

``recorded_failures()`` yields the list of every failure a boundary contains inside the block, in render order, and every enclosing ``recorded_failures()`` block receives each failure as it is recorded.
The failures of a ``NextClient`` response, of ``read_stream`` and ``aread_stream``, and of ``render_page`` and ``render_component_by_name`` reach every block open where the request or the render began once the document is complete, each exactly once and in document order.
A block around ``get_stream`` therefore sees the failures of its chunks, and a block around ``get`` alone sees them too when the test reads the stream after the block closed, on another thread or on another event loop.
A stream closed before its end hands on what its chunks contained so far, a failure a job records after the document is complete reaches the blocks as it arrives, and a helper that raises hands on its failures in render order.
A compressed response is ordered by its decoded document.
``HeldFailures`` is the hold behind these helpers, for a project helper that reads a response of its own.

``boundary_errors(mode)`` sets what a contained failure does inside the block, ``"raise"``, the default of every test, or ``"render"``, which keeps the error UI in the response and still records the failure, and any other mode raises ``ValueError``.
The ``rendered_boundary_errors`` fixture of the pytest plugin opens ``boundary_errors("render")`` for the whole test.

``parallel_boundaries()`` runs the deferred jobs of the block on the pool, outside the test transaction, so a job reads only committed rows and the block suits a ``django_db(transaction=True)`` test.
``boundary_gate(component=name)`` holds every deferred job of the component until the test calls ``release()`` on the gate it yields.
``boundary_gate(page=directory)`` holds the job of the page boundary whose ``loading.djx`` sits in ``directory``, an absolute path or one relative to ``BASE_DIR``, named as the page tree names it.
Naming neither or both raises ``TypeError``, and a ``directory`` without a ``loading.djx`` or a component no component source holds raises ``LookupError``, so a gate that could hold nothing fails the test at once.
``wait(timeout=None)`` on the gate blocks until a job is held and answers ``False`` once the timeout passed, and a held job still settles at its deadline.
The gate receives ``boundary_job_started`` on the thread of the job, so it holds a job of any thread, a live server's included.

Streamed shells
^^^^^^^^^^^^^^^

``NextClient.get_stream(url)`` and ``read_stream(client, url)`` read a streamed page whole into a ``StreamedPage``, sending the request as a threaded worker serves it, and ``aread_stream`` does the same with an async client.
A ``StreamedPage`` holds the ``shell``, the ``chunks`` as ``StreamedChunk`` values, and ``final_html()``, the shell with every chunk applied as a browser applies it, and ``boundary(key)`` or ``boundary(page=directory)`` returns the chunk of one boundary.
``tail`` holds the document after the last chunk, ``ended`` tells whether the stream reached its end marker, ``cut`` whether the body stopped before its end, a frame cut mid-way included, and ``response`` is the streamed response the page was read from.
``key`` is the wire id, the stable ``data-next-boundary-key``, or the component name, and ``page`` names a page boundary by the directory of its ``loading.djx``, an absolute path or one relative to ``BASE_DIR``, as ``boundary_gate(page=...)`` does.
The names come from ``boundary_settled``, which ``get_stream``, ``read_stream``, ``aread_stream``, and the ``stream`` of a ``Navigation`` record while they read.
A ``StreamedChunk`` holds the ``id`` of the wrapper, the ``boundary`` it settles, its ``state``, ``ready`` or ``error``, the ``ErrorKind`` of a failure as ``kind``, the ``digest``, the ``html`` that fills the wrapper, and ``parent``, the wire id of the boundary that nests this one, ``None`` for a boundary of the shell.
A name that two chunks share, as two calls of one component do, raises ``LookupError`` that lists each wire id with its key, and a boundary no chunk settles raises ``LookupError`` too.
A streamed response writes its shell before any job runs, and a gate makes the order of the reads deterministic as well.
``boundary_gate(..., after_shell=True)`` lets ``get_stream`` and ``aread_stream`` release the gate once they hold the shell, so the boundary always shows its loading UI in ``shell`` and its content arrives in its chunk.
A gate without it holds the job past the shell until ``release()`` or the deadline, which suits a test of heartbeats or of a ``timeout`` chunk.

.. code-block:: python
   :caption: tests/test_dashboard.py

   from next.testing import NextClient, boundary_gate

   def test_the_shell_shows_the_skeleton_then_the_chunk_brings_the_chart(db, pages):
       with (
           boundary_gate(component="chart", after_shell=True),
           boundary_gate(page=pages / "reports", after_shell=True),
       ):
           page = NextClient().get_stream("/reports/")
       assert "Loading chart" in page.shell
       assert "<svg" not in page.shell
       assert all(chunk.state == "ready" for chunk in page.chunks)
       assert "<svg" in page.final_html()

A test that checks state between the shell and the chunks reads ``streaming_content`` of the response itself, calls ``gate.wait()`` and ``gate.release()`` after the first write, and closes the response at the end.

``issue_boundary_token(request, claims, *, tokens=(), at=None)`` mints the token the configured backend issues for ``claims``, at the Unix second ``at`` when one is given.
``expire_boundary_token(request, claims, *, tokens=())`` mints one whose lifetime ended a second before now, or at the epoch for a backend other than the shipped stack.
``freeze_token_clock(at)`` holds the clock every token reads at the Unix second ``at`` inside the block and yields the ``FrozenClock``.
``NoSeal`` is a token seal that protects nothing, so a test that names ``"next.testing.NoSeal"`` in ``DEFER["TOKENS"]["OPTIONS"]["SEAL"]`` reads the claims of its tokens, and :checkcode:`next.defer.E001` refuses it while ``DEBUG`` is off.
``reset_framework``, under `Isolation`_, makes a repeated failure log again.

``gated(name)`` holds every job of the component ``name`` inside the block and yields the ``ComponentGate`` that ``boundary_gate(component=name)`` yields, with its ``wait()`` and ``release()``.

.. automodule:: next.testing.boundaries
   :members: RecordedFailure, ComponentGate, HeldFailures, boundary_errors, boundary_gate, gated, parallel_boundaries, recorded_failures

.. automodule:: next.testing.streaming
   :members:

.. automodule:: next.testing.tokens
   :members:

See also
--------

.. seealso::

   :doc:`/content/topics/testing` for the topic guide.
   :doc:`/content/howto/test-a-page-with-actions` for a recipe.
   :doc:`/content/howto/test-a-component-in-isolation` for rendering one component without HTTP.
