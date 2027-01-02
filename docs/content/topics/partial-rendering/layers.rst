.. _topics-partial-rendering-layers:

Layers and modals
=================

A layer is a modal the runtime opens over the current view and fills with a zone of a page.
A ``data-next-layer`` link opens one from the markup, ``Patches.layer_open`` opens one from a handler, and both load the same thing, a named zone of a page that also renders on its own.

.. contents::
   :local:
   :depth: 1

Intercepting modals
-------------------

A ``data-next-layer`` link opens a modal over the current view and pushes the real URL of the modal body.
A relative href resolves once at the click against the page that holds the link, as a plain link does, and the push and the body GET both use that URL.
A link to another origin opens no layer, and the browser follows it as a plain link.
The pushed URL is the real address of the body rather than a masked URL of the page beneath it.
A refresh or a shared link resolves that URL as its own standalone page through its own ``page.py``, and Back closes the top layer.
By default the client router takes a plain link to an intercepted page to the target page, so an intercept opens over the current view only from a ``data-next-layer`` link, see :ref:`topics-file-router-intercepts`.
``ROUTER["INTERCEPT"] = "links"`` opens the layer for every plain link the router owns as well, the way Next.js applies intercepting routes, see :ref:`topics-router-intercept`.

``data-next-confirm`` and ``data-next-layer`` combine on one link, and the confirm always asks first.
A cancelled confirm leaves the layer closed, and an accepted one opens it.
The same gate fronts every click-driven trigger, such as a pagination merge, see :ref:`internals-client-runtime-click-order`.

.. _topics-partial-rendering-layers-history:

The address and the history of a layer
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Every page on screen has an address of its own, the base page and each layer opened with an ``href``.
The address bar shows the topmost one that has a history entry, and ``Next.navigation.current(el)`` answers the address of any of them, see :doc:`/content/ref/client-extras`.
The polls, the refreshes, and the forms of a page go to its own address, whichever page the address bar shows.
A filter or a batch of ``{% more url= %}`` on the page beneath an open layer moves the address of that page at once, and the address bar shows it as soon as the layer above gives it back.

A layer gets its history entry as it opens, so Back closes it even while its body is still loading.
Back closes a layer over a page of the same address too, and two layers opened at one address close one Back at a time.
Two openers of one address open two layers, also while the body of the first is still loading, and a second click on the same opener is the one that is dropped.
The page beneath stays as it is, and nothing is requested.
A layer that closes another way, such as by Escape or by ``layer_close``, gives its entry to the page beneath, so the next Back stays on that page.
When a filter or a batch has moved that page under the layer meanwhile, the next Back fetches it at the address it had before.
A page lands under an open layer when Back was still loading it as the layer opened, or when a navigation was loading it as a script or the server opened the layer.
A click on a layer link drops a navigation on its way instead, see :ref:`topics-router-browser-leads`.
Back from the layer keeps the page that landed on screen, a page of a navigation gets its own entry there, and the next Back goes to the page before it.
Forward onto the address of a layer that Back has closed opens that address as a page.

``data-next-history="off"`` on the link keeps its layer out of the history, a fit for a picker inside a form, whose choice belongs neither in Back nor in a shared link.

.. code-block:: jinja
   :caption: teams/pages/new/template.djx

   <a href="/people/" data-next-layer="people" data-next-history="off">Choose a person</a>

Such a layer still knows its address, so its zones, filters, and forms work as in any other, while the address bar stays on the page beneath and no page view is announced.
Back leaves that page and closes the layer on the way.
A layer whose entry the browser refuses to write behaves the same, and ``partial:error`` of kind ``op`` reports the refusal.
``off`` is the one value, and a dev console warning reports any other.
The attribute counts on the opener of a layer, a ``data-next-layer`` link or the element a script gives to ``Next.partial.layers.open``.

.. _topics-partial-rendering-layers-steps:

Steps inside a layer
~~~~~~~~~~~~~~~~~~~~

A request from a layer whose answer pushes an address moves the layer to another step.
``push_url`` and ``morph_url`` push one, and so does a wizard that advances with ``Meta.push_steps`` on.
A step is a history entry, and Back and Forward between the steps keep the layer open.
The push adds the entry only while the address bar shows the layer.
A layer without an entry, such as one under ``data-next-history="off"``, and a layer under another one that has an entry change their address and add no step.

