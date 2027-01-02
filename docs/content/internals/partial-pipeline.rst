.. _internals-partial-pipeline:

Partial pipeline
================

The partial pipeline compiles a zone out of a page template, routes a partial request to it, and turns an action outcome into a patch envelope, keeping a few memos between requests.

.. contents::
   :local:
   :depth: 2

Overview
--------

``next.partial`` answers the kinds of request below with the same envelope.
A zone request names one or more zones of a page and gets their re-rendered HTML back.
A form dispatch that happens to be partial gets the patches its outcome implies, which may morph a zone, morph the failed form alone, raise a toast, or drive a navigation.

Both paths build a ``Patches`` builder, turn it into an ``Envelope``, and hand that to the active protocol backend for serialisation.
The page view in ``next.views`` sits above ``next.partial`` and calls it directly.
The form dispatcher never imports it and asks the backend's ``ResponseShaper``, which defaults to ``FormShaper`` from ``next.partial.shaping.shaper`` through the ``OPTIONS["SHAPER"]`` dotted path.

Pipeline
--------

.. mermaid::

   flowchart TB
       Request[HTTP request] --> Intent[partial_intent parses headers]
       Intent --> View{intent.zones}
       View -- empty --> Full[Full page render]
       View -- names --> Dynamic{dynamic body}
       Dynamic -- yes --> Bad400[400 zone in dynamic body]
       Dynamic -- no --> Version{version asserted}
       Version -- mismatch on GET --> Conflict[409 empty body]
       Version -- match or absent --> Zones[zones_of composed template]
       Zones --> Batch[Drop undeclared names]
       Batch -- all unknown --> Bad400
       Batch --> Reads[Reads of the batch bodies and wrapper options]
       Reads --> Ctx[build_render_context with the reads]
       Ctx --> Body[render_zone_body per zone]
       Body --> Builder[Patches builder]
       Builder --> Env[Envelope]
       Env --> Backend[Protocol backend serialize]
       Backend --> Patch[PatchResponse]

Modules
-------

``next.partial.headers``.
   The request header names, the ``PartialIntent`` value object, ``partial_intent``, ``is_partial_request``, ``in_layer``, and ``set_partial_vary``.
   ``partial_intent`` parses once and memoises the result on the request, and a request without the ``X-Next-Request`` switch shares one frozen empty intent rather than building a new one.
   ``VARY_HEADERS`` names the headers that change the body under one URL, the switch, the zone list, the merge mode, the asserted version, the boundary, the navigation, the declared layouts, and the prefetch, while the validate and request-id headers stay out because they never change what a shared cache could store.
   ``set_stream_vary`` adds ``Accept`` to a read that may answer a stream, a stream adds ``Accept`` and ``Accept-Encoding`` itself, and each of them joins its names through ``vary_on`` of ``next.utils``, see :ref:`topics-partial-rendering-reference-vary`.
   ``in_layer`` answers from the ``origin`` of the intent and marks a safe request with ``X-Next-Origin``, and the zone finish of the router marks it while the active-link pass is on, both through ``mark_vary`` of ``next.requests``, see :ref:`internals-request-lifecycle-vary`.

