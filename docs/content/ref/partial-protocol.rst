.. _ref-partial-protocol:

Partial protocol reference
==========================

The envelope fields, the patch verbs, the request and response headers, the ``{% more %}`` options, the ``data-next-*`` attributes, and the ``PARTIAL_BACKENDS`` settings, in tables.
:doc:`partial` records the Python API that writes this protocol and :doc:`client` the runtime that applies it, while this page records the values that travel between them.
For the narrative behind any entry, read the scenario that uses it in :doc:`/content/topics/partial-rendering/scenarios`.

.. contents::
   :local:
   :depth: 1

.. _ref-partial-protocol-envelope:

Envelope fields
---------------

A partial response carries one JSON envelope with the top-level keys below.
A protocol backend that authors its own wire format carries the same fields under whatever names it chooses.
A navigation envelope adds the fields :doc:`router` lists.
A streamed response carries the envelope in its first ``patch`` frame, see :ref:`ref-partial-protocol-stream-frames`.

.. list-table::
   :header-rows: 1
   :widths: 18 22 60

   * - Field
     - When
     - Semantics
   * - ``version``
     - Always
     - The asset version the envelope was built under, the value the client compares against the one it holds.
   * - ``ops``
     - Always
     - The ordered patch list, ``[]`` when the response carries no operation.
   * - ``assets``
     - Always
     - The asset manifest of the rendered targets, ``[]`` when empty.
   * - ``form``
     - Always
     - The form meta of a submitted action, its ``uid``, ``valid`` flag and ``errors`` mapping, and ``null`` when the response answers no form.
       The ``errors`` keys are field names with non-field errors under ``__all__``.
       A formset prefixes each row, as in ``form-1-title`` and ``form-1-__all__``, keeps its own errors under ``__all__``, and skips a row marked for deletion.
   * - ``csrf``
     - A token rotation
     - The ``header`` and ``token`` pair the runtime switches to.
       The client rewrites every ``csrfmiddlewaretoken`` input in the document and sends the new token on the next mutation.
   * - ``request_id``
     - A stream envelope
     - The id of the mutation the envelope echoes, which a subscriber matches against its echo ring to drop its own write, see :doc:`/content/topics/partial-rendering/sse`.
   * - ``rendered``
     - The reply of an action that renders a zone or writes markup
     - The time the server began to read what the reply shows, in whole milliseconds since the epoch.
       The client orders two replies that crossed on their way by it, see :ref:`topics-partial-rendering-zones-replies`.
       The answer to a ``GET`` and a stream envelope built without a request carry none.

Stream frames add transport metadata beside the envelope.
``server_time`` is an epoch timestamp in milliseconds on every ``next-patches`` frame.
A realtime topic frame also has ``topic``, ``epoch``, and ``seq``.
These keys are absent from ordinary HTTP response bodies and are not fields of ``Envelope``.

.. list-table:: Realtime stream control frames
   :header-rows: 1
   :widths: 24 76

   * - Event
     - Data
   * - ``next-hello``
     - ``protocol: 2``, ``server_time``, ``topics`` mapping each topic name to ``{"epoch": ..., "seq": ...}``, and the supported ``transports``.
       It is sent once the broker subscription is live.
       A WebSocket ``hello`` carries further keys, see :doc:`/content/ref/realtime`.
   * - ``next-skip``
     - ``topic``, ``epoch``, and ``seq`` acknowledge a message suppressed by a subscriber transform.
   * - ``next-end``
     - ``code``, ``"auth"`` when the topic authorizer denied a grant.
       The client closes the stream, see :ref:`ref-client-stream-refused`.
       A revoked session sends no ``next-end``, so the reconnect goes through the page guard again.
       Only an SSE stream carries it.
       A WebSocket sends no end frame, and a denied grant there closes the socket with ``4403`` after an ``error`` frame, which sends that stream to SSE until the tab is shown again.
   * - ``next-patches``
     - The ordinary envelope plus ``server_time``, and on topic streams ``topic``, ``epoch``, and ``seq``.

A ``retry:`` line names the milliseconds within which a reader returns after the stream ends.
Every stream opens with one that holds ``SSE.RETRY_MS``.
A ``TopicStream`` that ends because the broker fails or an access recheck gets no answer writes a last one, which holds ``REALTIME['CONNECTIONS']['RECONNECT']``, and ends without ``next-end``.
The client runtime draws a random time under that bound, see :ref:`ref-client-stream-returns`.

A response header ``X-Next-Heartbeat`` names the seconds a stream is silent for at most, so a reader can tell a dead connection from a quiet one.
``TopicStream`` sends it, and so does a ``PatchEventStream`` with an async source.
A sync source may block for as long as it likes, so its stream sends no such header.

A ``204`` or a ``4xx`` other than ``429`` to the request of a stream closes it, see :ref:`ref-client-stream-refused`.

The control frames are compact JSON in this fixed schema whatever protocol backend is installed.
A WebSocket carries the hello, skip, and patches frames as JSON objects with a ``type`` of ``hello``, ``skip``, or ``patches``, see :doc:`/content/ref/realtime`.

The client keeps an ``(epoch, seq)`` cursor per topic and ignores duplicates.
It requests every zone the document holds after a gap in the same epoch, a change between two non-empty epochs, or a changed position on reconnect.
A tab shown again after three seconds or more also requests them when a hello repeats the empty epoch of a topic, since a message that came and expired meanwhile leaves the same position.
A nonzero sequence on the first hello requests the zones the page of the stream names.
A live connection adopts a new epoch that starts at ``seq`` ``1`` without a request, see :ref:`ref-client-stream`.
An epoch change means the broker counter started again, so the client resets that topic's cursor to the new position.
A reconnect replays only what the broker's bounded log still holds, see :doc:`/content/topics/realtime`.
A zone GET restores current state through the page's guards and the subscriber's cookies.

.. _ref-partial-protocol-stream-frames:

Streamed partial responses
--------------------------

A partial ``GET`` that accepts ``text/event-stream`` answers an event stream when the delivery policy streams the deferred boundaries of its render, see :ref:`topics-boundaries-streaming`.
The frames are compact JSON in this fixed schema whatever protocol backend is installed.

.. list-table::
   :header-rows: 1
   :widths: 24 76

   * - Event
     - Data
   * - ``hello``
     - ``protocol: 2`` and ``streamed: true``.
   * - ``patch``
     - The first frame holds the envelope under ``e``, with the loading UI in place.
       Each later frame settles one boundary and holds its id under ``z``, its state under ``s``, ``ready`` or ``error``, and its envelope under ``e``.
       ``k`` names the ``ErrorKind`` of a failure and ``p`` the id of the parent boundary, each present only when there is one.
       Under ``DEBUG`` a later frame adds its timing under ``d`` and the digest of a failure under ``g``.
       The envelope of a failed boundary holds a ``replace`` of the whole wrapper, so the element carries its own state and, when it can be retried, ``data-next-token``, beside ``data-next-carrier`` when the token travels outside the header.
       The envelope of a settled one holds an ``inner``, or a ``replace`` when the boundary adopts its root.
   * - ``end``
     - ``code``, which is ``complete``, ``deadline`` when unfinished boundaries settled as timeouts, or ``error`` when the stream itself failed.

Patch verbs
-----------

A patch is one addressed DOM operation with a verb, an optional target, optional HTML, and verb-specific extras.
The operations apply in list order.
The server is the only author of a target, and the client never names one.
``Patches(request)`` opens the builder in a handler.
``Patches.versioned(version, *, echo_of=None, request=None)`` opens the same builder for a path that already holds the asset version and renders its own HTML, pinning that version literally instead of resolving it.
Pass ``request`` whenever one exists, so the asset URLs of the envelope stay scoped per request, and ``echo_of`` to stamp the request id a stream envelope echoes.
Each method settles its arguments at the call, a lazy string in the language active there, see :ref:`ref-partial-values`.