- The runtime fetches the zone of the layer at the address of the step.
  The step on screen stays until the answer lands, and a further Back or Forward drops the request on its way.
  The loading content of a ``reload="loading"`` zone never replaces a part that holds the focus, and a layer moves the focus to its heading or its first control.
  A step with either therefore keeps the part around it on screen, while the parts that do not hold the focus show their loading content, see :doc:`zones`.
- The content of the layer is replaced, not morphed, so a text typed in a step and not sent is lost.
  A wizard fills the step from its stored draft, see :doc:`/content/topics/forms/wizard`.
- Back from the first step closes the layer and requests nothing.
- ``replace_url``, a filter, and a batch of ``{% more %}`` under either ``url=`` mode change the address of the step and add none.

A step the server refuses or fails to answer closes the layer with the reason ``refused``, and the page beneath is shown.
A step answered with a redirect closes the layer the same way and opens the target as a document.
The ``409`` of another release loads the address of the step as a document.

The entries of the earlier steps stay in the history once the layer has closed, by Escape as well as by the last step of a wizard.
Back then opens those steps one by one as pages of their own.

Opening another page's zone over its own URL
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

An intercepting route lets a link open a different page in the modal while the address bar shows the honest URL of the link target, see :ref:`topics-file-router-intercepts` for the directory layout.
The opt-in stays the link.
``<a href="/photo/7/" data-next-layer="photo-modal">`` sends a zone GET of ``/photo/7/`` with ``X-Next-Zone: photo-modal``, and the zone name selects which page renders it.
The client needs no extra attribute, and the zone name on ``data-next-layer`` stays mandatory.
The markers ``(.)``, ``(..)``, and ``(...)`` of the directory name only the target, and the directory gives the intercept its markup, its loading UI, and its components.
The intercept reads the context of its target and of the pages from the marked directory down, never of the pages above the marker, see :ref:`topics-context-intercepts`.
Its access is the rule of the target joined with the chain of its own file, see :ref:`topics-access-intercepts`.
A ``data-next-layer`` link opens the modal from any page that names the zone, and under ``ROUTER["INTERCEPT"] = "links"`` a plain link opens it only from a page below the directory that holds the marked directory, see :ref:`topics-router-intercept`.

The selection runs on a GET or a HEAD only and follows the rules below.
The target keeps every zone it declares as a standalone zone itself.
Otherwise the first intercept of the target, in file order, whose page declares every requested zone as a standalone zone serves the request.
The zone sets come from the compiled template of each page, so the selection renders nothing.
A request names the zones of one page only.
A set that mixes a zone of the target with a zone of an intercept is served by no intercept, so the target renders the zones it declares and a server-side render of the intercept zone raises ``UnknownZoneError``.
A target without intercepts pays one dictionary lookup.

The URL stays the real address of the target.
A reload renders the real target page with its own head, Back closes the layer, and a plain link without ``data-next-layer`` navigates to the target page under the default ``ROUTER["INTERCEPT"]``.

``Patches.layer_open(href="/photo/7/", zone="photo-modal")`` makes the client issue the same GET, so it selects the intercept the same way.

The modal title comes from the intercept page.
The zone response carries one ``meta`` patch with the metadata of the target folded under that of the intercept page, the title, the description, the canonical link, and the robots meta, and a key both leave out removes its tag.
The request is the honest target GET, so a self canonical names the target URL.
The head of the host is back once the layer closes, see `Titles under a layer`_.
A metadata callable that fails is logged, the patch is left out, and the zone still answers 200.
A zone GET served by the target itself carries no ``meta`` patch.

A request from inside the modal runs the same selection and the joined rule every time.
A refresh, a poll, and a pagination link GET the layer URL, or the href of the pagination link, and the ``X-Next-Zone`` of the request makes the selection, while ``X-Next-Origin`` names the host and takes no part in it.
A pagination href is therefore rendered on the target path, and a query string is fine.
A nested zone of the intercept page is selected like its outer zone.
An object permission on the intercept reads the URL kwargs of the target.