``next.partial.zone``.
   The ``{% zone %}`` tag, its ``ZoneOptions``, the ``ZoneNode`` that renders inline, and the ``ZonePartial`` that renders the body alone.
   ``ZoneOptions`` joins the wrapper attributes known at compile time once, and on each render ``attrs_for`` adds the ``data-next-poll`` of a ``poll=`` expression and ``close_for`` resolves the ``data-next-close`` of a ``close=`` value, both before the body and inside the boundaries around it.
   The ``data-next-close`` joins the wrapper only once the body rendered, so the error UI of a boundary that contained a failure never closes a layer.
   The template analyses read ``declared_attrs``, which writes both attributes empty, and ``ZoneOptions.reads`` holds the names the two expressions read.
   ``ZonePartial`` keeps no per-render state and renders its body under a render-context state owned by the page template, binding that template to the context when none is bound, which is what lets one zone body render outside the page render it was compiled in and keeps a ``DEBUG`` traceback pointing at the real source.
   Only a render with no page template binds the ``ZonePartial`` itself, whose ``get_exception_info`` answers no debug info.
   ``ZoneNode.render`` always renders the body inline inside the addressable marker element, and a ``reload="loading"`` zone follows it with its ``loading.<zone>.djx`` in a ``<template data-next-loading>`` stash, once per zone and response.
   A ``reload="loading"`` zone body renders inside a ``stashing`` block of ``next.boundaries.stash``, so each ``defer="inline"`` component inside stashes its ``loading.djx`` under its boundary key once.
   ``next.pages.skeletons`` finds the skeleton file beside the page body or the layout that declares the zone, with the walk held until the page registry reloads and repeated on every render while template edits are watched.

``next.partial.registry``.
   Unrelated records behind one address, ``ops`` for the patch verbs and ``zones`` for the zones of a compiled template.

``next.partial.render``.
   ``render_zone`` and the ``ZoneRenderResult`` it returns, which carries the wrapped HTML per zone, the bare body per zone, and the collector the bodies registered assets on.
   The wrapped and the bare forms exist because a morph addresses the wrapper and an append or prepend grafts the bare body, which would otherwise nest a second wrapper inside the live one.
   ``batch_reads`` returns what a batch of zones reads, which picks the context callables the render runs and which the :checkcode:`next.partial.W008` check reads as well.

``next.partial.view``.
   ``zone_response``, the branch the page view takes when the intent names zones, together with the 400 and 409 short-circuits.

``next.partial.intercept``.
   ``pick_intercept`` and ``served_page``, the static pick of the intercepting page that serves the zones a request names over a target, which renders nothing and asks no rule.
   ``intercept_refused`` sends ``intercept_access_denied``, and ``InterceptServing`` binds both to the ``served_page_slot`` port the form dispatch reads.

``next.partial.patches``.
   The ``Patches`` builder and the ``PatchResponse`` it serialises into.
   Every verb has a method of its own, ``morph``, ``replace``, ``inner``, ``append``, ``prepend``, ``remove``, ``refresh``, ``toast``, ``event``, ``layer_open``, ``layer_close``, ``push_url``, ``replace_url``, ``redirect``, ``context``, and ``meta``.
   The builder also has ``morph_zone``, ``morph_foreign_zone``, and ``morph_url``, which render before recording.
   Each asks the page it renders, the intercepting page that serves the zone included, before the render and raises ``ForeignPageNotAuthorizedError`` on a refusal.
   ``morph_zone`` and ``morph_foreign_zone`` render on a GET visit through ``admitted_visit`` of ``next.pages.grants``, and ``morph_url`` through ``render_visit`` of ``next.pages.visits``.
   It has ``add_asset`` for an asset the render did not collect and ``op`` for a registered project verb.
   Every method settles its arguments at the call, a text through ``text_of`` of ``next.utils`` and a value through ``plain`` of ``next.serializers``, so ``Patch`` and ``Envelope`` hold plain data alone.
   ``_wire_context`` reads the serializer of each key from ``contexts.published``, which builds the origin page context only for a keyless ``serialize=True`` provider.

``next.partial.envelope``.
   ``Patch``, ``Asset``, ``FormMeta``, and ``Envelope``, the value objects of the wire form.
   The module imports no request or rendering machinery, so an envelope can be built and serialised outside a request cycle, which is what the SSE path does.

``next.partial.keys``.
   The wire-key constants every area that writes a patch shares.
   The TypeScript runtime mirrors them, so a change here is a wire break that moves in lockstep with the client.

``next.partial.backends``.
   ``PartialProtocolBackend`` and the bundled ``JsonPartialProtocolBackend``, which decide the content type, the envelope serialisation, and the SSE frame format.