.. list-table::
   :header-rows: 1
   :widths: 16 30 40 14

   * - Verb
     - Builder method
     - Semantics
     - Default
   * - ``morph``
     - ``morph()``
     - The default verb.
       Morph the target into the HTML.
       The target names a zone or a form by uid.
       ``extract: true`` carries a whole document the client trims to the target, and ``morph_form(uid, html)`` is the builder route that sets it.
       ``morph(zone=)`` renders the zone on a GET visit of the posted origin, see :ref:`topics-forms-validation-rerender-visit`.
       ``morph(zone=, page=)`` renders a zone of another page, where a URL gives the render its query string and URL kwargs, ``url_kwargs=`` adds to those kwargs and raises ``ValueError`` for a value the URL contradicts, and a file path renders at the address of the posted origin.
       ``morph(zone=, overrides=)`` merges a mapping into the zone's render context, so a handler can bind a value the zone body reads without registering a provider for it.
       ``morph(zone=)`` follows the morph with the ``context`` op a zone GET sends, ``context=`` merges a mapping of serialize-provider values over it, and ``context=False`` leaves the client context alone.
       ``morph_url(href, *zones, history="push")`` renders the named zones of the page a same-site ``href`` routes to for a GET visit of that URL, its path and its query, see `Morphing zones under a URL`_.
       A render of a list brings a morph of each zone that holds a ``{% more %}`` link of it, see :ref:`topics-partial-rendering-reference-more`.
     - ``extract: false``
   * - ``replace``
     - ``replace()``
     - Replace the node wholesale, no morph.
     - none
   * - ``inner``
     - ``inner()``
     - Replace only the contents, no morph.
     - none
   * - ``append``
     - ``append()``
     - Add children at the end, dedup by ``data-next-key`` or ``id``.
     - ``dedupe: "key"``
   * - ``prepend``
     - ``prepend()``
     - Add children at the start, dedup the same way.
     - ``dedupe: "key"``
   * - ``remove``
     - ``remove()``
     - Remove the target.
     - none
   * - ``refresh``
     - ``refresh()``
     - Tell the client that the zone is stale, so it re-fetches the zone with its own cookies.
       The safe default of an SSE fan-out.
       The operation carries its ``zone`` beside ``op``, and ``within=`` adds ``within``, the window in whole milliseconds its refreshes share a GET for.
       The client sends the GETs after the last operation of the envelope, one per page, for every zone of that name, a layer and the page under it included.
       It ignores a ``within`` that is no positive number and cuts one above a day down to a day.
       See :ref:`topics-partial-rendering-zones-refresh` for when the client waits, asks again, and stops.
     - no ``within``
   * - ``context``
     - ``context()``
     - Merge named serialize-provider values into ``Next.context`` and fire ``context-updated``.
     - none
   * - ``event``
     - ``event()``
     - Dispatch a ``CustomEvent`` on the document and the ``Next.on`` bus.
     - ``detail: {}``
   * - ``toast``
     - ``toast()``
     - Show a toast in the page's ``[data-next-toasts]`` tray, or in one the runtime builds when the page renders none.
       The text is set as ``textContent`` and never parsed as HTML, and the item goes through the mount pass, so ``onMount`` and ``next:mounted`` reach it.
     - ``variant: "info"``
   * - ``layer.open``
     - ``layer_open()``
     - Open a layer from the server, optionally seeding a zone to fill later or an href whose zone loads into the modal.
       The GET of the href selects an intercepting route the same way a ``data-next-layer`` link does, see :doc:`/content/topics/partial-rendering/layers`.
       See :ref:`partial-server-layers`.
     - none
   * - ``layer.close``
     - ``layer_close()``
     - Close the layer the request came from with an accept result or a dismissal, after dismissing the layers above it with the reason ``parent``.
       The answer to a request sent from outside every layer closes no layer, and a stream closes only the layer that holds its container.
       A programmatic ``Next.partial.apply()`` names no request, so it closes the top layer, see :ref:`partial-layer-submissions`.
     - accept, no result
   * - ``url``
     - ``push_url()``, ``replace_url()``, ``morph_url()``
     - Push or replace the browser history entry, with ``action: "push"`` or ``action: "replace"``.
       The server validates the href and resolves it against the page the response answers, the page the form was rendered on for a POST and the request URL for a GET, so the operation carries an absolute path with the query and the fragment.
       The write waits for the envelope to commit, so one ``next:navigated`` announces it.
       It moves the page the request came from, a layer or the page under it, and the address bar follows while it shows that page.
       A push inside a layer adds a step to it, see :ref:`topics-partial-rendering-layers-steps`.
     - ``action: "push"``
   * - ``visit``
     - ``redirect()``
     - A full client navigation to a server-authored href.
       The server validates the href and resolves it against the page the response answers, the page the form was rendered on for a POST and the request URL for a GET, so the operation carries an absolute path with the query and the fragment.
       A same-site URL whose scheme differs from the scheme of the request stays whole, so an ``https`` target never lands on ``http``.
       Without the runtime, ``response()`` answers with a 303 to that target unless a ``fallback`` names another one.
       ``external=True`` skips same-host validation and takes an ``http`` or ``https`` URL that names its host alone, raising ``UnsafeHrefError`` otherwise, see :ref:`security-overview`.
       ``refused: true`` marks the redirect the server sent in place of an action that never ran or did not run to its end, such as a login redirect.
       The framework alone sets it.
       The runtime follows such a ``visit`` once no action of the visitor is open, and not at all when a later action has moved the page or the answer of a logout action in the same tab leads it, see :ref:`topics-router-browser-leads`.
     - none
   * - ``meta``
     - ``meta()``, ``title()``
     - Sync the title, the description, the canonical link, and the robots meta the origin page would render with the given text or ``MetadataDict`` folded over its chain as the page's own segment.
       ``title(text)`` queues a ``meta`` that sets the document title alone.
       The operation carries ``title``, ``description``, ``canonical``, and ``robots``, a ``null`` removing the tag and an absent key leaving it alone.
       No markup travels, see :doc:`/content/topics/seo/metadata`.
       An inherited metadata callable of an ancestor runs as in the render, after the guard of the origin page.
       A zone GET served by an intercept page carries one ``meta`` patch with the head of that page, its metadata folded over the metadata of its target.
       The tags belong to the page whose envelope carried them, and a ``meta`` for a URL that is neither the page nor an open layer is dropped, see :doc:`/content/topics/partial-rendering/layers`.
     - none

.. warning::

   The ``html`` of ``morph``, ``replace``, ``inner``, ``append``, and ``prepend`` is inserted as given and never escaped.
   A handler escapes untrusted text before it passes it as ``html``, or renders the markup through a template that escapes.
   Only ``toast`` sets its text as ``textContent``.

The ``morph`` that answers a boundary reload also carries ``s``, ``ready`` or ``error``.
A failed one adds ``k`` with the kind, and ``token`` with a fresh retry token when the boundary can be retried.

A target carries exactly one address key, and the client resolves ``zone``, then ``boundary``, then ``form``, then ``field``, then ``css``.
``zone`` names a ``data-next-zone`` wrapper and ``form`` names an action uid.
The ``morph`` of a paging link that comes with its list carries ``list`` beside ``zone``, the name of that list.
``boundary`` names the wrapper of a deferred boundary by its id, the target of a settled or reloaded boundary.
``field`` is a ``[uid, name]`` pair addressing one named input of a form by its uid.
``css`` is a raw selector, the escape hatch a bare layer shell relies on.
The ``slot`` and ``body`` targets of a navigation are in :doc:`router`.
Every builder verb that takes a target mapping accepts a field target as written.

.. code-block:: python
   :caption: a handler building a field target

   from django.http import HttpRequest, HttpResponse

   from next.partial import Patches

   def morph_email(request: HttpRequest, uid: str, rendered_input: str) -> HttpResponse:
       """Morph the email input of the form addressed by its uid."""
       return Patches(request).morph({"field": [uid, "email"]}, rendered_input).response()

A handler that returns ``None`` under the runtime also drains the pending :doc:`django.contrib.messages <django:ref/contrib/messages>` into ``toast`` patches, one per message, with the message level mapped to the toast variant.
The drained variants are ``info``, ``success``, ``warning``, and ``error``, with ``debug`` mapped to ``info``.
An action that already sets ``Meta.success_message`` therefore shows a toast without a builder call.
Draining marks the messages read, so a later full navigation does not replay them.
A partial answer that moves a wizard to another step drains them the same way, a plain advance included, and so does one that brings a form back invalid or refused.
In each of these answers a zone that prints the messages itself shows them there, and no toast follows.
A message the action read itself earlier in the same request is drained with the others, as a template rendered in that request would print it too.
The opposite direction runs on a request without the runtime, where ``response`` adds every queued ``toast`` to the messages framework before its 303, see :ref:`partial-toasts-without-runtime`.

.. _ref-partial-protocol-target-page:

The page of a target
~~~~~~~~~~~~~~~~~~~~

A page on screen is the base page or one open layer, whatever address it shows.
The page of the sender is the one that holds the submitted form, the element a script names in ``from``, or the container of a stream, see :doc:`client`.
A ``form`` or a ``field`` is looked up on the page of the sender alone, and a zone the request named only on the page where it was found before the request left.
Any other zone is looked up on the page of the sender first, then in the layers from the top down, then on the base page.
A zone whose target carries ``list`` is looked up on the page that holds that list alone.
An answer that carries a ``layer.close`` looks up every zone, form, and field in that second order, so an operation after the ``layer.close`` reaches the page beneath the closed layer.
A stream with containers on several pages changes a zone on the page of the last subscribed container that holds it, and everything else on the page of the first one.

A ``layer.open`` with a zone and no ``href`` puts its layer before all of these for the later operations of the same envelope on that zone and on the zones inside the layer, so they fill the modal and not a zone of the same name on the page.
A layer opened by a script or by an earlier answer has no such precedence, so the answer to an element of the page fills the zone of the page.
Once the promise of ``Next.partial.layers.open`` has resolved, a script fills its layer with a submission without ``from``, or with a request whose ``from`` is an element of the layer.
When the request carries the ``data-next-key`` of its form, the target is the form with that key, else a form with neither a key nor a ``data-next-record``, and never a form of another key or record.
``boundary`` and ``css`` search the whole document.
An operation whose target is found nowhere changes nothing, and the rest of the envelope applies.

Morphing zones under a URL
~~~~~~~~~~~~~~~~~~~~~~~~~~

``Patches.morph_url(href, *zones, history="push")`` answers an action with the zones a GET of another URL renders, a preset filter or a saved view jumping the listing to its canonical query.
The zones render for a GET visit of ``href``, a request of its own built through ``next.pages.visits.visit_request``, so ``request.GET``, the path, the dependency cache, and every context processor of the render read that URL.
A ``{% form %}`` inside those zones binds to the URL kwargs of ``href`` and posts ``href`` as its origin.
The POST the handler runs in stays as it arrived, so nothing that already read its query disagrees with the zones.
A relative ``href`` resolves against the page the form was rendered on, or against the request URL for a GET, and the pushed URL is the address the zones rendered for.

.. code-block:: python
   :caption: a preset filter moving the listing to its canonical URL

   from django.http import HttpRequest, HttpResponse

   from next.partial import Patches

   LISTING_ZONES = ("catalog-results", "catalog-count", "catalog-chips")

   def apply_preset(request: HttpRequest) -> HttpResponse:
       """Push the preset URL and morph the listing zones rendered for it."""
       patches = Patches(request).morph_url("/catalog/?sort=price_asc", *LISTING_ZONES)
       return patches.response()

The call runs in a fixed order and records nothing until every step passed.
A cross-site ``href`` raises ``CrossSiteHrefError``, as for ``push_url()``.
A URL no page routes raises ``LookupError``, and a page whose body comes from ``render()`` raises ``DynamicForeignPageError``.
The page then admits the visit, its access rule and its guard steps asked against the visit, and the guard steps are not asked again by the render.
A refusal raises ``ForeignPageNotAuthorizedError``, which an action answers with a 403, the login redirect of a rule included, and a 404 or a 400 of the page propagates as the page raises it.
The envelope then carries the ``url`` op first, ``action: "push"`` or ``action: "replace"`` as ``history`` names it, one ``morph`` per zone and per link zone of a list among them, and the ``context`` op a zone GET of that URL sends.
Their active links are marked for ``href``, not for the posted origin, so a navigation inside a zone highlights the address the browser moves to, see :doc:`/content/topics/router/active-links`.
A ``meta()`` chained after it folds the head for the same URL, since ``meta()`` reads the last queued address.

A verb beyond this set is registered on both sides, ``register_patch_op`` on the server and ``Next.partial.defineOp`` on the client, see :doc:`/content/topics/partial-rendering/extending`.

