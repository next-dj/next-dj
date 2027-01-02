.. _ref-client:

Client runtime reference
========================

Module summary
--------------

The client runtime is the browser half of partial rendering.
It exposes one global, ``window.Next``, and every name it owns reaches an application through that object.
The runtime applies the patch envelopes the server authors, drives the ``data-next-*`` triggers, and publishes a lifecycle event stream a page subscribes to.
It never invents a target or a swap strategy, so this page records what the runtime accepts rather than what it decides.

The core bundle loads on every page, and the lazy chunks below load only for a page that needs them.

.. list-table::
   :header-rows: 1
   :widths: 18 82

   * - Chunk
     - Carries and fetched when
   * - ``scripts``
     - Consent and third-party scripts, fetched only for a page that needs them, see :doc:`client-extras`.
   * - ``stream``
     - The shared stream state and the SSE transport, fetched once a scan finds a ``data-next-stream`` container or page code calls ``Next.partial.stream.on()``.
   * - ``ws``
     - The WebSocket transport, its upstream events, and the request tunnel, fetched only when the server enables WebSockets for a stream.
   * - ``csrf``
     - The fetch of a deferred CSRF token, fetched on the first need of a page that shipped only the endpoint.
   * - ``zones``
     - The zone refresh and the zone poller, fetched once a scan finds a ``data-next-stream`` container or a ``data-next-poll`` zone.
       A ``refresh`` op, ``Next.partial.refresh()``, an accepted layer whose link carries ``data-next-accepted``, and a page Back restores that has to ask for a zone around it again fetch it too.
       A refresh asked for before it lands is sent once it does.
   * - ``forms``
     - Inline validation and filter forms, fetched once a scan finds a ``form[data-next-validate]``, or a ``data-next-target`` on anything but a link or the form of an action.
       A blur or an input before it lands is not sent, and a submit before it lands is the browser's own.
   * - ``layers``
     - The modal layers, fetched once a scan finds a ``data-next-layer`` link or an envelope holds a ``layer.open`` op, which waits for it.
       Until it lands ``Next.partial.layers.size()`` answers ``0``, and a layer link whose bundle cannot load is a full visit.
       Toasts stay in the runtime, since any page may receive one.
   * - ``more``
     - The pruning and the address writes of ``{% more %}``, fetched once a scan finds a link that sets ``prune=`` or ``url=``.
       The request of a link pressed before it lands leaves at once, and the answer waits for the chunk.
       When the chunk cannot load, the rows are shown without the pruning and without the new address.
   * - ``dev``
     - The diagnostics of a ``DEBUG`` render, never fetched by a production page.
       Under ``DEBUG`` a boundary whose token the server refused carries the reason in ``data-next-error-detail`` and in a console warning.

Declared bundles are a second kind of lazy code.
The server renders a script tag for each one a page needs, right after the runtime, so no chunk list names it and ``Next.ready`` does not fetch it.

.. list-table::
   :header-rows: 1
   :widths: 18 82

   * - Bundle
     - Carries and declared when
   * - ``boundaries``
     - The reader of a streamed page or partial response, and the fetch of client-trip boundaries, the ``data-next-fetch`` and ``data-next-retry`` controls, the token expiry reload, and the second fetch of an ``incomplete`` boundary.
       Declared under the one need ``boundaries`` by a streamed page, by a page whose partial responses may stream, and by a page with a client-trip boundary or an error UI that offers a retry, so a boundary a stream fails or leaves incomplete is retried by the same bundle.
       Once it loads, ``Next.partial.fetch`` also takes an element, and fetches the boundary of a wrapper or reloads the zone of a zone element.
       Without the bundle such a call resolves as ``dropped``.
       The fills that wait apply as envelopes sized to an 8 ms budget, the cost of the last batch deciding how many fit, and the rest waits for ``scheduler.yield()`` where the browser has it and for the next animation frame otherwise, so a burst of fills from a cache hit never blocks input for one long task.
       A stream whose hello frame names another wire protocol is refused and the page loads again, see :ref:`ref-partial-protocol-loop-guard`.
   * - ``reload``
     - The loading UI of a ``reload="loading"`` zone and the skeletons of the boundaries inside it, and the loading UI of a layer before its answer, declared by a page with such a zone or with a layer link whose zone has one.
   * - ``router``
     - The client router with its history, snapshots, scroll, focus, swap, ``GET`` form navigation, and progress bar, each module listed in `The module graph`_.
       Declared by every routed document while ``ROUTER["ENABLED"]`` holds and loaded as a plain ``async`` script, since the first click needs it.
       Once it evaluates, ``Next.router`` exists, see `The router`_.
   * - ``intent``
     - The intent and viewport prefetch of links and layers, the cache of prefetched answers, and the client pass of active links.
       Named by URL in the ``$router`` payload entry rather than by a tag, and loaded by the router once the page is idle or two seconds have passed, at once when a container of active links holds no link a render marked, and on ``Next.router.prefetch()``.
       A navigation never waits for it.

Every chunk installs through one handshake as it evaluates, whether the runtime fetched it or the server declared its tag, and a second copy of a bundle installs nothing.
The load attributes of each tag are listed under ``NEXT_JS_OPTIONS`` in :doc:`settings`, and the ``disabled`` script policy renders none, which :checkcode:`next.defer.W013` reports.

A chunk that fails to load, or has not loaded within 15 seconds, fires ``partial:error`` of kind ``asset`` once and is fetched again on its next need, three attempts in all, so a stalled request holds no ``Next.ready``, form submit, or stream for good.
The ``intent`` and ``boundaries`` bundles the router fetches by URL fail the same way.
A chunk that lands after its timeout is still delivered to every subscriber that waited for it.
Every bundle of one build carries the same build id, and the runtime installs no chunk of another build.
It loads the page again, and a page that still mixes builds reports ``partial:error`` of kind ``asset``, goes on without that chunk, and loads again after a growing pause, see :ref:`ref-partial-protocol-loop-guard`.
The statements the unit suite needs alone, the harness seams, are compiled out of every bundle.
The TypeScript sources are not part of the installed package, so a project imports no TypeScript and installs no Node toolchain.
:doc:`/content/contributing/quality-gates` describes how the bundles are built and budgeted, and :doc:`assets` describes how Django's app directories finder serves them.

.. _ref-client-tiers:

API tiers
---------

The surface splits into tiers that describe the intended audience for each name.
A member whose name starts with an underscore is a bootstrap or test seam rather than application API.

Stable.
   ``Next.context``, ``Next.on``, ``Next.use``, ``Next.ready``, ``Next.navigation``, ``Next.router``, ``Next.consent``, ``Next.scripts``, ``Next.partial.onMount``, ``Next.partial.mount``, ``Next.partial.apply``, ``Next.partial.fetch``, ``Next.partial.submit``, ``Next.partial.refresh``, ``Next.partial.setCsrf``, ``Next.partial.layers``, and ``Next.partial.stream``.
   The ``next:*`` events, the ``partial:*`` document events, and the ``router:*`` events belong to the same tier.
   Use these from a co-located asset, an island adapter, or a page script.

Extension.
   ``Next.partial.defineOp`` and ``Next.partial.parseHook`` are the seams that widen the protocol itself.
   ``Next.use`` is the registration point a plugin built on either of them exposes.
   See :doc:`/content/topics/partial-rendering/extending` for the server half of both recipes.

The Stable and Extension tiers are public API as :doc:`/content/misc/project-status` defines it, the same contract as a documented Python name, so a third-party package may build on them.
The Internal tier carries no such contract, and a third-party package cannot install a chunk through ``Next._extend``, since the runtime installs only the chunks its own build names.

Internal.
   ``Next._init`` is the bootstrap the injected inline payload calls, and ``Next._extend`` is the handshake every chunk calls as it evaluates, with its name, its install function and its build id.
   The install function receives the kernel, the internal contract of the runtime.
   The chunk serves the handlers the runtime calls, such as the stream reader or the slot bounds of the router.
   It hooks the apply phases in a fixed order that runs before the public events, so no chunk writes a field of the runtime or of another chunk and the order never depends on which bundle evaluated first.
   A name the runtime does not know installs nothing.
   ``Next.partial._configure`` and ``Next.partial._reset`` are the harness seams the unit suite drives, and the shipped bundles leave them out.
   ``Next.partial.ready`` carries no underscore because the bootstrap calls it across a module boundary, and a page reaches for it only when it drives the runtime by hand.
   None of them is an application entry point.

Public API
----------

The window global
~~~~~~~~~~~~~~~~~

The entry module ends by assigning ``window.Next``.
``Next`` is a class with static members and no constructor, because one page holds one runtime.
The class itself is not exported from the bundle, so ``window.Next`` is the only handle.

.. list-table::
   :header-rows: 1
   :widths: 34 24 42

   * - Member
     - Returns
     - Description
   * - ``Next.context``
     - ``Readonly<Record<string, unknown>>``
     - A getter, not a call.
       Each read returns a frozen copy of the context the server seeded and the ``context`` verb merges into, so a held reference never sees a later merge.
   * - ``Next.on(event, listener)``
     - ``() => void``
     - Subscribe to a runtime event and receive the unsubscribe function.
       An event named in ``NextEventMap`` types its payload, and any other string falls through to an ``unknown`` payload.
   * - ``Next.use(plugin)``
     - Whatever the plugin returns
     - Call ``plugin(Next)`` and pass its result straight back, the registration point of an island adapter or a wire-format plugin.
   * - ``Next.partial``
     - ``PartialSurface``
     - The apply, fetch, layer, and stream surface, built once when the bundle evaluates.
   * - ``Next.navigation.current(el?)``
     - ``NavigationState``
     - ``{url, path, title}`` of the page the visitor sees, or of the page an element is on, see :doc:`client-extras`.
   * - ``Next.navigation.configure({history?})``
     - ``void``
     - Replace the history the addresses are written to, see :ref:`ref-client-history-port`.
   * - ``Next.router``
     - ``Router``
     - The client router, ``undefined`` until the ``router`` bundle has evaluated and on a page the router does not serve, see `The router`_.
   * - ``Next.ready(chunk)``
     - ``Promise<NextChunks[K]>``
     - Resolve with the surfaces of a lazy chunk once it has loaded and taken the init payload, fetching it when needed, and reject when it cannot load.
       ``"scripts"`` is the one chunk, see :doc:`client-extras`.
   * - ``Next.consent``, ``Next.scripts``
     - See :doc:`client-extras`
     - The surfaces of the scripts chunk, ``undefined`` until it loads.
   * - ``Next._init(context)``
     - ``void``
     - The bootstrap the injected inline payload calls once per page.
       It is not an application hook, and a page that calls it a second time reseeds the store and re-fires ``ready``.

``Next.on`` replays one event to a listener that subscribes late.
``ready`` describes a state rather than a moment, so a ``ready`` listener registered after the runtime is already ready is called at once with the current context.
Every other event reaches only listeners registered before it fires, ``next:consent`` included, and a ``document`` listener never receives a replay.

A listener that throws is caught, logged through ``console.error``, and skipped, and the rest of the fan-out still runs.
A plugin author therefore reasons about failure per listener rather than per event, and a broken subscriber degrades its own feature instead of the whole page.
The bus snapshots its listener set before each fan-out, so a listener that unsubscribes mid-delivery does not disturb the round it is in.

Runtime events
~~~~~~~~~~~~~~

