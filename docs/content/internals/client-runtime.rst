.. _internals-client-runtime:

The client runtime for contributors
===================================

The browser runtime is TypeScript under ``next/client/``, built into minified bundles under ``next/static/next/``.
This page explains the build, how a chunk joins the runtime, how a protocol constant reaches the client, and how the golden fixtures pin both sides of the wire.
:doc:`/content/contributing/quality-gates` states the gates a change to the runtime passes.

.. contents::
   :local:
   :depth: 2

The build
---------

``make build-js`` runs ``next/client/build.mjs``, which runs the steps below in order.

1. It runs ``next/assets/protocol.py`` to write ``next/client/protocol.gen.ts`` from the Python constants of the wire protocol.
2. It compiles every entry point with esbuild into a minified bundle with an external source map.

The runtime ``next.ts`` is the first entry and every file of ``next/client/entries/`` is another, so each lazy chunk is a bundle of its own.
Every bundle carries one build id, a digest of the sources of ``next/client/`` and its ``entries/``, which esbuild defines as ``__BUILD__``.
A chunk refuses to install into a runtime of another build and has the page load again, so a browser cache that kept a chunk of an older release never mixes with a newer runtime.
Build the bundles before a test that reads them, and never edit a file under ``next/static/next/``.

.. mermaid::

   flowchart LR
       Constants["Python constants of the wire protocol"]
       Protocol["next/assets/protocol.py"]
       Generated["next/client/protocol.gen.ts"]
       Entries["esbuild entries: next.ts and entries/*.ts"]
       Bundles["minified bundles in next/static/next/"]
       Extend["Next._extend(name, install, __BUILD__)"]
       Installed["chunk installed into the runtime"]
       Reload["page loads again"]
       Constants --> Protocol --> Generated --> Entries --> Bundles
       Bundles --> Extend
       Extend -->|same build id| Installed
       Extend -->|other build id| Reload

A statement carrying the ``TEST:`` label is a seam for the unit tests, such as a reset of module state or a hook that observes an abort.
The build passes ``dropLabels: ["TEST"]``, so the production bundle never holds one and the unit tests, which run the sources directly, keep it.
The label never marks logic a production path needs.

Adding a chunk
--------------

A chunk is a feature the runtime loads only on a page that needs it.
The chunk seams, ``Next._extend``, ``kernel.serve``, and ``kernel.hook``, are internal to the core and carry no compatibility contract.
A third-party package builds on the public seams instead, ``Next.partial.defineOp``, ``Next.partial.parseHook``, ``Next.use``, ``Next.on``, and the documented events, see :ref:`ref-client-tiers`.
Adding one touches a short list of places, and the tests of ``tests/assets/test_chunk_sync.py`` name each one that is forgotten.

1. Write the module of the chunk in ``next/client/``, exporting a factory.
2. Write its entry in ``next/client/entries/<name>.ts``.
   The entry calls ``window.Next._extend("<name>", install, __BUILD__)``, and ``install`` builds the chunk from the kernel it receives.
3. Declare its type in ``Modules`` of ``next/client/kernel.ts``, which maps each chunk name to what it exports.
4. Add the entry to ``ENTRIES`` of ``next/client/build.mjs`` under the name ``next.<name>.min``.
5. Name the chunk in the ``#modules`` table of ``next/client/next.ts``.
6. Register the bundle in ``CHUNK_STATIC_PATHS`` of ``next/assets/runtime.py`` so the server can name its URL.
   A chunk a page names by script tag or in ``$router`` joins ``DECLARED_CHUNK_KEYS``, and any other is listed in ``$chunks``.
7. Add the bundle to the lists of ``build_hooks.py`` and of the wheel and sdist artifacts in ``pyproject.toml``, which the test also compares.
8. Add its gzip budget to ``BUDGETS`` of ``next/client/budget.mjs``.

The contract between a chunk and the runtime is ``Kernel`` in ``kernel.ts``.
A chunk installs through ``Next._extend`` with a function of the kernel, serves the handlers the runtime calls through ``kernel.serve``, and hooks the apply phases through ``kernel.hook``.
No chunk writes a field of the runtime or of another chunk, and a chunk reaches another through ``kernel.load`` and ``kernel.module``.
Hooks run in ascending order, which the ``ORDER_`` constants of ``kernel.ts`` fix, so the result never depends on which bundle evaluated first.
A second copy of a bundle installs nothing.

