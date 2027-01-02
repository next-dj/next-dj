.. _internals-router-pipeline:

The client router inside
========================

The client router turns a link click into a request for the part of the page that changes.
This page follows a navigation through both halves, the Python area ``next.router`` on the server and the TypeScript runtime in ``next/client/`` in the browser.
Read :doc:`/content/topics/router/index` first for what the router does and how a project switches it on.

.. contents::
   :local:
   :depth: 2

The shape of a navigation
-------------------------

.. mermaid::

   sequenceDiagram
       participant C as router.ts
       participant S as router/lifecycle.py
       C->>S: GET target with X-Next-Navigate and X-Next-Layouts
       S->>S: gate, then claim the kind navigate
       S->>S: foresee the cut from fixed chrome, or render whole
       S->>S: digest the layouts, cut, build the envelope
       S-->>C: envelope with morph of the slot, layouts and head ops
       C->>C: swap the slot, commit the chain, save the snapshot

The client declares the layouts on screen, each with the digest of its chrome, in ``X-Next-Layouts``.
The server renders the target, compares its layouts with the declaration, and answers only with what differs.
Everything else in this page serves that comparison, making it cheap, making it safe, or making the client able to apply the answer.

The server side
---------------

The participant
~~~~~~~~~~~~~~~

``RouterParticipant`` in ``next/router/lifecycle.py`` is the router's part in the page view, see :ref:`internals-request-lifecycle-participants`.
It claims a navigation request while the router is on, and the ``preempt`` of its gate answers without rendering when it can.
The page access check runs ahead of it, so a page the visitor may not see never answers with a refusal of the router.
The gate refuses a request another site sent, answers a stale client version, lets an intercept answer, and refuses a prefetch the page opts out of or the process sheds under load.
A page that opts out of navigation and a path that opens with ``//``, which browsers read as a host, get a ``visit`` envelope, which tells the client to load the page whole.
The participant then gives the render a block that binds the router state, a ``respond`` that builds the envelope, and a ``finish`` that stamps the directives of the router on the response, ``X-Next-Router`` among them.

The navigation package
~~~~~~~~~~~~~~~~~~~~~~

The server half of a navigation lives in the ``next/router/navigation/`` package, one submodule per concern, and ``next.router.navigation`` re-exports its names.

- ``intent`` reads what a request declares, its layouts on screen, its origin, and its URL.
- ``shedding`` answers before any render with a refusal, a stale version, or a shed prefetch.
- ``interception`` opens the layer of a link to an intercepted page.
- ``shell`` reads the rendered page, the bounds and the digests of each layout.
- ``cuts`` picks the cut a navigation lands on, and ``envelopes`` builds the answer.
- ``marking`` runs the active-link passes, and ``clearing`` sets the router directives on login, logout, and a cycled session.
- ``reporting`` sends ``navigation_rendered`` and the ``DEBUG`` report of the cut, and ``state`` holds the router state of one page view.

The envelope
~~~~~~~~~~~~

``navigation_envelope`` in ``next/router/navigation/envelopes.py`` builds the answer from a ``ScannedPage``, the rendered page with the bounds of each layout and its slot, and a ``Cut``.
The cut is one of the kinds below.

``SLOT``
   The declared chain matches the page down to some layout, and the answer replaces that layout's slot.
``BODY``
   No layout matches but the root and its head do, and the answer replaces the body.
``VISIT``
   The root or its head differs, or the page cannot be applied softly, and the client loads the page whole.

The envelope also carries the new chain of layout ids, digests and response ids, which the client keeps for the next navigation, the head tags, the assets the page adds, and the context.
When the response holds deferred boundaries, the envelope is the first frame of an event stream and the boundaries follow, see :doc:`boundary-pipeline`.

The digest of a layout
~~~~~~~~~~~~~~~~~~~~~~

A layout's digest says that its chrome, the markup around the slot, is the same bytes as the client has.
``next/router/digest.py`` finds the regions of a rendered layout by the comment markers the router encloses each slot with, removes what changes per response, such as nonces and CSRF tokens, and hashes the rest.
``ChromeDigest`` in ``next/router/backends.py`` is the shipped backend, and a project subclass strips a token of its own.
``VerifiedCut`` walks the declared chain from the root and keeps the deepest layout whose id and digest both match.

The digest is computed from a render, so the straight way renders the whole page before it knows what to keep.
The cheap way needs no render of the chrome.

