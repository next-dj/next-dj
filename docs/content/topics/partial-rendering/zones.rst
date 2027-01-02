.. _topics-partial-rendering-zones:

Zones
=====

A page region that actions and polls address is a zone and is always inline.
Anything deferred, streamed or loaded later is a component with ``loading.djx``, or a page with ``loading.djx``.

A zone is an optimisation, and partial rendering works on pages with no zones at all.
The JSON examples on this page omit the empty ``assets`` and ``form`` keys, see :doc:`/content/ref/partial-protocol`.

.. contents::
   :local:
   :depth: 1

The default without a zone
--------------------------

The default shape of an invalid form submission is an extract-morph.
The server re-renders the whole origin page through the existing re-render path and sends it with ``extract: true``.
The client parses the document, trims out the failed form by its ``data-next-action`` uid, and morphs only that form into the live page.

Only the failed form changes on screen, so the neighbouring forms keep their typed input and the caret.
The cost is on the server, which renders the whole page to keep one form.

.. code-block:: json
   :caption: an extract-morph envelope

   {
     "version": "9f3c2e1b",
     "ops": [
       {"op": "morph", "target": {"form": "ab12cd34"}, "extract": true,
        "html": "<!doctype html>…the whole page…"}
     ],
     "form": {"uid": "ab12cd34", "valid": false, "errors": {"title": ["…"]}}
   }

The no-runtime cycle re-renders the full page on every invalid submission too, so the runtime adds the targeted DOM update at no extra render cost.

Adding a zone
-------------

Wrapping the form in a ``{% zone %}`` and naming it on the tag trades the full render for a single-zone render.

.. code-block:: jinja
   :caption: a zoned form

   {% zone "rename-board" %}
     {% form "rename_board_form" zone="rename-board" %}…{% endform %}
   {% endzone %}

The ``zone="rename-board"`` argument compiles to ``data-next-target`` on the ``<form>``.
The submission carries the zone name, and the server re-renders only that zone with the bound form in its context.
The envelope addresses the zone by name and the client morphs it in place.
A zone morph after an action renders on a GET visit of the posted origin, so a list filtered by the query string keeps its filter, see :ref:`topics-forms-validation-rerender-visit`.

.. code-block:: json
   :caption: a zone morph envelope

   {
     "version": "9f3c2e1b",
     "ops": [
       {"op": "morph", "target": {"zone": "rename-board"},
        "html": "<div data-next-zone=\"rename-board\">…the one form…</div>"}
     ],
     "form": {"uid": "ab12cd34", "valid": false, "errors": {"title": ["…"]}}
   }

A page with ``serialize=True`` providers adds a ``context`` op after the morph, see `The context patch`_.

The network payload shrinks from a page to a zone, and the server render shrinks with it.
Add a zone when the page is heavy or the response size matters.

Zone assets on a standalone render
----------------------------------

A standalone zone render collects the co-located assets its body registers, component widgets included.
The envelope carries them outward as an asset manifest, URL-form and inline alike.
The client loads only what the page does not already have.
It inserts the link-verb assets before the operations apply and the script and module verbs after.
Each asset executes once per page lifetime, see :doc:`co-located-js` for what that means for behaviour.

The verb comes from the renderer registered for the asset kind.
A kind registered with a custom renderer is skipped and reaches the browser only on a full render.
An inline body keeps that verb only when the kind wraps it in the element the runtime builds.
A body of a kind that wraps it differently, or not at all, also stays with the full render.
See :doc:`/content/topics/assets/asset-kinds` for the renderer that decides the verb, and :doc:`/content/topics/assets/index` for how the assets are discovered and bundled.

The context patch
~~~~~~~~~~~~~~~~~

The envelope of a zone ``GET`` also ships the values of the page's ``serialize=True`` context providers as a ``context`` patch, see :doc:`/content/topics/context`.
A ``morph(zone=)`` from a handler ships it the same way.
``Next.context`` therefore stays in step with the re-rendered zone.
``context=False`` keeps the morph alone, and a mapping merges its values over the zone's own.
The :doc:`extending` page covers both.
A zone declared inside the body of another renders as part of that body, so a standalone render of the outer zone also runs the context functions bound to the inner one.

