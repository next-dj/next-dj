.. _ref-partial:

next.partial API reference
==========================

Module summary
--------------

``next.partial`` exposes the server side of partial rendering.
The surface covers the ``Patches`` builder that authors a patch envelope, the response and stream classes that carry it, and the zone-render and origin helpers.
It also covers the custom-verb registration hook and the protocol backend that serializes the wire format.
The wire protocol and the accepted values of the ``data-next-*`` attributes have their own page, see :doc:`partial-protocol`.
The browser half of the same protocol has its own page, see :doc:`client`.

One module graph sits behind the package facade, and the table below names the piece each concern lives in.

.. list-table::
   :header-rows: 1
   :widths: 22 78

   * - Module
     - Concern
   * - ``backends``
     - The ``PartialProtocolBackend`` contract and the shipped ``JsonPartialProtocolBackend``.
   * - ``checks``
     - The startup validation of zone placement, intercept zones, context bindings, custom verbs, repeated forms, infinite lists, and backend configuration.
       A package whose submodules re-export through the package address.
   * - ``codes``
     - The ``CheckCode`` constants of the area.
   * - ``envelope``
     - The frozen value objects of the wire contract, ``Envelope``, ``Patch``, ``Asset``, and ``FormMeta``, and their wire forms.
   * - ``errors``
     - Every exception the builder and the zone branch raise when a caller breaks a wire contract.
   * - ``guards``
     - The zones a standalone render refuses, read once for checks and the registry.
   * - ``headers``
     - The request and response header names, ``PartialIntent`` parsing, ``in_layer``, ``MergeMode``, and the ``Vary`` stamping.
   * - ``hrefs``
     - The rules an href passes before a patch or a layer takes it as this site's.
   * - ``intercept``
     - The selection of the intercept page that serves a zone request over its target, the ``served_page_slot`` binding the form dispatch reads, and ``intercept_refused``.
   * - ``keys``
     - The wire keys of the patch protocol, the one module the TypeScript runtime mirrors.
   * - ``layers``
     - The loading UI a page carries for each layer zone its links open.
   * - ``lifecycle``
     - The part the partial protocol takes in the page view lifecycle.
   * - ``manager``
     - The protocol-backend manager and the resolution of the asset version.
   * - ``manifest``
     - The startup wiring of the area, its layer pass and its lifecycle participant.
   * - ``more``
     - The ``{% more %}`` tag, its ``MoreMode`` and ``UrlMode`` values, and the ``next_page`` and ``previous_page`` filters that adapt a Django ``Page`` to it.
   * - ``paging``
     - The pagers of a ``{% more %}`` list, ``NumberPager`` and ``KeysetPager`` on the ``Pager`` contract, the ``WindowPlan`` a pager returns, the ``Window`` that plan builds, and the ``Paging`` a context callable receives.
   * - ``patches``
     - The request-bound ``Patches`` builder and the ``PatchResponse`` it finalises.
   * - ``registry``
     - The patch verbs and the zones of a compiled page template.
       A package holding unrelated records, the verbs in its ``ops`` submodule and the zones in its ``zones`` submodule, both re-exporting through the package address.
   * - ``release``
     - The asset version and wire protocol every runtime page asserts, as a page script provider.
   * - ``render``
     - Standalone zone rendering over the zone-scoped context of the batch, behind ``render_zone``.
   * - ``shaping``
     - The pipeline that turns a form action outcome into an envelope, split across submodules behind the package address.
       ``shape_partial`` and ``FormShaper``, the default ``ResponseShaper`` a form backend answers partial requests through, which lives in ``shaping.shaper``, are its entries on the curated ``next.partial`` surface.
   * - ``signals``
     - The signals the subsystem emits.
   * - ``sse``
     - The ``PatchEventStream`` bridge over the page render escape hatch.
   * - ``stream``
     - ``StreamMeta``, the ``StreamPosition`` and ``TopicPosition`` Protocols, and the ``hello``, ``skip``, ``end``, and ``retry`` control frames of a streamed response.
   * - ``view``
     - The zone branch of the unified page view and its status short-circuits.
   * - ``zone``
     - The ``{% zone %}`` tag, its node, and the standalone zone-body renderable.

API tiers
---------