An event name that starts with ``partial:`` or ``next:``, or equals ``ready`` or ``context-updated``, is reserved for the runtime lifecycle.
``Patches.event()`` rejects such a name with ``ReservedEventNameError``, symmetric to ``op()`` rejecting a built-in verb on the generic channel, so an application cannot forge a lifecycle event.

The ``$csrf``, ``$dev``, ``$chunks``, ``$realtime``, ``$scripts``, ``$consent``, ``$stream``, ``$version``, ``$protocol``, and ``$router`` keys of the init payload are reserved the same way.
``Patches.context()`` and ``morph(zone=, context=)`` reject any of them with ``ReservedContextKeyError``, and the js-context delta of a zone render drops them before it becomes a ``context`` op.
The ``$`` namespace therefore belongs to the framework on a patch exactly as it does on a full render.
A full render drops a page or component key of such a name from the payload whether or not it has a framework value to write there, so no patch has a registered value to update.

Asset manifest
--------------

The ``assets`` key of an envelope lists the co-located assets the rendered targets registered.
Each entry carries ``kind`` and ``url`` always, plus ``inline``, ``load``, and ``scope`` when they apply.
A reference a zone body registers, through ``{% use_style %}``, ``{% use_script %}``, or a module-level list, is resolved by the same backend on both paths, so the ``url`` of an entry is the URL a full render prints for that asset.
``Patches.add_asset(kind, url, *, inline=None)`` is the route by which a handler authors an entry of its own, and the ``url`` it takes passes that same resolution, so a logical name reaches the manifest as the URL a full render would have written, see :doc:`/content/topics/assets/name-resolution`.

.. list-table::
   :header-rows: 1
   :widths: 14 26 60

   * - Field
     - Value
     - Semantics
   * - ``kind``
     - A registered asset kind
     - The kind the asset was discovered under, ``css``, ``js``, ``module``, or a kind the project registered.
   * - ``url``
     - A published URL
     - The URL form of the asset.
       An inline asset carries an empty string here.
   * - ``inline``
     - An asset body
     - The body of an inline asset, absent on a URL-form asset.
   * - ``load``
     - ``link``, ``script``, or ``module``
     - The insertion verb, derived from the renderer registered for the kind.
       Absent when that renderer is a custom backend method, and absent on an inline body whose kind does not wrap it in the element the verb builds.
   * - ``scope``
     - ``page``
     - The owner of a stylesheet, written on a ``link`` entry while ``ROUTER["ENABLED"]`` is on.
       The client router retires such a stylesheet once a page drops it.

The runtime inserts an asset by its verb rather than by its kind, so a custom kind registered with one of the built-in renderers loads like the built-in kind that shares it.
The verb of an entry resolves through the steps that follow.
A ``load`` field the server wrote wins.
A URL-form entry without that field falls back to the verb the name of a built-in kind implies, ``link`` for ``css``, ``script`` for ``js``, and ``module`` for ``module``.
An envelope from a backend that spells no ``load`` field therefore still loads.
An entry carrying an inline body takes no such fallback, because the server spells the verb only when the kind wraps the body in the element the runtime builds.
A body with no explicit ``load`` is therefore dropped at the boundary rather than executed in an element a full page render prints verbatim.

An entry that resolves to no verb is skipped.
The :checkcode:`next.assets.W016` check reports a registered kind whose renderer implies no verb unless it is registered with ``patchable=False``, which keeps its assets out of the manifest, and :checkcode:`next.assets.W006` a registered kind whose inline bodies lose the verb its URL form keeps.
Both checks walk the kinds registered in the running process, so an entry naming a kind no registration backs is skipped with no check to announce it.
See :doc:`/content/topics/assets/asset-kinds` for the renderer-to-verb mapping.

.. _ref-partial-protocol-request-headers:

Request headers
---------------

Client to server.
All values are ASCII, and zone names are ASCII slugs.
Every request goes to an absolute URL on the page's own origin with ``mode: "same-origin"``, so these headers never leave the site.
A target off that origin is refused before any request leaves, with a ``partial:error`` of kind ``network``.

.. list-table::
   :header-rows: 1
   :widths: 26 24 50

   * - Header
     - When
     - Semantics
   * - ``X-Next-Request: 1``
     - Every intercepted request
     - The partial switch.
       Without it the response is the full page, byte for byte.
   * - ``Accept``
     - Every intercepted request
     - ``application/vnd.next.patches+json, text/html;q=0.9``, the switch at the content-negotiation level.
       On a page whose partial responses may stream, a ``GET`` other than a layer prefetch sends ``text/event-stream, application/json;q=0.9`` once the stream reader is loaded.
   * - ``X-Next-Zone``
     - Zone GET, poll, refresh, filter, and a zoned form submission
     - The zones to render, comma-joined for a batch.
       Without ``X-Next-Merge`` the answer to a list also holds the zones of its ``{% more %}`` links.
       On a GET or a HEAD the zone names also select an intercepting route of the page, see :ref:`topics-file-router-intercepts`.
   * - ``X-Next-Validate``
     - Inline validation
     - The field names to validate without saving.
   * - ``X-Next-Merge``
     - Pagination
     - ``append`` or ``prepend``, the merge intent.
   * - ``X-Next-Version``
     - Every request of a page whose payload names a version
     - The asset version the page was rendered with, read from ``$version`` of the init payload, so the first request after a deploy asserts it too.
       A safe zone request naming another version answers an empty ``409``.
   * - ``X-Next-Protocol``
     - Every request
     - The wire protocol the runtime speaks, ``PROTOCOL`` of ``next.partial.stream``.
       A zone request naming another answers an empty ``409``, and a hello frame or a ``$protocol`` payload naming another makes the runtime load the page again under :ref:`the loop guard <ref-partial-protocol-loop-guard>`.
   * - ``X-Next-Request-Id``
     - Every non-abortable mutation
     - The ring id used to suppress an SSE echo.
   * - ``X-Next-Transport: ws``
     - The GET of a stream URL while WebSockets are enabled
     - Asks for a socket ticket in place of the stream, sent with ``Accept: application/json``, see :ref:`topics-realtime-tunnel` and :doc:`/content/ref/realtime`.
   * - ``X-Next-Cursor``
     - The GET of a stream URL that resumes from known positions
     - The ``last_seq`` object of a ``sub`` frame as JSON, at most 4096 characters, which a ``TopicStream`` replays from, see :doc:`/content/ref/realtime`.
   * - ``X-Next-Repeat: 1``
     - A form post the runtime sends once more without a press
     - The server does not run the action when nothing tells this copy from a first send, and answers ``503``, see :ref:`topics-forms-actions-repeats`.
   * - ``X-Next-Origin``
     - A request sent from inside a layer, the fetch of its body, a form, an inline validation, a poll, a batch, a deferred component, or a request of a script whose ``from`` sits there.
       The connection of a stream and a script request without ``from`` do not send it.
     - The path and query string of the page under the layer.
       ``next.partial.in_layer`` reads whether it is there, see :ref:`ref-partial-in-layer`.
       On a mutation it names the return page, where ``redirect_back`` and the login redirect of the action send the user, and it never takes part in access, see :doc:`/content/ref/forms`.
       The server validates the value as sent as a same-site path, and a mutation whose header fails that test returns to the posted form origin.
       A client router navigation sends it too, naming the page it leaves, see :doc:`/content/ref/router`.
   * - CSRF header
     - Every unsafe method once the runtime holds a token
     - The name comes from ``CSRF_HEADER_NAME``, the token from the ``$csrf`` init payload, from ``/_next/csrf/`` when the payload defers it, and from any later rotation meta, and the cookie is never read.

The headers of a client router navigation are in :doc:`router`, and the ``X-Next-Boundary`` header of a boundary reload is in :doc:`defer`.

An inline-validation POST sends ``X-Next-Zone`` only when its form carries ``data-next-target``, and otherwise the server answers with the extract default.
A batch renders every declared name it carries and drops the rest, so one stale name never poisons a sweep.
Only a batch in which no name is declared is a 400.
The zones of a batch share one context, so a provider that raises fails every zone of the batch and not only the zone that reads its key.

Response headers
----------------

Server to client.

.. list-table::
   :header-rows: 1
   :widths: 30 24 46

   * - Header
     - When
     - Semantics
   * - ``Content-Type``
     - Every envelope
     - ``application/vnd.next.patches+json``, the marker the runtime keys on.
   * - ``Vary``
     - Every response from a zone-capable URL
     - The request headers a shared cache keys the response on, listed per response kind in :ref:`topics-partial-rendering-reference-vary`.
   * - ``X-Next-Version``
     - Every envelope, and the ``409`` of a zone GET
     - The current asset version.
   * - ``X-Next-Form: invalid``
     - An invalid form
     - The marker of a submission that is not accepted, stamped alongside ``X-Next-Action``.
   * - ``X-Next-Form: running``
     - A repeat of a form whose first press is still under way
     - The marker that tells this 409 envelope from a 409 the action answered itself, stamped without ``X-Next-Action``.
   * - ``X-Next-Action``
     - An invalid form
     - The uid of the failed action.
   * - ``X-Next-Heartbeat``
     - A ``TopicStream``, and a ``PatchEventStream`` with an async source
     - The seconds the stream is silent for at most.
   * - ``X-Next-Transport``
     - A tunneled request, and a reply of an action declared ``transport="any"``
     - ``http`` on a ``421`` refusal of an action that answers over HTTP only, ``any`` on the reply of an opted-in action, ``session`` on a ``421`` for an action that rotated or flushed the session, and ``unguarded`` on a ``421`` for a form whose number the shared run store failed to claim, see :ref:`topics-forms-actions-transport`.

The ``X-Next-Router`` directives are in :doc:`router`, and the ``X-Next-Reload`` answers of a boundary reload are in :ref:`topics-boundaries-loading`.

.. _topics-partial-rendering-reference-vary:

Vary by response kind
---------------------

A page, its zones, its navigation envelope, and its boundary reloads share one URL, so each response names in ``Vary`` the request headers that chose its body.
The partial set is ``X-Next-Request, X-Next-Zone, X-Next-Merge, X-Next-Version, X-Next-Boundary, X-Next-Navigate, X-Next-Layouts, X-Next-Prefetch``, exported as ``VARY_HEADERS`` from ``next.partial.headers``.
``X-Next-Validate`` and ``X-Next-Request-Id`` never enter ``Vary``, and ``X-Next-Origin`` enters it only where the table says or where the page asked ``in_layer``.