Poll a zone on an interval
--------------------------

A zone polls itself when the tag carries a ``poll=`` interval.
The body renders inline on the first paint, and the runtime re-GETs the zone on the interval through the same zone request an action or a filter uses.

.. code-block:: jinja
   :caption: a polling zone

   {% zone "overview-totals" poll="5s" %}
     {% component "stat_card" label="Pages" value=totals.pages %}
   {% endzone %}

The interval follows the duration grammar of the framework.
A number counts seconds, as in ``poll=5``, and a string names its unit, ``"5s"``, ``"1.5s"`` or ``"1500ms"``.
A string without a unit, such as ``"3000"``, is refused.
A duration with a unit takes quotes, and an unquoted ``poll=5s`` raises ``TemplateSyntaxError`` instead of reading a variable named ``5s``.
The interval runs from one second up to one day.

A constant ``poll=`` is checked when the template compiles.
A constant outside the grammar or the bounds raises ``TemplateSyntaxError``, which ``manage.py check`` reports as :checkcode:`next.partial.E007`.

Any other value, a variable or a filter chain such as ``poll=job.poll_interval`` or ``poll=interval|default:"15s"``, resolves on every render of the zone, the full page and a zone render alike.
A value of ``None`` or ``""`` renders the wrapper without ``data-next-poll``, and the next tick drops the zone without a request.
A missing variable resolves to ``None`` as in any Django template, and ``|default:"15s"`` turns it into an interval.
A flag of the context turns into an interval through the ``yesno`` filter of :doc:`django:ref/templates/builtins`, as in ``poll=job.running|yesno:"5s,"``.
A true flag polls every five seconds, and ``False`` or ``None`` resolve to ``""``, which renders the zone without polling.
A resolved value outside the grammar or the bounds raises ``TemplateSyntaxError`` naming the zone and the value under ``DEBUG`` or ``NEXT_FRAMEWORK["STRICT_LOADING"]``.
Otherwise the zone renders without polling, and the ``next.partial.zone`` logger writes a warning, rate-limited per zone name and the template that declares it.

An interval from the context lets a zone stop polling once its work is done.

.. code-block:: python
   :caption: jobs/pages/export/page.py

   from django.http import HttpRequest, HttpResponse
   from jobs.models import ExportJob

   from next import action, context
   from next.partial import Patches

   @context("job")
   def job(request: HttpRequest) -> ExportJob | None:
       """Return the latest export of the visitor."""
       return ExportJob.objects.filter(owner=request.user).order_by("-created").first()


   @action("start_export")
   def start_export(request: HttpRequest) -> HttpResponse:
       """Start an export and show its progress, polling from the first answer."""
       ExportJob.start(owner=request.user)
       return Patches(request).morph_zone("progress").response()

.. code-block:: jinja
   :caption: jobs/pages/export/template.djx

   {% zone "progress" poll=job.poll_interval %}
     {% if job %}{{ job.percent }}%{% endif %}
   {% endzone %}

``ExportJob.poll_interval`` stands for a model property that returns ``"5s"`` while the job runs and ``None`` once it ends.
The first tick after the job ends answers a wrapper without ``data-next-poll``, and the polling stops.
The action morphs the zone with the interval of the running job, and the runtime starts polling the morphed wrapper without a reload.
A changed interval re-times the zone on the morph that carries it.
A polling zone inside a layer closes that layer once the job ends through ``close=``, see :ref:`topics-partial-rendering-layers-close-from-state`.

The wrapper carries ``data-next-poll`` with the milliseconds of that render, and the live element stays the source of truth across morphs.
A poll tick, ``Patches.morph_zone``, a ``refresh``, an action that re-renders the zone, and a navigation morph the zone wrapper, and only such a response changes the interval.
An ``append`` or ``prepend`` merge grafts the body alone and leaves the wrapper attributes as they are.

The names the expression reads count as reads of the zone, so a poll tick runs the context callable that publishes the interval, see :ref:`topics-context-zone-render`.
The expression resolves before the body and inside the boundaries around the zone, so an expression that raises renders the error UI of its boundary without ``data-next-poll``.
Under the error UI of a boundary that caught the page context, the expression does not resolve, so an expression poll stops there and the retry control renders the zone again.