Foreseeing the cut
~~~~~~~~~~~~~~~~~~

A layout whose chrome holds only text, zones, the metadata tag, comments, loads, the CSRF tag, and the asset slots writes the same bytes on every render once normalised.
``next/views/fixed.py`` reads such a layout from its compiled template and derives its digest from its source, held per template.
When every layout of the target page is fixed, ``foresee`` in ``next/router/navigation/cuts.py`` runs ``VerifiedCut`` on those digests before any render, and the answer is a ``Foreseen`` cut.

The page then renders only the slot the cut keeps.
``SlotView`` renders that one layout's slot and runs the chrome around it for its effects, the metadata fold and the CSRF token, and the HTML it returns is the whole shell of the answer.
The prediction is trusted while the cut sets ``foresees`` and the digest sets ``source_stable``, both true on the shipped classes and kept by their subclasses.
A request that clears the router, or a page with errors or deferred work in its chain, renders whole.
A test compares the envelope of a foreseen navigation with the one of a full render, so the shortcut cannot drift.

Active links
~~~~~~~~~~~~

A navigation container, ``<nav>`` or whatever ``ROUTER["ACTIVE_LINKS"]["CONTAINERS"]`` lists, marks the links that point at the current URL.
The template pass and the document pass must agree.

The template pass runs at compile time.
``mark_containers`` in ``next/views/containers.py`` is the compile pass the ``views`` manifest binds to ``template_pass_slot`` of ``next.ports``.
A page or component template the framework compiles once and holds runs it inside ``compile_nodelist`` of ``next.djx.Template``, so it wraps each container the template writes in a ``ContainerNode`` before anything reads the nodes, and the container marks its own links when it renders and no pass reads the document.
The pass notes the containers it read and whether the source showed every one under the ``next.containers`` key of the template's ``extra_data``, which ``compiled_containers`` compares with the active links on each request.
A container of plain text is read once at compile time into ``StaticLinks``, and a request only compares the path with the notes of its anchors.
The nodes live in ``next/marks.py`` and ``FragmentPass`` binds the request to them.

The document pass is the fallback.
``DocumentLinks`` in ``next/router/links.py`` scans the rendered HTML once for containers and marks them.
A page uses it when a template cannot be compiled that way, when a container comes from a variable or an include the compiler cannot see, or when ``ROUTER["ACTIVE_LINKS"]["PASS"]`` is ``"document"``.
``PagePlan.fragments`` in ``next/views/plan.py`` is the decision, made once per page and held with the plan.

Prefetch and shed
~~~~~~~~~~~~~~~~~

A prefetch is a navigation request with a depth, ``shell`` for the page without its deferred jobs and ``full`` for the page a press may show.
The gate checks that the page allows it, then ``shed`` asks the ``ZoneShed`` backend whether the process is behind.
A zone request with a safe method meets the same ``shed``, while a zone ``POST`` always goes through.
``LoadShed`` answers with the age of the oldest waiting job, and the response is a 429 with ``Retry-After``, which makes the client back off before it asks again.
``zone_shed`` reports each one.
A navigation or a zone request a cross-site page sends meets an empty 403 ahead of every other refusal of the gate.
A project without deferred boundaries binds no load, so nothing sheds.

The client side
---------------

Chunks
~~~~~~

The runtime in ``next/client/next.ts`` is small, and every other feature is a chunk that registers through ``Next._extend``, see :doc:`client-runtime`.
A routed document declares ``next.router.min.js`` in its payload.
``next/client/entries/router.ts`` installs ``createRouter`` of ``router.ts``, and the router loads the ``intent`` chunk when the page is idle, and the ``boundaries`` chunk that reads streamed answers.
The router never waits for the intent chunk, so a navigation works before prefetch exists.

A visit
~~~~~~~

``router.ts`` owns plain same-origin links and GET forms, under the default scope only those whose URL the route table of ``routes.ts`` names as a page.
The table loads once at boot from the URL in ``$router.routes``, and ``decide`` holds an activation that arrives earlier until the table settles, then visits it in place or leaves for the URL through ``leave.ts``.
``claim`` answers no for a URL that names a place on the page shown, ``#`` included, and yes for the page itself.
``isPage`` decodes the path, refuses one past 512 characters or holding a control character, cuts the script prefix, and lets the first row that matches decide, reading the path again with a slash while the table says the server appends one.

