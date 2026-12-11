.. _topics-partial-rendering-comparison:

Zones and the router compared with htmx, Turbo, and Django Unicorn
==================================================================

Zones and the client router answer questions several mature projects already answer.
htmx, Turbo, and Django Unicorn each ship a working partial-update model, htmx and Turbo also speed up navigation, and for many projects one of them is the better choice.
This page sets the models side by side on axes that can be checked rather than argued, and then names where each alternative fits better.
Claims about the alternatives stay inside the model each project describes as its own, with no version-specific detail.

The thesis the page checks is that the whole set reaches further than any one part of it.
A zone request, a router navigation, a deferred boundary, and a realtime ``refresh`` all reach the same page view and run the same access rule and guard steps, and one runtime applies every answer under the closed protocol.
Assembling the same behaviour from htmx, Turbo, and Django Channels means a view or a consumer for each concern, and each of them carries its own copy of the access check of the page it serves.
:ref:`intro-why-one-feature` shows that difference on one feature built both ways.

.. contents::
   :local:
   :depth: 1

The axes at a glance
--------------------

.. list-table::
   :header-rows: 1
   :widths: 14 22 22 20 22

   * - Approach
     - Who authorizes the patch
     - Where the selector lives
     - With JavaScript off
     - Who owns the wire format
   * - next.dj zones
     - The page view.
       A zone request resolves the page body before any zone renders.
     - On the server.
       The wire carries zone names, and every address in an envelope is written by a handler.
     - The same URL answers the whole document, and the interaction stays an ordinary link or form post.
     - The project.
       One protocol backend from ``PARTIAL_BACKENDS`` serializes every envelope.
   * - htmx
     - The view the attribute points at, like any Django view.
     - In the markup, on the element that triggers the request.
     - It depends on the trigger.
       An attribute over a real link or form leaves the plain navigation in place.
     - htmx.
       The body is an HTML fragment and the ``HX-`` response headers steer the client.
   * - Turbo
     - The view behind the frame or the stream.
     - In the frame identifier on both sides, and in the target of a stream element.
     - Links and forms stay links and forms, and a frame renders its content in place.
     - Turbo.
       Frames and streams are custom elements with a fixed action vocabulary.
   * - Django Unicorn
     - The component class that handles the action, the way a view handles a request.
     - Neither side names one.
       The component is the unit that updates.
     - The component renders once and its interactions do not run.
     - Django Unicorn.
       The endpoint, the payload, and the state round trip belong to the library.
   * - Full page reload
     - The view, and the whole document is the answer.
     - Nowhere.
     - Unchanged.
       This is the baseline every other row falls back to.
     - HTML.

Who authorizes the patch
------------------------

Every model here can enforce access, because every model puts a server view behind the request.
The axis that separates them is how much of that enforcement comes for free.
In next.dj a zone request is the same URL as the page, and the unified page view resolves the page body before it hands the request to the zone branch.
A redirect, a login bounce, or a denial the page already performs therefore stands before any zone renders, without a second guard written for the partial path.

A zone rendered for another page re-runs that page's body resolution first, see :ref:`topics-partial-rendering-layers`.

htmx and Turbo place the same responsibility on the view the request reaches, which is the ordinary Django position and is neither better nor worse in itself.
The difference is that the region to update is chosen in the template rather than derived from the page the server has already authorized.
Unicorn moves the decision into a component class, so the class is where both the action and its permission checks live.

Where the selector lives
------------------------

This is the axis where the models genuinely disagree.
In next.dj a template declares an address with ``{% zone "name" %}``, the client sends zone names in ``X-Next-Zone``, and the server writes every target of every patch.
A batch renders every declared name it carries and drops the rest, and only a batch in which no name is declared is a 400 before any render.
A verb no registry holds fails with ``UnknownPatchOpError`` rather than reaching the browser.
The single raw CSS selector a patch may carry is written by the server as an escape hatch, so no selector travels from the browser to the server at any point.
The cost is that a new update surface is a template edit plus a handler, not an attribute.