``NextEventMap`` is the exported interface that keys each bus payload by event name.
The table below lists every event of the bus.
The ``next:mounted``, ``next:removed``, and ``next:morph-*`` element events fire on the DOM instead and carry no entry here, see `Document and element events`_.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Event
     - Payload
   * - ``ready``
     - ``NextContext``, the seeded context, the same value ``Next.context`` returns.
   * - ``context-updated``
     - ``{context, changed}``, where ``context`` is the whole merged store and ``changed`` lists only the keys of the delta that arrived.
       The initial seed counts as one large delta, so it lists every seeded key.
       An island reads ``changed`` to skip a re-render triggered by a foreign key.
   * - ``partial:before-request``
     - ``{url, method, kind, intent, targets}``, where ``intent`` is ``{zone?, uid?, merge?}``.
       ``zone`` names the zones the request asks for, without the ones a background GET left to another request that already fills them.
       ``merge`` is ``"append"`` or ``"prepend"`` when the answer adds rows to the zone, as the link of ``{% more %}`` asks for.
       ``targets`` lists the zone and boundary elements on screen that the request fills, so a zone of the same name on another page is not among them, and is empty for router traffic.
       ``url`` is the absolute URL the request goes to, resolved against the page when the runtime read it.
       ``kind`` names what the request is, one of ``"zone"`` (a zone read, the fetch of a component by its token over ``GET`` or ``POST``, or an ``abortable`` POST with a ``zone`` and no ``queue``), ``"action"`` (a form or action submit, or an inline validation), ``"navigation"`` (a router page request), ``"prefetch"`` (a speculative link request), ``"routes"`` (the route table fetched at boot), and ``"document"`` (a plain document request).
       A listener that cares about interactions filters on ``"zone"`` and ``"action"``, since the other kinds are router traffic.
       The event is not cancelable, so a listener observes rather than vetoes.
   * - ``partial:before-apply``
     - ``BeforeApply``, ``{envelope, response?, boundaries, hold}``, the parsed envelope with a mutable op list, the ``Response`` it arrived in when there is one, the boundary wrappers its ops touch, and ``hold()``.
       ``hold()`` returns a release function, and the ops of this envelope and of every later one wait until each hold taken is released, so an exit animation of a boundary finishes first.
       The veto lives on the document event of the same name, not here.
   * - ``partial:applied``
     - ``{envelope, ok, nodes, stale?}``.
       ``ok`` is ``false`` when any op threw or named an unknown verb, so a listener tells a clean apply from a degraded one that still mounted what did change.
       ``nodes`` are the elements the ops inserted or morphed, the roots the mount pass ran over.
       ``stale`` is ``true`` when a newer request superseded the envelope while its stylesheets loaded, so no op ran, ``ok`` is ``false``, and ``nodes`` is empty.
   * - ``partial:error``
     - A ``PartialError``, discriminated on ``kind`` over ``network``, ``timeout``, ``http``, ``parse``, ``op``, ``asset``, ``csrf``, ``undelivered``, and ``incomplete``, with the ``zones`` of the request when it addressed any.
       A ``url`` of a sent request is absolute, and a refused one carries the string as the caller wrote it.
       ``timeout`` carries ``url`` and means an HTTP request outlived its deadline and was aborted, so a mutation may have committed.
       ``csrf`` means a deferred token could not be fetched, so the mutation never left.
       ``incomplete`` carries ``boundaries``, the ids of the boundaries a streamed partial response ended without filling.
       ``undelivered`` carries ``url`` and ``reason`` and means a mutation sent over the WebSocket may have run on the server but its reply never came back, so the page should re-read its state rather than resend.
       For the ``reason`` ``http_only`` the runtime reloads the page after the event, and a listener runs before the reload but cannot cancel it.
       The reload waits for the later actions of the visitor that are still open and is dropped when one of them has moved the page.
       Each cause carries only its own fields, so a listener branches on ``kind`` before reading ``status`` or ``body``.
   * - ``partial:settled``
     - ``Settled``, ``{zones, boundaries, status}``, once a request finished, however often it was sent, and once a batch of stream chunks applied, naming the zones and the boundary ids it settled and the ``status`` of its ``Outcome``.
       ``zones`` lists the zones a GET kept to its end, so a zone a newer GET took comes with the event of that GET.
       A GET that lost every zone names all of them under the status ``dropped``.
   * - ``partial:layer-opened``
     - ``{opener, root}``, the opening element, or ``null`` for a server-initiated open, and the zone container the body fills.
   * - ``partial:layer-accepted``
     - ``{result}``, the accept result the closing side passed, the parsed ``data-next-close`` of a zone that closed its layer, or ``undefined`` for a close without one.
   * - ``partial:layer-dismissed``
     - ``{reason}``, one of ``escape``, ``backdrop``, ``popstate``, ``navigate`` for a layer a router navigation closes, ``parent`` for a layer above one that closes, ``dismissed``, ``refused`` for a layer whose body the server refuses or whose earlier step does not come back, the ``returnValue`` of a ``<form method="dialog">`` close or the value of a ``data-next-dismiss`` control, ``dialog`` when either is empty, or the text a server dismiss carried.
   * - ``partial:submit-start``
     - ``{form, submitter}``, as the runtime takes over the submit of a ``data-next-action`` form, or ``Next.partial.submit(form)`` sends one, and marks it pending.
       ``submitter`` is the button that submitted it, or ``null``.
   * - ``partial:submit-end``
     - The `Outcome`_ of that request with ``form`` and ``submitter`` beside its fields, once the request settled and the pending marks came off.
       ``error`` holds the failure when the runtime has one, ``leaving`` tells whether the page is on its way out for the answer, and ``applied`` is ``false`` beside the status ``ok`` when an op of the answer failed.
       ``form`` is the form that was sent, which a patch may have taken out of the document since.
   * - ``next:stream-state``
     - ``{url, transport, state, code?}``, on every change of a stream connection, see `Connection state events`_.
   * - ``next:stream-gap``
     - ``{topic, from, to}``, for every gap or epoch change that triggers a zone resync.
   * - ``next:toast``
     - ``{text, variant, element}``, fired once the toast item is in its tray, with ``element`` the inserted item.
   * - ``next:navigated``
     - ``{url, path, title, action}``, once per commit that changes the address or the title, and never for the page load.
       A change of the title alone carries ``action: "none"``, see :doc:`client-extras`.
   * - ``next:address``
     - ``{page, url, path}``, as a page on screen changes its address in place, the one under a layer included, see :doc:`client-extras`.
   * - ``next:consent``
     - ``{granted, denied, changed, initial}``, on every consent choice and once for the state the page starts from.
   * - ``next:script-loaded``, ``next:script-error``
     - ``{name}`` and ``{name, url}``, for a script of the manifest.

:doc:`client-extras` describes the navigation, consent, and script events of the table.
One rule covers the channels.
Every event of the table fires on the document as a ``CustomEvent`` and on the ``Next.on`` bus with the same payload, except ``ready`` and ``context-updated``, which reach the bus alone because the store is a runtime concern rather than a DOM one.
The rule holds for every source, so a ``partial:error`` from the wire, the asset loader, a stream, a chunk that failed to load, or a lazy CSRF fetch reaches both channels as the ``op`` kind of the apply pipeline does.

Document and element events
~~~~~~~~~~~~~~~~~~~~~~~~~~~

The runtime also dispatches ``CustomEvent`` instances on the DOM, a channel distinct from the ``Next.on`` bus.
The element events bubble and are caught with a delegated ``document.addEventListener``, and the document events are dispatched on the document directly.
A cancelable event is the only kind whose ``preventDefault()`` changes what the runtime does, and a ``Next.on`` listener for the same name cannot veto anything.

.. list-table::
   :header-rows: 1
   :widths: 26 24 14 36

   * - Event
     - Target
     - Cancelable
     - Dispatched from
   * - ``next:mounted``
     - The mounted node, bubbles
     - No
     - The mount pass at the end of an apply, once per touched node still in the document.
   * - ``next:removed``
     - The detaching node, bubbles
     - No
     - The morph engine before it discards a node, and the layer stack before a dialog leaves the document.
   * - ``next:morph-element``
     - The old element, bubbles
     - Yes
     - The morph engine before a matched pair morphs, with detail ``{newNode}``, only under a target or an ancestor marked ``data-next-morph-events``.
       A veto skips that node and its whole subtree.
   * - ``next:morph-attribute``
     - The old element, bubbles
     - Yes
     - The morph engine before one attribute changes, with detail ``{name, mutationType}`` over ``update`` and ``remove``, under the same opt-in.
       A veto skips that one mutation.
   * - ``partial:before-request``
     - The document
     - No
     - The fetch layer, before the request leaves.
   * - ``partial:before-apply``
     - The document
     - Yes
     - The applier, before the asset gate and the ops.
       A veto abandons the whole envelope.
   * - ``partial:applied``
     - The document
     - No
     - The applier, after the ops, the asset loads, and the mount pass.
   * - ``partial:error``
     - The document
     - No
     - Every source of a failure, the applier, the fetch layer, the asset loader, a stream, the chunk loader, the lazy CSRF fetch, and the reader of a streamed partial response.
   * - ``partial:settled``
     - The document
     - No
     - The fetch layer once a request finished, and the boundary fills once a batch applied.
   * - ``partial:layer-opened``
     - The document
     - No
     - The layer stack, once the dialog and its zone container are in the document.
   * - ``partial:layer-accepted``
     - The document
     - No
     - The layer stack, on every close that is not a dismissal, with or without a result, the close a ``data-next-close`` zone asks for included.
   * - ``partial:layer-dismissed``
     - The document
     - No
     - The layer stack, on a browser gesture, a ``data-next-dismiss`` control, a server dismiss, Back, a router navigation, a refused body or step, or the close of a layer below.
   * - ``partial:submit-start``, ``partial:submit-end``
     - The document
     - No
     - The triggers, around the request of an intercepted action form submit or of a form given to ``Next.partial.submit()``.

``next:navigated``, ``next:address``, ``next:consent``, ``next:script-loaded``, and ``next:script-error`` fire on the document as well, as the channel rule of `Runtime events`_ states, see :doc:`client-extras`.

The ``event`` patch verb dispatches a server-named ``CustomEvent`` on the document and on the bus through the same path, so an application event name joins this channel without a client registration.
:doc:`/content/topics/partial-rendering/extending` covers the server side and the reserved names the builder refuses.
The mount and morph events run inside the apply, which is what lets a framework island veto the morph of its own root and manage that subtree itself, see :doc:`/content/topics/partial-rendering/framework-islands`.

The partial surface
~~~~~~~~~~~~~~~~~~~

``Next.partial`` is a ``PartialSurface``, one object built when the bundle evaluates and never replaced.
``layers`` and ``stream`` hand every call to live sub-modules, so a held reference to the surface keeps reaching the current stack and registry.
``stream`` is the transport-neutral API over SSE and the WebSocket alike.