.. list-table::
   :header-rows: 1
   :widths: 24 76

   * - Response
     - Request headers in ``Vary``
   * - Full document
     - The partial set, because a cache that stored the unvaried HTML would answer a later partial request with it.
       A response ``render()`` returns gets the set only when it is an :class:`~django.http.HttpResponse` with a 2xx or a 304 status, so a view that answers otherwise calls ``set_partial_vary(response)`` from ``next.partial.headers`` when the same URL also answers partial requests.
   * - Streamed document
     - The partial set, ``Accept``, and ``Accept-Encoding``.
   * - Zone response
     - The partial set, ``Accept`` on a ``GET`` or ``HEAD`` because a zone read may answer a stream by it, and ``X-Next-Origin`` while the active-link pass of ``ROUTER["ACTIVE_LINKS"]`` marks the links against the origin.
       The 400 and 409 short-circuits and the refusal of an intercept carry the partial set, plus ``X-Next-Origin`` under the active-link pass.
   * - Streamed zone response
     - The partial set, ``Accept``, ``Accept-Encoding``, and ``X-Next-Origin`` under the active-link pass.
   * - Form result
     - The partial set on every answer to a submission that sends ``X-Next-Request``, the invalid re-render and a wizard advance included.
       A submission without it gets the handler's response unvaried.
   * - Navigation envelope
     - The partial set, on the envelope, on a redirect passed to the router, and on the 409 of a stale version.
       ``X-Next-Origin`` is no part of it, because the declared layouts in ``X-Next-Layouts`` decide the cut.
   * - Streamed navigation
     - The partial set, ``Accept``, and ``Accept-Encoding``.
   * - Prefetch
     - The partial set, on the envelope, on the refusal of a page that opts out, and on the 429 of a lagging pool.
   * - Boundary reload
     - The partial set on every answer, the refusals included, and ``Accept`` on a ``GET`` or ``HEAD`` answered whole.
       A reload that streams adds ``Accept`` and ``Accept-Encoding``.
   * - Realtime event stream
     - The partial set.
       The ticket answer of a stream URL varies on ``Cookie`` and ``X-Next-Transport``.

An answer of a page, whatever its kind, also names what its code has read.
A page that asked ``in_layer`` on a safe request adds ``X-Next-Origin``, within the limits of :ref:`ref-partial-in-layer`, and one that read the consent cookie adds ``Cookie``, see :doc:`/content/topics/scripts/consent`.
An answer whose page asked neither stays as the table lists it.
Django adds ``Cookie`` to any of these when the session or the CSRF cookie is read, and the compression layer adds ``Accept-Encoding`` to a body it compresses.

Status codes
------------

.. list-table::
   :header-rows: 1
   :widths: 22 78

   * - Status
     - Semantics
   * - 200 with an envelope
     - Patches, including an invalid form.
       A validation error is state, not an HTTP failure.
       A redirect a handler or an ``on_invalid`` hook returns, or one that denies an action, arrives this way too, as a ``visit``, with the cookies of the redirect and every header that does not describe its body.
       The step redirect a wizard falls back to and a ``307`` or ``308`` of a handler or a hook to the origin of the request stay redirects, which the fetch follows.
       A ``visit`` is a ``GET``, so a ``307`` or ``308`` keeps its method and its body only as a redirect, and one to another origin becomes a ``visit`` without the body, since no fetch of the runtime reaches it.
   * - 200 without an envelope
     - The request reached a page, most often through a redirect, a guard bounce or a login wall.
       The runtime performs a full navigation to ``response.url``.
       For a safe method that navigation runs under the loop guard and waits for the actions of the visitor, and for a redirected mutation it takes the turn of that mutation, see :ref:`topics-router-browser-leads`.
       A mutation that was not redirected stays in place and fires ``partial:error`` of kind ``http``.
   * - 204
     - A success with no patch to apply, for example a wizard advance with no redirect target.
       The runtime applies nothing.
   * - 303
     - A mutation succeeded with no runtime on the page, the plain ``POST`` then ``303`` then ``GET`` cycle.
   * - Any redirect of a boundary reload
     - The runtime does not follow it, so the boundary token stays with the page, and loads the page again under the loop guard.
   * - 400
     - An intent that did not validate, such as a zone no name in the batch declares, a bad origin, or a zone named on a dynamic page body.
       `What a refusal does`_ states the reaction of the runtime.
   * - 403 without an envelope
     - A guard denial, an access rule of the page, or a CSRF failure served outside the shaping path.
       `What a refusal does`_ states the reaction of the runtime.
   * - 404
     - The request named a form uid the action registry does not hold, or the page answered a zone GET with 404, such as a ``DObject`` row outside the scope.
       `What a refusal does`_ states the reaction of the runtime.
   * - 409
     - A version mismatch on a safe method, with an empty body and the version of the server in ``X-Next-Version``.
       For a GET the visitor asked for the runtime fully visits its URL, and for a poll, a refresh, and a deferred zone it loads the page on screen, as for a stream message of another release.
       A page that stays loads later under the timer of :ref:`the loop guard <ref-partial-protocol-loop-guard>`, so a poll refused again meanwhile loads nothing and fires no further event.
       Without the header the runtime visits the URL of the request for every GET and starts no timer.
       The load waits for the actions of the visitor, and a router navigation that lands in the meantime drops it.
       A mutation always runs.
       The version mismatch then travels in the envelope version, and the client applies none of the envelope and loads the page again under the loop guard, as background work.
       An envelope that holds a ``visit`` performs that ``visit`` alone, since the page it opens brings the new version along.
   * - 409 with an envelope
     - A repeat of a form whose first press is still under way, with ``X-Next-Form: running`` and ``Retry-After``, see :ref:`topics-forms-actions-repeats`.
       Its operations redraw the form with the reason and the number it was sent under, and the envelope carries no ``form``.
       The runtime applies them and ends the submission with the status ``error``.
       The header has it send the next press under the same number, which a 409 of the action itself does not.
   * - 421
     - A tunneled request to an action that answers over HTTP only, a tunneled form whose number the shared run store failed to claim, or a tunneled action that rotated or flushed the session.
       For the first two nothing ran, and the client repeats the request over ``fetch``.
       For the last the runtime reloads the page, see :ref:`topics-forms-actions-transport`.
   * - 429
     - An overload, such as a zone read ``ROUTER["SHED"]`` sheds, with ``Retry-After``.
       The page stays, and every poll, refresh, and prefetch waits for that time, five minutes at most, and a random extra on top.
       An answer that names no time brings a random pause that grows with each overload in a row up to five minutes.
       A ``503`` holds them back the same way.
   * - 503 to a marked repeat
     - A post with ``X-Next-Repeat: 1`` that carries no form number or wizard pass, or whose number the run store failed to claim.
       The action did not run.
   * - 5xx
     - No envelope.
       The runtime swaps nothing, fires ``partial:error``, and leaves the page in place.

.. _ref-partial-protocol-refusals:

What a refusal does
~~~~~~~~~~~~~~~~~~~

A refusal here is a status from 400 whose body is no envelope.
It fires ``partial:error`` with its status and body, the 409 of a version mismatch aside, and a mutation refused over HTTP leaves the page in place.
The reaction to a refused GET depends on who asked for it.
A GET of the visitor is a filter, a click on a pagination link, a layer link, or a ``fetch`` with a ``turn``.
A background GET is a poll, a ``refresh``, a pagination sentinel, or a ``fetch`` without a ``turn``.

.. list-table::
   :header-rows: 1
   :widths: 22 39 39

   * - Status
     - A GET of the visitor
     - A background GET
   * - 400, 403, 404, and any other 4xx but 409 and 429
     - The runtime loads the address of the request.
       ``navigate: false`` keeps the page.
     - The page stays.
       A ``refresh`` and a sentinel stop asking, and a poll goes on with its next tick.
   * - 409
     - The runtime loads the address of the request, ``navigate: false`` included.
     - The same.
   * - 429, 5xx, a lost connection, and a timeout
     - The page stays, and nothing asks again.
     - The page stays.
       A ``refresh`` and a sentinel in view ask again after a growing pause, and a poll goes on with its next tick.
       Each of them waits for the ``Retry-After`` of a ``429`` or a ``503`` first, five minutes at most, and a random extra on top.
   * - Any 4xx but 409 for the body of a layer
     - The layer closes with the reason ``refused``, and the runtime loads the page of the layer, so Back from it returns to the page beneath.
       For a ``429``, and when the loop guard or a later action keeps the page, the page beneath the layer stays.
     - A layer opened without a link, such as one the server opens, closes with the reason ``refused``.
   * - Any of these but 409 for an earlier step of a layer
     - The layer closes with the reason ``refused``, and the page beneath it stays, see :ref:`topics-partial-rendering-layers-steps`.
     - No background GET asks for a step.

A page that has to say that a zone went stale shows a notice in a listener and leaves the reload to the visitor.

.. code-block:: javascript
   :caption: static/site/refused.js

   document.addEventListener("partial:error", ({ detail }) => {
     if (detail.kind === "http" && detail.status === 403)
       document.getElementById("refused").hidden = false;
   });

The loop guard covers no load a listener starts, so one that reloads the page by itself does it without end over a request that every load of the page sends.

The request of a deferred boundary follows the rules of its token instead, see :doc:`/content/topics/boundaries/loading`.

.. _ref-partial-protocol-loop-guard:

The loop guard
~~~~~~~~~~~~~~

A page load that no action of the visitor asked for or that comes in place of an answer runs under the loop guard, so a page never reloads itself without end.
It covers a refused GET of the visitor, a zone GET that answers with a non-envelope, a ``visit`` in the answer of a zone GET, an inline validation, or a background mutation, a refused action, a version mismatch, another release, and a refused boundary.
A ``visit`` a stream sends runs outside the guard, so a server may move an unattended screen from page to page.