htmx puts the target and the swap strategy on the element that fires the request, which is its central strength.
Reading the element tells the whole story of the interaction, and no server change is needed to point an update somewhere else.
The matching cost is that a selector in a template and the markup it addresses drift independently, and that a template author can point a swap at any region of the document.
htmx also offers the other direction through out-of-band swaps and response headers, so a server that wants to take the addressing back can.

Turbo splits the axis.
A frame is addressed by a matching identifier that has to exist on both the page and the response, so the address is shared markup rather than a selector.
A stream element carries its action and its target from the server, which is the position closest to zones in this table.

Unicorn removes the question by making the component the unit of update.
Neither side writes an address, and the whole component subtree is what the library reconciles.

With JavaScript off
-------------------

next.dj switches to a partial response only when the request carries ``X-Next-Request``, and the runtime stamps that header.
Without the runtime the same URL answers with the full document.
The client router takes over same-origin links and ``GET`` forms only through the runtime, so with JavaScript off every link navigates and every form posts as the browser would.
A filter form stays a GET form, a paginating link stays a link to the next page, and a form written with the ``{% form %}`` tag falls back to the ``POST`` then ``303`` then ``GET`` cycle.

htmx degrades according to how the trigger is written.
An attribute layered over a real link or a real form leaves a working navigation underneath it, while an attribute on an element that is neither has no fallback to degrade to.
Turbo layers on ordinary links and forms as its normal mode, so the no-script path is the plain HTML path.
Unicorn renders its component once on the server and then needs its runtime for every interaction after that.

Who owns the wire format
------------------------

next.dj treats the wire as a project decision.
``PARTIAL_BACKENDS`` holds one active protocol backend, and ``PartialProtocolBackend`` requires ``serialize_envelope``, ``stream_data``, and ``deserialize_envelope`` over the same envelope object.
The default serializes compact JSON under ``application/vnd.next.patches+json``, and a replacement changes the format without touching shaping or the registries.
The client side of the same seam is ``Next.partial.parseHook``, which turns a foreign content type into an envelope before the apply pipeline runs.
The cost of owning the format is that a custom envelope becomes a compatibility surface the project maintains itself, against a client that has to learn to read it.

htmx sends HTML, which needs no format decision at all and stays readable in the network panel.
Its steering vocabulary is the ``HX-`` response headers, defined by htmx.
Turbo defines a stream element with a fixed set of actions, extensible on the client, carried under its own content type.
Unicorn defines the endpoint and the state payload, which is what lets it round-trip component state without the application describing a wire at all.

.. _topics-partial-rendering-comparison-navigation:

Navigation compared
-------------------

The next.dj client router, Turbo Drive, and ``hx-boost`` each turn a click on a link into a fetch and a swap, so the page never tears down its window.
They differ in which links they take, what the server sends back, and what stays on screen.

.. list-table::
   :header-rows: 1
   :widths: 16 22 22 20 20

   * - Approach
     - Which links it takes
     - What the server sends
     - What stays on screen
     - Forms
   * - next.dj router
     - On by default, every same-origin link and ``GET`` form whose URL a page of the file router answers, see :ref:`topics-router-scope`.
       A link to a plain Django view loads as a document.
     - The slot of the deepest layout the old and the new page share, rendered by the same page view a document request runs, or the body when no layout matches.
     - Every shared layout, with its scroll positions, open menus, typed values, and running media.
     - A ``GET`` form navigates.
       A ``POST`` form goes through its action, never through the router.
   * - Turbo Drive
     - On by default, every same-origin link and form until ``data-turbo="false"`` opts one out.
     - The whole document.
     - The window, the document object, and the head assets the new head repeats.
       The body is replaced.
     - A submission is fetched, and the redirect that answers it is followed.
   * - ``hx-boost``
     - The links and forms inside an element carrying the attribute.
     - The whole response, swapped into the body by default.
     - The window and the head.
     - A ``GET`` and a ``POST`` form are both boosted.