The surface splits into tiers that describe the intended audience for each name.
The lists below are representative.
The autodoc blocks under `Public API`_ cover the Stable and Advanced tiers and part of the framework machinery, and a machinery name without an entry of its own is listed here only.
The ``signals`` and ``checks`` submodules are documented on the pages `Signals`_ and `System checks`_ point at.

Stable.
   ``Patches``, ``PatchResponse``, ``PatchEventStream``, ``render_zone``, ``ZoneRenderResult``, ``zone_requested``, ``is_partial_request``, ``in_layer``, ``partial_intent``, ``register_patch_op``, ``UnknownZoneError``, ``ForeignPageNotAuthorizedError``, ``LayerHrefWithoutZoneError``, ``OriginUnavailableError``, ``PatchValueError``, and ``UndeclaredReadError``.
   ``Envelope``, ``Patch``, ``Asset``, and ``FormMeta`` are the frozen value objects of the wire contract.
   ``NumberPager``, ``KeysetPager``, ``Paging``, and ``Window`` page a ``{% more %}`` list from a context callable.
   Import all of these from ``next.partial``.
   Use them in page modules, action handlers, and stream sources.

Advanced.
   ``shape_partial``, ``FormShaper``, ``PartialProtocolBackend``, ``JsonPartialProtocolBackend``, and ``StreamMeta`` are imported from ``next.partial``.
   ``Pager``, ``WindowPlan``, and ``PagedRows`` are the contract of a pager of another scheme.
   ``DedupeMode``, the ``"key"`` or ``"id"`` literal that the ``dedupe=`` argument of ``append`` and ``prepend`` takes, lives in ``next.partial.patches``.
   ``ZoneInfo`` and ``zones_of`` live in ``next.partial.registry``.
   The stream control frames and position Protocols live in ``next.partial.stream``.
   The custom-verb exceptions live in ``next.partial.errors``.

   The ``signals`` submodule carries the partial telemetry.
   The ``checks`` submodule carries the startup validation, which a project reads rather than calls.
   Use these when writing a custom protocol backend, a wire-format plugin, or telemetry.

Framework machinery.
   ``REQUEST_ID`` is the ``X-Next-Request-Id`` header name and lives in ``next.partial.headers``.
   ``PartialIntent`` and ``MergeMode`` live in ``next.partial.headers``.
   ``VARY_HEADERS`` is the tuple of request headers a partial-capable URL negotiates on, and ``set_partial_vary(response)`` stamps it, both in ``next.partial.headers``.
   A response ``render()`` returns gets the set only when it is an ``HttpResponse`` with a 2xx or a 304 status, so any other one calls ``set_partial_vary`` when the same URL also answers partial requests.

   ``ActionRef``, ``shape_validate``, and ``drain_messages`` live in ``next.partial.shaping``.
   ``served_target(request, page_path)`` of ``next.partial.shaping.targets`` returns the page serving the zones of a form POST over its origin page, the intercepting page the request names a zone of or the origin page itself, and asks no rule, since the dispatch admitted that page before the handler ran.
   ``pick_intercept``, ``served_page``, ``intercept_refused``, and ``InterceptServing`` live in ``next.partial.intercept``.
   ``PatchOpRegistry``, the ``patch_op_registry`` instance, and ``BUILTIN_OPS`` live in ``next.partial.registry``.
   The wire keys of the patch protocol, ``TARGET_ATTR`` and ``KEY_ATTR`` among them, live in ``next.partial.keys``, which is the one module the TypeScript runtime mirrors.

Internal hooks.
   Underscore-prefixed helpers inside the submodules are implementation details.
   ``next.partial.__all__`` is the source of truth for the curated package surface and exports no underscore names.

Public API
----------

Detecting a partial request
~~~~~~~~~~~~~~~~~~~~~~~~~~~

``is_partial_request`` returns ``True`` when the request carries the ``X-Next-Request`` switch, the test a ``render`` escape hatch reads before shaping a patch response.
``partial_intent`` parses and memoises the ``X-Next-*`` headers into a ``PartialIntent``.
``in_layer`` answers whether the request came from inside a layer, see `Telling a layer from a page`_, and ``next.forms.return_path`` reads the host page a mutation inside a layer names in ``X-Next-Origin``, see :ref:`partial-layer-submissions`.
``zone_requested`` answers whether the intent names a given zone, the in-body guard a context provider reads to do work only for a request that re-renders that zone.
A zone GET runs only the context callables its zones read, while a full render runs every one, see :ref:`topics-context-zone-render`.