Forms and actions in the modal
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The template of the intercept renders the forms and actions of its own ``page.py`` and of the ``page.py`` of its target, so the modal posts a form of the target under the UID the target page renders, see :doc:`/content/topics/forms/actions`.
A form posts with the origin of the target, and ``zone=`` on its ``{% form %}`` adds the ``X-Next-Zone`` of the intercept zone that holds it.
A form without ``zone=`` names no zone, so its POST is the POST of the target page, and :checkcode:`next.partial.E023` refuses one whose action belongs to the ``page.py`` of a guarded intercept, since dispatch answers it 403.
The server picks the page that serves that zone over the origin, and the dispatcher asks the joined rule of the intercept before the handler runs.
A refusal answers its 403, the response a guard step returned, or a login redirect back to the page under the modal, and a refused POST writes nothing.
An ``Http404`` of that rule answers the POST with 400, see :doc:`/content/security/actions`.
An action declared in the ``page.py`` of the intercept reaches the directory of its target, so the modal posts it with the origin of the target.
An invalid form re-renders the intercept zone, an action that returns ``None`` morphs it, and a wizard step advances inside it.
``Patches.morph_zone(zone)`` on such a request renders an intercept zone the origin page lacks, after the intercept page admits a GET visit of the posted origin.
A POST to the target URL never selects an intercept on the page view, so no mutation reaches an intercept through it.
``Patches.morph_foreign_zone`` does not consult intercepts and raises ``UnknownZoneError`` for an intercept zone.
The joined rule of the intercept and the rule of the action owner both hold for a mutation.
A valid submission that ``redirect_back`` answers returns the user to the page under the modal, the host the layer names in ``X-Next-Origin``, and the ``visit`` reloads that page and closes the modal, see `Answering a submission from a layer`_.
:doc:`done-choreographies` compares the ways the last step of a wizard in a modal refreshes the page beneath.

Response order of a zone GET
~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A zone GET of a target with intercepts answers with the first step that applies.

#. The intercept is picked from the zone names, with nothing rendered.
#. The page that serves the zones is admitted, the intercept with its joined rule or the target with its own, and a refusal is the answer with no fallback to the target.
   A 403, a 404, or a login redirect arrives carrying ``private, no-store``, and a refusal of an intercept carries the partial ``Vary`` as well, since the same URL serves the target in full.
   The project ``handler403`` and ``handler404`` render the 403 and the 404 inside the page view, so ``process_exception`` of a middleware never sees them, and ``page_access_denied`` announces each refusal for the intercept page, with ``intercept_access_denied`` announcing it once more with the target, see :doc:`/content/ref/signals`.
#. The ``render()`` of a target that resolves a body runs, and an ``HttpResponse`` it returns is the answer.
#. A dynamic body answers 400, only when no intercept serves.
#. A stale asset version answers 409.
#. The zone renders over the intercept page, and a zone the page does not declare answers 400.

The browser follows a login redirect with the zone headers kept, so the login page answers 400 for a zone it does not declare, and the runtime then navigates to the login page in full.
An action of the visitor that is still open goes first, see :ref:`topics-router-browser-leads`.

Zone names are public markup and no secret.
A requester the target admits sees a 403 or a login redirect for a real intercept zone whose own chain refuses them and a 400 for an unknown one.
A refusal by the rule of the target reports as a refusal of the intercept, since the joined rule holds the rule of the target.
A ``render()`` of the target that returns a soft-denial string does not stop an intercept, which still serves.
Deny by raising ``PermissionDenied`` or ``Http404``, or by returning an ``HttpResponse``.
:doc:`/content/howto/open-a-page-as-a-modal-over-another` walks the whole setup.

Before the answer arrives
-------------------------

The dialog opens before its request leaves, with an empty zone container that carries ``data-next-busy`` and ``aria-busy="true"``.
No framework CSS is applied, so ``dialog[data-next-dialog] > [data-next-busy]:empty`` styles that wait, and the container stays empty when no loading UI is declared.

A ``loading.<zone>.djx`` beside the template that declares the zone a layer opens is its loading UI, the same file a ``reload="loading"`` zone of that name shows.
A page that holds a ``data-next-layer`` link carries it in a ``<template data-next-layer="<zone>">`` before the first link of each zone, whichever template wrote the link and whether its attributes are literals or variables.
A link a variable writes as safe markup, such as ``{{ menu }}`` holding ready HTML, is invisible to the source, so a document ``GET`` carries no loading UI for it, the same contract :doc:`/content/topics/router/active-links` sets for a container written that way.
The first link of a zone names the page whose file the template holds, and an intercept that serves the zone over that page wins over it.
The file renders over the request alone, since the context of the page it belongs to is not built yet.
A page, a zone answer, and an appended page of rows all carry it, and the reload bundle loads with it.