The router knows the layout tree of every page, so it keeps the shared layouts on screen and asks the server for the part that changed, see :doc:`/content/topics/router/layouts`.
Turbo Drive and ``hx-boost`` know nothing of the server's layouts, so they work over any backend and any view, and the body is rebuilt on every visit.
The cost on the next.dj side is that a page has to come from the file router to be taken over, and that a page whose template holds a script the swap would lose loads whole, see :ref:`topics-router-browser-scripts`.

Where each alternative fits better
----------------------------------

htmx
~~~~

Reach for htmx when the interactions are few and local, when the project keeps its existing views and URLconf, or when the server is not Django at all.
Its model is smaller than a framework, its published body of patterns is far larger than this section, and it adds nothing to the request path on the server.
It is also the right tool when the people writing the interactions are the people writing the templates, since the whole behaviour is visible in the element.
next.dj does not compete with it on the same page, and :doc:`/content/howto/drive-form-actions-with-htmx` shows htmx driving a next.dj form action on a page whose bundled runtime is switched off.

Turbo
~~~~~

Reach for Turbo when the site is not built from next.dj pages.
Turbo Drive speeds up every same-origin link of any server, while the next.dj router takes over only the links to pages it renders through the page view, so a project made mostly of plain Django views gains more from Turbo Drive.
Turbo is also the established choice for a project that already follows Hotwire idioms or wraps its web views in a native shell.

Django Unicorn
~~~~~~~~~~~~~~

Reach for Unicorn when the natural unit is a stateful component whose state lives on the server between interactions.
A zone renders from the page context on every request, and next.dj keeps no per-component state between requests, so an interaction that needs remembered state puts it in the URL, the form, or the database.
The one server-held exception is the multi-step wizard, which stores step drafts through its own backend, by default in the Django session, and that is a wizard rather than a general component-state mechanism.
Unicorn is also the shorter path when a team wants reactive behaviour without writing an endpoint for each interaction.

.. _topics-partial-rendering-comparison-spa:

When an SPA is still the better fit
-----------------------------------

next.dj renders on the server for every interaction and keeps no client component state between requests, and a boundary delivers server-rendered HTML with no hydration, see :doc:`/content/intro/limitations`.
A single-page application built on a client framework stays the better choice in the cases below.

- The application has to work offline, since every next.dj interaction needs the server.
- The state of the screen outlives a page and changes faster than a round trip, as in a rich text editor, a canvas, or a spreadsheet grid.
- A mobile application or a third party consumes the same API, so a JSON API exists anyway and the browser can be one more client of it.

A project with one such screen among many ordinary ones keeps next.dj for the rest and mounts a Vue or React root inside a zone for that screen, see :doc:`framework-islands`.
An existing client screen moves to a page with a zone as :ref:`howto-replace-a-react-screen-with-pages-and-zones` shows.

Server push
-----------

This comparison covers request-driven partial updates.
Pushing an update to a browser that asked for nothing is a separate concern, and next.dj answers it with topics, replay, and presence rather than with zones alone.
See :doc:`/content/topics/realtime` and :doc:`sse`.

When zones are the better fit
-----------------------------

The whole set fits a project that wants one page view and one access rule behind every path, the zone request, the navigation, the deferred boundary, and the realtime ``refresh`` alike.
:ref:`intro-why-one-feature` builds one feature both ways.
The case for zones alone is narrower.
They fit a project that wants the server to stay the only author of what the browser does, so the partial path inherits the page's authorization and the no-script path stays structural rather than a discipline.

Everything this section documents is optional, and a next.dj site that declares no zone at all serves ordinary full pages.
:doc:`limitations` states where the model stops, and reading it beside this page completes the comparison.

See also
--------

.. seealso::

   :doc:`limitations` for the boundaries the model draws on purpose.
   :doc:`/content/topics/router/index` for the client router the navigation comparison describes.
   :doc:`extending` for the seams that open the protocol without forking the runtime.
   :doc:`/content/howto/drive-form-actions-with-htmx` for running htmx over a next.dj form action.