The guard records the cause of each load in ``sessionStorage``, the address for a non-envelope or a ``visit`` and the expected version for a mismatch, and the page that load produces reads it as it boots.
A component deferred with ``load`` asks again on the freshly loaded page, so an expired session, a WAF stub, or a maintenance page that keeps answering non-envelope would otherwise loop the navigation.
The same cause on the page its load produced degrades to a ``partial:error`` of kind ``network`` for a non-envelope or a ``visit`` and of kind ``asset`` for a version, and leaves the page in place.
A refused cause is handed to the next page as well, so a fault that lasts costs one navigation, while a page the cause spares hands on nothing.
A cause with an address waits for the visitor from there on, so a maintenance page never reloads on a timer.

A version mismatch or another release also starts one timer for the page, as a rolling deploy ends by itself, and that timer loads the page past the guard.
The first pause takes half a minute to a minute, each such load in a row doubles it up to half an hour, and the count travels in ``sessionStorage`` beside the causes.
The count starts over on a page that lived for half an hour, after a load that needed no pause, and on a page no other release reached.
On a page the guard keeps, the messages of the new release and the refused polls are dropped and only the first of them fires ``partial:error``, while each answer to an action of the visitor fires its own.

The first load takes a text the visitor has typed and not sent, and only the later loads wait for one.
When a pause ends, the page loads only while no action of the visitor is open, no other load began in that pause, and no field holds unsent work.
Unsent work is a field the visitor touched since its form was last answered and that holds something else than its markup gave it, or one they touched in a form that was refused.
A value a script or the browser put in a field, a hidden field, and a form with ``method="get"``, as a filter is, are none.
Neither is a form the server has answered since its fields changed, whether or not the page could show the answer.
Otherwise the page waits another pause, and the timer holds back no click, no navigation, and no other load.

An unrelated cause navigates unless two forced loads in a row produced the page, so a chain between pages, or to an address that changes on every answer, stops after two hops.
An address that answers a correct envelope again may be left for once more, and a browser whose ``sessionStorage`` is blocked or full makes none of the guarded loads.

.. _topics-partial-rendering-reference-more:

Infinite lists
--------------

``{% more zone="<zone>" next=<expr> %}label{% empty %}end{% endmore %}`` renders the sentinel of an infinite list as a zone named ``<zone>-more``.
The zone holds a real ``<a>`` whose ``href`` is the query string of the request with the paging parameter set to the token of the next batch and ``_restore`` removed, so the link works without the runtime.
When the list has no next batch, the zone holds the ``{% empty %}`` branch in a ``<div>`` instead.
Both carry ``data-next-key="<zone>-more"``, so an ``append`` merge swaps one for the other.
The ``<zone>-more`` zone is declared like any ``{% zone %}`` of the template, and a request for the next batch names it beside the list zone.
A list that is rendered whole starts over, so the server sends the zones of its links along with it, and those of a list inside a zone it renders as well.
That holds for a zone request without ``X-Next-Merge``, for ``Patches.morph(zone=)`` and ``Patches.morph_url()``, and for a step of a wizard.
A poll, a ``refresh``, ``data-next-accepted``, a filter, and an action therefore name the list alone.
Only the zones the ``{% more %}`` tags make come along, and a zone written by hand as ``<zone>-more`` is an ordinary zone.
A link zone that may not render on its own, such as one inside an ``{% if %}``, does not come along either, and one outside the page boundary that caught a failure of the list stays as it is.
The runtime resolves the ``href`` against the address of the page the list is on, so a layer open over that page changes nothing.
The runtime counts a zone request as a batch of the list only when its URL is the ``href`` of the link and its zones are exactly the ``data-next-target`` of the link.
Any other request that names the same zones, a live filter among them, is an ordinary zone request that stamps no row, prunes nothing and writes no ``_restore``, whatever order it lists the zones in.

A batch is not sent while such a request is about to replace the list, but it takes the list over from a poll or a ``refresh``.
It lands only while a link of the list still names its address, and :ref:`topics-partial-rendering-zones-order` states what the visitor sees.
A sentinel whose batch gets no answer asks again for as long as it stays in view, after the ``Retry-After`` of the answer and a growing random pause.
A refusal or a redirect ends that and leaves the link to a click.
A clicked link asks once and takes the place of a request its sentinel has under way.

``{% more zone="<zone>" previous=<expr> %}label{% empty %}start{% endmore %}``, placed above the list, renders the zone ``<zone>-less`` the same way, with a visible link to the batch before the list.
It defaults to ``merge="prepend"`` and ``mode="manual"``, so the earlier batch lands above the rows on a click and a page opened at the top never fetches on its own.
On the first window its ``<div>`` holds the ``{% empty %}`` branch and, after it, a link to the first window with the ``hidden`` attribute, which the runtime reveals in place of the ``<div>`` once ``prune=`` first drops rows, so a list that started at the top can load its pruned rows back.
One tag takes either ``next=`` or ``previous=``, never both.

``next=`` and ``previous=`` take the ``Window`` a pager returns, and the tag reads the ``next`` or the ``previous`` token of the window and the query parameter the window names.
Either option also takes a raw token, which the tag writes under ``param=``.
A raw token is an integer from 1, a string of up to 18 ASCII digits read as that integer, or any other slug of letters, digits, ``-`` and ``_`` up to 512 characters.
``None`` and a missing variable end the list.
Any other value is a template bug, so the tag raises ``TemplateSyntaxError`` at render under ``DEBUG`` or ``STRICT_LOADING`` and renders the end branch otherwise.

.. list-table::
   :header-rows: 1
   :widths: 18 22 60

   * - Option
     - Default
     - Semantics
   * - ``zone``
     - Required
     - The quoted name of the list zone the fetched rows merge into.
       :checkcode:`next.partial.E016` reports a name the page does not declare.
   * - ``next``
     - Required unless ``previous`` is set
     - A template expression for the batch after the list, usually the ``Window`` the list loops over.
   * - ``previous``
     - Required unless ``next`` is set
     - A template expression for the batch before the list, usually the same ``Window``.
   * - ``mode``
     - ``"visible"``, ``"manual"`` with ``previous``
     - ``visible`` writes ``data-next-defer="visible"`` so the runtime fetches when the link scrolls into view.
       ``manual`` leaves it out, so the link fetches on a click.
   * - ``merge``
     - ``"append"``, ``"prepend"`` with ``previous``
     - ``append`` or ``prepend``, written as ``data-next-merge``.
   * - ``margin``
     - None
     - One to four ``px`` or ``%`` lengths of up to six digits, written as ``data-next-margin``.
       A bare integer of up to six digits reads as pixels.
       Only ``mode="visible"`` takes it.
   * - ``param``
     - ``"page"``
     - The query parameter that carries a raw token.
       ``_restore`` is refused.
       A ``Window`` names its own parameter, so a ``param=`` that differs from it raises ``TemplateSyntaxError`` at render under ``DEBUG`` or ``STRICT_LOADING`` and yields to the window otherwise.
       A parameter other than ``page`` is written as ``data-next-param``.
   * - ``prune``
     - None
     - A row count from 1, written as ``data-next-prune``.
       Once the list holds more rows, the runtime drops whole batches from its top and points the ``<zone>-less`` link above the list at the batch right before the rows that remain.
       Only a ``next=`` tag takes it, and it needs a ``Window``.
       With a raw token the tag raises ``TemplateSyntaxError`` at render under ``DEBUG`` or ``STRICT_LOADING`` and renders the link without pruning otherwise, since a raw token names no batch for the link above the list.
   * - ``url``
     - None
     - ``replace`` or ``push``, written as ``data-next-url``.
       After each fetched batch the runtime writes ``?<param>=<token>&_restore=<param>`` into the address of the page the list is on, in place under ``replace`` and as a new history entry under ``push``, so a reload or a shared link restores the window.
       The write fires ``next:address`` and does not count as a page view.
       A list in a layer writes it in place in both modes, so Back closes the layer.
       A batch that lands under an open layer moves the address of its own page, which the address bar shows once the layer closes.
       A list in a layer with no address of its own writes none.
       Only a ``next=`` tag takes it.

Option values are quoted literals, and ``margin`` and ``prune`` also take a bare integer.
An unknown option, a repeated one, or a value outside its set fails the template compile with a ``TemplateSyntaxError``.

The ``next_page`` filter returns ``next_page_number()`` of a Django :class:`~django.core.paginator.Page` that ``has_next()`` and ``None`` for anything else.
The ``previous_page`` filter returns ``previous_page_number()`` of a ``Page`` that ``has_previous()`` and ``None`` for anything else.
Both adapt a list paged by a Django :class:`~django.core.paginator.Paginator` to the raw-token form of the tag, which pages by ``?page=N`` and serves neither ``prune=`` nor a restored window.

Pagers
~~~~~~

A pager cuts the rows of a list into the window the query string of the request asks for.
It keeps no request state, so one module-level instance serves every render.
A context callable names the pager in an ``Annotated[Paging, <pager>]`` parameter and receives a ``Paging`` bound to the request.
``page.paginate(rows)`` returns the ``Window``, and ``await page.apaginate(rows)`` does the same from an ``async def`` callable, reading a queryset through its async API.
The template loops over the window and passes it to both tags.

.. code-block:: python
   :caption: feed/pages/feed/page.py

   from typing import Annotated

   from feed.models import Post

   from next import context
   from next.partial import KeysetPager, Paging, Window

   latest = KeysetPager(("-created", "-pk"), per_page=20)

   @context("rows")
   def rows(page: Annotated[Paging, latest]) -> Window[Post]:
       return page.paginate(Post.objects.filter(published=True))

.. code-block:: jinja
   :caption: feed/pages/feed/template.djx

   {% more zone="feed" previous=rows %}Show earlier{% endmore %}

   {% zone "feed" tag="ul" %}
     {% for post in rows %}
       <li data-next-key="{{ post.pk }}">{{ post.title }}</li>
     {% endfor %}
   {% endzone %}

   {% more zone="feed" next=rows prune=40 url="replace" %}Show more{% empty %}End of the feed.{% endmore %}

.. list-table::
   :header-rows: 1
   :widths: 22 22 56

   * - Pager
     - Query
     - Rows
   * - ``NumberPager(*, param="page", per_page=20, count=False, max_restore=10)``
     - ``?page=N``
     - A queryset or a sequence in its own order, read in one slice that runs one row past the window.
   * - ``KeysetPager(ordering, *, param="cursor", per_page=20, count=False, max_token=512, max_restore=10)``
     - ``?cursor=<token>``
     - A queryset, which the pager filters past the position of the token and orders itself, or a sequence of model instances already in the ordering, which it bisects without a query.