The layer shows the template in its container once ``data-next-delay`` on the link passes, 150 milliseconds when it is absent, so an answer that comes sooner never flashes it.
The answer replaces it, and the container stays busy until then.
A ``refresh`` of the zone waits for that answer.
A ``5xx``, a timeout, or a lost connection leaves the layer open with an empty container.
A refused body, such as a ``403`` or a ``404``, closes the layer with the reason ``refused`` and loads the page of the link as a document, where the visitor meets the refusal.
Back from that document returns to the page beneath.

The layer closes with the same reason in the cases below, and the page beneath stays as it was.

- The server answers ``429`` without an envelope.
- The server refuses a layer opened without a link, such as one the server opens, with any other ``4xx`` than the ``409`` of another release.
- The answer asks for another page, and :ref:`the loop guard <ref-partial-protocol-loop-guard>` or a later action of the visitor keeps this one.

:ref:`ref-partial-protocol-refusals` lists the reaction to each status.
:checkcode:`next.partial.W007` reports a ``loading.<zone>.djx`` whose zone neither opens in a layer nor reloads to its loading UI.

.. code-block:: jinja
   :caption: gallery/pages/feed/(..)photo/[int:photo]/loading.photo-modal.djx

   <article class="modal" aria-hidden="true">
     <div class="skeleton skeleton-title"></div>
     <div class="skeleton skeleton-image"></div>
   </article>

Under the client router the answer often arrives before the click.
A layer link is prefetched like a link the router owns, by intent, in view, or at the press of the pointer, and the layer that opens takes a ready answer and sends nothing.
A layer that opens while the prefetch is still in flight sends its own request as well and shows the answer that comes first, see :doc:`/content/topics/router/prefetch`.

.. _topics-partial-rendering-layers-focus:

Focus inside a layer
--------------------

The layer moves focus into the dialog as it opens and again once its body lands, unless the user has moved focus anywhere by then or another layer has opened above it.
A server open that fills its zone later in the same envelope moves focus once the envelope has applied.
The target is the first match of this order.

#. The element carrying ``autofocus``.
#. The first heading, an ``<h1>`` to ``<h6>`` or an element with ``role="heading"``, which receives ``tabindex="-1"`` until it loses focus again.
#. The first Tab stop, an ``<a>`` or ``<area>`` with ``href``, an element whose ``tabindex`` is not negative, or an enabled ``<button>``, ``<select>``, ``<textarea>``, or ``<input>`` that is not hidden.
#. The dialog itself.

The heading comes before the first control, so a screen reader starts with the title of the modal and a close button at the top of the header does not take the focus.
The element ``aria-labelledby`` names is usually that same heading, and the order does not follow ``aria-labelledby``, since a field inside the body can carry one as well.

A move to a target that is no Tab stop, the heading or the dialog, passes ``focusVisible: false`` to ``focus()``, so a browser that reads the option draws no focus ring around it, and the next Tab draws the ring as usual.
A move to a Tab stop, the ``autofocus`` control or the first control, leaves the ring to the browser's own ``:focus-visible`` heuristic, so a keyboard user always sees which field or button holds the focus.
A browser that ignores the option falls back to its own ``:focus-visible`` heuristic, and a stylesheet hides the ring of the targets that are no Tab stop, the heading with ``tabindex="-1"`` and the dialog.

.. code-block:: css
   :caption: static/layers.css

   [data-next-dialog]:focus,
   [data-next-dialog] [tabindex="-1"]:focus {
     outline: none;
   }

A layer that closes returns focus to the element that held it before the layer opened.

.. _topics-partial-rendering-layers-closing:

Closing a layer
---------------

A browser gesture and a control in the markup dismiss a layer through the same path as a server dismiss, and ``partial:layer-dismissed`` carries the reason.