``next.partial.manager``.
   ``partial_backend_manager``, the single-backend façade over ``PARTIAL_BACKENDS``, and ``asset_version``, the memoised version every partial response stamps.

``next.partial.shaping``.
   The form-outcome half, split into ``outcomes`` for the routing of one ``ActionOutcome``, ``validate`` for a validate-only pass, ``scrub`` for trimming validation errors to the fields the pass asked for, ``targets`` for resolving the origin page, its zone, and the overrides a re-render needs, ``csrf`` for the rotation marker, and ``responses`` for the serialisation.

``next.partial.sse``.
   ``PatchEventStream``, the long-lived response that emits envelopes as ``next-patches`` events, see :doc:`/content/topics/partial-rendering/sse`.

``next.partial.shaping.shaper``.
   ``FormShaper``, the default ``ResponseShaper`` of every form backend.

``next.partial.errors``.
   The exceptions a caller that breaks a wire contract meets, from ``UnknownZoneError``, ``UnknownPatchOpError``, and ``PatchValueError`` to ``ForeignPageNotAuthorizedError`` and ``UnsafeHrefError``.

``next.partial.checks``.
   The checks package, split into ``backends``, ``forms``, ``intercepts``, ``more``, ``ops``, ``templates``, and ``zones``, with ``nodes`` holding the node walk the zone and form checks share.

``next.partial.codes``.
   The ``CheckCode`` constants of every identifier the area emits.

Where the view branches
-----------------------

There is no separate partial URL and no partial middleware.
A page is mounted under one view, built by ``unified_view`` in ``next.views.pages``, and that view decides per request.

A page whose body comes from files on disk takes the static branch, and a page with a ``render()`` function takes the resolving branch.
Both branches do the same thing at the end.
They read the intent through ``partial_intent``.
``route_request`` in ``next.views.kinds`` takes the ``RequestKind.ZONE`` the partial participant claims for a non-empty ``intent.zones``, whose serve point hands off to ``zone_response``, and anything else renders the full page and stamps the partial ``Vary`` headers on the way out.

Before either branch, the ``pick`` of the partial gate names the intercepting page that serves a safe zone read as ``PageCall.served``, so the admission asks the joined rule of that page in place of the rule of the target.
A refusal there carries the partial ``Vary`` headers and sends ``intercept_access_denied``.

The resolving branch resolves the page body next, so a ``render()`` that returns its own ``HttpResponse`` short-circuits before the partial branch is reached at all.
It also passes the ``dynamic`` flag through, because a body a ``render()`` produced per request has no compiled zone source to re-render, which is the 400 the zone branch answers with when no intercepting page serves the zones.

The form dispatcher branches at the same seam.
``FormActionBackend.shape_response`` asks the backend's ``shaper`` first, a class named by a dotted path rather than imported, which is why ``next.forms`` does not depend on ``next.partial``.

Rendering a zone
----------------

``render_zone`` takes the page path and the requested names and performs the steps below.

First it compiles the page, through ``page.composed_template_for``, which is the same composed template a full render uses, layout chain included.
Second it indexes the zones of that template with ``zones_of(template, page_path)``.
Third it reduces the requested names to the declared ones that may render on their own, deduplicated in request order.
A zone whose ``ZoneInfo.standalone`` is ``False``, one under a ``{% has_perm %}``, an ``{% if %}``, or a ``{% for %}``, or in the body of a component whose template reaches a ``{% has_perm %}``, is dropped as if it were undeclared.
An undeclared name is dropped, so one stale name in a batch never poisons the rest, and only a batch left with nothing declared raises ``UnknownZoneError``, which the view turns into a 400.
A list among the names then brings its ``ZoneInfo.links``, the zones its ``{% more %}`` tags make, unless the request asks for rows to merge.
``ZoneRenderResult.links`` maps each of them to its list, and ``Patches.morph_result`` writes that list into the target of the ``morph``.