``set_partial_vary`` in ``next.partial.headers`` stamps the ``VARY_HEADERS`` tuple on a response that a ``render()`` escape hatch builds itself.

.. autofunction:: next.partial.is_partial_request

.. autofunction:: next.partial.partial_intent

.. autofunction:: next.partial.zone_requested

.. autoclass:: next.partial.headers.PartialIntent
   :members:

.. autoclass:: next.partial.headers.MergeMode
   :members:

.. autofunction:: next.partial.headers.set_partial_vary

.. autodata:: next.partial.headers.VARY_HEADERS

.. _ref-partial-in-layer:

Telling a layer from a page
~~~~~~~~~~~~~~~~~~~~~~~~~~~

``in_layer(request)`` returns ``True`` when the request was sent from inside a layer, so one handler serves the layer and the standalone page.
It takes the :class:`~django.http.HttpRequest`, raises nothing, and holds for a form, an inline validation, the fetch of the layer body, a poll, a batch, a deferred component, and a script request whose ``from`` sits in the layer.
It is ``False`` for a document, a navigation of the client router, a form outside every layer, a request without the runtime, and any request to a page outside the protocol, see :ref:`ref-pages-protocol`.
It is ``False`` inside a layer too for the connection of a ``data-next-stream`` container, over SSE and WebSocket alike, and for a script request without ``from``.
The render that follows an action answers as the POST does.

.. code-block:: python
   :caption: people/pages/people/page.py

   from django.http import HttpRequest, HttpResponse
   from django.shortcuts import get_object_or_404, redirect
   from people.models import Person

   from next import action
   from next.partial import Patches, in_layer

   @action("pick_person")
   def pick_person(request: HttpRequest) -> HttpResponse:
       """Hand the person to the layer that asks, or open the page of the person."""
       person = get_object_or_404(Person, pk=request.POST["person"])
       if in_layer(request):
           return Patches(request).layer_close(result={"id": person.pk}).response()
       return redirect(f"/people/{person.pk}/")

The function reads whether ``X-Next-Origin`` is there, which a client may send at will, so it decides the shape of an answer and never access.
The page the header names is read by ``next.forms.return_path`` on a POST.

On a safe request the answer depends on that header, so the call adds ``X-Next-Origin`` to the ``Vary`` of the response.
Every answer of a page carries it, a document, a stream, a zone, a navigation, a boundary reload, and a refusal.
The header is missing in the cases below.

- A view of the project that is no page, and a middleware that answers by itself or asks once the page has answered, add it with :func:`~django.utils.cache.patch_vary_headers`.
- An exception Django answers, such as a raised ``Http404``, carries no ``Vary`` of the page.
- A deferred component that asks after the headers of a stream were sent cannot add to them, so the page asks ahead of the stream.
- A page outside the protocol gets ``False`` for every request and needs none.

.. autofunction:: next.partial.in_layer

Building patches
~~~~~~~~~~~~~~~~

``Patches`` is the request-bound builder.
Each method records one operation and returns ``self`` for chaining, and ``response`` finalises a ``PatchResponse`` or falls back to a redirect when the runtime is absent.
The fallback 303 goes to ``fallback`` when the call passes one, else to the target of the last queued ``redirect``, else to the origin page.
The fallback 303 adds every queued ``toast`` to :doc:`django.contrib.messages <django:ref/contrib/messages>` first, with ``info``, ``success``, ``warning``, and ``error`` mapped to the message level of the same name and any other variant to ``INFO``.
A request without the ``MessageMiddleware`` gets the 303 alone, see :ref:`partial-toasts-without-runtime`.
``Envelope``, ``Patch``, ``Asset``, and ``FormMeta`` are the frozen value objects the builder assembles, surfaced for a custom backend that serializes the wire format itself.
``morph``, ``replace``, ``inner``, ``append``, and ``prepend`` take the markup as an ``html`` string.

.. warning::

   The builder inserts ``html`` into the DOM as given and never escapes it.
   A caller escapes untrusted text before it reaches ``html``, or renders the markup through a template that escapes.

``add_asset(kind, url, *, inline=None)`` is the route by which a handler authors an asset reference of its own into the manifest, and the ``url`` it takes passes the same name resolution a full render performs, so a logical name a backend maps to a build output answers alike on both paths, see :doc:`/content/topics/assets/name-resolution`.