.. list-table::
   :header-rows: 1
   :widths: 40 60

   * - Gesture
     - Reason
   * - The Escape key
     - ``escape``
   * - A click on the backdrop
     - ``backdrop``
   * - A submit of a ``<form method="dialog">`` inside the layer
     - The ``returnValue`` of the dialog, the value of the pressed button, or ``dialog`` when it is empty.
   * - A click on an element carrying ``data-next-dismiss`` inside the layer
     - The value of the attribute, or ``dialog`` when it is empty.

Back closes a layer with the reason ``popstate``, see `The address and the history of a layer`_.
A layer a refusal leaves without a body closes by itself with the reason ``refused``, see `Before the answer arrives`_, and so does one whose earlier step does not come back, see `Steps inside a layer`_.

``data-next-dismiss`` closes the layer that holds the control without a ``<form>`` around it.
CSS frameworks that position the close button as a direct child of the modal header break once a ``<form>`` wraps that button, and the attribute keeps the markup as the framework expects it.
The click on the control, or on any element inside it, dismisses the layer and cancels the default action of the click, so a ``<button>`` inside a form does not submit it.
The attribute belongs on the control itself, since on a wrapper every click on a link or field inside it would dismiss the layer.
A click that a handler or ``data-next-confirm`` cancelled leaves the layer open.

.. code-block:: jinja
   :caption: records/templates/record.djx

   {% zone "record" %}
     <div class="modal-content">
       <div class="modal-header">
         <h2 class="modal-title">{{ record.title }}</h2>
         <button type="button" class="btn-close" aria-label="Close" data-next-dismiss></button>
       </div>
       <div class="modal-body">{{ record.body }}</div>
       <div class="modal-footer">
         <button type="button" class="btn" data-next-dismiss="cancel">Cancel</button>
       </div>
     </div>
   {% endzone %}

Opened on its own page, outside every layer, the zone renders the controls as plain buttons that do nothing.

Closing a layer that has another layer open above it dismisses the layers above first, each with the reason ``parent``, the order Back follows as well.
A closed layer aborts every safe request in flight whose zones and boundaries all sit inside its dialog, such as a poll tick, while a GET that also fills the page beneath goes on.
A field that loses the focus because its layer closes, as on Escape, sends neither its inline validation nor its filter, and the answer to a validation already sent is dropped.
A mutation sent from the layer goes on, see `Answering a submission from a layer`_.

.. _topics-partial-rendering-layers-close-from-state:

Closing a layer from its state
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A zone closes the layer that holds it once its render turns from work in progress to work done.
``close=`` on ``{% zone %}`` takes a value or a template expression, and every render of the zone resolves it before the body, the way it resolves ``poll=``.
A result other than ``None``, ``""``, and ``False`` writes ``data-next-close`` on the wrapper with the result written by the ``JSON_SERIALIZER``, so ``0`` closes the layer and ``True`` closes it with ``true``.
The decision stays in the render context of the zone, and the server sends no operation for it.
The layer closes on the transition, when the attribute appears on an element of an open layer that did not carry it before.

.. code-block:: python
   :caption: jobs/pages/export/[int:job_id]/page.py

   from django.http import HttpRequest
   from django.shortcuts import get_object_or_404
   from jobs.models import ExportJob

   from next import context
   from next.urls import DUrl

   @context("job")
   def job(request: HttpRequest, job_id: DUrl[int]) -> ExportJob:
       """Return the export of the visitor the layer follows."""
       return get_object_or_404(ExportJob, pk=job_id, owner=request.user)

.. code-block:: jinja
   :caption: jobs/pages/export/[int:job_id]/template.djx

   {% zone "export" %}
     <h2>Export {{ job.pk }}</h2>
     {% zone "export-progress" poll=job.poll_interval close=job.summary %}
       {{ job.percent }}%
     {% endzone %}
   {% endzone %}

.. code-block:: jinja
   :caption: jobs/pages/template.djx

   <a href="/export/{{ job.pk }}/" data-next-layer="export" data-next-accepted="job-list">Follow the export</a>

``ExportJob.summary`` stands for a model property that returns ``None`` while the job runs and a mapping such as ``{"rows": 1200}`` once it ends.
While the job runs the wrapper carries no ``data-next-close``, and the zone polls.
The first poll tick after the job ends morphs the wrapper with the attribute, and the mount pass that follows the morph accepts the layer with the parsed result.
The runtime fires ``partial:layer-accepted`` with that result and re-GETs the ``job-list`` zone the opening link names in ``data-next-accepted``, as it does for a ``layer_close(result=...)`` from an action.