.. list-table::
   :header-rows: 1
   :widths: 44 20 36

   * - Member
     - Returns
     - Description
   * - ``apply(raw: unknown)``
     - ``Envelope``
     - Parse and apply one wire envelope, the entry a parse hook or a test feeds.
       The return is the parsed envelope rather than a completion signal, because a stylesheet in the manifest gates the ops into a continuation.
       A body that is not an object, or one carrying no ``version``, raises a ``TypeError``.
       A ``layer.close`` op of the envelope closes the top layer, since the call names no request.
   * - ``fetch(request: WireRequest)``
     - ``Promise<Outcome>``
     - Send one partial request through the queues and the mutation lock, and resolve with its `Outcome`_ once the reply is applied.
       Network, HTTP, and parse failures surface as ``partial:error`` and as an outcome rather than as a rejection.
       A mutation sent while its lock, held per page on screen, uid, and key, is taken is not sent and resolves as ``dropped``.
       An HTTP request still unanswered after its deadline is aborted, fires ``partial:error`` of kind ``timeout`` with its ``url``, resolves as ``error``, and frees its lock.
       The default deadline is 30 seconds.
       A ``$timeout`` key of the init payload sets it in milliseconds for every HTTP request of the page, and ``0`` turns it off, while the framework writes no such key itself.
       The requests of a stream keep deadlines of their own, see :ref:`ref-client-stream-returns`.
       The same deadline covers a request over the WebSocket tunnel, beside the timeout of the tunnel, and a repeat of it over ``fetch``.
       A redirected request, and a GET answered with a page instead of an envelope, send the browser to that address.
       ``navigate: false`` keeps the page in place then, and on a ``visit`` in the envelope as well, and ``location`` holds the address.
       A request that names ``boundaries`` follows no redirect, and the runtime loads the page again instead.
       A GET refused with a ``4xx`` publishes ``partial:error`` of kind ``http`` with the status and the body.
       The page stays then for a request without a ``turn``, one that names ``boundaries``, one with ``navigate: false``, and a ``429``, and any other one has the runtime load its address.
       The ``409`` of another release loads that address for a GET with a ``turn`` and the page itself for any other one, and it publishes an ``asset`` error where the page stays, see :ref:`ref-partial-protocol-refusals`.
       A redirect to the login page navigates without the event.
       A page load a safe request asks for waits for the open actions of the visitor, and one a mutation asks for takes its turn among them, see :ref:`topics-router-browser-leads`.
       A relative ``url`` resolves at the call on the page of ``from``, or without it on the top page, the topmost one that has an address, and a leading ``//`` is read as a path.
       The request goes to that absolute URL on the page's own origin with ``mode: "same-origin"``.
       A URL off that origin, or one that parses as no URL, is refused unsent with a ``partial:error`` of kind ``network``.
       ``transport`` is ``"http"`` or ``"any"``, and the triggers set it from the form's ``data-next-transport``.
       A POST marked ``"any"`` rides the open WebSocket when one advertises the tunnel, see `The stream API`_, and anything else, or a request the socket cannot carry, goes over ``fetch``.
   * - ``submit(target: HTMLFormElement | SubmitAction)``
     - ``Promise<Outcome>``
     - Send a form, or an action without one, through the same pipeline as a declarative submit and resolve with its `Outcome`_.
       A form posts to its ``action`` with its fields, zone, key, and ``data-next-transport``.
       Its ``_next_form_origin`` follows the query string of the page the form sits on, a layer included, see :doc:`/content/topics/forms/validation-rerender`.
       Its lock is the page it sits on and its ``data-next-action`` uid, or its URL without one, together with its ``data-next-key``, or its ``data-next-record`` where it has no key.
       The forms of two keys or two records post side by side, and two buttons of one form share its lock whatever their ``formaction``.
       A ``SubmitAction`` is ``{ action, data?, zone?, transport?, key?, navigate?, background?, from? }``, where ``action`` is the URL ``{% action_url %}`` renders and ``data`` is a ``FormData`` or a record of strings, numbers, booleans, and blobs.
       A relative ``action`` resolves on the page of ``from``, or on the top page without it, as the ``url`` of ``fetch`` does.
       The body gains ``_next_form_origin`` with the address of that same page, unless ``data`` already carries one, and ``transport`` defaults to ``"http"``.
       A form goes out under its ``_next_form_number``, and the runtime draws a number for an empty field.
       A send that got no answer keeps its number for the next press, and so does one whose answer has the page on its way to another address, see :ref:`topics-forms-actions-repeats`.
       A ``SubmitAction`` carries no number unless its ``data`` names ``_next_form_number``, and an empty value there gets a new one, so an action that must run once names it.
       ``from`` is the element the action is fired from, and it names the page of the sender as in a ``WireRequest``, see `WireRequest fields`_.
       A ``from`` inside a modal layer stamps the ``X-Next-Origin`` host the way a ``<form>`` in that layer does, so a redirect back returns the user to the host, see :doc:`/content/ref/forms`.
       A submit while the lock is held waits for it, and the waiting submits run one by one in the order they were made, so three quick creates send three requests.
       A ``SubmitAction`` locks on the page of ``from``, its ``action``, and its ``key`` together, so moves of two cards keyed by card id neither wait for nor replace each other.
       Two different actions under one ``key`` do not wait for each other either.
       With a ``key`` the newest waiting submit wins and the older one resolves as ``dropped``, so only the last move of a card is sent after the one in flight.
       The ``key`` also travels as the request key, so a ``form`` op of the reply lands on the repeated form of that key and on no form of another key, see :ref:`ref-partial-protocol-target-page`.
       With ``navigate: false`` a redirect or a ``visit`` leaves the page in place and resolves ``ok`` with its target in ``location``, over ``fetch`` and the WebSocket tunnel alike.
       A ``visit`` marked ``refused`` resolves ``error`` instead, with its target in ``location`` as well.
       ``background: true`` marks a submit the visitor did not start, such as an autosave.
       It stops no navigation, and a page its answer asks for waits for the actions of the visitor.
   * - ``refresh(zone: string, options?: { within?: string })``
     - ``void``
     - Mark a zone stale, or several joined by commas, as the ``refresh`` operation of the server does.
       ``within`` is the window in which the refreshes of one zone share a GET, a text such as ``"1s"`` or ``"500ms"`` from one millisecond up to one day.
       Any other value throws a ``TypeError``, a number included.
       The call returns nothing, and ``partial:settled`` and ``partial:error`` report each GET it sends.
       See :ref:`topics-partial-rendering-zones-refresh` for when a refresh waits, asks again, and stops.
   * - ``defineOp(name: string, handler: OpHandler)``
     - ``void``
     - Register the client handler of a custom verb.
       Extension tier.
   * - ``parseHook(contentType: string, hook: ParseHook)``
     - ``void``
     - Register a parser for a foreign response content type.
       Extension tier.
   * - ``setCsrf(csrf: CsrfPayload | undefined)``
     - ``void``
     - Replace the header and the token, or the header and the endpoint URL of a deferred token, that the next mutation submits with, and clear it with ``undefined``.
       A deferred token is fetched once before the first unsafe request, and an envelope carrying a rotated token overwrites whatever was set here.
       A token whose unmasked secret is new reconnects the open WebSockets once their pending replies settle and asks again for every refused stream, and a fresh masking of the same secret changes nothing.
   * - ``onMount(selector: string, callback: (el: Element) => void)``
     - ``() => void``
     - Register a mount callback and receive the teardown that unregisters it.
       The callback runs over every matching element a patch inserts, and a registration made after the runtime is ready catches up over the present document at once.
       Stable tier.
   * - ``layers``
     - ``LayerStack``
     - The live stack of open layers, for driving a modal from script, see `The layer stack`_.
   * - ``stream``
     - ``StreamSurface``
     - The stream registry and clock API.
       ``on(topic, name, callback)`` adds a topic listener, and ``meta()`` reads metadata during synchronous delivery.
       ``send(topic, name, data, options?)`` sends an upstream event over the WebSocket.
       ``now()`` and ``offset()`` estimate server time.
       ``scan``, ``remember``, ``forget``, and ``size`` are the seams the apply pipeline drives, and ``_reset`` is a harness seam the shipped bundle leaves out, none of them application API.
       See `The stream API`_ and :doc:`/content/topics/realtime`.
   * - ``mount(nodes: readonly Element[])``
     - ``void``
     - Run the mount pass over elements inserted outside an envelope.
   * - ``ready()``
     - ``void``
     - Seed the asset registry from the document, run the mount callbacks over it, then arm the triggers.
   * - ``_configure(adapters: PartialAdapters)``
     - ``void``
     - Swap the platform seams and rebuild the sub-modules, a harness seam the shipped bundle leaves out.
   * - ``_reset()``
     - ``void``
     - Tear down every registry, timer, observer, and open layer, a harness seam the shipped bundle leaves out.

The layer stack
~~~~~~~~~~~~~~~

``Next.partial.layers`` opens, closes, and counts the modal layers, see :doc:`/content/topics/partial-rendering/layers`.

.. list-table::
   :header-rows: 1
   :widths: 40 16 44

   * - Member
     - Returns
     - Description
   * - ``open(opener, href?, zone?)``
     - ``Promise<void>``
     - Open a layer and fetch ``zone`` of the page at ``href`` into it.
       The promise resolves once the request for the body has settled.
       ``opener`` is the element the layer opens for, or ``null``.
       A ``data-next-history`` and a ``data-next-accepted`` on it count as on a layer link, and a call for an opener whose layer is still loading does nothing.
       ``href`` is resolved at the call on the page of ``opener``, or on the top page without one, and an address off the origin of the page fires ``partial:error`` of kind ``op`` and opens nothing.
       Without ``href`` or without ``zone`` the layer opens empty, sends no request, and has no address of its own.
       When the ``layers`` chunk cannot load, the page visits ``href`` instead.
   * - ``close(detail, from?)``
     - ``void``
     - Close the layer ``from`` is in, or the top one without it, after dismissing the layers above it with the reason ``parent``.
       ``{result}`` accepts the layer, and ``{dismiss: true, reason}`` dismisses it, with the reason ``dismissed`` when none is given.
       An element outside every layer closes none.
   * - ``size()``
     - ``number``
     - The number of open layers.

The address of a layer, or of the page under it, comes from ``Next.navigation.current(el)``, see :doc:`client-extras`.

WireRequest fields
~~~~~~~~~~~~~~~~~~

``fetch`` takes a ``WireRequest``, and only ``url`` is required.