.. autoclass:: next.partial.Patches
   :members:

.. autoclass:: next.partial.PatchResponse
   :members:

.. autoclass:: next.partial.Envelope
   :members:

.. autoclass:: next.partial.Patch
   :members:

.. autoclass:: next.partial.Asset
   :members:

.. autoclass:: next.partial.FormMeta
   :members:

.. _ref-partial-reading:

The time of a reply
~~~~~~~~~~~~~~~~~~~

``Patches.reading()`` notes the time the reply of an action begins to read what it shows.
The envelope carries it as ``rendered``, and the runtime orders two crossed replies by it, see :ref:`topics-partial-rendering-zones-replies`.
The builder calls it as a zone render starts and with the first operation that writes markup, and only the first call counts.
A handler that runs slow queries before it builds the markup calls it ahead of them, so the time is not younger than the data.
On a ``GET`` or a ``HEAD`` and without a request it does nothing.

.. code-block:: python
   :caption: notes/pages/notes/page.py

   from django.http import HttpRequest, HttpResponse
   from django.utils.html import format_html
   from notes.models import Note

   from next import action
   from next.partial import Patches

   @action("recount")
   def recount(request: HttpRequest) -> HttpResponse:
       patches = Patches(request).reading()
       total = Note.objects.count()
       badge = format_html('<b id="total">{}</b>', total)
       return patches.replace({"css": "#total"}, badge).response()

.. _ref-partial-values:

Accepted arguments
~~~~~~~~~~~~~~~~~~

The methods of ``Patches`` settle the arguments below at the call and record plain data.
``head``, ``navigation``, ``replace_context``, ``set_csrf``, and ``set_form`` serve the framework, which passes them values that are plain already.
A lazy string becomes text in the language active at that moment, and a later change of a list or a dict never reaches the client.

.. list-table::
   :header-rows: 1
   :widths: 15 45 40

   * - Kind
     - Arguments
     - Accepts
   * - Text
     - The ``text`` and ``variant`` of ``toast``, the ``text`` of ``title``, the ``name`` of ``event`` and ``op``, ``dismiss``, zone names, form uids, ``html``, ``dedupe``, ``history``, the ``kind`` and ``inline`` of ``add_asset``, and the ``version`` and ``echo_of`` of the builder.
     - A string or a lazy string.
   * - URL
     - ``href``, the ``url`` of ``add_asset``, a ``page`` named by its URL, and ``fallback``.
     - A string or a lazy string, such as one from ``page_reverse_lazy``.
   * - Duration
     - The ``within`` of ``refresh``.
     - Text with a unit, such as ``"1s"``, ``"1.5s"``, or ``"500ms"``, from one millisecond up to one day, and ``None`` for no window.
       A number raises :class:`~next.errors.DurationError` as any other value does, since a script would read it as milliseconds.
   * - Value
     - The ``detail`` of ``event``, the ``result`` of ``layer_close``, the payload of ``op``, and the values of ``context`` and ``morph(zone=, context=)``.
     - What ``JSON_SERIALIZER`` writes, see :ref:`ref-serializers-values`.
   * - Target
     - The ``target`` mapping.
     - What the default serializer writes, whatever ``JSON_SERIALIZER`` names.

The ``detail`` of ``event`` is a mapping or a value the serializer writes as an object, and ``None`` sends an empty one.
``context`` writes a key through the ``serializer=`` its provider declares, so the key keeps the form of the page render.
``op`` takes its name by position only, so a payload may carry a field called ``name``.
``title`` decodes the HTML entities of a :func:`~django.utils.safestring.mark_safe` string and takes any other string as written.

Anything else in these arguments raises ``PatchValueError`` at the call, a ``ValueError`` with the argument in ``where`` and the cause in ``reason``.
Its subclass ``PatchArgumentError`` in ``next.partial.errors`` reports an argument of the wrong kind, such as a number passed to ``toast`` or a selector string passed as ``target``.
A text outside the choices of ``dedupe`` raises ``UnknownDedupeError``, and one outside those of ``history`` a plain ``ValueError``.

Custom verbs
~~~~~~~~~~~~

``register_patch_op`` registers a custom verb name on the server and earns the generic ``Patches.op`` channel, and the client supplies the handler through ``Next.partial.defineOp``.
See :doc:`/content/topics/partial-rendering/extending` for the end-to-end recipe.