A layer body that already carries the attribute when it lands, from the open GET or from a prefetched answer, leaves the layer open.
A visitor who opens the layer after the job ended sees the result and closes the layer as any other.
A later answer that keeps the attribute closes nothing either, so only the answer that adds it closes the layer.
An answer that drops the attribute and a later one that adds it back close the layer again.
A value that is not JSON counts as no attribute, so a later readable value closes the layer.
The transition counts on every path that brings new HTML into an open layer, a poll tick, a ``refresh``, a stream, the re-render of an invalid form or of an action, a ``morph_zone``, and a node inserted into the layer.

The mount pass closes the layer before it arms any poll or stream inside the removed dialog, so the closed zone sends no further tick.
A marked zone outside every layer does nothing, so the standalone page of ``/export/7/`` shows the finished job and stays where it is.
A zone of a layer under another open layer closes its own layer, after the layers above are dismissed with the reason ``parent``.

An ``append`` or ``prepend`` merge grafts the body alone and leaves the wrapper attributes as they are, so a page of rows never closes a layer.
The error UI of a boundary around the zone never carries the attribute, so a zone whose render failed leaves its layer open.
A result the serializer cannot encode raises ``TemplateSyntaxError`` naming the zone under ``DEBUG`` or ``NEXT_FRAMEWORK["STRICT_LOADING"]``.
Otherwise the zone renders without the attribute, and the ``next.partial.zone`` logger writes a warning, rate-limited per zone name and the template that declares it.

Titles under a layer
--------------------

Every page on screen keeps a head of its own, the title, the description, the canonical link, and the robots meta.
The document shows each tag from the topmost page that sets it, so a layer that closes, by accept, dismiss, or Back, brings back the tags of the page beneath.
A ``meta`` patch syncs the head of the page whose envelope carried it.
A tag a page script writes, ``document.title`` included, belongs to the topmost page on screen, an empty layer included, and goes as that layer closes.

Which page a title belongs to decides how long it lasts.

.. list-table::
   :header-rows: 1
   :widths: 40 60

   * - Title carried by
     - Effect
   * - The layer's own page, through the layer body, a zone GET inside the layer, or a mutation fired from it.
       The ``meta`` patch of an intercept page is included, see `Opening another page's zone over its own URL`_.
     - Lasts as long as the layer.
   * - The host page or a lower layer, through a poll of the base page or a stream the host subscribed.
     - Belongs to the page underneath, so its newest title is shown once the covering layers close.
       It shows at once when the covering layers set no title of their own.
       Otherwise the layer title stays in the tab until they close.

A mutation counts as the page its form sits in.
That is the host page for a form outside every layer, and the layer itself for a form inside one, an empty layer the server opened and filled included.
A programmatic ``Next.partial.apply()`` carries no page, so its title belongs to the topmost page on screen, an empty layer included.
A stream counts as the page that holds its container.

An envelope that also changes the URL gives its title to the page it moves.
That is the page of the request, the page beneath for a layer without an address, and the top page, the topmost one that has an address, once its ``layer.close`` has closed the layer it came from.
Any other title applies while a page on screen is at the address it belongs to, the URL of a GET or the address its page had as the mutation left.
Otherwise it is dropped, such as the title of an older GET after a filter in the layer has moved its address.

.. _partial-server-layers:

Server-initiated layers
-----------------------

``Patches.layer_open`` opens a layer from a handler, the server counterpart of the ``data-next-layer`` opener.
Its signature is ``layer_open(*, zone=None, href=None)``, and the two keywords select one of the forms below.

A layer shows a zone of a page, uniformly.
There is no separate mechanism for a whole page in a modal.
A page that opens in a layer declares a zone with ``{% zone "name" %}``.
That name travels to ``layer_open`` or to ``data-next-layer``.

.. list-table::
   :header-rows: 1
   :widths: 40 60

   * - Call
     - Effect
   * - ``layer_open()``
     - Open a bare modal shell.
       Its container carries no zone name, so only a css-targeted patch can address it.
       Name a zone to fill the modal with zone patches.
   * - ``layer_open(zone="cart")``
     - Open a layer whose zone container is named ``cart``, so a following ``morph(zone="cart")`` in the same envelope lands inside the modal.
   * - ``layer_open(href="/records/42/", zone="record")``
     - Fetch the ``record`` zone of ``/records/42/`` and load it into the layer.
       The page at that href declares ``{% zone "record" %}``.