The budget is the reason a feature lands in a chunk rather than in the core.
``make budget-js`` compresses each bundle with gzip and fails when one passes its budget or has none, and raising a budget is a decision for the review, not a fix for a red job.
The order of answers stays in the core, since a filter, a batch of rows, and a form reply cross on pages that never load the zones chunk.

Adding a protocol constant
--------------------------

A header, an attribute, a payload key, an event name, or a chunk key that both sides spell is declared once in Python and generated for the client.

1. Declare the constant in the Python module that owns it, such as ``next/partial/headers.py``, ``next/partial/keys.py``, or ``next/wire.py``.
2. Add a row to ``EXPORTS`` of ``next/assets/protocol.py`` with the TypeScript name, the module, and the constant.
3. Run ``make build-js``, which rewrites ``next/client/protocol.gen.ts``, and commit the result.
4. Import the name from ``./protocol`` in the TypeScript module that uses it.

``protocol.py`` reads the constants with ``ast``, so it needs neither Django nor an installed package.
The tests below guard the arrangement.
``tests/assets/test_protocol.py`` fails when the checked-in ``protocol.gen.ts`` differs from what ``render()`` writes, and its message says to run ``make build-js``.
``tests/assets/test_literals.py`` scans the Python sources and fails on a protocol string spelled apart from its constant, naming the file, the line, and the constant to use.
Declare a new string once, next to its siblings in ``next/partial/keys.py``, and spell it everywhere else through the constant.

The golden fixtures
-------------------

The golden fixtures pin the bytes the server writes and prove the client applies exactly those bytes.
They live in ``tests/partial/golden/``.

- The envelopes of zone and form answers sit beside a ``.meta.json`` that names the headers and the status.
- ``chunk/`` holds the document chunks of a streamed boundary, ``stream/`` an event stream, and ``navigation/`` the navigation envelopes of a slot, a body, and a visit.

``tests/partial/test_golden.py`` and ``tests/partial/test_golden_formats.py`` build each case with the real serializers and compare it with the committed file.
``next/client/golden.test.ts`` reads the same files and feeds them through the client, the ``Applier``, the reader, the drain and the navigation code, and asserts the resulting DOM.
A wire change that moves either side therefore fails the Python suite or the client suite.

A deliberate change to the format regenerates the files with ``GOLDEN_UPDATE=1`` on the Python tests, then ``make test-js`` proves the client still applies them.
Review the diff of the fixtures as the diff of the protocol.

.. _internals-client-runtime-leaves:

Leaving the page
----------------

The browser follows the last call that loads a document, whoever made it.
``next/client/leave.ts`` is therefore the one owner of such calls, and :ref:`topics-router-browser-leads` states the order it keeps.
``partial.ts`` builds it over the ``navigate`` and ``reload`` adapters and hands it to the wire, the assets, the layer stack, the pages on screen, and the kernel.
ESLint refuses ``location.assign``, ``location.replace``, ``location.reload``, and an assignment to ``location`` in every module but ``adapters.ts``.

``act()``
   Opens an action and gives it a turn, a number that grows with each one.
   The wire opens one per mutation and per GET with a ``turn``, the router one per visit, and ``end()`` closes it once its answer is in.
   The caller sets ``over`` on an action whose answer ended the session, and ``end()`` then owes a reload when a later action has moved the page.
   No later action and no other cause takes that reload back, since the page on screen was served in the session that ended.

``act.leave(href)``
   Leaves for that action, or loads the page again without an ``href``.
   It waits for the later actions open at that moment, and a leave with a later turn replaces it.
   The leave of an action marked ``over`` waits for none.

``act.refuse(cause, href, looped)``
   Loads what the server answered in place of the action, the target of a refused ``visit``, or the redirect, the refusal, or the other release a GET with a ``turn`` meets.
   It waits until no action is open and yields, for the deadline of a request, to the leave of a session that ended and to a leave the browser made by itself after the action began.
   Any other leave under way, an earlier download included, does not hold it, and a later action that moved the page drops it.