Both read one row past the window to learn whether a next batch follows, so neither counts the rows.
``count=True`` reads the total into ``window.count`` with one more query, for a header that shows it.
``param`` is a slug other than ``_restore`` and ``per_page`` an integer from 1, and a pager built with anything else raises ``ValueError``.
A ``Paging`` annotation that names no pager, or more than one, raises ``TypeError`` when the callable is first resolved.
A render without a request reads the first window.

A ``NumberPager`` reads its page as follows.

.. list-table::
   :header-rows: 1
   :widths: 34 66

   * - Query
     - Window
   * - No page, or a value that is not ASCII digits naming a page from 1 that a database offset can address
     - Page 1.
   * - ``?page=N``
     - Page ``N`` alone, and when ``N`` lies past the last row an empty window with no next batch whose previous batch is the last page, which one more query counts.
   * - ``?page=N&_restore=page``
     - Pages ``max(1, N - max_restore + 1)`` to ``N``, ending on the last page that holds a row, or the empty window above when none does.

A ``KeysetPager`` pages by the position of a row under a total ordering.
The ordering is a sequence of field names, a leading ``-`` for descending, as in ``("-created", "-pk")``.
Every name is a local non-null column of the model, a foreign key by its attname as in ``author_id``, and the last one is unique, usually ``pk``, so no two rows share a position.
An ordering that is a bare string, empty, or names a column twice raises ``ValueError`` when the pager is built.
An ordering the model cannot page by raises :exc:`~django.core.exceptions.ImproperlyConfigured` on the first window read from that model.
The pager applies the ordering itself with ``order_by()``, so the ordering of the queryset it receives is not read.
A sequence whose rows are not model instances raises ``TypeError``.

.. list-table::
   :header-rows: 1
   :widths: 34 66

   * - Query
     - Window
   * - No cursor, or a token the pager refuses
     - The first batch.
   * - ``?cursor=<token>`` from ``next``
     - The batch after the position of the token.
   * - ``?cursor=<token>`` from ``previous``
     - The batch before the position of the token.
   * - ``?cursor=<token>&_restore=cursor``
     - The batch the token names with the whole batches before it, ``max_restore`` batches at most.

A token holds a direction and the values of the ordering columns of one row, written as unpadded base64url of compact JSON.
It is neither signed nor encrypted, so a visitor can read those values and write a position of their own.
Such a position moves the window within the rows the queryset already serves and reaches no other row.
Each value is converted and validated by its model field before it reaches the query, and a datetime carries a time zone exactly when ``USE_TZ`` is on.
A token that is malformed, longer than ``max_token`` characters, or holds a value its column refuses reads the first batch instead of raising.
A row whose token would run past ``max_token`` raises ``ValueError`` when the window is built.
``encode(values, *, reverse)`` and ``decode(token)`` are the methods a subclass overrides to sign or shorten tokens, and a ``Pager`` subclass that implements ``plan`` and returns the ``WindowPlan`` of its window pages by a scheme of its own, ``window`` and ``awindow`` running that plan, see :doc:`/content/ref/partial` and :ref:`topics-partial-rendering-reference-tokens`.

Windows
~~~~~~~

A ``Window`` is the frozen value a pager returns.
It iterates over its rows and has their length, so a template loops over the window itself and an empty window is falsy.

.. list-table::
   :header-rows: 1
   :widths: 18 82

   * - Field
     - Meaning
   * - ``rows``
     - The rows this render shows.
   * - ``param``
     - The query parameter the tokens travel in.
   * - ``next``
     - The token of the batch after the rows, ``None`` at the end of the list.
   * - ``previous``
     - The token of the batch before the rows, ``None`` on the first window.
   * - ``back``
     - The token of the batch right before the one ``next`` fetches, which is the last batch of the window, ``None`` at the end of the list.
       Written as ``data-next-back`` on a link with ``prune=`` or ``url=``.
   * - ``backs``
     - The same token for every batch of a restored window after its first, in order.
       Written space-separated as ``data-next-backs`` on a link with ``prune=`` or ``url=``.
   * - ``count``
     - The total of the rows when the pager counts, ``None`` otherwise.

The runtime stamps every row of a list whose link sets ``prune=`` or ``url=`` with ``data-next-batch`` and keeps, for each batch, the token of the batch before it.
A fetched batch takes the ``data-next-back`` of the link that fetched it.
The rows a restored window renders are split evenly across its batches and take the tokens of ``data-next-backs``, so the first prune after a restore drops the oldest batch alone.
A prune drops whole batches from the top, never the last one, and writes the token kept for the first batch that remains into the ``<zone>-less`` link.

Restored windows
~~~~~~~~~~~~~~~~

``url=`` writes ``?<param>=<token>&_restore=<param>`` after each fetched batch, with the token that fetched it.
A request for that address renders the batch the token names together with the batches before it, ``max_restore`` batches of the pager at most, ten by default, so a long scroll costs a bounded read.
Only a value naming the parameter of the pager flags a restore, so the flag of another list on the page reads one batch, and both tags drop ``_restore`` from the links they render.

A ``NumberPager`` reads the restored pages in its one slice.
A ``KeysetPager`` reads the batch after the position and the rows before it in two bounded queries.
While a next batch follows, it keeps whole batches only, so every batch boundary matches a back token, and a remainder short of a batch stays out of the window for the ``previous`` token to link.
At the end of the list it keeps every row it read.
A restored window that starts below the top of the list is grown back by the ``previous=`` tag above it, while the ``next=`` tag below keeps linking the batch after it.

:checkcode:`next.partial.E018` reports a ``{% more %}`` with ``prune=`` or ``url=`` on a page where no context callable a render runs, its own or one it inherits, takes an ``Annotated[Paging, <pager>]``, since the written restore address would render a single batch.
:checkcode:`next.partial.E019` reports two distinct pagers of one page that read the same query parameter, since each list would page by the token of the other.

.. _topics-partial-rendering-reference-tokens:

Signed and shortened tokens
~~~~~~~~~~~~~~~~~~~~~~~~~~~

The token described under `Pagers`_ is neither signed nor encrypted.

``encode()`` and ``decode()`` are the methods to override when that default does not fit.
``encode(values, *, reverse)`` receives the column values of a row and the direction, and returns the token.
``decode(token)`` returns the direction and the raw values, or ``None`` for a token it refuses.
A token contains no whitespace, since the tokens of a restored window travel space-separated in one attribute, and it stays within ``max_token`` characters, 512 unless the pager is built with another cap.

Signing stops a visitor from writing positions, which matters when the ordering column is a value the page does not otherwise show.

.. code-block:: python
   :caption: feed/paging.py

   from typing import override

   from django.core import signing

   from next.partial import KeysetPager

   class SignedPager(KeysetPager):
       signer = signing.Signer(salt="feed.cursor")

       @override
       def encode(self, values: tuple[object, ...], *, reverse: bool) -> str:
           return self.signer.sign(super().encode(values, reverse=reverse))

       @override
       def decode(self, token: str) -> tuple[bool, tuple[object, ...]] | None:
           try:
               raw = self.signer.unsign(token)
           except signing.BadSignature:
               return None
           return super().decode(raw)

A signature hides nothing, so a column that must stay secret calls for encryption in the same methods.
A token signed under a key that has since left ``SECRET_KEY`` and ``SECRET_KEY_FALLBACKS`` reads the first batch, like any other token the pager refuses.

A list ordered by one integer column fits a far shorter token.

.. code-block:: python
   :caption: feed/paging.py

   class IdPager(KeysetPager):
       def __init__(self, *, per_page: int = 20) -> None:
           super().__init__(("pk",), per_page=per_page)

       @override
       def encode(self, values: tuple[object, ...], *, reverse: bool) -> str:
           return f"{'b' if reverse else 'a'}{values[0]}"

       @override
       def decode(self, token: str) -> tuple[bool, tuple[object, ...]] | None:
           head, digits = token[:1], token[1:]
           if head not in {"a", "b"} or not (digits.isascii() and digits.isdecimal()):
               return None
           return head == "b", (int(digits),)

The pager checks what ``decode()`` returns the same way it checks the default, one value per ordering column, each converted by its field, so a codec only has to parse.

Pagers of another scheme
~~~~~~~~~~~~~~~~~~~~~~~~

A list that pages by neither a number nor a position subclasses ``Pager``.
The subclass implements ``plan(rows, request)``, which returns a ``WindowPlan``, and keeps no request state, since one instance serves every render.
A plan holds the slices the window reads and a ``finish`` step that builds the ``Window`` from what they fetched, and it reads nothing itself.
``window`` and ``awindow`` are the base class's own, one running the plan on the thread and the other awaiting it, so a pager written this way serves a sync and an async callable with the decision written once.
A directory that loads one initial letter at a time is such a scheme.

.. code-block:: python
   :caption: people/paging.py

   import string
   from functools import partial
   from typing import override

   from django.db.models import QuerySet
   from django.http import HttpRequest

   from next.partial import PagedRows, Pager, Window, WindowPlan

   LETTERS = string.ascii_lowercase

   class LetterPager(Pager):
       def __init__(self, field: str, *, param: str = "letter") -> None:
           super().__init__(param=param, per_page=1, count=False)
           self.field = field

       def _letter(self, request: HttpRequest | None) -> str:
           raw = "" if request is None else request.GET.get(self.param, "")
           return raw if len(raw) == 1 and raw in LETTERS else LETTERS[0]

       @override
       def plan[T](self, rows: PagedRows[T], request: HttpRequest | None) -> WindowPlan[T]:
           if not isinstance(rows, QuerySet):
               msg = "LetterPager pages a queryset."
               raise TypeError(msg)
           letter = self._letter(request)
           lookup = {f"{self.field}__istartswith": letter}
           section = rows.filter(**lookup).order_by(self.field, "pk")
           return WindowPlan((section,), None, partial(self._finish, letter))

       def _finish[T](
           self, letter: str, fetched: list[list[T]], count: int | None
       ) -> Window[T]:
           [found] = fetched
           at = LETTERS.index(letter)
           following = LETTERS[at + 1] if at + 1 < len(LETTERS) else None
           return Window(
               rows=found,
               param=self.param,
               next=following,
               previous=LETTERS[at - 1] if at else None,
               back=letter if following else None,
           )