.. autofunction:: next.partial.register_patch_op

.. autoclass:: next.partial.registry.PatchOpRegistry
   :members:

Zones
~~~~~

``render_zone`` renders one or more zones of a page standalone, returning a ``ZoneRenderResult`` that carries the wrapped HTML and the collected assets.
It builds the zone-scoped context a zone GET builds, the ``@context`` callables the requested zones read with the guard steps and the ``serialize=True`` callables, see :ref:`topics-context-zone-render`, and a ``morph_zone`` patch renders through the same call.
The keyword ``dep_cache`` passes the dependency cache of the request, so the render reads the rows its admission loaded, and without it the render uses the cache bound to the request.
A ``page_path`` the intercept table names as an intercepting page renders over the context of its target, see :ref:`topics-context-intercepts`, and each of its zones carries its skeleton.
``zones_of(template, page_path)`` returns the compiled zones of the composed template of a page as a mapping of ``ZoneInfo``, both reached through ``next.partial.registry``.
``ZoneInfo.standalone`` is ``True`` when the zone may render on its own and ``False`` for a zone under a ``{% has_perm %}``, an ``{% if %}``, or a ``{% for %}`` of the page, or in the body of a component that decides whether that part shows, and for a zone under a block tag from a module outside ``django.`` and ``next.``, whose body the analysis cannot read.
A zone that is not standalone counts as undeclared for every request, see :ref:`topics-permissions-zones`.
``ZoneInfo.links`` names the zones the ``{% more %}`` tags of the page make for the zone, and a zone written by hand under such a name is no link.
``render_zone`` adds these links to a list it renders, unless the request asks for rows to merge, and ``ZoneRenderResult.links`` maps each link of the result to its list.
When a page boundary caught the failure of the list, a link outside that boundary is left out and stays on the page as it is.
The page path anchors the component lookups, and with ``DEBUG`` on an edit to a template the analysis read makes the next read analyse it again.

.. autofunction:: next.partial.render_zone

.. autoclass:: next.partial.ZoneRenderResult
   :members:

.. autoclass:: next.partial.registry.ZoneInfo
   :members:

.. autofunction:: next.partial.registry.zones_of

.. _ref-partial-infinite-lists:

Infinite lists
~~~~~~~~~~~~~~

A pager cuts the rows of a ``{% more %}`` list into the ``Window`` the query string of the request asks for.
It is a stateless module-level object, a ``NumberPager`` that pages by ``?page=N`` or a ``KeysetPager`` that pages by an opaque ``?cursor=<token>``.
A context callable takes ``Annotated[Paging, <pager>]`` and returns ``page.paginate(rows)`` or ``await page.apaginate(rows)``, and the template passes that ``Window`` to ``next=`` and ``previous=``.
Both pagers read one row past the window instead of counting, while ``count=True`` reads the total into ``Window.count`` with one more query, see :ref:`topics-partial-rendering-reference-more`.
``?<param>=<token>&_restore=<param>`` reaches back ``max_restore`` batches at most, an integer from ``1`` that both pagers take, ``10`` by default.
A ``NumberPager`` page past the last one renders no rows, counts the rows with one more query, and sets ``previous`` to the last page, so a stale ``?page=999`` leads back to the list, the way :meth:`~django.core.paginator.Paginator.get_page` falls back to the last page, without repeating rows a ``{% more %}`` list already holds.
A ``Window`` iterates, measures, indexes, and reverses its rows, and ``has_next()`` and ``has_previous()`` answer what a :class:`~django.core.paginator.Page` answers, so ``{% if rows.has_next %}`` reads the same in a template.
The ``{% more %}`` tag and its filters are listed in :doc:`template-tags`, and :doc:`/content/howto/page-a-list-by-cursor` walks through a keyset list, its token codec, and a pager of another scheme.

.. autoclass:: next.partial.Window
   :members:

``MoreMode`` and ``UrlMode`` of ``next.partial.more`` are the string choices of the ``{% more %}`` tag, ``mode=`` taking ``visible`` or ``manual`` and ``url=`` taking ``replace`` or ``push``, and each equals the string a template writes.

.. autoclass:: next.partial.more.MoreMode
   :no-special-members:

.. autoclass:: next.partial.more.UrlMode
   :no-special-members:

.. autoclass:: next.partial.Paging
   :members:

``Pager`` has one abstract method, ``plan(rows, request)``, which returns the ``WindowPlan`` of the window the request asks for.
A ``WindowPlan`` holds the bounded ``slices`` to read, the ``total`` to count when ``count=True`` asks for it, and the ``finish`` step that builds the ``Window`` from what was read, or answers the ``WindowPlan`` of one more read, which ``run`` and ``arun`` then carry out.
Planning reads nothing, so ``WindowPlan.run()`` and ``await WindowPlan.arun()`` share every decision, and ``window`` and ``awindow`` of ``Pager`` are the concrete methods that run the plan.
A pager of another scheme implements ``plan`` alone and is async-capable with no second code path, see :doc:`/content/howto/page-a-list-by-cursor`.

.. autoclass:: next.partial.Pager
   :members:

.. autoclass:: next.partial.WindowPlan
   :members:

.. autoclass:: next.partial.NumberPager
   :members:

.. autoclass:: next.partial.KeysetPager
   :members:

``next.partial.PagedRows`` is the type of the row source a pager takes, a queryset or a sequence, and a custom ``Pager`` annotates the ``rows`` of its ``plan`` with it.

``PagingProvider`` fills every ``Paging`` parameter at priority ``25``, ahead of the provider that matches a parameter name against the context, so a context value named like the parameter does not shadow the annotation.
A ``Paging`` annotation that names no pager, or more than one, raises ``TypeError`` when the callable is first resolved.

.. autoclass:: next.partial.paging.PagingProvider
   :members:

Origin and authorization
~~~~~~~~~~~~~~~~~~~~~~~~

``next.forms.return_path(request)`` answers the page a POST returns its user to, the host a layer names in ``X-Next-Origin`` or else the form page, so a ``done`` step can hand the path to ``morph(zone=, page=)`` for a server out-of-band swap of a host zone.
The header is validated as sent, percent-encoded like the form origin, and ``morph`` decodes its path the way Django builds ``request.path`` only once split from the query, so an encoded ``?`` stays in its segment.
The return page never takes part in access.
The core reads the form page, ``next.forms.form_origin``, for every dispatch, re-render, and ``morph(zone=)``, see :doc:`/content/ref/forms`.
A render after an action runs on a GET visit, where ``return_path`` answers ``None``, so a handler reads the host before it hands it to ``morph``.

Shaping
~~~~~~~

``shape_partial`` turns a form action outcome into a patch envelope for a partial request.

.. autofunction:: next.partial.shape_partial

``FormShaper`` is the default ``ResponseShaper`` of every form backend, named by the ``OPTIONS["SHAPER"]`` entry of ``FORM_ACTION_BACKENDS``.
Its ``shape`` answers a partial request through ``shape_partial`` and a plain one with ``None``, so the backend serves the full page.
Its ``partial`` is true for a request the client runtime sent.
Its ``validating`` is true for a submission whose ``X-Next-Validate`` header names fields, and its ``validate`` answers that one with a form morph envelope.
A project that shapes form responses differently names its own class under ``OPTIONS["SHAPER"]``, and a subclass of ``FormShaper`` keeps the patch envelopes for what it does not change.
A custom backend that overrides ``shape_response`` without calling ``super().shape_response`` or ``self.shaper.shape`` serves a full page to a partial request, which the :checkcode:`next.partial.W002` check warns about.
See :doc:`forms` for the protocol and :doc:`settings` for the option.

.. autoclass:: next.partial.FormShaper
   :members:

SSE stream
~~~~~~~~~~

``PatchEventStream`` is a :class:`~django.http.StreamingHttpResponse` that serializes each ``Patches`` from a sync or async source as one ``next-patches`` event.
An async source requires ASGI and a sync source requires WSGI, and a mismatch raises :exc:`~django.core.exceptions.ImproperlyConfigured` when the response is built.
See :doc:`/content/topics/partial-rendering/sse` for the WSGI and ASGI contract.

.. autoclass:: next.partial.PatchEventStream
   :members:

Protocol backend
~~~~~~~~~~~~~~~~

``PartialProtocolBackend`` is the abstract root of the protocol family and names the patch wire format contract.
``JsonPartialProtocolBackend`` is the shipped implementation and the default first entry of ``PARTIAL_BACKENDS``.
Subclass the root and serialize a different envelope shape to support another wire format, or subclass the JSON backend to keep its serialization and change one part of it.