``act.land()``
   Records that the action moved the page in place, by a navigation that lands or opens a layer, a snapshot, a GET whose ``turn`` is ``"page"``, or a ``url`` or ``layer.open`` operation in the answer of an action.
   It drops the leaves of earlier turns and the load the page owes, but for the reload of an ended session.

``leave(href)``
   Leaves for a new action that is over at once, for the visitor's own choice, such as a layer link without its bundle or a consent change that reloads.

``once(cause, href, looped)``
   Asks for a load on the page's own account, such as a redirected poll or a new release, the one the answer of a mutation reports included.
   The page owes one such load at a time, the last one asked.
   A ``visit`` of a stream names an address and an empty cause, and it waits for no earlier ``visit`` of a stream that is still loading.

``leaving()``
   Tells whether a leave has begun within the deadline of a request, a native one included, so the router sends the next visit as a document.

``keeps(cause)``
   Tells whether the loop guard would keep the page.
   It tries ``sessionStorage`` with the cause at each call, since a store that takes no cause could stop no loop.
   The wire reads it into ``leaving`` of the ``Outcome`` for a load no action asked for.
   For one an action asked for it takes what ``act.leave`` and ``act.refuse`` return, ``false`` when the page is known to stay.

``later()``
   Starts the one timer of the page and answers whether this call started it.
   The asset safeguard calls it for a version mismatch and for another release, beside the ``once`` of the first load, and so does the wire for a ``409`` that names a version.
   When a pause ends with no action open, no leave begun in it, and nothing unsent by ``dirty.ts``, the timer loads the page past the guard, and in any case it starts again.
   The count is written as a pause starts and as the page loads, so a visitor who leaves earlier hands it on as well, and a page that started no timer hands on none.
   It is no load the page owes, so ``act.land()`` and the other loads neither drop it nor wait for it.

``heal(cause)``
   Forgets a cause, so the page may load for it again.

A load the page owes runs when no action is open and no leave has begun within the deadline of a request, ``REQUEST_TIMEOUT_MS`` when ``$timeout`` is ``0``.
No event tells a slow page from a download, so the deadline stands in for one.
``settle`` runs whatever no longer waits, and it arms a timer for the rest of the deadline when a load waits for nothing else, so the load needs no further answer to go.
The ``navigate`` event of the Navigation API marks the leaves the browser starts, a link with ``download`` aside, and a page restored from the back-forward cache reloads when a leave or a load was still waiting.

``once`` and ``act.refuse`` run under the loop guard, which :doc:`/content/ref/partial-protocol` describes under its status codes.
The guard judges a cause as its load comes due, calls ``looped`` in place of a load that would loop, and never stops an empty cause.

A mutation and its action
~~~~~~~~~~~~~~~~~~~~~~~~~

The wire opens an action for each unsafe request but one marked ``abortable`` or ``background``.
It then calls the ``mutation`` handler of the kernel with that action, or with ``undefined`` for a background mutation, and the router serves the handler.
The function the handler returns receives the ``Outcome`` before the action closes, see :doc:`router-pipeline`.
A ``visit`` marked ``refused`` leaves through ``act.refuse``, and through ``once`` when a background mutation, which has no action, was refused.

A safe request opens an action only when it carries a ``turn``, which the trigger of a click or a filter sets and a poll, a sentinel, and a ``refresh`` operation leave out.
The ``mutation`` handler never hears of it, so it stops no visit.
A refused GET loads the page only through the action it opened, so one without a ``turn`` ends in ``partial:error`` alone, and so does every ``429``.
The ``409`` of another release loads the page for any GET, through ``once`` when it opened no action.

.. _internals-client-runtime-pages:

The pages on screen
-------------------

``next/client/pages.ts`` holds the base page and the dialog of each layer over it as one stack, and it is the one module that reads and writes the history.
The address bar shows the page of one entry only, so each page on screen keeps its own address, its own place in the history, and its own head tags.
The rest of the runtime asks it by an element, and ESLint holds the modules to that.
It refuses ``pushState``, ``replaceState``, ``scrollRestoration``, and the ``href``, ``pathname``, ``search``, and ``hash`` of ``location`` in every module but ``adapters.ts``, and it lets only ``partial.ts`` import the history adapter.
Only ``pages.ts`` reads ``history.state``, through the adapter.
The ``URL``, ``documentURI``, and ``baseURI`` of a document are refused as well, except in ``pages.ts``, in ``protocol.ts``, which parses the addresses a server spells, and in ``router.ts``, ``wire.ts``, and ``defer.ts``, which ask what the browser would load or jump to by itself.