Zones that share an interval batch into one zone request per owning page.
A tick leaves out a zone another GET is filling, and that zone is asked for again on the next tick.
A tick the server refuses leaves the page in place, and the polling goes on.
The ``409`` of another release is the exception and loads the page, see :ref:`ref-partial-protocol-refusals`.

A hidden tab holds no poll timers.
On its return to the foreground each zone refetches only when its own interval elapsed while hidden, and otherwise the countdown resumes with the remaining time.
A poll GET runs the context callables the polled zones read and leaves out a callable that feeds only another part of the page, see :ref:`topics-context-zone-render`.

The interval is a client timer, so a page without the runtime shows the body of the first paint and never refreshes it.
A polling zone is therefore an enhancement over what the page already renders rather than the only path to the value, and a page that has to stay fresh without JavaScript keeps a plain reload control beside the zone.

.. _topics-partial-rendering-zones-refresh:

Refreshing a zone
-----------------

A refresh tells the browser that a zone is stale, and the browser fetches the zone again with its own cookies.
It comes from ``Patches.refresh(zone=...)`` in an envelope or a topic message, from ``data-next-accepted`` on a layer link, from the resync of a stream, from a page Back restores, and from a script.

.. code-block:: javascript
   :caption: static/room/visitors.js

   Next.partial.refresh("visitors", { within: "1s" });

``within`` is optional and lets the refreshes that come in a burst share a GET, see :ref:`topics-realtime-window`.

- A refresh waits for the GET that is about to fill the zone, and one more GET follows, however many refreshes came meanwhile.
  It takes no zone from a filter, and the GET that follows asks for the address the filter left.
- A refresh of a list names the list alone, and the server sends its ``{% more %}`` links along, so the rows and the links agree.
- A refresh of a zone reaches no zone inside a ``data-next-keep`` node or a custom element in it, which takes a refresh of its own name.
  A refresh or a poll of both sends a GET for each.
- A refresh that gets no answer goes out again after a pause.
  A lost connection, a timeout, a ``5xx``, an unreadable body, and a ``429`` without an envelope count as no answer.
  The pause is random and grows with each failure in a row up to five minutes.
  A ``Retry-After`` of a ``429`` or a ``503`` holds it back for that time first, five minutes at most, with a random extra on top, so the tabs come back apart.
  A new refresh does not cut it short.
- Any other ``4xx`` is an answer, and so is an envelope with a ``4xx``.
  The page stays, and nothing asks again until the next refresh or poll tick.
  Only the ``409`` of another release loads the page, see :ref:`ref-partial-protocol-refusals`.
- A hidden tab sends nothing and asks for its stale zones once it is shown.
- A name with no zone on the page waits.
  A zone of that name that appears later is asked for when its render is older than the refresh.

Each failed or refused attempt leaves ``data-next-error`` on the zone, which the next request of the zone clears, and fires ``partial:error`` unless its body is an envelope.

.. _topics-partial-rendering-zones-order:

When answers cross
------------------

Several requests may fill one zone at the same time, and their answers arrive in any order.
The runtime judges each answer as it lands, against the answer the zone shows by then.