The base constructor checks ``param`` and ``per_page``, and a window of this pager is one section, so ``per_page`` is ``1``.
The first field of the plan, ``slices``, holds one queryset here, the section of the letter, and the second, ``total``, holds the source to count or ``None`` for no count, which the pager here never asks.
``finish`` receives the rows of each slice in order and the count, and returns the window.
A query value the pager does not recognise reads the first window, as the shipped pagers do, and ``request`` is ``None`` for a render without a request.

The fields of the ``Window`` are the contract with ``{% more %}``.
``next`` and ``previous`` are the tokens of the batches around the rows, ``None`` where the list ends, and ``has_next()`` and ``has_previous()`` answer whether each is set.
``back`` is the token of the batch right before the one ``next`` fetches, here the letter of the window itself, and ``prune=`` reads it to point the link above the list at the right batch once rows are dropped.
A pager that also serves ``url=`` reads ``_restore=<param>`` from the query, renders the batches before the token up to its ``max_restore``, and fills ``backs`` with the same token for every batch after the first.
``LetterPager`` leaves that out, so a reload of a restored address renders the one section its letter names and the link above it loads the earlier ones.

The callable and the template use it like a shipped pager.

.. code-block:: python
   :caption: people/pages/people/page.py

   from typing import Annotated

   from people.models import Person
   from people.paging import LetterPager

   from next import context
   from next.partial import Paging, Window

   directory = LetterPager("name")

   @context("people")
   def people(page: Annotated[Paging, directory]) -> Window[Person]:
       return page.paginate(Person.objects.all())

.. _ref-partial-protocol-attributes:

Attributes
----------

The single namespace the runtime reads is ``data-next-*``.
On the form of an action the ``{% form %}`` tag writes the form-behaviour attributes from its parameters.
A ``GET`` filter form is plain HTML and carries ``data-next-target``, ``data-next-trigger``, and ``data-next-debounce`` written by hand.