A modal that shows a page's content takes the third form.

.. code-block:: python
   :caption: page.py

   from django.http import HttpRequest, HttpResponse

   from next import action
   from next.partial import Patches

   @action("open_record")
   def open_record(request: HttpRequest) -> HttpResponse:
       """Open the record's detail zone in a layer."""
       record_id = int(request.POST["record_id"])
       return (
           Patches(request)
           .layer_open(href=f"/records/{record_id}/", zone="record")
           .response()
       )

An href without a zone raises ``LayerHrefWithoutZoneError``.
A layer loads a zone, so an href that names no zone has nowhere to mount its content.
To open a page in a layer, wrap the page content in a zone and pass the zone name.
The href is validated same-site like every navigation sink.
A cross-site value raises ``CrossSiteHrefError``.
On a POST a relative href resolves against the page the form was rendered on, the layer page for a form in a layer body, and on a GET against the request URL, so the operation carries the absolute path.
A relative href on a POST that carries no form origin raises ``RelativeHrefError``.

The client ``data-next-layer="record"`` opener and the server ``layer_open(href, zone)`` do the same work.
Both load a page zone into a layer.

Foreign-zone authorization
--------------------------

The layer runtime sends ``X-Next-Origin`` with the address of the page under the layer on the requests fired inside it, the fetch of its body, a poll, a batch, and a mutation alike.
The connection of a ``data-next-stream`` container and a script request without ``from`` carry no such header.
On a mutation a handler reads the host back through ``return_path(request)`` and passes it to ``morph(zone=, page=)``, which takes the query string and the URL kwargs of the host from that URL, see :doc:`/content/topics/partial-rendering/done-choreographies`.
``morph(zone=)`` always renders against the posted form origin and ignores the header.
The server authorizes the page behind every zone render whose own view did not run, the one the handler names and the one the posted form origin names alike, raising ``ForeignPageNotAuthorizedError`` when that page may not be rendered for the requester.
This keeps a page-addressed render in a response from reaching a zone the requester has no claim on.
A foreign page whose module fails to import, or that sits under a ``page.py`` that fails to import, raises ``PageModuleImportError`` from the same authorization step in production too, rather than turning the in-flight request into a 404 and dropping the patches already queued for it.

.. _partial-layer-submissions:

Answering a submission from a layer
-----------------------------------

A form in a layer takes its turn among the actions of the visitor like any other form, and closing the layer does not cancel it.
Its ``visit`` therefore gives way to a link or a form the visitor chose later, see :ref:`topics-router-browser-leads`.
A ``data-next-layer`` link counts as such a link, and so does a plain link that opens a layer under ``ROUTER["INTERCEPT"] = "links"``.
Once the content of the layer has arrived, the late redirect of an earlier form does not close that layer.
A layer that opens without a link, by an operation of the server or by page code, takes no turn, and the ``visit`` of an earlier form still leads.

The answer to a form in a layer changes that form, and the zone of the layer its ``zone=`` names, in that layer alone, see :ref:`ref-partial-protocol-target-page`.
Once the layer is closed the answer leaves both out, even when the page beneath holds the same form or a zone of the same name, while its toasts, its events, and its operations on other zones apply.
A handler that updates the zone of that name on the page beneath calls ``layer_close`` before the ``morph``.

A POST names two pages, the form page that rendered the form and the return page the user stands on, see :doc:`/content/ref/forms`.
On a POST fired inside a layer, by a form or by a script's mutation whose ``from`` sits in one, ``return_path(request)`` answers the host ``X-Next-Origin`` names, query string included.
Every other POST returns to its form page, a submission outside every layer and a request without the runtime alike.
``redirect_back`` and the default ``on_valid`` of a form send the user to the return page, so a valid submission inside a layer lands back on the host as a ``visit``, which reloads the host and closes every layer.

A form that renders both inside a layer and on its own page and answers without a reload needs two answers.
Inside the layer the handler closes it and shows a toast, while on the standalone page there is no layer to close and ``layer_close`` does nothing.
``next.partial.in_layer(request)`` tells the two apart, see :ref:`ref-partial-in-layer`.