.. list-table::
   :header-rows: 1
   :widths: 40 60

   * - What crosses
     - What happens
   * - A filter and an older GET of the zone
     - The filter takes the zone, and the older GET is aborted once it holds no other zone.
   * - A filter, and a poll or a refresh that comes while it is on its way
     - The filter lands.
       The poll asks on its next tick, and the refresh follows the filter, whether or not the filter brought an answer.
   * - A batch of ``{% more %}`` and a filter of the list
     - The filter wins in both orders, so no row of the old list reaches the filtered one.
       The batch is dropped whole, its rows and its link.
       A click on the link is not repeated, while a sentinel still in view asks again.
   * - A batch of ``{% more %}`` and a refresh or a poll of the list
     - The batch takes the list, and the refresh or the next tick follows it.
   * - A click on a ``{% more %}`` link and the request of its sentinel
     - The click takes the batch over, and the request of the sentinel is aborted.
   * - A form reply that renders the zone and a GET of it
     - The reply is shown, and the GET of a poll or a refresh gives the zone up.
       The poll asks again on its next tick.
       A filter or a GET of a script without ``background`` goes on and lands, and so does a batch of ``{% more %}`` while a link of the list still names its address.
   * - A form reply that writes a part of the zone, such as an ``append`` or a ``remove``, and a GET of it
     - The same, and a refresh that gave the zone up is asked for once more by itself.
   * - A form reply and a refresh that came while the action ran
     - The reply is shown, and one more GET follows, since the reply may be older than the change the refresh told of.
   * - A form sent before a filter, and its reply that lands after the filter
     - The reply is shown, since no GET holds a reply back.
   * - The replies of two forms that write one zone
     - The older render writes nothing into an element the newer one wrote whole, see `Two form replies that cross`_.
   * - A navigation, or Back and Forward, and a GET of a zone the page replaces
     - The page ends the GET, except for a zone it keeps inside ``data-next-persist``, see :ref:`topics-router-browser-snapshots`.
   * - A poll or a refresh of a zone, and a filter in a zone inside it
     - The filter goes on and lands.
   * - A poll or a refresh of a zone, and a newer answer the zone inside it already shows
     - The older answer lands around the inner zone, which keeps the newer one.

The reply of a form with errors is always shown, leaves the GETs of its zone alone, and calls for none.

A refresh renders the whole zone, so a text the visitor typed before its GET left and is no longer editing gives way to the new render.
Keep a form with a long text outside a zone that refreshes on its own.

Markup a stream pushes carries no such order, since the browser never asked for it.
Write a zone either from pushed markup or through ``refresh``, not through both.

.. _topics-partial-rendering-zones-replies:

Two form replies that cross
~~~~~~~~~~~~~~~~~~~~~~~~~~~

The reply of an action carries the time the server began to read what it shows, ``rendered`` of :ref:`the envelope <ref-partial-protocol-envelope>`.
When two replies cross on their way, an operation of the one rendered earlier skips an element the other wrote whole and everything inside it, and a ``morph`` around such an element passes it by.
Two presses that render one zone therefore end with the later render, whichever reply arrives last.

An older ``inner`` or ``replace`` of an element around it still replaces the contents, and an older ``morph`` of a whole list knows nothing of a row the newer reply added or removed.
Publish a ``refresh`` of the zone where that matters.

An action sent after the other reply has landed is always the younger one, whatever the clocks say.
A GET is not compared with a reply by this time.

The time comes from the clock of the server that answers.
Keep the clocks of several servers in step, with NTP for example.
A difference between them matters only for two crossed replies rendered closer together than that difference.

A handler that runs slow queries before it builds its markup calls ``Patches(request).reading()`` ahead of them, see :ref:`ref-partial-reading`.

What a zone shows while it reloads
----------------------------------

A zone carries ``data-next-busy`` while a request reloads it.
An action, a filter, and a batch of ``{% more %}`` set ``aria-busy`` beside it, while a poll and a refresh leave it out, so assistive technology hears nothing of them.
``reload=`` decides what the zone shows in the meantime.

``reload="keep"``, the default, keeps the current content on screen, marked busy, until the new content arrives.
A component boundary inside the zone that held ready content keeps it as well until its own content lands, so a fast reload never flashes a skeleton.
A ``load`` component inside the zone, a ``visible`` one in view, and a ``manual`` one the visitor has opened are fetched on requests of their own after the zone, see :ref:`topics-boundaries-loading-zone-reload`.

``reload="loading"`` shows loading content once the request outlasts ``delay=``, 150 milliseconds unless the tag names another duration such as ``"300ms"`` or ``"1s"``.
``delay=`` belongs to ``reload="loading"`` alone, and a zone that keeps its content refuses it when the template compiles.
Every component boundary inside the zone shows its own ``loading.djx``.
The zone itself shows its reload skeleton when it has one, a file named ``loading.<zone>.djx`` beside the template that declares the zone.