.. list-table:: The protocol-backend contract
   :header-rows: 1
   :widths: 34 16 50

   * - Member
     - Kind
     - Role
   * - ``content_type``
     - Attribute
     - The MIME type stamped on every patch response, which the client keys its parse hook on.
   * - ``serialize_envelope(envelope)``
     - Abstract
     - The HTTP response body of one envelope.
   * - ``deserialize_envelope(body)``
     - Abstract
     - The inverse of ``serialize_envelope``, used by readers such as the test-client helper.
   * - ``stream_data(envelope, meta)``
     - Abstract
     - One topic frame with its ``StreamMeta``, either a JSON object or the codec's own text.
       A WebSocket ``patches`` frame carries it as ``data``, and a text value reaches the parse hook for ``content_type``.
   * - ``sse_stream_event(envelope, meta)``
     - Concrete
     - One ``next-patches`` frame built from ``stream_data``, an object as compact JSON and a text with one ``data:`` line per line.
   * - ``sse_hello(frame)``, ``sse_skip(frame)``, ``sse_end(frame)``
     - Concrete
     - The ``next-hello``, ``next-skip``, and ``next-end`` control frames, compact JSON in a fixed schema.
   * - ``options``
     - Property
     - The ``OPTIONS`` mapping of the ``PARTIAL_BACKENDS`` entry.

``JsonPartialProtocolBackend.stream_data`` merges the ``StreamMeta`` keys into the JSON envelope and returns that object, or the same frame as JSON text once a subclass sets its own ``content_type``.
A backend with another format overrides ``stream_data`` to carry ``meta`` in its own encoding, or the client loses gap detection and topic listeners.
A subclass of ``JsonPartialProtocolBackend`` that changes part of the wire format overrides ``serialize_envelope``, ``deserialize_envelope``, and ``stream_data``.
An envelope holds plain data alone, so ``dumps`` and ``loads`` of :doc:`serializers` write and read it.

The control frames are part of the protocol, not of the wire format.
The client parses ``next-hello``, ``next-skip``, and ``next-end`` as JSON in the schema :doc:`partial-protocol` lists, and WebSocket control frames bypass these hooks entirely, so a backend leaves these hooks alone.
``StreamPosition`` and ``TopicPosition`` are the Protocols a broker's own position type satisfies, and ``StreamHello``, ``StreamSkip``, ``StreamEnd``, and ``stream_hello`` build the control frames, all importable from ``next.partial.stream``.
``StreamRetry(delay)`` is the control frame that writes a ``retry:`` line, which the stream writes itself and no backend hook encodes.
``StreamControl`` of the same module is the base of the control frames, and a frame of that base does not count in ``envelopes_sent``.

.. autoclass:: next.partial.StreamMeta
   :members:

.. automodule:: next.partial.stream
   :members: StreamPosition, TopicPosition, StreamControl, StreamHello, StreamSkip, StreamEnd, StreamRetry, stream_hello

.. autoclass:: next.partial.PartialProtocolBackend
   :members:

.. autoclass:: next.partial.JsonPartialProtocolBackend
   :members:

Exceptions
~~~~~~~~~~