.. list-table::
   :header-rows: 1
   :widths: 20 80

   * - Field
     - Meaning
   * - ``url``
     - The target, an absolute URL or a path on the page's own origin.
   * - ``method``
     - The HTTP method.
   * - ``uid``
     - The form uid a mutation locks on, together with ``key`` and the page of ``from``.
       Without it a mutation runs unlocked.
   * - ``zone``
     - The value of ``X-Next-Zone``, absent when the answer addresses the whole page.
       A GET takes a zone of one page on screen over from an older one, which is aborted once it holds no other zone.
       It lands after the reply of an action that wrote the zone meanwhile, and its promise resolves with its own answer.
       A ``background`` GET takes no zone from any request and gives its zone up to the reply of an action that writes it, in whole or in part.
       A GET with ``X-Next-Merge: append`` or ``prepend`` is a batch of rows, which takes the zone from a ``background`` GET alone and is dropped while any other GET holds it.
       With a ``turn`` it takes the place of another batch as well.
       A zone that is a list needs no link zones beside it, since the answer brings them.
       :ref:`topics-partial-rendering-zones-order` lists what happens when answers cross.
   * - ``queue``
     - A string or an element that names a GET or an ``abortable`` POST, and a newer request of the same queue aborts the older one.
       A ``background`` GET that finds the queue taken aborts nothing and is dropped.
       An action joins no queue, so a GET of the same name leaves it alone.
       A GET takes part in the order of its zones as well, while an ``abortable`` POST with a ``queue`` counts as a validation and changes no order, unless it names ``boundaries``.
       An element also ends its queue as it leaves the document, so a late answer is dropped.
   * - ``headers``
     - Extra request headers.
       A request keeps the ``X-Next-Origin`` given here, and a mutation the ``X-Next-Request-Id``, in place of the ones the runtime sets.
   * - ``body``
     - The request body, a ``BodyInit``.
   * - ``abortable``
     - Marks a POST that mutates nothing, such as an inline validation.
       It skips the mutation lock and is superseded by its ``queue``, or without one by its zones as a GET is.
   * - ``key``
     - The ``data-next-key`` of the initiating form, of a submission and of an inline validation alike, which picks the form the answer lands on.
   * - ``from``
     - The element the request is sent from, in the document at the call.
       One detached on its own counts as part of the base page, and one that left with its closed layer still names that layer.
       Its layer, or the base page outside every layer, is the page of the sender, where the answer looks for its targets first, see :ref:`ref-partial-protocol-target-page`.
       A request sent from inside a layer names the page under that layer in ``X-Next-Origin``.
       A ``layer.close`` op of the reply closes that layer, and none for an element of the base page.
       Absent, a zone GET whose ``url`` is the address of a page on screen looks for its zones on that page alone, and any other request looks for its targets in the layers from the top down, then on the base page.
       A ``layer.close`` op then closes the layer at the address of the zone GET, none when no layer is there, and the top layer for any other request.
       A mutation without ``from`` takes the lock of the base page.
   * - ``transport``
     - ``"any"`` lets a POST ride the open WebSocket, and ``"http"`` or absent keeps it on ``fetch``.
   * - ``wait``
     - What a mutation does while its lock is taken.
       Absent, it is dropped and resolves as ``dropped``.
       ``true`` queues it behind the lock, and ``"latest"`` queues it and drops the older waiters.
   * - ``navigate``
     - ``false`` keeps the page on a redirect, a ``visit``, or a refusal.
       ``location`` holds the address of the redirect or the ``visit`` either way.
       A 409 of a GET loads the page all the same, since another release of the server answers it.
   * - ``background``
     - Marks a request no visitor started, such as a poll or an autosave.
       A mutation sent this way is no action of the visitor, so it stops no navigation and its redirect waits for theirs.
       It sets no ``aria-busy`` and is dropped while its ``queue`` holds another request.
       It leaves out a zone another GET is filling, and is dropped when no zone is left.
       After a ``429`` or a ``503`` from its origin a background GET waits out the ``Retry-After``, five minutes at most, and a random extra that grows with each overload in a row, which is the whole wait when the answer names no time.
       Another such answer that comes meanwhile and asks for longer extends the wait.
       A background mutation is sent at once.
   * - ``turn``
     - Makes a GET an action of the visitor, ``"zone"`` for one that fills a part of the page and ``"page"`` for one that moves the page as it lands, such as a layer.
       Absent, a GET is background work, so any refusal but the ``409`` of another release leaves the page in place, and a page its answer asks for waits for the actions of the visitor.
       It still takes its zones from an older GET unless ``background`` is set.
   * - ``boundaries``
     - The boundary wrappers the request reloads, which the runtime marks busy while it runs and names in ``partial:settled``.
       Such a request follows no redirect, so its token reaches no other address.

.. _ref-client-outcome:

Outcome
~~~~~~~

``fetch`` and ``submit`` resolve with an ``Outcome`` of ``status``, ``applied``, and the optional ``errors``, ``envelope``, ``error``, ``location``, ``leaving``, ``boundaries``, and ``zones``.
The promise never rejects, and the usual ``partial:before-request``, ``partial:applied``, and ``partial:error`` events still fire.

.. list-table::
   :header-rows: 1
   :widths: 20 80

   * - ``status``
     - Meaning
   * - ``"ok"``
     - An envelope came back with a status below 400, no invalid form, and no refusal, or the reply was a redirect or a page.
       A redirected mutation resolves ``ok`` even when the runtime follows the redirect later or not at all, because a later action leads the page.
   * - ``"invalid"``
     - The envelope's form meta is invalid, and ``errors`` holds its field errors.
   * - ``"error"``
     - The request fired ``partial:error``, kept in ``error``, or an envelope came back with a ``4xx``, or the CSRF chunk failed to load, which leaves ``error`` unset.
       An action the server refused with a redirect, such as one sent after the session ended, resolves ``error`` too, with the login page in ``location`` and ``error`` unset.
   * - ``"dropped"``
     - The request was never answered for this caller.
       A mutation is dropped by its lock or by a newer submit of the same ``key``.
       A GET is dropped once newer requests took over its queue or all of its zones, a page that landed replaced them, or every element it filled left the document or sat in a closed layer.
       A ``background`` GET is dropped as well when it finds its zones or its queue taken, or when the replies of actions write into all of its zones.
       A batch of rows is dropped when its list is about to be replaced, another batch is on its way, or no link of the list names its address any more.
       An inline validation is dropped with its form.
       A safe request that was redirected, or one with a ``turn`` that met the ``409`` of another release, resolves ``dropped`` as well, with the address in ``location``, when the page the runtime opens for it has to wait.
       For a request with a ``turn`` that page always waits, since it opens only after the request has ended.

``applied`` is the ``ok`` of the matching ``partial:applied``, true once every op ran, and false when an op failed, the page refused the envelope in ``partial:before-apply``, a version mismatch reloaded the page, or no envelope came back.
A mount callback or a script that throws after the ops still settles the outcome with ``applied`` false and frees the lock, and the error itself propagates to the page.
A header name the browser refuses fires ``partial:error`` of kind ``network`` and sends nothing, and a ``SubmitAction`` whose ``data`` cannot be read resolves as ``error`` with that ``network`` error in ``error`` and fires nothing.

An envelope with a ``4xx`` applies its ops like any other and sets ``error`` to the ``http`` kind, beside the status ``invalid`` too.
It fires no ``partial:error``, since the server answered with what the page shows.
An envelope with a ``5xx`` is never applied and fires ``partial:error`` like any other body of that status.

``envelope`` is the parsed envelope whenever one came back, and ``boundaries`` lists the ids of the boundaries a streamed reply filled.
``zones`` lists the zones a zone GET kept to its end.
It leaves out a zone another request took, and it is absent for a mutation and for a GET that lost every zone.

``location`` is the absolute URL the answer asks the page to open, the target of a redirect or a ``visit``, or the address of the GET itself after the ``409`` of another release or a refusal that has the page load it.
It names an address alone, whether or not the page leaves for it, so a create sent with ``navigate: false`` reads the id of the new row from it.
It is ``undefined`` for a redirected request that names ``boundaries``, since the browser hides the target of a redirect it does not follow.

``leaving`` is ``true`` only when the page leaves for the answer.
It is ``false`` when the answer asked for that and the page stays, because of ``navigate: false``, the :ref:`loop guard <ref-partial-protocol-loop-guard>`, a blocked or full ``sessionStorage`` included, or a later action that leads the page.
It is absent when the answer did not ask.
An answer that has the page load itself again, such as an envelope of another release, sets ``leaving`` without a ``location``.

A declarative submit still drops a second submit of a busy form, so a double click sends one request, while ``submit`` queues because a script submits on purpose, such as a second drop of a drag while the first is in flight.

.. code-block:: javascript
   :caption: static/board/move.js

   const outcome = await Next.partial.submit({
     action: board.actions.move,
     data: { card: id, column, position },
     zone: "board",
     transport: "any",
     key: `card-${id}`,
   });
   if (outcome.status !== "ok" || !outcome.applied) rollback();

   const created = await Next.partial.submit({
     action: board.actions.create,
     data: { title },
     navigate: false,
   });
   if (created.status === "ok" && created.location)
     confirmCard(new URL(created.location).searchParams.get("created"));

``defineOp`` and ``parseHook`` are the extension points, and the rest of the surface drives machinery that already exists.
``defineOp`` widens the verb vocabulary.
A handler receives the raw ``CustomPatch``, an ``ApplyContext`` of ``dispatch``, ``mergeContext``, ``root``, and ``dev``, and the array of elements the envelope touched.
An element the handler pushes to that array gets the mount pass and appears in the ``nodes`` of ``partial:applied``.
A second registration under one name replaces the first.
A name the server has not registered through ``register_patch_op`` never reaches the client, and a built-in name never reaches the registry because the verb switch claims it first.

.. code-block:: javascript
   :caption: static/dashboard/confetti.js

   Next.partial.defineOp("confetti", (patch, ctx) => {
     burst(patch.count ?? 50);
     ctx.dispatch("confetti", { count: patch.count });
   });

``parseHook`` widens the wire format.
The hook owns the response body before classification and returns a value the applier parses as an envelope, so a backend answering a content type of its own is applied instead of navigated to.
A hook that throws, and a value the applier rejects as no envelope, surface as a ``partial:error`` of kind ``parse``.
A frame of a streamed response that is no JSON, met after the first fill landed, fires the same kind with the frame as its ``body``, and the stream goes on with the next frame.
The registry is keyed by the bare content type, with the charset and any other parameter stripped before the lookup.
A body no hook claims and no envelope content type covers becomes a full navigation on a safe request answered with a status below 400, and a ``kind: "http"`` error on a mutation, because the action endpoint is no page to navigate to.
:ref:`ref-partial-protocol-refusals` covers the statuses from 400.
A redirected reply of a zone request reaches the hook of its content type, while a boundary request follows no redirect, so its hook never sees the page behind one.

.. code-block:: javascript
   :caption: static/site/wire-plugin.js

   Next.use((next) => {
     next.partial.parseHook("application/vnd.example.patches+msgpack", (response, body) =>
       decode(body),
     );
     return { name: "msgpack-wire" };
   });

.. _ref-client-router:

The router
~~~~~~~~~~

``Next.router`` is the surface of the ``router`` bundle, present on a document the client router serves, see :doc:`/content/topics/router/index`.

.. list-table::
   :header-rows: 1
   :widths: 34 20 46

   * - Member
     - Returns
     - Description
   * - ``visit(url, {replace?, scroll?})``
     - ``Promise<void>``
     - Navigate to ``url`` as a click would, resolving once the navigation settled or a form stopped it.
       A relative ``url`` is read on the top page, the topmost one that has an address.
       A URL that names a place on the page on screen scrolls there on every call, without a request.
       ``replace`` replaces the history entry, ``scroll: false`` keeps the scroll position, and a URL the router does not take over loads hard.
       Under the ``pages`` scope a call made before the route table has loaded waits for the table, as a click does.
   * - ``prefetch(url)``
     - ``Promise<void>``
     - Prefetch ``url``, read as ``visit`` reads it, into the cache a navigation applies, waiting for the ``intent`` bundle and the route table first when needed, whatever ``ROUTER["PREFETCH"]`` says, see :doc:`/content/topics/router/prefetch`.
       A call made while a mutation is in flight resolves without a request.
   * - ``flush()``
     - ``void``
     - Drop every history snapshot and every prefetched answer.
   * - ``configure({focus?, announce?})``
     - ``void``
     - Replace the focus move after a navigation, ``focus(nodes)`` returning whether it moved focus, or the announcement of the new title, ``announce(text)``.
       The history belongs to every page, routed or not, so ``Next.navigation.configure()`` replaces it, see :ref:`ref-client-history-port`.

Every router event fires on the document as a ``CustomEvent`` and on the ``Next.on`` bus with the same payload, and only the document event of ``router:before`` can cancel.