.. code-block:: jinja
   :caption: pages/catalog/template.djx

   {% zone "catalog-results" tag="tbody" reload="loading" delay="300ms" %}
     {% for product in page_obj %}
       <tr data-next-key="{{ product.pk }}">…</tr>
     {% endfor %}
   {% endzone %}

.. code-block:: jinja
   :caption: pages/catalog/loading.catalog-results.djx

   {% for _ in "xxxxx" %}<tr><td colspan="4" class="skeleton"></td></tr>{% endfor %}

The skeleton belongs to the template beside it, a ``template.djx``, a ``layout.djx`` or a ``component.djx``, and is never inherited by a directory below.
It never renders on the first paint, because a zone always renders inline.
A ``reload="loading"`` zone shows it while it reloads, and a layer that opens the zone shows it until its answer arrives, see :doc:`layers`.
A page whose zone uses ``reload="loading"`` ships the skeleton once per response, rendered with the zone's context inside ``<template data-next-loading="<zone>">``, and ships the ``loading.djx`` of every ``defer="inline"`` component inside the zone the same way, named by its boundary key.
Without the file, a zone with no component boundary inside stays busy only.
A batch that ``{% more %}`` adds to the zone shows no loading content, so the rows already on the page stay while it loads.
The loading content never replaces a part of the zone that holds the focused element or a field the user changed.
The live nodes of a part the loading content stands in for stay in the document, in a hidden container beside it, and return to their place before the answer applies, so the morph runs over them with their state and listeners intact and a node the answer drops fires ``next:removed`` like any other.
A replaced part keeps its measured height as ``min-height`` while the loading content shows, so the page below it does not jump, and ``data-next-reserve="off"`` on the zone or on an element around it lets the part shrink to the loading content instead.
:checkcode:`next.partial.E017` reports a ``loading.<zone>.djx`` whose template declares no zone of that name, and :checkcode:`next.partial.W007` one whose zone neither opens in a layer nor reloads to its loading UI.

A zone is not an error boundary, so there is no ``error.<zone>.djx``.
A failure inside the zone falls to the nearest page or component ``error.djx``.

The wrapper element
-------------------

A zone wraps its body in ``<div data-next-zone="name">`` by default.
A ``<div>`` is not valid everywhere.
Inside a ``<ul>``, a ``<select>``, or a ``<table>`` the parser would drop it, so name the wrapping element with ``tag=``.

.. code-block:: jinja
   :caption: a list zone

   {% zone "catalog-results" tag="ul" %}
     {% for product in page_obj %}
       <li data-next-key="{{ product.pk }}">{% component "product_card" %}</li>
     {% endfor %}
   {% endzone %}

Here ``page_obj`` is a Django :class:`~django.core.paginator.Page`, published by the paginated context function of :ref:`topics-pages-pagination`.
A ``Page`` iterates over its own rows, so the loop reads it directly.
A table zone names ``tag="tbody"`` for the same reason, shown in the pagination scenario of :doc:`scenarios`.
The wrapper carries ``data-next-zone`` regardless of the tag, so the zone stays addressable.

The wrapper also takes the HTML global attributes, ``aria-*``, and ``data-*`` as quoted literals, so it can be the sticky or flex element of a layout itself.

.. code-block:: jinja
   :caption: a sticky header zone

   {% zone "site-header" tag="header" class="sticky top-0 flex" aria-label="Site" %}
     {% include "header.djx" %}
   {% endzone %}

A zone render writes the same attributes, so a refresh keeps them.
The hand-written router and toast attributes of :doc:`/content/ref/client` pass too, so a zone can be a ``data-next-nav`` container whose links the router marks, or the ``data-next-toasts`` tray the ``toast`` op fills, and so does ``data-next-reserve="off"``, the only value it takes.
Every other ``data-next-*`` name stays reserved for the runtime, since the runtime writes it on the wrapper or reads it to decide how the zone reloads.

Key your dynamic list rows
--------------------------