It sends the request with the layouts on screen and reads the envelope.
``plan`` sorts the operations in it, a ``morph`` of a slot or the body, a ``layer.open``, or a ``visit``.
The first envelope of a visit swaps the slot with ``swap.ts``, which carries persisted nodes across, runs the scripts of the new slot, and retires the stylesheets of the left page.
``commit`` then records the new chain, so the next navigation declares what is now on screen.
A visit in flight is aborted by the next one, and the progress bar shows only when a visit outlives its delay.

A visit and a mutation
~~~~~~~~~~~~~~~~~~~~~~

Each visit is an action with a turn of its own, see :ref:`internals-client-runtime-leaves`.
An applied envelope lands that action, one that opens a layer included, which drops the leaves of older actions and the load the page owes.

A ``Trip`` is the visit from its activation to its end, and a ``Visit`` is one attempt at its page.
The trip holds what outlives an attempt.

- The action with its turn.
- Whether ``router:before`` let it through, and whether it replaces the history entry.
- ``waits``, the mutations in flight whose write its page may lack, and ``ended``, how those that ended did.
- ``held``, whether a mutation has stopped it, and ``redone``, whether one it was asked beside had it asked for again.
- ``landed``, whether an envelope of it is on screen, ``whole``, the answer that holds the whole page, and ``shown``, whether that page is on screen.
- ``touched``, the count of touched fields read as its first envelope landed.

``onMutation`` serves the ``mutation`` handler of the kernel, which the wire calls as a mutation starts.
It halts the attempt of a trip whose whole page has not come, one that still waits in ``decide`` or shows a shell included, and returns a function the wire calls with the ``Outcome``.
``held`` keeps every later mutation from halting it once more.
A halted trip waits for that mutation and for those that start before the first of them ends.
The first attempt takes the mutations already in flight into ``waits`` and runs beside them.
When the last of them ends before the whole page has come, one of them ended ``ok``, and none asked to leave, ``hold`` stops that attempt and ``redone`` keeps it from happening again.
A trip whose whole page has come ignores the mutations that end after it.

``proceed`` then decides for a trip whose attempt was stopped, once ``waits`` is empty.

- A trip a mutation halted with nothing landed asks again when each mutation ended ``ok`` or ``dropped`` and no later action has moved the page.
  A Back or Forward step, whose address has moved already, asks again after an invalid or a failed one too.
- A trip that ``redone`` marks asks again while no later action has moved the page.
- A trip that shows a shell asks for the whole page in place, whatever the outcomes.
- A mutation that asked to leave closes the trip in each case, and ``once`` with an empty cause then owes a reload to a trip that shows a shell.

The whole page behind a shell morphs with ``touched``, so a field touched later keeps its value.
The deadline of an attempt is disarmed by the whole page and not by its shell.
A trip that asks again in place takes the address of the page under the layers, replaces its history entry, and closes no layer.
A body morph under an open layer goes to ``visitHard``, since a new body would drop the dialog.

A newer visit takes the place of a halted trip, which then never starts again.
A mutation marked ``background`` passes no action and halts nothing.

``navigate`` asks ``leaving`` of the kernel before the first attempt, and while a document is on its way the trip leaves for its URL without an attempt.
A Back or Forward step skips that question.

``passes`` fires ``router:before`` and remembers a yes on the trip, so a later attempt does not ask again, and a no closes the trip.
A trip halted in ``decide`` was not asked yet, so its question comes with the new attempt.

An answer with ``X-Next-Router: clear`` halts the attempt of a trip whose whole page is not shown and leaves for its URL, so the target is asked in the new session.
The answer that holds the whole page of the trip itself never halts it.
It asks ``passes`` first when the trip has not been asked, and a no loads nothing.

The epoch
~~~~~~~~~

``epoch`` counts the mutations and the cleared sessions, and it is ``NaN`` while a mutation is in flight, so it equals nothing then.
A visit and a prefetch remember the epoch they were asked in.
``commit`` keeps a page out of the snapshots and ``store`` keeps an answer out of the prefetch cache when that epoch differs from the current one, because either may show data from before the write.
Both caches are also flushed as a mutation starts and as it ends, before its action closes, so a leave or a visit that waited for it finds none of the old answers.

Prefetch and press
~~~~~~~~~~~~~~~~~~