.. code-block:: python
   :caption: records/page.py

   from django.contrib import messages
   from django.http import HttpRequest, HttpResponse
   from django.shortcuts import redirect
   from records.models import Record

   from next import action
   from next.partial import Patches, in_layer

   @action("archive_record")
   def archive_record(request: HttpRequest) -> HttpResponse:
       """Archive the record, closing the layer it was opened in."""
       pk = int(request.POST["record_id"])
       Record.objects.filter(pk=pk).update(archived=True)
       if in_layer(request):
           return (
               Patches(request)
               .layer_close(result={"id": pk})
               .toast("Record archived", variant="success")
               .response()
           )
       messages.success(request, "Record archived")
       return redirect("/records/")

The redirect serves both remaining cases.
Under the runtime the action answers it with a ``visit``, and without the runtime the browser follows it.
In both cases the next page shows the flash message once.

``layer_close`` closes the layer the request came from, and never the layer that happens to be on top when the answer lands.
The runtime reads the dialog that holds the submitting form as the request leaves, so an answer that arrives after a nested layer opened above that dialog still closes the layer of the form.
The layers above it are dismissed first with the reason ``parent``.
An answer to a form outside every layer closes no layer.
A ``layer.close`` a stream pushes closes only the layer that holds the container of the stream, so a stream of the host page closes none.
A programmatic ``Next.partial.apply()`` names no request, so its ``layer.close`` closes the top layer.

.. _partial-toasts-without-runtime:

Toasts without the runtime
--------------------------

A request without the runtime has no tray to show a toast in, so ``Patches.response`` adds every queued toast to :doc:`django.contrib.messages <django:ref/contrib/messages>` before its 303.
The variants ``info``, ``success``, ``warning``, and ``error`` map to the message level of the same name, and any other variant maps to ``INFO``.
The page the redirect lands on renders the messages like any other flash, once, because the answer is always a redirect.
Without the ``MessageMiddleware`` on the request the toasts are dropped and the 303 stands.
A partial request keeps its toasts in the envelope and adds no message, the mirror of the drain that turns pending messages into toasts under the runtime, see :doc:`/content/ref/partial-protocol`.

Styling layers and toasts
-------------------------

The runtime creates a bare ``<dialog>`` with the ``data-next-dialog`` attribute for every layer.
Toasts go into the first element with ``data-next-toasts`` found top layer down, so a tray the layout or a modal renders receives them.
Only a page that renders no tray gets one from the runtime, a ``<div data-next-toasts aria-live="polite">`` at the end of the body, built on the first toast.
No framework CSS is applied.
The selectors are the hook.

.. code-block:: css
   :caption: plain CSS

   [data-next-dialog] {
     width: 100%;
     max-width: 32rem;
     border-radius: 0.5rem;
     border: 1px solid hsl(var(--border));
     background-color: hsl(var(--background));
     color: hsl(var(--foreground));
     padding: 1.5rem;
     box-shadow: 0 20px 25px -5px rgb(0 0 0 / 0.1);
   }
   [data-next-dialog]::backdrop {
     background-color: rgb(0 0 0 / 0.4);
   }
   [data-next-toasts] {
     position: fixed;
     bottom: 1rem;
     right: 1rem;
     display: flex;
     flex-direction: column;
     gap: 0.5rem;
   }
   [data-next-toast] { /* default variant */ }
   [data-next-toast="success"] { /* success variant */ }
   [data-next-toast="warning"] { /* warning variant */ }
   [data-next-toast="error"] { /* error variant */ }

With Tailwind Play CDN ``@apply`` is available inside a ``<style type="text/tailwindcss">`` block in the layout template.

.. code-block:: jinja
   :caption: layout.djx

   <style type="text/tailwindcss">
     [data-next-dialog] {
       @apply w-full max-w-lg rounded-lg border border-border
              bg-background text-foreground shadow-xl p-6;
     }
     [data-next-dialog]::backdrop {
       @apply bg-black/40;
     }
   </style>

The Tailwind ``@apply`` block is an alternative for a project that already runs Tailwind.

See also
--------

.. seealso::

   :doc:`scenarios` for the modal wizard walked from markup to handler.
   :doc:`/content/ref/partial-protocol` for the layer verbs, attributes, and events in tables.