The morph engine matches old nodes to new ones to preserve identity, focus, and the caret.
A node it reuses keeps its own state, scroll position included, because the node never leaves the document.
A node it replaces wholesale loses that state, so matching is what keeps a row stable.
For a list of rows the engine needs a stable key.
Give every row of a dynamic list a ``data-next-key`` or an ``id``.
The engine reads identity from ``data-next-key`` first and falls back to ``id`` when no key is present.
A row that carries both earns a console warning in dev, and the key wins.

.. code-block:: jinja
   :caption: keyed rows

   {% for product in page_obj %}
     <li data-next-key="{{ product.pk }}">{% component "product_card" %}</li>
   {% endfor %}

A keyless morph matches rows by position.
When a row is inserted or removed at the top of the list, every row below it shifts by one, and the morph rewrites labels and re-runs widgets that should have stayed put.
A key pins each row to its data, so an insert adds one node and leaves the rest untouched.

An element pairs only with an element of the same tag and the same ``data-next-key``, and a keyed one never pairs with one that carries no key.
A ``{% form %}`` pairs only with a form of the same action as well, so a rename form and a delete form side by side may carry one key.
A zone pairs only with the zone of its name, so a zone that takes the place of another starts from the markup of the server.
The rule holds for the target of the morph as well as for the elements inside it.

When another record takes the place of a keyed one, the old element fires ``next:removed`` and leaves with its typed text, chosen file, choices, focus, and open ``<details>``, and the new one starts from the markup of the server.
A row without a key follows the key or the record of the form inside it, so the text stays with its record when a row above it goes.
An ``id`` finds its row anywhere in the list, but a row whose ``id`` left the list may lend its element to the new row in its place, so key every row that holds a field.
Two lists on one page whose rows share key values, such as orders and products by ``pk``, each take a zone or a ``data-next-key`` of their own, or the fields of one list may land in the other once the first one empties.

``data-next-key`` also drives the dedup of ``append`` and ``prepend``.
A merge that brings a row whose key already exists replaces the existing row rather than duplicating it, which is what keeps infinite scroll free of duplicate rows under a race.

Preserved state
~~~~~~~~~~~~~~~

A text in the focused field, or one typed after the request left, survives a morph while the field keeps its ``name``, where a number in the name may change as a formset renumbers its rows.
A field that comes under another name takes the value of the server.
Two wizard steps that share a field name therefore pass the focused text on as well, unless an element around the field carries a ``data-next-key`` of its step.

The morph never rewrites the live selection of an ``<input type="file">``, so a file the user already chose survives a morph of the surrounding zone.
A multipart selection is never reset by a re-render of the form around it.

A choice in a ``<select>``, a radio group, or a checkbox made after the request left survives the morph by its value, so it stays on the same option when the list around it changes.
The focus of a radio or a checkbox follows its value as well, and the choice holds against every other answer whose request left before it.
When the new list no longer offers the chosen value, the choice of the server stands.
A checkbox of a group is held on its own, so the boxes the visitor left alone follow the server.
Boxes that share one name and one value are told apart by their elements, so give each row of such a list an ``id`` or a ``data-next-key``.
A choice in the focused control is held the same way, against a push as well.

A ``<details>`` the user toggled keeps its open state across a morph, because a ``toggle`` event marks the element touched and the morph then skips its ``open`` attribute for the life of the page.
The ``open`` state has no live focus signal a form field relies on, so once the user has toggled it the state is theirs even against a poll or stream patch they never asked for.
A ``<details>`` the user never touched takes whatever ``open`` state the server sends.
An element the server renders open on the first paint and closed on a later morph collapses, since no toggle ever stamped it.
Render the same ``open`` state the client should keep, or let a real toggle carry the state forward.

Repeated forms
~~~~~~~~~~~~~~

A repeated form needs the same key.
A ``{% form %}`` rendered inside a ``{% for %}`` produces one instance per iteration, all sharing the action uid the morph addresses.
Give each instance a ``key=`` with a stable per-row value, ``{% form "rename_item" key=item.pk %}``, so the answer to a submission lands on the submitted instance.
The key travels with the form too, so when its page or its zone renders again only that row keeps what the visitor typed, the errors, and the number that guards it from a second send.
Every other row renders as on a visit.
A ``ModelForm`` bound to a saved instance names its record in the opening tag as well, so the forms of two records never share a typed text or a chosen file, with or without a key.
Such a form still takes ``key=`` inside a loop, because the answer to a submission is matched by the key.
A plain form and a wizard name no record, so two records they show without a key share their fields.
The text in the focused field, or typed after the request left, then lands in the form of the other record, on a page that shows one record too, unless the form carries the ``key=`` of that record.
A ``zone=`` around the list does not replace the key, and a looped form without a key earns the :checkcode:`next.partial.W004` warning at ``manage.py check``.