A history entry holds ``{next: 1, page, key}`` in its state beside what a page script put there.
``page`` is the name the entries of one page share, and a snapshot is kept under that name and the address.
The scroll is kept under ``key``.
A write in place keeps both and what a script holds in the state, and a push takes new ones.
A script may copy the state to an entry of another address, so neither of the two tells what an entry shows.

``urlFor(el)``, ``pathFor(el)``, and ``current(el)``
   The page an element is on, as its address, as its path and query, and as the public ``{url, path, title}``.
   Without an element the first two answer for the top page, the topmost one that has an address, and ``current`` for the topmost one in the history.

``hostPathFor(el)``
   The path and query of the page under the layer of an element, which the wire sends in ``X-Next-Origin``.

``link(el, raw, spelled)``
   Resolves an address on the page of an element, or on the top page without one, unless the document names a base of its own.
   ``raw`` is the ``href`` of the element when it is left out, and ``spelled`` marks an address a caller or the server wrote, whose leading ``//`` stays a path on this origin.

``find(selector, page)`` and ``zone(name, page)``
   The lookup of a target on one page first, then from the top layer down.

``base(next)``
   The base page on screen, or with ``next`` the one a Back is loading in its place.

``open(el, url, unlisted)``, ``opened(el)``, ``close(el)``
   The page of a layer as it opens, as its body or a step of it lands, and as it closes and gives the address bar back.

``move(el, href, action, quiet)``
   The one way an address changes in place, for a ``url`` operation, a filter, and a batch.
   The address bar follows only while it shows that page.
   A push inside a layer keeps the name of the step it leaves, and a quiet move is no page view and adds no step.

``land(how, href)``
   A new base page in place of the one on screen, by a push, a replace, or a pop.
   One that lands under a layer writes its entry as the layer closes, and Back from the layer adds one for it.

``begin()``
   Opens a commit and returns its end.
   The moves inside one commit fire one ``next:navigated``, and a page whose body is still on its way counts for none.

A ``popstate`` asks each page on screen whether the entry is its own.

- An entry with a name is the page's when ``page`` matches and its address is one the page shows, or the one its own entry still holds.
  The page shows the address it landed at and those its script wrote, and a move of the runtime leaves only the address it goes to.
  A move under a layer leaves the entry at the address before, which the page remembers, and the entry takes the newer address as Back reaches it.
- An entry without a name is one a page script wrote or the browser added for a fragment.
  At the path and query of the page on screen it is a place on that page.
  Any other one changes nothing on screen and requests nothing until the document shows another page or address than it was loaded with, by a push, a replace, or a page that Back or Forward brings.
  Naming an entry is no such change.

The entry of a page on screen dismisses the layers above that page which have an entry, and the ``hop`` handler moves the scroll of the base one.
A layer without an entry directly over that page stays.
An entry of a step of a layer has ``layers.ts`` fetch the zone of the layer at its address.
Any other entry dismisses every layer, and one with a name goes to the ``pop`` handler of the router, while one without a name, or a page without a router, loads the document.
Until the content of the entry lands the page on screen keeps its own record, and the page of the entry waits beside it as ``coming``.

The random sequences of ``pages.model.test.ts`` hold these rules together, that the address bar shows the topmost page with an entry, that Back shows what belongs to the address of its entry, and that a close brings the host back.

.. _internals-client-runtime-order:

The order of answers
--------------------

``next/client/order.ts`` decides which answer may write what.
Each zone and boundary element carries a mark of the last answer it shows, when that answer landed, when its request left, and which older requests may no longer write there.
The mark belongs to the element, so a node a navigation carries over keeps its place in the order.
``step()`` of ``state.ts`` is a counter that every request, every write, and every refresh advances, so two moments compare without a clock.

``open`` gives a request a ticket, or none when it yields to one in flight.
It takes the zones from older tickets and ends only a ticket left with none.
``kindOf`` of ``wire.ts`` reads the kind of a request from its shape, and the kind decides how it leaves and lands.