``next/client/prefetch.ts`` lives in the intent chunk.
Hover and focus wishes wait out a delay, and a viewport wish waits for a spare slot.
A press sends the full request at once when ``ROUTER["PRESS"]`` covers its pointer, so the click that usually follows finds it under way, and any other press or touch makes a wish without the delay.
The wishes share one request limit, and a full request leaves outside it.
A visit takes its answer from the cache or from the press in flight, never both for one URL.
It adopts a wish in flight through ``adopt`` and sends its own request beside it, and the first answer stops the other when it holds the whole page.
A layer does the same through ``race``.

While a mutation is in flight ``writing`` holds every send.
``drop`` then clears the cache, the press, the hover timer, and the urgent wishes, and keeps the wishes of links in view, which ``sendWishes`` picks up when the mutation left the page in place.
A 429 or a 503 opens the overload breaker of the origin in ``wire.ts`` for the ``Retry-After`` time, five minutes at most, and a doubling random pause on top, which holds every prefetch, poll, and refresh back.
A 204 refuses the one page for good.

Snapshots and history
~~~~~~~~~~~~~~~~~~~~~

``history.ts`` keeps the snapshot of the slot each page showed at one address, the scroll position of each history entry, and the paths the server refused to answer as an envelope.
The names it keeps them under come from ``pages.ts``, which reads and writes the history for the whole runtime, see :ref:`internals-client-runtime-pages`.
A snapshot also holds the moment it was taken at and, for each zone, the moment its answer was asked for, see :ref:`internals-client-runtime-order`.
The router serves the ``pop`` handler, which ``pages.ts`` calls for an entry of another page, and the ``hop`` handler for a step between two entries of the page on screen.
``pop`` restores the snapshot of the page, one of a bounded number, and fetches the page otherwise, while ``hop`` moves the scroll alone.
A fresh restore gives each zone its moment back, so what a refresh still owes follows from it.
Every restore ends the GETs of the zones around the slot, and a fresh one marks stale each of them that lost a GET or was written after the snapshot was taken.
A page that lands takes its address from ``land`` of ``pages.ts`` ahead of the operations of its envelope, so a request they send goes to the new address.
The router clear, which login and logout send, drops the snapshots that may show what the session held before it changed.

When a navigation becomes a full load
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The client calls ``visitHard`` in each of these cases, and the load is the leave of that visit, ranked like the leave of any action.

- The envelope holds a ``visit`` operation, which the server sends for a root or head that differs, a page that opts out, a cleared router, and a swap that would lose a script.
- The answer is the ``409`` of another asset version.
- The answer is a ``2xx`` the router does not read as an envelope, a stream, or an extracted document.
- The envelope is malformed, or its operations fail to apply.
- The request fails or outlives its deadline.

Any other error answer lands in place with the page it carries, and one that carries none leaves the page on screen.

The script case is decided on the server by ``scripted`` in ``next/router/navigation/cuts.py`` through ``dropped_script`` of ``next/assets/runtime.py``.
A swap runs an inline script only under the nonce of the response, so a ``src`` script or an inline script without it turns the cut into a ``VISIT`` with the reason ``script``.
Under ``DEBUG`` the envelope names the script and the template that holds it.

Where to look
-------------

.. list-table::
   :header-rows: 1
   :widths: 40 60

   * - The symptom
     - The first files
   * - A navigation loads the page whole
     - ``X-Next-Navigate`` under ``DEBUG``, then ``next/router/backends.py`` and ``next/router/navigation/cuts.py``
   * - A layout is not kept
     - ``next/router/digest.py`` and the chrome of the layout
   * - A link is not marked current
     - ``next/router/links.py``, ``next/views/containers.py`` and ``PagePlan.fragments``
   * - A prefetch does nothing or backs off
     - ``next/router/lifecycle.py`` for the gate and ``next/client/prefetch.ts``
   * - Back shows the wrong page
     - ``next/client/pages.ts``, then ``next/client/history.ts`` and ``next/client/router.ts``
   * - An address, a title, or a request goes to the wrong page under a layer
     - ``next/client/pages.ts``
   * - A form and a link end on the wrong page
     - ``next/client/leave.ts``, then ``onMutation`` in ``next/client/router.ts``

See also
--------

.. seealso::

   :doc:`request-lifecycle` for the participants and the kinds of request.
   :doc:`boundary-pipeline` for the boundaries a navigation streams.
   :doc:`client-runtime` for the build and the chunks of the runtime.
   :doc:`/content/topics/router/index` for the router as a user meets it.