.. list-table::
   :header-rows: 1
   :widths: 24 30 46

   * - Event
     - Detail
     - Fires
   * - ``router:before``
     - ``{url, trigger, cached}``
     - Once for each navigation, cancelable for good, and never for a Back or Forward step, ``cached`` telling whether a prefetched answer is kept or a press request is in flight.
   * - ``router:start``
     - ``{url, trigger}``
     - As the navigation request is about to leave.
   * - ``router:before-swap``
     - ``{url, layouts, hold, nodes}``
     - Before the envelope applies, ``hold()`` returning a release function the swap waits for.
   * - ``router:commit``
     - ``{url}``
     - Once for each navigation, after its first content, the address, and the title are in place.
   * - ``router:end``
     - ``{url, status, initial?}``
     - Once the navigation settled, ``status`` being ``complete``, ``error``, ``hard``, or ``superseded``, and once at boot with ``initial: true``.
       A navigation a form stopped ends ``superseded``, and one that runs again fires its own ``router:start`` and ``router:end``.
       A navigation that goes as a document because another document is already loading fires neither.
   * - ``router:error``
     - ``{url, status}`` or ``{url, error}``
     - With ``status`` when the server answers the navigation with a 4xx or 5xx status.
       An error envelope, stream, or HTML page lands in place without loading the address again, and a ``409`` loads the address hard.
       Any other error answer leaves the current page on screen.
       With ``error`` when the request throws, outlives the request deadline of ``Next.partial.fetch``, or the envelope fails to apply, before the hard load.

Router attributes
^^^^^^^^^^^^^^^^^

.. list-table::
   :header-rows: 1
   :widths: 30 22 48

   * - Attribute
     - Author
     - Meaning
   * - ``data-next-router``
     - Hand-written
     - ``off`` keeps the links and forms inside it out of the router, and under ``ROUTER["SCOPE"]`` of ``"pages"`` or ``"opt_in"`` the attribute with any other value takes the links inside it in, a page the route table cannot carry among them.
   * - ``data-next-scroll="preserve"``
     - Hand-written
     - A link or a ``GET`` form inside it, or the form that carries it, keeps the scroll position.
   * - ``data-next-scroll-region``
     - Hand-written
     - An element whose own scroll Back and Forward restore beside the scroll of the window.
   * - ``data-next-focus``
     - Hand-written
     - The element that takes focus after a navigation, ahead of the first ``<h1>``.
   * - ``data-next-persist``
     - Hand-written
     - An element a navigation moves into the place of the element with the same value in the new content, so its state survives the swap, the requests of the zones inside it included.
   * - ``data-next-prefetch``
     - Hand-written
     - Overrides ``ROUTER["PREFETCH"]`` for the links inside it, ``viewport`` prefetching them as they scroll into view, ``intent`` only on intent, and ``off`` never, which also keeps them out of the Speculation Rules.
   * - ``data-next-press``
     - Hand-written
     - Overrides ``ROUTER["PRESS"]`` for the links inside it, ``mouse`` sending the full page request at the press of a mouse, ``all`` at the press of every pointer, and ``off`` keeping every press at the shell depth.
   * - ``data-next-transition``
     - The runtime
     - Set on ``<html>`` as each view transition under ``ROUTER["TRANSITIONS"]`` starts, ``forward``, ``back``, or ``replace``.
   * - ``data-next-asset="page"``
     - The server
     - On each stylesheet a routed document injects, which the router disables once a page that does not list it is shown.
   * - ``data-next-pending``
     - The runtime
     - On the link or form that started a navigation, until it commits or ends, the time a form holds it back included.
       The runtime also writes it on an action form and its submit button while their submission is in flight, see `The attribute contract`_.
   * - ``data-next-navigating``
     - The runtime
     - On ``<html>`` once a navigation outlasts ``ROUTER["PROGRESS_DELAY"]``, beside ``aria-busy="true"`` on the element around the slot that will change.
       Also on ``<html>`` while the redirect of a form waits for a later action, see :ref:`topics-router-browser-leads`.
       The default progress bar of ``ROUTER["PROGRESS"]`` is drawn from it.
   * - ``aria-current``, ``data-next-current``
     - The server, then the ``intent`` bundle
     - The active-link marks, ``page`` or ``ancestor``, on the links of a navigation container, and ``data-next-current="off"`` hand-written to keep a link or a container as written.
   * - ``data-next-match``
     - Hand-written
     - ``exact``, ``query``, or both, changing the active-link rule for a link or a container.
   * - ``data-next-nav``
     - Hand-written
     - Marks a navigation container whose links are marked, one of the default containers.

See :doc:`/content/topics/router/browser`, :doc:`/content/topics/router/prefetch`, and :doc:`/content/topics/router/active-links`.

.. _ref-client-stream:

The stream API
~~~~~~~~~~~~~~

``Next.partial.stream`` keeps one connection per distinct address a ``data-next-stream`` URL resolves to, and an ``(epoch, seq)`` cursor per topic on it.
A relative URL resolves against the page of its container.
The cursor keeps the topics the last ``hello`` granted, at most 64, the limit a subscribe frame may carry.
Past 64 topics it drops the topic whose cursor advanced longest ago.
A container that changes the URL of its stream on the same page keeps its position on the topics both streams carry, see :ref:`topics-realtime-change-topics`.
The sections below cover the listener API, the connection state events, the returns, the WebSocket negotiation, and the request tunnel.

Listening and sending
^^^^^^^^^^^^^^^^^^^^^

``on(topic, name, callback)`` calls ``callback(detail, meta)`` for each ``event`` patch of that name on that topic and returns the function that removes the listener.
``meta`` is a ``StreamMeta`` of ``topic``, ``epoch``, ``seq``, ``serverTime``, and ``connection``, and ``meta()`` returns the same object while a delivery runs and ``undefined`` outside it.
``connection`` is the opaque id the ``hello`` of the WebSocket carrying the topic names, the same id the server hands an upstream handler, so a listener can skip the echo of its own ``send``, and it is ``undefined`` on SSE.
``now()`` adds the median ``offset()`` of the last five ``server_time`` samples to the local clock.

``send(topic, name, data, options?)`` sends an upstream event over the WebSocket that carries ``topic`` and returns a ``Promise<boolean>``.
``options`` is ``{ ack?: boolean }``, and ``ack`` defaults to ``true``.
An ``up`` frame whose compact JSON, with its ``type``, ``topic``, ``name``, ``data``, and id, exceeds in UTF-8 bytes the ``upstream.frame`` limit of the socket's ``hello``, 16 KiB when the hello names none, resolves to ``false`` and is never sent.
Without options the frame carries an id and the promise resolves to ``true`` once the server acknowledges that a handler ran, and to ``false`` for a refusal, a missing acknowledgment, a dropped socket, or a topic no open socket carries.
The client waits for the acknowledgment five seconds past the ``upstream.timeout`` of the socket's ``hello``, and five seconds when the hello names none.
A ``timeout`` acknowledgment means the handler outlived the server's limit and may still have run, so it resolves to ``false`` and the event is not resent.
``{ ack: false }`` sends the frame without an id and resolves to ``true`` as soon as it is queued.
On an SSE connection there is no upstream channel, so the promise resolves to ``false`` and nothing is sent.
See :ref:`topics-realtime` for handlers.

Connection state events
^^^^^^^^^^^^^^^^^^^^^^^

Every change of a connection's state fires ``next:stream-state`` with ``url``, ``transport``, and ``state``.
``url`` is the resolved address, a path with its query on the origin of the page and an absolute URL elsewhere.
``transport`` is ``"sse"`` or ``"ws"``, the names ``REALTIME['TRANSPORTS']``, the ``hello`` frame, and the ``stream_subscribed`` signal use, and from ``open`` on it names the transport actually carrying the connection, ``"sse"`` after a fallback.
The first ``connecting`` of a connection names the configured transport.

.. list-table::
   :header-rows: 1
   :widths: 18 82

   * - ``state``
     - When
   * - ``connecting``
     - While the stream is asked for and between two attempts, however long the server stays away.
   * - ``open``
     - Once the server has given the stream, with a ``hello`` frame over a WebSocket and with an answered ``text/event-stream`` over SSE.
   * - ``closed``
     - While the tab is hidden, once the last container of the stream has left, and on the word of the server, a ``204``, a ``4xx`` other than ``429``, or a ``next-end`` frame.

A page loaded in a hidden tab starts paused and opens its connections on the first show.

A paused or removed WebSocket reports ``closed`` at once but stays open until the tunneled requests and acknowledged ``up`` frames sent on it before then get their replies, each within its own timeout.
While it drains, it answers the server ping and ignores every other frame except those replies.

.. _ref-client-stream-refused:

A refused stream
^^^^^^^^^^^^^^^^

The word of the server over the last transport of a stream closes it, and ``partial:error`` of kind ``network`` fires.
A ``next-end`` frame, sent when the topic authorizer denies a grant, puts its ``code`` in the ``next:stream-state`` detail and in the ``error`` of that event, and a ``4xx`` or a ``204`` answer leaves ``error`` as ``null``.
Only an SSE stream carries ``next-end``, so a refusal of the WebSocket sends the stream to SSE, where the server answers for itself.

A refused stream stays counted by ``Next.partial.stream.size()`` while a container names it.
It is asked for again in the cases below, and a patch, a poll, or a tab shown again asks nothing.

- A container on another page joins it.
- The CSRF secret of the page changes, as a sign-in does.
- A container arrives after the last one has left.

.. _ref-client-stream-returns:

Returns
^^^^^^^

A stream that loses its connection comes back by itself, on both transports, and never gives up.

.. list-table::
   :header-rows: 1
   :widths: 46 54

   * - How the connection ended
     - How long the runtime waits
   * - A loss nothing explains, such as another close code, a socket without a ``hello`` within five seconds, a silent connection, a request without an answer, a ``5xx``, a ``429``, or a page in place of the stream
     - The growing pause, from between half a second and a second to between 15 and 30 seconds.
   * - ``1001``, ``1012``, or ``1013`` with no ``error`` frame ahead of it
     - A random time up to the ``reconnect`` of the last ``hello``, three seconds before one.
   * - An SSE stream that ends in order
     - A random time up to the last ``retry:`` line of the stream.
   * - ``going_away`` or ``busy`` with a ``retry``
     - That time.
   * - A ``429`` or a ``503`` with ``Retry-After`` to a request for the stream
     - That time, which the other requests of the page to its own origin wait out as well.

The first loss in a row waits the time of the table, and no wait is longer than five minutes.
From the second loss in a row the growing pause is the least of every wait, so a time the server names again never brings the page back sooner than that pause.
A connection that lived for five seconds, or an SSE stream that ends in order after its ``hello``, starts the count of losses anew.
A stream also waits out a pause the server has named to any other request of the page.

A request for a stream that gets no answer within 30 seconds, and a request for a ticket within five, counts as a loss, whatever ``$timeout`` is.
The browser event ``online`` ends a pause at once, except one the server named with ``Retry-After``, and asks anew for a stream whose request nobody has answered.
It also asks a live socket for a sign of life, and opens an SSE stream that carries topics again from its position.

A connection that gives no sign of life for two and a half heartbeats counts as lost, with the heartbeat of the ``hello`` over a WebSocket and of the ``X-Next-Heartbeat`` header over SSE.
A stream without the header is not watched.

With WebSockets enabled a stream starts on the socket and moves to SSE after three connections that speak against it, with no socket between them that lived for five seconds.
A connection speaks against the socket when it ends within five seconds with nothing to explain it, or when no ticket comes within five seconds, and a failed handshake counts only when its ticket was granted in the same attempt.
Five minutes later the runtime tries the socket beside the SSE stream and moves over without a gap once the server grants it, and a trial that fails repeats after the same time.
A refusal of the socket moves the stream to SSE with no trial.
A tab shown again starts from the socket.