.. list-table::
   :header-rows: 1
   :widths: 10 26 32 32

   * - Kind
     - Requests
     - As it leaves
     - As it lands
   * - ``quiet``
     - A poll, a refresh, a ``background`` GET.
     - It yields to every GET of the zone, and all but a refresh wait for a stream that still fills it.
     - It closes the zone to older ``quiet`` GETs.
   * - ``rows``
     - A batch of ``{% more %}``.
     - It takes the list from a ``quiet`` GET and yields to an ``ask``, and a sentinel yields to another batch too.
     - It closes its list to older ``quiet`` GETs, the page behind a stale snapshot among them.
   * - ``ask``
     - A filter, a layer body, a GET of a script, an ``abortable`` POST with a zone and no ``queue``.
     - It takes the zone from every other GET, a stream included.
     - It closes the zone to every older GET.
   * - ``part``
     - A deferred component.
     - It ends the request before it for the same boundary.
     - As an ``ask``, for the zones inside its content.
   * - ``check``
     - An inline validation.
     - It ends the one before it of the same form.
     - It changes no order.
   * - ``act``
     - A mutation.
     - It joins no queue, and nothing aborts it.
     - It closes each zone it wrote whole, and the nearest zone around each part it wrote, to the ``quiet`` GETs in flight.
   * - ``page``
     - A navigation, a snapshot.
     - The router decides.
     - It closes the zones it wrote to every GET made before it.

The applier asks the ``Place`` of an answer as the ops run.
``admits`` tells whether an operation may write into its zone, ``pair`` has a morph pass over a zone inside that shows a newer answer, and ``landed`` writes the marks between the last operation and the mount pass.
A zone the reply of an action wrote whole counts as asked for when the action left, so a refresh told meanwhile is still owed.
A part it wrote never makes the zone younger, so a refresh whose GET it closed the zone to stays owed as well.
An invalid form changes no order.
The whole page behind a prefetched shell and the fresh render behind an older snapshot land as a ``quiet`` GET.
Two replies of actions that crossed are ordered by the ``rendered`` time of their envelopes.

``zones.ts`` keeps the moment of the last refresh per zone name.
A zone is owed a GET while the answer it shows was asked for before that moment, so any answer that is new enough pays it and nothing has to clear a mark.
Only a refresh calls for a GET, and answers that cross without one call for none.
``pay`` records the moment for an answer to the refresh that wrote nothing, such as a refusal.
``verdictOf`` of ``protocol.ts`` tells an answer and a refusal from silence, after which the sender asks again, and ``watch`` of ``triggers.ts`` reads it for the sentinels and the ``visible`` boundaries.

``defer.ts`` aborts the request of a component once no element of the page carries the id it was sent under, as each render draws another one.
It notes the place of every opened ``manual`` wrapper ahead of the ops and asks for the wrapper that mounts at that place.
A place is the zone, the ``data-next-asks`` or else the ``data-next-boundary-key`` of the wrapper, and its order among the equal ones of that zone.

:ref:`topics-partial-rendering-zones-order` states the rules as a page meets them.

.. _internals-client-runtime-click-order:

The order of click handlers
---------------------------

The confirm gate of ``next/client/triggers.ts`` listens for clicks in the capture phase.
The trigger dispatch of the same file, the layer opener of ``next/client/stack.ts``, and the router listen in the bubble phase.
The gate therefore runs first whatever the install order.
A cancelled ``data-next-confirm`` calls ``preventDefault()`` and ``stopImmediatePropagation()``, so no later listener sees the click.
A bubble-phase listener skips a click a handler on the link already cancelled.

The commands
------------

``make build-js``
   Writes the generated module and the bundles.
``make test-js`` and ``make test-js-coverage``
   Run vitest, the second with the coverage gate over ``next/client/``.
``make lint-js``, ``make format-js`` and ``make type-check-js``
   Run ESLint, Prettier, and ``tsc --noEmit``.

``next/client/adapters.ts`` wraps the browser globals the test environment cannot model and is the one file left out of the coverage gate.
New code that touches a global goes through an adapter, so the rest stays testable.

See also
--------

.. seealso::

   :doc:`router-pipeline` for the router chunk and its server half.
   :doc:`boundary-pipeline` for the boundary chunk and the chunk format of a stream.
   :doc:`/content/ref/client` for the public surface of the runtime.