.. list-table::
   :header-rows: 1
   :widths: 26 26 48

   * - Attribute
     - On
     - Semantics
   * - ``data-next-zone``
     - Zone wrapper
     - The zone address, written by the ``{% zone %}`` and ``{% more %}`` tags.
       The morph never pairs two zones whose names differ.
   * - ``data-next-defer``
     - Deferred component wrapper, infinite-scroll sentinel
     - ``load``, ``visible`` or ``manual``, the delivery mode of a component that renders on its own later request.
       ``load`` fetches on ``ready``, ``visible`` waits for the viewport, and ``manual`` waits for a ``data-next-fetch`` control inside its loading content.
       On a pagination sentinel the value is not read, and the attribute only marks the link the observer watches for the merge GET.
       A dev build warns about an unrecognised value in either place.
   * - ``data-next-poll``
     - Zone wrapper
     - The poll interval in milliseconds that ``poll=`` resolves to on that render, written on the full render and on the partial response wrapper, and absent when the render resolves no interval.
       The runtime re-GETs the zone on the interval while the tab is visible, re-times it when a morph changes the value, and drops it when a morph removes the attribute.
       A hand-written value outside the whole-millisecond grammar, below the one-second floor, or above one day is dropped, as is the attribute on an element without ``data-next-zone``, each with a console warning in dev.
   * - ``data-next-close``
     - Zone wrapper
     - The JSON result ``close=`` resolves to on that render, written on the full render and on the partial response wrapper, and absent when the render resolves ``None``, ``""``, or ``False``.
       The mount pass accepts the layer whose dialog holds the element with the parsed result when the attribute appears on an element of an open layer that did not carry it.
       A layer body that arrives with the attribute, an answer that keeps it, and an element outside every layer close nothing.
       A value that is not JSON counts as no attribute and closes nothing, with a console warning in dev, and an attribute removed and added back closes the layer again, see :ref:`topics-partial-rendering-layers-close-from-state`.
   * - ``data-next-reload``
     - Zone wrapper
     - ``loading``, written by ``reload="loading"`` and left out for the default ``keep``.
       While a request reloads the zone, the runtime shows loading content after the delay instead of keeping the current content busy.
   * - ``data-next-delay``
     - Zone wrapper, or a ``data-next-layer`` link
     - The milliseconds a ``reload="loading"`` zone waits before it shows loading content, written from ``delay=`` when it differs from the default of 150.
       Written by hand on a layer link, it is the wait before the layer shows the loading UI of its zone.
       A hand-written value is a number of milliseconds or a duration such as ``300ms``, ``1s``, or ``0.3s``, and any other one falls back to the default.
   * - ``data-next-loading``
     - ``<template>``
     - The zone name or the boundary key whose loading content the template holds, written once per name and response on a page whose zone uses ``reload="loading"``.
       A zone's template holds its ``loading.<zone>.djx``, a boundary's template holds the ``loading.djx`` of a ``defer="inline"`` component inside such a zone.
   * - ``data-next-action``
     - ``<form>``
     - The action uid, written by ``{% form %}``, enables submit interception.
       The morph never pairs two forms whose uids differ.
   * - ``data-next-transport``
     - ``<form>``
     - ``any``, written by ``{% form %}`` for an action declared ``transport="any"``.
       The submission and the inline validation of the form may then ride the open WebSocket, see :ref:`topics-forms-actions-transport`.
   * - ``data-next-validate``
     - ``<form>``
     - Inline validation on blur, written from the ``validate=`` tag parameter.
       The runtime keys off the presence of the attribute alone and never reads its value, so every value behaves the same and there is no closed set to choose from.
       The examples write ``blur`` because blur is the trigger.
   * - ``data-next-target``
     - ``<a>``, ``<form>``, a field of a filter
     - Route the response into a zone.
       On a GET filter it names the zone to morph, and on a POST form it is written by the ``zone=`` tag parameter and travels as the morph target of the submission.
       On a ``{% more %}`` link it names the list zone and the zone of the link.
       A link with ``data-next-target`` and no ``data-next-merge`` stays a plain link, which the client router navigates like any other.
   * - ``data-next-trigger``
     - Filter ``<form>``, sort ``<select>``
     - The event that auto-submits a GET filter, ``input`` or ``change``.
       The submit of the form sends the zone GET without it, see :ref:`topics-partial-rendering-filter`.
       A ``method="post"`` form is never a filter.
   * - ``data-next-debounce``
     - With ``data-next-trigger``, or on a validating ``<form>``
     - Debounce in milliseconds.
       On a filter it collapses a burst of keystrokes into one GET, on a validating form it collapses a burst of blur probes into one validate POST.
       The submit of a filter drops the one that waits.
   * - ``data-next-merge``
     - Pagination link
     - ``append`` or ``prepend``, travels as ``X-Next-Merge``.
       Written by ``{% more %}`` from its ``merge=`` option.
       Any other value is ignored, with a console warning in dev.
   * - ``data-next-margin``
     - Infinite-scroll sentinel
     - The observer root margin, one to four ``px`` or ``%`` lengths, written by ``{% more %}`` from its ``margin=`` option.
       A value outside that grammar falls back to no margin.
   * - ``data-next-param``
     - Pagination link
     - The query parameter of the token, written by ``{% more %}`` when it is not ``page``.
   * - ``data-next-prune``
     - Pagination link
     - The row count above which the runtime drops whole batches from the top of the list, written by ``{% more %}`` from its ``prune=`` option.
   * - ``data-next-back``
     - Pagination link
     - The token of the batch right before the one the link fetches, written by ``{% more %}`` from the ``back`` of a ``Window`` on a link with ``prune=`` or ``url=``.
       The runtime keeps it with the rows the link fetches, for the link above the list after a prune.
   * - ``data-next-backs``
     - Pagination link
     - The same token for every batch of a restored window after its first, space-separated, written by ``{% more %}`` from the ``backs`` of a ``Window``.
   * - ``data-next-url``
     - Pagination link
     - ``replace`` or ``push``, how the runtime writes ``?<param>=<token>&_restore=<param>`` into the address of the page after each fetched batch, written by ``{% more %}`` from its ``url=`` option.
   * - ``data-next-batch``
     - List rows
     - Written by the runtime on every row of a list whose link sets ``prune=`` or ``url=``, the batch the row arrived in, read back to drop whole batches.
   * - ``data-next-layer``
     - ``<a>``
     - Open the href in a layer, the zone container is created before the request.
   * - ``data-next-layer``
     - ``<template>``
     - The zone whose ``loading.<zone>.djx`` the template holds, written before the first link of the page that opens a layer of that zone, see :doc:`/content/topics/partial-rendering/layers`.
   * - ``data-next-accepted``
     - The opening ``<a>``
     - A comma-separated list of zones the runtime refreshes once the layer is accepted, under the rules of the ``refresh`` verb.
   * - ``data-next-history``
     - The opener of a layer, a ``data-next-layer`` link or the element a script gives to ``Next.partial.layers.open``
     - ``off`` keeps the layer out of the history, so the address bar stays on the page under it, see :ref:`topics-partial-rendering-layers-history`.
       Any other value is ignored, with a console warning in dev.
   * - ``data-next-dismiss``
     - A control inside a layer
     - A click dismisses the layer that holds the control, with the value as the reason, or ``dialog`` when it is empty, see :ref:`topics-partial-rendering-layers-closing`.
   * - ``data-next-confirm``
     - Form, link
     - A confirmation prompt before the request.
   * - ``data-next-keep``
     - Any element
     - The morph leaves the node untouched while the server renders a ``data-next-keep`` node of the same ``id`` and ``data-next-key``, and pairs with the first sibling keep node that carries neither when it carries neither itself.
       A ``refresh`` of the zone around it reaches no zone inside it, which takes a ``refresh`` of its own name.
       A deferred component inside it keeps its content and a request already on its way, see :ref:`topics-boundaries-loading-zone-reload`.
   * - ``data-next-key``
     - List rows, repeated ``<form>``, ``{% more %}`` sentinel
     - The match key for the morph and for ``append`` dedup, falling back to ``id``.
       The morph never pairs two elements whose keys differ, or a keyed element with one without a key.
       On a repeated form it names the instance, written by the ``key=`` tag parameter, so a partial morph lands on the submitted form rather than the first.
       On a ``{% more %}`` sentinel it is the name of the zone that holds it, so a merge replaces the spent link.
   * - ``data-next-record``
     - ``<form>``
     - A digest of the model and the primary key, written by ``{% form %}`` for a ``ModelForm`` bound to a saved instance or an inline formset of a saved parent, with or without ``key=``.
       The morph never pairs the forms of two records, or a form that names a record with one that names none.
       The form posts the name in ``_next_form_record``, and the answer keeps it for that form even where the posted fields chose another record, so the form on screen stays with its focus and text.
       A form without ``data-next-key`` goes by its record for its answer, its lock, and its number, and a form with one goes by the key alone, whatever record it shows.
       The answer to a form without a key lands only on the form of the same record, or on one without a record where its own form names none.
       Where an answer with ``extract: true`` holds no such form, it brings the one form of the action that the page does not show, such as the form of the record a create form made.
       With none or several of those the operation changes nothing and fires ``partial:error``.
   * - ``data-next-consented``
     - ``<template>``
     - The consent category whose grant reveals the inert body, written by ``{% #consented %}`` when the runtime decides consent, see :doc:`/content/topics/scripts/consent`.
   * - ``data-next-script``
     - ``<script>``
     - The name of a ``scripts.py`` script, written by the server on every script tag it renders, so the runtime never inserts the same script twice, see :doc:`/content/topics/scripts/declaring`.
   * - ``data-next-stream``
     - A container
     - Subscribe to a patch stream at the URL, over WebSocket when the server enables it and over SSE otherwise.
   * - ``data-next-busy``
     - Zone, boundary wrapper, layer opener, layer zone container
     - Written by the runtime while a request fills the element, and on the opener link during a layer open.
       ``aria-busy="true"`` stands beside it except on a zone a poll or a ``refresh`` reloads.
       The submit double-click guard is the mutation lock held per page on screen, action, and ``data-next-key`` or else ``data-next-record``, not this attribute.
   * - ``data-next-pending``
     - Action ``<form>``, its submit button
     - Written by the runtime while a submission is in flight, beside ``aria-busy="true"`` on the form, see :ref:`topics-forms-templates-submission-state`.
   * - ``data-next-dialog``
     - Runtime ``<dialog>``
     - Set by the runtime on every layer dialog, with the name of the layer as the value, such as ``layer:1``, and the styling hook for the modal shell.
       A value that starts with ``layer`` is reserved for the runtime, so a dialog the page writes itself carries the attribute empty.
   * - ``data-next-toasts``
     - A container in the page, or the runtime's own
     - The toast tray and the styling hook for the stack, found top layer down so a tray in the layout or in a modal receives every toast.
       Only a tray the runtime builds itself, on the first ``toast`` of a page that renders none, gets ``aria-live="polite"``, so a hand-written tray carries its own live region.
   * - ``data-next-toast``
     - Runtime toast item
     - One toast, the value is the variant, the styling hook for a single notification.
       The text is set as ``textContent`` and never parsed as HTML, so a toast string cannot carry markup.

.. warning::

   ``data-next-validate`` carries no off switch, unlike the closed value sets of ``data-next-defer`` and ``data-next-merge``.
   Writing ``validate="off"`` on the tag turns inline validation on, because the rendered attribute is present either way.
   Omit the ``validate=`` parameter to leave inline validation off.

Lifecycle events
----------------

The runtime fires its events on the element, the document, and the ``Next.on`` bus.
Every ``partial:*`` event and every ``next:*`` runtime event fires on the document and the bus with the same payload, while ``ready`` and ``context-updated`` reach only the bus.
The ``next:mounted``, ``next:removed``, and ``next:morph-*`` node events fire on the element as a bubbling ``CustomEvent`` and never reach the bus.
See :ref:`ref-client` for every event and its payload.

``partial:error`` is a discriminated union on ``kind``, and each cause carries only its own fields, so a listener branches on ``kind`` before reading them.
Any kind may also carry ``zones``, the zones its request addressed.
An ``AbortError`` never reaches this event.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Kind
     - Cause
   * - ``{kind: "network", error, url?}``
     - A fetch reject, a response body whose read fails after the headers arrived, a header name the browser refuses, a stream the server refused by a ``204``, a ``4xx`` other than ``429``, or a ``next-end`` frame, whose code is the ``error``, a zone that still answers a non-envelope, or a background answer or a refused action that still leads to the same page, after the loop guard let one load through, or a target off the page's origin refused unsent.
       ``url`` is present only on a refused target.
   * - ``{kind: "timeout", url, error}``
     - An HTTP request that outlived its deadline and was aborted, so a mutation may have committed.
   * - ``{kind: "http", status, body}``
     - A 5xx, a mutating reply that is not an envelope, or a 4xx a GET got without an envelope, see `What a refusal does`_.
   * - ``{kind: "parse", body, error}``
     - A malformed JSON body, a JSON body that is not an envelope, or a body a parse hook rejects.
   * - ``{kind: "op", op, error, target?}``
     - A thrown or unknown verb mid-apply, where ``op`` names the verb and ``target`` is the human-readable address of the patch, present only when the op carried a recognised target.
   * - ``{kind: "asset", error, url?}``
     - A stylesheet that failed to load, a runtime of another release or a version mismatch surviving a reload, or a runtime chunk or a route table that failed to load.
       ``url`` is present only for a chunk and for the route table.
   * - ``{kind: "csrf", error, url?}``
     - A deferred CSRF token the runtime could not fetch, where ``url`` names the mutation that never left.
   * - ``{kind: "undelivered", url, reason}``
     - A mutation the WebSocket tunnel ran or may have run whose reply never reached the page, where ``reason`` is the refusal code, ``closed`` for a dropped socket, or ``timeout`` for a wait that ran out.
       The page re-reads its state rather than resending, and on ``http_only`` the runtime reloads it once the listeners ran, see :ref:`topics-realtime-tunnel`.
   * - ``{kind: "incomplete", boundaries}``
     - A streamed partial response that ended without filling some boundaries, whose ids ``boundaries`` lists.

.. _ref-partial-protocol-dev:

Client runtime
--------------

The runtime exposes ``window.Next`` once the bundle loads, and :doc:`/content/ref/client` records that surface in full, its members, its layer and stream objects, and how the bundle is shipped.
What belongs here is the part of the runtime that observes the protocol this page describes.

The runtime's dev mode follows Django ``DEBUG``.
Under the default ``auto`` script injection policy a full render seeds the ``$dev`` key of the init payload while ``DEBUG`` is on.
The runtime reads that key once at bootstrap, and every diagnostic this reference calls dev-only rides it.
In dev each applied patch shows up in the browser Performance panel as a ``next:apply:<label>`` measurement and prints the same span as a ``console.debug`` line.
The label is the zone the op addresses, read the way the verb itself reads it.
``refresh`` and ``layer.open`` read their top-level ``zone``, and every other verb reads ``target.zone``.
An op that names no zone that way is labelled by its verb.
A ``refresh`` of a zone the page does not have prints one ``console.debug`` line when the name starts to wait, so a misspelled name shows.
Dev also counts what the envelope boundary dropped, so a malformed op and a malformed asset each earn a console warning with the number dropped instead of vanishing.
An ``ops`` or ``assets`` value that is not an array is dropped whole and earns its own console warning naming the field, since the per-entry counts would otherwise report nothing wrong.
An asset whose insertion verb the envelope boundary cannot resolve is a ``console.debug`` skip naming its kind, because a kind with a custom renderer is a normal configuration rather than damage.
A production page carries no ``$dev`` key, so it carries neither the measurements nor any of the console lines.

Settings
--------

The partial subsystem reads ``PARTIAL_BACKENDS`` inside ``NEXT_FRAMEWORK``.
The list holds the protocol backends, and only the first entry is active.
The rest are ignored, multi-backend selection is not supported, and a list with more than one entry earns the :checkcode:`next.partial.W005` warning at ``manage.py check``.

.. code-block:: python
   :caption: the default

   [
       {
           "BACKEND": "next.partial.JsonPartialProtocolBackend",
           "OPTIONS": {
               "VERSION": None,
               "PUSH_WIZARD_STEPS": False,
               "SSE": {
                   "HEARTBEAT_SECONDS": 25,
                   "RETRY_MS": 3000,
               },
           },
       },
   ]

.. list-table::
   :header-rows: 1
   :widths: 30 16 54

   * - Key
     - Default
     - Meaning
   * - ``VERSION``
     - ``None``
     - The source of ``X-Next-Version``.
       The default derives it from ``NEXT_FRAMEWORK["ASSET_VERSION"]``, falls back to the hash of the staticfiles manifest when the active storage hashes its files, and resolves the stable string ``"0"`` when neither is there, which :checkcode:`next.partial.W006` reports on a deployment audit.
       The sentinel ``"manifest"`` skips the deploy stamp and demands the manifest, which is the requirement :checkcode:`next.partial.W003` enforces, and any other string pins a release tag of its own.
   * - ``PUSH_WIZARD_STEPS``
     - ``False``
     - The global default for pushing wizard steps to history.
       A wizard's ``Meta.push_steps`` overrides it per wizard, see :doc:`/content/topics/forms/wizard` for what Back does then.
   * - ``SSE.HEARTBEAT_SECONDS``
     - ``25``
     - The heartbeat period of a ``PatchEventStream`` with an async source and of every ``TopicStream``, ``None`` or a finite number of seconds above ``0``.
   * - ``SSE.RETRY_MS``
     - ``3000``
     - The ``retry`` value a stream opens with, the bound of the random pause a reader takes after the stream ends in order.
       ``None`` or an integer of milliseconds from ``0`` that is not a bool, where ``0`` leaves no pause.

``SSE`` itself is a dict or ``None``, and ``None`` in either option takes the default.
A wrong value raises :exc:`~django.core.exceptions.ImproperlyConfigured` at the first stream that reads it, and ``manage.py check`` reports it earlier as :checkcode:`next.partial.E021`.

See :doc:`/content/ref/settings` for every key inside ``NEXT_FRAMEWORK``.

See also
--------

.. seealso::

   :doc:`/content/topics/partial-rendering/reference` for the names most pages use.
   :doc:`/content/topics/partial-rendering/scenarios` for each verb, header, and attribute in the context of a task.
   :doc:`client` for the ``window.Next`` surface that applies every envelope.
   :doc:`/content/topics/partial-rendering/layers` for the modal narrative behind the layer verbs and attributes.
   :doc:`system-checks` for the zone and verb checks.
   :doc:`/content/topics/signals` for the partial subsystem signals.