A ``hello`` that names another wire protocol ends the connection, and the page loads again.
The stream of a page that load did not help goes on asking, and the page gets one ``partial:error`` of kind ``asset`` and loads again after a growing pause, see :ref:`ref-partial-protocol-loop-guard`.

A stream of another origin is asked over SSE with credentials, with no position and no header of the runtime.
Its server allows the origin and the credentials by CORS, and exposes ``X-Next-Heartbeat`` for the silence watch.

A ``next:stream-gap`` event with ``topic``, ``from``, and ``to`` fires for every gap or epoch change that triggers a zone resync.
A change between two non-empty epochs resets the cursor and resyncs, while a change from the empty epoch of a never-published topic is contiguous at ``seq`` ``1`` and a gap above it.
A topic idle past the replay TTL starts a new epoch at ``seq`` ``1``, and a connection whose ``hello`` already landed adopts that epoch without a resync, since the broker delivered every message live.
Any other epoch change, a later ``seq`` or a reconnect ``hello`` under a new epoch, still resyncs.

WebSocket negotiation
^^^^^^^^^^^^^^^^^^^^^

With WebSockets enabled, the client first sends the stream URL a GET with ``X-Next-Transport: ws`` and ``Accept: application/json``.
It opens the socket only for a ``2xx`` reply whose content type is ``application/json``, and keeps the ticket for later handshakes until it expires.
The replies below send the stream to SSE.

- A ``204``, or a ``4xx`` other than ``429``.
- An event stream in place of a ticket.
- A JSON body that is no usable grant, such as one whose ``protocol`` is not ``2``, whose ``ticket`` is empty, or whose ``url`` leaves the page origin.

A ``5xx``, a ``429``, a reply of any other type, and no reply within five seconds count as a loss, and the client asks again, see `Returns`_.
A stream URL of another origin is never negotiated.

The server sends an ``error`` frame before a ``4400``, ``4401``, ``4403``, or ``4429`` close, and the client decides by the close code, while an ``error`` frame of code ``auth`` that no close follows within five seconds counts as a ``4401``.
A ``4401`` close asks for a new ticket at once, since two negotiations on a first visit can issue different anonymous identities and the browser keeps the cookie of the last.
A socket that refuses, before its ``hello``, a ticket granted in the same attempt sends the stream to SSE, and so does a ``4403`` at any time.
A ``patches`` frame whose ``data`` is a string hands that text to the registered parse hook unchanged, as an SSE frame does.
A ``patches`` frame whose ``data`` is an object is applied as is and skips the hook.

.. _ref-client-tunnel:

The request tunnel
^^^^^^^^^^^^^^^^^^

A socket tunnels requests only once its ``hello`` carries the ``tunnel`` key, and without it every request of that socket goes over ``fetch``.
``tunnel.timeout`` is the server's request timeout in seconds, and the client waits five seconds past it, 35 seconds when it is missing.
``tunnel.frame`` caps a whole frame in bytes, 64 KiB when it is missing.
``tunnel.headers`` and ``tunnel.prefixes`` list the request header names the tunnel accepts, and ``tunnel.csrf`` names the CSRF header, while a request carrying any other header goes over ``fetch``.
A body travels only as a string, ``URLSearchParams``, or ``FormData`` without files, and a body with a file goes over ``fetch``.

A refusal the server marks ``retry`` never ran the action, so the client resends the request over ``fetch`` once.
Any other refusal ends a mutation in ``partial:error`` of kind ``undelivered`` whose ``reason`` is the refusal code.
When the echo of such a mutation already arrived and the ring dropped it, the stream resyncs the zones of the document once, and an echo that arrives later applies as a foreign event.
The codes with a rule of their own are in the table.

.. list-table::
   :header-rows: 1
   :widths: 22 78

   * - Reason
     - What the client does
   * - ``disabled``
     - Resends over ``fetch`` and stops the tunnel on that socket.
   * - ``stale``
     - Resends over ``fetch`` and reconnects the socket once for fresh cookies.
       A second ``stale`` on the renewed socket stops the tunnel on it.
   * - ``http_only``
     - Ends the mutation in ``undelivered``, and after the event the runtime reloads the page, unless a later action of the visitor has moved it.
       The server marks a response it keeps to plain HTTP this way, such as one that sets a cookie or rotates the session, so the page shows the server state under the session the browser still holds.
   * - ``closed``
     - Raised by the client when the socket closed, or gave no sign of life, before the reply came.
       A form may go out once more first, as described below.
   * - ``timeout``
     - Raised by the client when no reply came within the time of the tunnel.
   * - any other code
     - Ends the mutation in ``undelivered`` unless the server marked it ``retry``.

An inline validation mutates nothing, so in each of these cases it resends over ``fetch`` instead.

While a socket owes a reply and stays silent, the client sends ``ping`` frames, and it gives the socket up after about seven and a half seconds without an answer.
A form whose reply is lost with the socket then goes out once more over ``fetch``, under the same ``_next_form_number`` and with ``X-Next-Repeat: 1``.
The client does so only where the ``hello`` of that socket named ``tunnel.repeats``, so the action runs once, see :ref:`topics-forms-actions-repeats`.

The form keeps its lock meanwhile, and a ``409`` with ``X-Next-Form: running`` makes it wait for ``Retry-After``, or a growing pause, and ask again.
One request deadline covers the send over the socket and every repeat.
Without ``tunnel.repeats``, without a form number, or on a ``503`` to the repeat, the mutation ends in ``undelivered`` with the reason ``closed``.

Only an answer of the form dispatch settles the number of a lost send.
After ``undelivered``, and after a ``403``, a ``429``, or a ``5xx`` that answers the repeat ahead of the forms, the next press goes out under the same number, as the same send.

A form sent over HTTP leaves the same doubt when a ``5xx`` without ``X-Next-Form``, a body that cannot be read, or no answer at all comes back.
The next press repeats its number as well, and the stream resyncs the zones of the document where it had dropped the echo of that send.

The attribute contract
~~~~~~~~~~~~~~~~~~~~~~