Fourth it builds the render context for the batch from what the batch reads.
``batch_reads`` walks the body of each zone through ``next.reads``, the zones nested in it included, and adds the names the ``poll=`` and ``close=`` expressions of each wrapper read and the names the ``error.djx`` of each page boundary around the zone reads, since a failure in the zone shows that file.
It returns the files the walk read with their modification stamps, and under ``DEBUG`` the kept reads of a batch are walked again once one of those files changes.
A node whose reads the walk cannot follow makes the result read every name, and the batch then runs every callable of the page.
Otherwise the keys become a ``ContextReads``, joined by the keys the metadata callables read when an intercept serves the batch and less the keys ``morph_zone`` passes as overrides, and ``build_render_context`` or ``guarded_context`` receives them as ``reads=``.
The context registry turns the keys into steps through ``select`` of ``next.pages.graph``, the guard steps and the steps a ``DObject`` row reads as its parent, every ``serialize=True`` step, and for each read key the steps that may write its final value, with the closure of what they read.
``render_zone`` asks ``intercepts.rule_for(page_path)`` of ``next.intercept`` whether the page is an intercepting page, and each zone of such a page carries its skeleton.
The graph of an intercepting page holds the steps of its target and of the ancestors of the target with their ``serialize=True`` flag dropped, see :ref:`topics-context-intercepts`.
The dependency cache a caller passes as ``dep_cache`` holds the rows the admission loaded, so the render reads them instead of querying again.
The writers of a key are its keyed steps, a keyless step of the page after them that its own keyed steps do not shield from the key, and every keyless step when no keyed step provides the key.
A key the render sets after every step, the request, the metadata, the dependency cache, the js-context, and the names the configured Django context processors always write, pulls in no step, while a URL kwarg or a template path still does, since a keyless step may override it.
``csrf_token`` pulls in its keyed steps alone, since the bottom layer of every context answers the name.
``next.pages`` sees keys alone and no zone, so the page layer stays below the protocol, see :ref:`topics-context-zone-render` for the rule an application reads.

Under ``DEBUG`` or ``STRICT_LOADING`` the context the zones render against is a ``dict`` whose ``in`` test raises ``UndeclaredReadError`` for a key of a step the selection left out.
Django looks a template variable up through ``in`` on each dict of the context, so a node that reads more than it declares fails at the first such lookup.

Fifth it renders each zone body through ``render_zone_body``, which returns the bare body and the wrapped element, and it seeds a fresh ``AssetCollector`` so the co-located assets the bodies pull in ride back in the envelope.

Each zone body is timed on its own, the context build left out, and only when something listens to ``zone_rendered``, so a production render with no receiver pays no clock reads.

Registries
----------

The registries in ``next.partial.registry`` have nothing in common but their address.

``zones`` is a read-through index rather than a registration point.
``zones_of`` walks a compiled template once for its ``ZoneNode`` instances, builds a ``ZoneInfo`` per name, and memoises the mapping in a ``WeakKeyDictionary`` keyed on the template object.
The page path anchors the component lookups of ``next.partial.guards``, the analysis :checkcode:`next.partial.E011` and :checkcode:`next.partial.E004` read as well, which sets ``standalone`` on each ``ZoneInfo``.
A zone under a ``{% has_perm %}``, an ``{% if %}``, a ``{% for %}``, or a block tag the analysis cannot read, or in the body of a component that decides what it shows, gets ``standalone=False``, and ``render_zone`` treats it as undeclared for every request.
The entry keeps the files that analysis read with their modification times, so with ``DEBUG`` on an edit to one of them recomputes ``standalone`` on the next read.
A recompiled page is a different object, so it gets a fresh entry and the old one is collected with the template it belonged to.
The first read of a template announces each zone through ``zone_registered``, which is why the signal fires on a render rather than at startup.