``UnknownZoneError``, ``ForeignPageNotAuthorizedError``, ``LayerHrefWithoutZoneError``, ``OriginUnavailableError``, ``PatchValueError``, and ``UndeclaredReadError`` are curated ``next.partial`` exceptions.
``UnknownZoneError`` is raised when a partial request names a zone the template does not declare, or one that may not render on its own, as ``ZoneInfo.standalone`` above describes, under an ``{% if %}``, a ``{% for %}``, or a ``{% has_perm %}`` of the composed page, or in the body of a component that decides whether that part shows, surfacing as a 400 before any render.
A server-side render of such a zone, ``Patches.morph_zone`` included, raises it as well.
``Patches.morph_foreign_zone`` raises it for a zone only an intercepting route serves, while ``morph_zone`` on a zone request renders that zone over the intercept page that serves the request, and a zone that page does not serve over the origin page.
``ForeignPageNotAuthorizedError`` is raised when a zone morph names a page that denies the request, whether the handler named that page itself or ``morph_zone`` took it from the posted origin, so a zone never travels in a response the page would have denied.
A refused intercepting route raises it from ``morph_zone`` too, its joined rule and guard steps asked against a GET visit of the posted origin, as the form dispatch asks them, and ``morph_url`` raises it when the page its URL routes to refuses the visit.
It is a ``PermissionDenied``, so the form and action path answers it with a 403.
``meta()`` raises it too when the fold runs an inherited metadata callable of an origin page that denies the request.
``LayerHrefWithoutZoneError`` is raised when a layer seeds an ``href`` but names no ``zone=`` to load it into, so the builder refuses the layer instead of opening an empty one on the client.
``OriginUnavailableError`` is raised when a builder operation needs a page origin but the request has none, as with ``Patches(None)`` or a GET stream request.
Use ``refresh`` or ``event`` for stream and background messages, see :ref:`topics-realtime-window` for the ``within`` of a ``refresh`` that comes in a burst.
Its subclass ``RelativeHrefError`` in ``next.partial.errors`` is raised when ``push_url``, ``replace_url``, ``morph_url``, ``layer_open``, or ``redirect`` takes a relative href on a request other than GET or HEAD that posts no origin page.
A POST resolves a relative href against the page the form was rendered on, and a GET resolves it against the request URL.
``PatchValueError`` is raised when a ``Patches`` method is given an argument the envelope cannot carry, see :ref:`ref-partial-values`.
A ``within`` outside its notation raises :class:`~next.errors.DurationError` instead.
``UndeclaredReadError`` is raised under ``DEBUG`` or ``NEXT_FRAMEWORK["STRICT_LOADING"]`` when a zone render reads a key whose context callable the render left out, because a node of the zone reads more than its class declares.
It carries the ``key``, the ``zones`` of the render, and the ``step``, the name of the callable that provides the key, see :ref:`topics-context-zone-render`.

The remaining exceptions are rarely caught and stay out of the curated surface.
They guard the custom-verb contract, the event-name, context-key, and dedupe vocabularies, and the foreign-page and href rules, and live in ``next.partial.errors``.

.. autoexception:: next.partial.UnknownZoneError
   :members:

.. autoexception:: next.partial.ForeignPageNotAuthorizedError
   :members:

.. autoexception:: next.partial.LayerHrefWithoutZoneError
   :members:

.. autoexception:: next.partial.OriginUnavailableError
   :members:

.. autoexception:: next.partial.PatchValueError
   :members:

.. autoexception:: next.partial.UndeclaredReadError
   :members:

.. autoexception:: next.partial.errors.PatchArgumentError
   :members:

.. autoexception:: next.partial.errors.UnknownPatchOpError
   :members:

.. autoexception:: next.partial.errors.BuiltinPatchOpError
   :members:

.. autoexception:: next.partial.errors.ReservedPatchKeyError
   :members:

.. autoexception:: next.partial.errors.UnknownContextNameError
   :members:

.. autoexception:: next.partial.errors.ReservedContextKeyError
   :members:

.. autoexception:: next.partial.errors.ReservedEventNameError
   :members:

.. autoexception:: next.partial.errors.DynamicForeignPageError
   :members:

.. autoexception:: next.partial.errors.UnknownDedupeError
   :members:

.. autoexception:: next.partial.errors.CrossSiteHrefError
   :members:

.. autoexception:: next.partial.errors.UnsafeHrefError
   :members:

.. autoexception:: next.partial.errors.RelativeHrefError
   :members:

Signals
-------

See :doc:`signals` and :doc:`/content/topics/signals` for the partial signals (``zone_registered``, ``zone_rendered``, ``patch_op_registered``, ``intercept_access_denied``, ``field_validated``, ``sse_stream_opened``, ``sse_stream_closed``, ``partial_backend_loaded``).

System checks
-------------

See :doc:`system-checks` for every ``next.partial`` check, from zone placement and pages outside the protocol to the backend configuration.

See also
--------

.. seealso::

   :doc:`/content/topics/partial-rendering/index` for the topic subtree.
   :doc:`partial-protocol` for the wire protocol and the attribute tables.
   :doc:`client` for the ``window.Next`` runtime that applies every envelope.
   :doc:`/content/topics/partial-rendering/extending` for custom verbs and server-pushed context.
   :doc:`settings` for ``PARTIAL_BACKENDS``.
   :repo:`search-catalog <tree/main/examples/search-catalog>` for a ``NumberPager`` with a ``{% more %}`` sentinel and :repo:`audit-forms <tree/main/examples/audit-forms>` for a ``KeysetPager``, see :doc:`/content/misc/examples`.