The runtime reads one attribute namespace, ``data-next-*``, and the names below make up the contract of zones, forms, pagination, layers, and streams.
The attributes of deferred boundaries follow in `Boundary attributes`_.
They fall into authorship groups, and a reader needs the split to know which are theirs to write.
The server writes some of them alone, from ``{% zone %}`` and ``{% form %}``, from ``{% more %}``, from ``{% #consented %}``, and on every script tag it renders from ``scripts.py``.
The runtime writes others as styling, state, and bookkeeping hooks, and some are hand-authored on plain markup.
The remaining names carry both authors, written by a template tag parameter, on a boundary wrapper, or by the runtime, and by hand on the element that drives the same behaviour without one.
``{% form %}`` reserves the ``data-next-`` prefix and raises a template syntax error on a hand-written one, so a hand-authored attribute goes on a wrapper, a link, or a submit control rather than on the tag.

.. list-table::
   :header-rows: 1
   :widths: 24 22 54

   * - Attribute
     - Author
     - Read by
   * - ``data-next-zone``
     - ``{% zone %}``
     - The applier resolves a ``zone`` target through it, the layer stack scopes that lookup per open layer, and the triggers require it on a polling element.
       The morph engine pairs a zone only with the zone of the same name.
   * - ``data-next-defer``
     - ``{% more %}`` on its link, a client-trip boundary on its wrapper, hand-written on a pagination sentinel
     - On a ``{% more %}`` link or another pagination sentinel the value is not read, and the attribute only marks the link the triggers hand to the intersection observer.
       On a boundary wrapper the ``boundaries`` bundle reads it, fetching a ``load`` boundary on ready and a ``visible`` one once it scrolls into view, and leaving a ``manual`` one to its controls.
       It also fetches a ``manual`` boundary the visitor has opened once its zone rendered it anew, see :ref:`topics-boundaries-loading-zone-reload`.
   * - ``data-next-poll``
     - ``{% zone poll= %}``
     - The triggers, which group every zone on one interval into a single timer chain and one batched GET.
       The GET names a list alone, and the answer brings its ``{% more %}`` links.
   * - ``data-next-close``
     - ``{% zone close= %}``
     - The layer stack, which accepts the layer whose dialog holds the element with the parsed JSON result once the attribute appears on an element of an open layer that did not carry it.
       It closes in the mount pass, before the triggers and the streams scan the same root, so a closed layer arms no poll or stream.
       A layer body that arrives with the attribute and an answer that keeps it close nothing.
   * - ``data-next-reload``
     - ``{% zone reload="loading" %}``
     - The reload bundle, which shows the loading content of the zone once a request that reloads it outlasts the delay.
       A ``data-next-reload`` outside a zone and a boundary wrapper also keeps the links inside it out of the client router.
   * - ``data-next-delay``
     - ``{% zone delay= %}``, or hand-written on a ``data-next-layer`` link
     - The reload bundle, which waits that long, 150 milliseconds when it is absent, before it shows the loading content of the zone or of the layer the link opens.
       A bare number is milliseconds, and ``300ms``, ``1s``, and a fraction such as ``0.3s`` work too.
   * - ``data-next-action``
     - ``{% form %}``
     - The triggers intercept a submit and lock on the uid, and the applier resolves a ``form`` target by it.
       The morph engine pairs a form only with one of the same uid.
       The triggers listen in the bubble phase, so a submit a handler of the form cancelled stays cancelled, and one that a handler stops from propagating posts natively.
       A submitter's ``formaction`` replaces the URL, and a ``formmethod`` other than ``post`` or a ``formtarget`` or form ``target`` naming another browsing context leaves the submit to the browser.
       A submit into another browsing context goes out without ``_next_form_number``, see :ref:`topics-forms-templates-target`.
   * - ``data-next-transport``
     - ``{% form %}``, from the transport of the action
     - The triggers, which let the submit and the inline validation of the form ride the open WebSocket when the action is declared ``transport="any"``, see :ref:`topics-forms-actions-transport`.
   * - ``data-next-target``
     - ``{% form zone= %}``, hand-written on a filter form, a field of it, or a pagination link
     - The triggers, which read the nearest ancestor carrying it to learn the zone a request addresses.
   * - ``data-next-key``
     - ``{% form key= %}``, hand-written on a list row
     - The morph engine pairs an element only with one of the same key, the merge verbs deduplicate rows by it before falling back to ``id``, and the triggers send it so a response lands on the submitted form instance.
   * - ``data-next-record``
     - ``{% form %}``, of a ``ModelForm`` bound to a saved instance or an inline formset of a saved parent
     - The morph engine, which pairs a form only with one of the same record, so a typed text or a chosen file stays with the record it was meant for.
       The lock, the number, and the answer of a form without ``data-next-key`` go by it as well, those of a form without a record included.
   * - ``data-next-validate``
     - ``{% form validate= %}``
     - The triggers, which probe the blurred field with a validate-only POST.
       Presence alone switches the behaviour on and the value is never read.
   * - ``data-next-trigger``
     - Hand-written on a GET filter form or on a control of it, such as a sort select
     - The triggers, which send a GET filter when the named event type fires.
       The submit of the form needs no trigger, see :ref:`topics-partial-rendering-filter`.
   * - ``data-next-debounce``
     - ``{% form debounce= %}``, hand-written beside a trigger
     - The triggers, which collapse a burst of events into the last one.
       The submit of a filter drops the one that waits.
   * - ``data-next-merge``
     - ``{% more merge= %}``, hand-written on a pagination link or sentinel
     - The triggers, which GET the link with an ``append`` or ``prepend`` intent so the server authors the merge patch.
       A click with a modifier key or a button other than the primary one, a click a handler cancelled, and a link with ``download`` or a ``target`` other than ``_self`` stay with the browser.
   * - ``data-next-margin``
     - ``{% more margin= %}``
     - The triggers, which pass it to the intersection observer of an infinite-scroll sentinel as its root margin.
   * - ``data-next-param``
     - ``{% more param= %}``
     - The ``more`` bundle, which reads the token of a fetched batch from that query parameter, ``page`` when it is absent.
   * - ``data-next-prune``
     - ``{% more prune= %}``
     - The ``more`` bundle, which drops whole batches from the top of the list once it holds more rows than that.
   * - ``data-next-back``
     - ``{% more %}`` on a link with ``prune=`` or ``url=``, from the ``back`` of a ``Window``
     - The ``more`` bundle, which keeps it with the rows the link fetches as the token of the batch before them, and writes it into the ``<zone>-less`` link once a prune makes those rows the top of the list.
   * - ``data-next-backs``
     - ``{% more %}`` on the link of a restored window, from the ``backs`` of a ``Window``
     - The ``more`` bundle, which splits the rows of the restored window evenly across its batches and keeps one space-separated token with each batch after the first.
   * - ``data-next-url``
     - ``{% more url= %}``
     - The ``more`` bundle, which writes ``?<param>=<token>&_restore=<param>`` into the address of the page the list is on after each fetched batch, with ``replace`` or ``push``.
       The write fires ``next:address`` and no ``next:navigated``, so it does not count as a page view.
   * - ``data-next-batch``
     - The runtime
     - The ``more`` bundle stamps each row of a list whose link sets ``prune=`` or ``url=`` with the batch it arrived in and reads it back to drop whole batches.
   * - ``data-next-confirm``
     - Hand-written on a link or a submit control
     - The triggers, which run the confirm gate on the nearest ancestor carrying it and cancel the interaction on a refusal.
   * - ``data-next-keep``
     - Hand-written on any element
     - The morph engine, which leaves the node and its subtree untouched so a mounted island root survives.
       The node pairs only with a ``data-next-keep`` node of the same ``id`` and ``data-next-key``, and leaves when the server renders another element in its place.
       The fetch layer, which lets the request of a boundary inside the node land although the zone around it was morphed meanwhile.
   * - ``data-next-reserve``
     - Hand-written on an element around a zone or a boundary
     - The reload bundle, which holds the height of a zone or a boundary while it shows loading content, unless an element around it carries ``data-next-reserve="off"``.
   * - ``data-next-morph-events``
     - Hand-written on a target or an ancestor
     - The morph engine, which fires the cancelable ``next:morph-element`` and ``next:morph-attribute`` events only under it.
   * - ``data-next-stream``
     - Hand-written on a container
     - The stream bridge, which opens one stream per distinct URL, over WebSocket when negotiation succeeds and over SSE otherwise, and rescans each inserted subtree.
   * - ``data-next-layer``
     - Hand-written on an ``<a>``
     - The layer stack, which opens the href in a modal and names the zone the dialog hosts.
       The client router prefetches the zone under the intent, viewport, and press rules, and the layer takes that answer instead of sending its own request.
       A link missing either the zone or the href stays a plain navigation.
       So does a click the pagination rule of ``data-next-merge`` leaves to the browser, such as a Ctrl-click that opens the URL in a new tab.
   * - ``data-next-accepted``
     - Hand-written on the opening ``<a>``
     - The layer stack, which refreshes the named zones once the layer closes by accept, with or without a result.
   * - ``data-next-history``
     - Hand-written on the opener of a layer, a ``data-next-layer`` link or the element given to ``layers.open``
     - The layer stack, which gives that layer no history entry when the value is ``off``, see :ref:`topics-partial-rendering-layers-history`.
   * - ``data-next-dismiss``
     - Hand-written on a control inside a layer
     - The layer stack, which dismisses the layer holding the control on a click, with the value as the reason, see :ref:`topics-partial-rendering-layers-closing`.
   * - ``data-next-consented``
     - ``{% #consented %}``
     - The scripts chunk, which swaps the inert ``<template>`` carrying it for its body once the named category is granted.
   * - ``data-next-script``
     - The server, on every script tag of ``scripts.py``
     - The scripts chunk, which finds a script tag the server already rendered by it so the tag is not inserted twice and ``load()`` resolves on it.
   * - ``data-next-busy``
     - The runtime
     - The runtime writes it for the span of a request on every zone the request reloads, on every boundary wrapper it fetches, and on the opener of a layer, alongside ``aria-busy="true"`` except for a poll, a ``refresh``, and any other ``background`` GET.
       The layer stack reads it back as the double-click guard, and the morph engine leaves both attributes alone while the element is busy.
   * - ``data-next-pending``
     - The runtime
     - The fetch layer, which keeps ``aria-busy`` on a form that still carries it once a request releases the form.
       The triggers write it on a ``data-next-action`` form and on the button that submitted it while the submission is in flight, beside ``aria-busy="true"`` on the form, see :ref:`topics-forms-templates-submission-state`.
   * - ``data-next-state``, ``data-next-error``
     - The runtime on a form and a zone, the server and the runtime on a boundary
     - A stylesheet, which shows that a submission or a zone request failed.
       The fetch layer writes ``error`` and the cause on a zone whose request failed, and the next request of the zone clears them.
       The triggers write ``error`` and the cause, ``network``, ``timeout``, or ``error``, on a form whose submission ended with the status ``error``, see :ref:`topics-forms-templates-failed-submission`.
       `Boundary attributes`_ lists the values of a boundary.
   * - ``data-next-dialog``
     - The runtime
     - The fetch layer, which reads the name of the layer a request is sent from for its lock and its zones, and the layer stack, which finds the page of a target and the layer a ``data-next-close`` zone closes.
       It also marks every layer ``<dialog>`` as the styling hook of the modal shell.
   * - ``data-next-toasts``
     - Hand-written on the page's own tray, or the runtime on the ``<div aria-live="polite">`` it appends to the body
     - The layer stack, which puts every toast into the first tray it finds top layer down and builds its own only when the page renders none.
   * - ``data-next-toast``
     - The runtime
     - Nothing in the runtime reads it.
       It marks one toast item and its value is the variant.

:ref:`ref-partial-protocol-attributes` records the accepted values, the closed value sets, and the dev warnings each attribute earns.

Boundary attributes
^^^^^^^^^^^^^^^^^^^

The server writes every attribute of a boundary wrapper, and the runtime keeps them current as the boundary settles.
A page reads ``data-next-state`` and ``data-next-error`` from a stylesheet, and writes ``data-next-fetch`` and ``data-next-retry`` into its loading and error UI.

.. list-table::
   :header-rows: 1
   :widths: 26 22 52

   * - Attribute
     - Author
     - Meaning
   * - ``data-next-boundary``
     - The server
     - The boundary id, equal to the ``id`` of the wrapper, which a chunk and a reload address.
   * - ``data-next-state``
     - The server, then the runtime
     - ``loading`` while a stream job runs, ``idle`` while a client-trip boundary waits, ``ready``, or ``error``.
   * - ``data-next-error``
     - The server, then the runtime
     - The ``ErrorKind`` of an ``error`` state, ``incomplete`` for a boundary a stream ended without filling, and ``timeout`` or ``network`` for a fetch the browser gave up on.
   * - ``data-next-error-digest``, ``data-next-boundary-source``, ``data-next-error-detail``
     - The server, under ``DEBUG``
     - The digest of the failure, the ``error.djx`` that rendered, and the traceback where no ``<details>`` element may stand.
       The runtime also writes ``data-next-error-detail``, with the reason the server refused a token.
   * - ``data-next-boundary-key``
     - The server
     - The key of the call site, the same across responses, which a zone reload matches a stashed loading UI by.
   * - ``data-next-asks``
     - The server, on a wrapper that carries a token
     - The fingerprint of the question the component answers, by which the ``boundaries`` bundle finds an opened ``manual`` boundary in a new render of the zone, see :ref:`topics-boundaries-loading-zone-reload`.
       A wrapper without it is matched by ``data-next-boundary-key``.
       It is keyed with ``SECRET_KEY`` and shows that two renders ask the same, not what they ask.
   * - ``data-next-token``, ``data-next-carrier``
     - The server, on a wrapper that can be fetched
     - The boundary token, and the place the token travels in when the carrier is not the header.
   * - ``data-next-defer``
     - The server, on a client-trip wrapper
     - ``load``, ``visible``, or ``manual``, read by the ``boundaries`` bundle.
   * - ``data-next-adopted``
     - The server
     - Marks an ``idle`` or ``error`` wrapper whose attributes sit on the root element of its body, so a body a later fetch brings keeps them.
       A ``<template>`` standing for a failed body that has no root element carries it too.
   * - ``data-next-snapshot``
     - The server, on a client-trip wrapper
     - ``off`` for a component declared with ``snapshot=False``, so the router fetches the boundary again when Back restores it ``ready`` from a fresh snapshot.
   * - ``data-next-fetch``
     - Hand-written in a loading UI
     - A click fetches the client-trip boundary around the control.
   * - ``data-next-retry``
     - Hand-written in an error UI
     - A click fetches the boundary again when it carries a token.
       Otherwise it fetches the nearest zone or outer boundary with a token around it, whichever is closer, and loads the page without one.
   * - ``data-next-streamed``
     - The server, on the root element
     - Marks a streamed page, so ``load`` boundaries fetch without waiting for the whole document.
   * - ``data-next-loading``
     - The server, on a ``<template>``
     - Holds the loading UI a ``reload="loading"`` zone shows, named after the zone.
   * - ``data-next-layer``
     - The server, on a ``<template>``
     - Holds the loading UI a layer of that zone shows until its answer arrives, written before the first link that opens it.

See :doc:`/content/topics/boundaries/streaming` for the states and :doc:`/content/topics/boundaries/errors` for the error UI.
:doc:`template-tags` records the ``{% zone %}``, ``{% form %}``, and ``{% #consented %}`` parameters that compile to the names a template tag can write, and :doc:`/content/topics/scripts/declaring` covers the script tags that carry ``data-next-script``.

Exported types
~~~~~~~~~~~~~~

The entry module exports the type names below.
See :doc:`client-extras` and :doc:`/content/topics/realtime` for the navigation, consent, scripts, and stream types.
The build emits no type declarations and the installed package holds no TypeScript sources, so a page written in TypeScript declares the types it needs from this listing.

.. code-block:: typescript
   :caption: the exported surface of next/client/next.ts

   export type NextContext = Readonly<Record<string, unknown>>;

   export interface NextChunks {
     scripts: ScriptsChunk;
   }

   export interface NextEventMap {
     ready: NextContext;
     "context-updated": { context: NextContext; changed: string[] };
     "partial:before-request": {
       url: string;
       method: string;
       kind: RequestKind;
       intent: { zone?: string; uid?: string; merge?: string };
       targets: readonly Element[];
     };
     "partial:before-apply": BeforeApply;
     "partial:applied": {
       envelope: Envelope;
       ok: boolean;
       nodes: readonly Element[];
       stale?: true;
     };
     "partial:error": PartialError;
     "partial:settled": Settled;
     "partial:layer-opened": { opener: HTMLElement | null; root: HTMLElement };
     "partial:layer-accepted": { result: unknown };
     "partial:layer-dismissed": { reason: string };
     "partial:submit-start": { form: HTMLFormElement; submitter: HTMLElement | null };
     "partial:submit-end": Outcome & {
       form: HTMLFormElement;
       submitter: HTMLElement | null;
     };
     "next:stream-gap": { topic: string; from: number; to: number };
     "next:stream-state": {
       url: string;
       transport: "sse" | "ws";
       state: "connecting" | "open" | "closed";
       code?: string;
     };
     "next:toast": { text: string; variant: string; element: Element };
     "next:navigated": NavigatedDetail;
     "next:address": AddressDetail;
     "next:consent": ConsentChange;
     "next:script-loaded": { name: string };
     "next:script-error": { name: string; url: string };
   }

   export type { PartialError, PartialErrorKind, RequestKind } from "./protocol";
   export type {
     AddressDetail,
     HistoryAdapter,
     NavigatedDetail,
     NavigationAction,
     NavigationState,
   } from "./pages";
   export type { Asset, AssetLoad, BeforeApply, Envelope, FormMeta, Patch } from "./apply";
   export type { ConsentChange } from "./consent";
   export type { ScriptsChunk } from "./chunks";
   export type { ScriptStatus } from "./scripts";
   export type { StreamMeta } from "./sse";
   export type { Outcome, Settled } from "./wire";
   export type { SubmitAction } from "./partial";

``PartialError`` is the discriminated union every ``partial:error`` payload inhabits, over the ``network``, ``timeout``, ``http``, ``parse``, ``op``, ``asset``, ``csrf``, ``undelivered``, and ``incomplete`` kinds, each with an optional ``zones`` list.
``BeforeApply`` is the payload of ``partial:before-apply`` and ``Settled`` the payload of ``partial:settled``.
``PartialErrorKind`` is its discriminant, aliased for a listener that switches on it.
``RequestKind`` is the string union of the ``kind`` a ``partial:before-request`` payload carries.
``PartialSurface`` is declared in the partial module and not re-exported, so its name reaches a reader through this page rather than through an import.

The plugin shape ``Next.use`` accepts stays module-local and carries no export.
It is ``(next: typeof Next) => T``, a single function of the facade returning whatever the plugin wants to hand back.
A plugin therefore needs no type import to be written, and its result type flows out of ``Next.use`` unchanged.

The module graph
----------------

One module graph sits behind the facade, and the table below names the piece each concern lives in.
None of these modules is reachable from application code, so the names serve reading a stack trace rather than writing against them.

.. list-table::
   :header-rows: 1
   :widths: 22 78

   * - Module
     - Concern
   * - ``next.ts``
     - The ``Next`` facade, the context store, the event bus, the plugin hook, and the bundle entry point.
   * - ``partial.ts``
     - Assembly of the ``Next.partial`` surface and of the kernel the chunks install against, over the other modules and their injectable platform seams.
   * - ``apply.ts``
     - Envelope parsing, the built-in patch verbs, the custom-verb registry, and script neutralisation before insertion.
   * - ``wire.ts``
     - Request shaping, intent and CSRF headers, response classification, the mutation lock held per page, uid, and the key or the record of the form, the request deadline, the overload pause, and the repeat of a form a socket lost.
   * - ``order.ts``
     - The order of the requests and answers that fill a zone or a boundary, a mark on each element for the answer it shows and a ticket for each request in flight, see :ref:`internals-client-runtime-order`.
   * - ``morph.ts``
     - The morph engine that reuses live nodes so focus, caret, typed values, choices, and scroll survive a patch.
       See :doc:`/content/topics/partial-rendering/zones` for the state a choice keeps.
   * - ``layers.ts``
     - Modal layers over the native ``<dialog>``, the fetch of a body and of a step Back goes to, and every way a layer closes, shipped in the layers chunk.
   * - ``triggers.ts``
     - The delegated ``data-next-*`` handlers, the ``data-next-defer`` triggers with their retries while in view, and the fetch of the zones and forms chunks.
   * - ``sse.ts``
     - The SSE transport, which reads an event stream through ``fetch``, and the factory that builds the stream bridge over the transports.
   * - ``stream.ts``
     - The transport-neutral life of a connection, its returns and the choice of transport, the ``(epoch, seq)`` cursors, the zone resync, the topic listeners and their metadata, the echo ring of own request ids, and the pause and resume on tab visibility.
   * - ``frames.ts``
     - The parser of a ``text/event-stream`` body, for a live stream and for a streamed response.
   * - ``ws.ts``
     - The WebSocket transport, its negotiation and ticket, the upstream frames, and the request tunnel, shipped in the ws chunk.
   * - ``diagnostics.ts``
     - The development diagnostics of a ``DEBUG`` render, shipped in the dev chunk.
   * - ``assets.ts``
     - The asset loader, the registry of URLs already on the page, and the asset version safeguard.
   * - ``leave.ts``
     - The order of the visitor's actions, every load of another document the runtime starts, and the guard against a loop of such loads.
   * - ``dirty.ts``
     - The touched-element tracker whose snapshots keep a response from overwriting what the user typed or chose, and the check for unsent work of the visitor ahead of a later page load.
   * - ``adapters.ts``
     - Default platform adapters over the browser globals a test harness replaces.
   * - ``events.ts``
     - The plain-activation test of a click and the in-place test of a browsing-context name, shared by the triggers, the layer openers, the router, and the intent bundle, and the temporary ``tabindex`` that lets an element take the focus a deferred boundary or a navigation moves to it.
   * - ``protocol.gen.ts``
     - The wire vocabulary of the server, its headers, media types, payload and chunk keys, events, query parameters and shared attributes, generated by ``next/assets/protocol.py`` from the Python constants at every build and checked in, so no client module spells a server constant by hand.
   * - ``protocol.ts``
     - The generated vocabulary re-exported beside the constants only the runtime reads, the ``PartialError`` union, and ``pageKey``, the same-origin path and query a layer and a zone are keyed by.
   * - ``pages.ts``
     - The pages on screen, the address, the history entry, and the head of each, every read and write of the history, the lookup of a zone or a selector by its page, and the ``next:navigated`` and ``next:address`` events, see :ref:`internals-client-runtime-pages`.
   * - ``head.ts``
     - The URL-bound head tags a ``meta`` operation syncs and each page on screen keeps.
   * - ``csrf.ts``
     - The token store, the CSRF cookie a mutation reads where scripts may, the single-flight fetch of a deferred token otherwise, and the prefetch on the first focus in a form.
       The fetch itself ships in the csrf chunk.
   * - ``chunks.ts``
     - The core side of the lazy chunks, which fetches each on demand, and of the scripts chunk, which answers ``Next.ready("scripts")`` once it loads.
   * - ``kernel.ts``
     - The contract a chunk installs against, which names what each chunk exports, the handlers it serves, and the order of the apply hooks.
   * - ``stack.ts``
     - The layer stack the runtime shares, the fetch of the layers chunk, the layer link clicks, and the toasts.
   * - ``forms.ts``
     - Inline validation and the zone requests of filter forms, by a trigger or a submit, shipped in the forms chunk.
   * - ``consent.ts``, ``scripts.ts``
     - Consent and the script manifest loader, shipped in the scripts chunk.
   * - ``zones.ts``
     - The zone refresh with the stale names, their windows, and their pauses, the batch of one GET per page, the zone poller with its interval groups, and the pause and resume on tab visibility, shipped in the zones chunk.
   * - ``drain.ts``
     - The queue that applies the fills of a streamed page or partial response in batches sized to a time budget and marks a boundary left ``loading`` as ``incomplete``, shipped in the boundaries bundle.
       A document chunk carries its markup in a ``<template>`` the parser already streamed in, so the queue hands its nodes to the boundary operation and removes the template as the chunk is taken, landed or dropped.
   * - ``defer.ts``
     - The client-trip fetch, the retry and fetch controls, the repeated fetch of an opened ``manual`` boundary, and the page reload a refused expired token asks for, shipped in the boundaries bundle.
   * - ``reload.ts``
     - The loading UI of a reloading zone and its boundary skeletons, shipped in the reload bundle.
   * - ``more.ts``
     - The pruning and the address writes of an infinite list, shipped in the more chunk.
   * - ``reader.ts``
     - The reader of a streamed response, shipped in the boundaries bundle.
   * - ``layout.ts``
     - The slot markers of the layout chain and the bounds a navigation target resolves to, shipped in the router bundle.
   * - ``router.ts``
     - The client router, its link and form takeover, the navigation request, the navigation a form stops and the one it runs again, the commit, the progress marks and bar, and the loading of the intent bundle, shipped in the router bundle.
   * - ``routes.ts``
     - The route table of the ``pages`` scope, which decides whether a page of the server answers a URL, shipped in the router bundle.
   * - ``history.ts``
     - The snapshots a page is restored from, the scroll restore, the scroll after a push, the memo of URLs that answered no envelope, and the memo of shared pages fetched as plain documents, shipped in the router bundle.
   * - ``swap.ts``
     - The focus move, the announcement, persisted elements, view transitions, page stylesheet retirement, the inline scripts a navigation runs, and the reading of a foreign ``text/html`` answer, shipped in the router bundle.
       A foreign document is read through its ``data-next-init`` script and its ``data-next-layouts`` block, and one whose swapped region holds an inline script the swap would not run loads as a page.
   * - ``prefetch.ts``
     - The prefetch queue of the viewport and intent prefetch, the cache of prefetched answers, the answer a layer takes, and the stylesheets a landed answer fetches ahead, shipped in the intent bundle.
   * - ``links.ts``
     - The client pass of active links, shipped in the intent bundle.
   * - ``submit.ts``
     - What a submit asks for, its method, target, action, and fields with those of the button, and whether the router or a zone takes it, shared by the runtime, the router bundle, and the forms chunk.
   * - ``entries/scripts.ts``, ``entries/stream.ts``, ``entries/ws.ts``, ``entries/csrf.ts``, ``entries/zones.ts``, ``entries/dev.ts``, ``entries/forms.ts``, ``entries/layers.ts``, ``entries/more.ts``
     - The entry of each lazy chunk, one module per chunk named after it.
   * - ``entries/boundaries.ts``, ``entries/reload.ts``, ``entries/router.ts``, ``entries/intent.ts``
     - The entry of each declared bundle.

Configuration
-------------

The settings of the server configure the runtime.
Page code replaces the history with ``Next.navigation.configure()``, and the focus move and the announcement of a navigation with ``Next.router.configure()``.
``NEXT_JS_OPTIONS`` inside ``NEXT_FRAMEWORK`` decides how the bundle and the inline ``_init`` payload reach the page, over the ``auto``, ``manual``, and ``disabled`` injection policies and the tag templates.
The ``boundaries``, ``reload``, and ``router`` bundles a page needs are declared by script tags right after the runtime, rendered through ``script_tag_template``, at the top of ``{% collect_scripts %}`` under ``manual`` and nowhere under ``disabled``.
``JSON_SERIALIZER`` decides how a context value is encoded on its way into ``Next.context``, and how the ``detail`` of an event and the result of a layer are.
An integer past ``Number.MAX_SAFE_INTEGER`` is rounded when the runtime parses it, so the server sends such an id as a string.
See :doc:`settings` for both keys and :doc:`/content/topics/assets/js-context` for the full option table.

The dev channel follows Django ``DEBUG`` rather than a client switch, see :ref:`ref-partial-protocol-dev`.

See also
--------

.. seealso::

   :doc:`/content/topics/partial-rendering/index` for the topic subtree the narrative lives in.
   :doc:`partial-protocol` for the envelope fields, the patch verbs, and the headers.
   :doc:`/content/topics/partial-rendering/co-located-js` for the idioms a page script follows to survive a patch.
   :doc:`partial` for the server side that authors every envelope the runtime applies.
   :doc:`/content/contributing/quality-gates` for how the bundle is built and what holds its size.