``ops`` is an ordinary registry.
``BUILTIN_OPS`` is the frozen set of verbs the client already understands, and ``PatchOpRegistry`` records the ones a project adds through ``register_patch_op``.
Membership is what ``Patches.op`` consults, and the recorded names are what :checkcode:`next.partial.E010` reads.
``register`` raises ``BuiltinPatchOpError`` for a built-in verb before anything is recorded or announced.
The registry carries a ``version`` drawn from the process-wide ``SERIALS`` source on each new name.

Caches
------

The memos below sit on the partial path, each with its own lifetime.

The zone index is per compiled template and weakly held, so it lives exactly as long as the template does.

The reads of a batch are a ``PageCache`` keyed on the compiled template and the zone names, and the selection of steps is a ``PageCache`` of the context registry keyed on the page path and the keys, kept while the context graph of the page stays the same object.
A warm zone render therefore walks no template to choose its callables.

The composed page template itself is memoised by ``next.pages``, and the composition is re-read from disk only under ``DEBUG``, see :doc:`page-discovery`.
A zone render therefore costs no template compile on a warm process.

``asset_version`` is a process-wide ``memo(SETTINGS)`` of ``next.caches``.
Every partial response stamps it, and the resolution reads the pinned ``VERSION``, then ``ASSET_VERSION``, then the manifest branch, which reads the storage's ``manifest_hash`` and hashes the staticfiles path mapping only when the storage records none, so it resolves once per configuration rather than once per request.
It is cleared on any settings change, because the storage behind the manifest hash is configured on the Django half of the settings.

The partial intent is memoised on the request object, so the page view, the dispatcher, and a template tag all read one parse.

The checks add the composed-pages memo in ``next.pages.checks.composed``, a ``RunMemo`` that keeps one compile per page for a whole check run and is dropped by ``forget_run_memos`` and by ``reset_framework``.

Signals
-------

``zone_registered`` fires the first time a compiled template is indexed, once per zone, with the template, the name, and the reload option.
``zone_rendered`` fires once per rendered zone of a batch, with the page path, the request, and the duration.
``patch_op_registered`` fires on every ``register_patch_op`` call that succeeds, including one that names a verb already on record.
``sse_stream_opened`` and ``sse_stream_closed`` bracket a patch stream, the second carrying the duration and the number of envelopes sent.
``partial_backend_loaded`` fires when the protocol backend is built from settings.

``field_validated`` fires once per validate-only pass, with the action, the field names the pass checked, and the error count.
``intercept_access_denied`` fires when the joined rule of an intercepting page refuses a zone GET over its target or a form or action POST it serves, with the served page, the target page, the status, and the reason, beside the ``page_access_denied`` of ``next.pages`` that every refused entry of a page sends once.
A refusal by the rule of the target on such a request reports as a refusal of the intercepting page, since the joined rule holds the rule of the target.
``sse_stream_opened``, ``sse_stream_closed``, ``field_validated``, and ``intercept_access_denied`` are sent robustly, and a raising receiver of any other partial signal breaks the operation that emitted it.

Extension points
----------------

- Subclass ``PartialProtocolBackend`` to replace the wire format, and name it in ``PARTIAL_BACKENDS``.
- Call ``register_patch_op`` to add a verb, then emit it through ``Patches.op`` and teach the client runtime to apply it.
- Build a ``Patches`` in a page ``render()`` or an action handler and return its ``response()`` to author patches by hand.
- Return a ``PatchEventStream`` from a ``render()`` to push envelopes rather than answer a request.
- Subscribe to ``zone_rendered`` for per-zone timing without touching the render path.

See also
--------

.. seealso::

   :doc:`/content/topics/partial-rendering/how-it-works` for the request path as a user reads it.
   :doc:`/content/ref/partial-protocol` for the headers, the verbs, and the status codes.
   :doc:`/content/ref/partial` for the public API.
   :doc:`request-lifecycle` for the surrounding request pipeline.