The check does not descend into a component template, so a form inside a looped ``{% component %}`` is not flagged and still needs its ``key=``.

Zone rules the checks enforce
-----------------------------

A few placements break a standalone zone render, and a system check catches each one before a request reaches it.
A standalone render does not see loop variables, the condition that gated a block, or a permission decision.
At runtime every zone the :checkcode:`next.partial.E003`, :checkcode:`next.partial.E004`, and :checkcode:`next.partial.E011` rules report counts as undeclared for every user.
A standalone request answers 400 ``unknown zone`` and ``Patches.morph_zone`` raises ``UnknownZoneError``.

.. list-table::
   :header-rows: 1
   :widths: 40 15 45

   * - Rule
     - Code
     - Effect
   * - A zone name is unique within the composed template, the layout chain plus the page template.
     - :checkcode:`next.partial.E001`
     - A duplicate name is reported.
   * - A zone does not sit inside a ``{% for %}`` or an ``{% if %}``, at any depth.
     - :checkcode:`next.partial.E003`, :checkcode:`next.partial.E004`
     - The standalone render sees neither the loop variable nor the condition.
   * - A zone does not sit under a block tag from a module outside ``django.`` and ``next.``.
     - :checkcode:`next.partial.E004`
     - Such a tag may hide its body in code the analysis cannot read, and the report names the tag.
   * - A zone does not sit inside a ``{% has_perm %}`` block of the page, the ``else`` branch included.
     - :checkcode:`next.partial.E011`
     - A standalone render does not ask the permission again.
   * - A zone in a component body, any slot or the children, is not rendered on its own when the component decides whether that part shows.
     - :checkcode:`next.partial.E011`
     - The permission decision lives inside the zone, see :ref:`topics-permissions-zones`.
   * - A zone does not sit directly inside a ``{% with %}``.
     - :checkcode:`next.partial.W001`
     - A warning, since the bindings are invisible to a standalone render.
       Move them into a context provider or inside the zone body.
   * - A zone belongs to a page, not a component.
     - :checkcode:`next.partial.E005`
     - A ``{% zone %}`` in a component template is rejected, and a component that loads later or shows a loading UI does so through its own ``loading.djx``.
   * - A ``loading.<zone>.djx`` sits beside the template that declares the zone.
     - :checkcode:`next.partial.E017`
     - A file whose zone the template beside it does not declare never renders.
   * - Something shows a ``loading.<zone>.djx``.
     - :checkcode:`next.partial.W007`
     - A file whose zone no partial request renders alone and that does not reload to its loading UI never renders.
   * - A page outside the protocol declares no zone in its composed template.
     - :checkcode:`next.partial.E024`
     - The page answers a zone request with its document, so the client loads the page again, on every interval of a ``poll=`` zone.

A zone name that is not an ASCII slug of letters, digits, hyphens, or underscores, an unknown option, or an invalid value of ``tag=``, a constant ``poll=``, ``reload=``, ``delay=`` or ``data-next-reserve`` never reaches a check, since it raises ``TemplateSyntaxError`` when the template compiles.
The name travels in the comma-separated ``X-Next-Zone`` header, so ``{% zone "a,b" %}`` would otherwise read as two zones.
See :doc:`/content/ref/system-checks` for the full list and the check codes.

See also
--------

.. seealso::

   :doc:`scenarios` for zones in the context of a full task.
   :ref:`topics-realtime-window` for the ``within`` of a refresh that comes from a topic.
   :doc:`/content/ref/partial-protocol` for the patch verbs and the zone tag attributes.
   :doc:`/content/ref/system-checks` for the zone placement checks.
