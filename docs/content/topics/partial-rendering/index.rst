.. _topics-partial-rendering:

Partial rendering
=================

Partial rendering updates a slice of a page instead of reloading the whole document.
A form re-renders only the form that failed, a filter swaps only the result list, a modal carries a wizard, and a stream pushes fresh results to every open tab.
Every form and link in this section is layered on the ``POST`` then ``303`` then ``GET`` flow the framework already serves, so it degrades to a full page cycle when JavaScript is off.
The mechanisms the runtime alone drives are listed in :ref:`topics-partial-rendering-limitations-no-script`.

.. rubric:: Minimum to know

An ordinary page with a filter, a paginated list, or a modal needs the terms below.

- A :term:`zone` is a named slice of a page template, wrapped in ``{% zone "name" %}``, that the server can render on its own.
  It renders with the page and reloads on demand, while a deferred boundary is a component that renders after the page, see :doc:`/content/topics/boundaries/index`.
- A :term:`patch` is one DOM operation the server writes and the client runtime applies, so no selector or swap strategy travels from the browser to the server.
  The one raw CSS selector a patch may carry, the ``css`` target, is written by the server, see :ref:`topics-partial-rendering-comparison`.
- A :term:`morph`, the default patch verb, updates the nodes already on screen to match the fresh HTML, so focus, the caret, and typed values survive.
- A :term:`layer` is a modal stacked over the page, opened by a ``data-next-layer`` link or by a handler, see :doc:`layers`.

The patch envelope, row keys, intercepting routes, streams, and custom verbs are advanced, and the pages under Concepts introduce each one where it matters.

Read :doc:`comparison` when the open question is whether to reach for zones at all rather than for htmx, Turbo, or Django Unicorn.
Read the Notes tutorial part that adds zones, :doc:`/content/intro/tutorial06`, for a first guided pass, and :doc:`scenarios` once the question is settled.
The rest of the section deepens one concern at a time.

.. rubric:: Orientation

:doc:`comparison`
   Zones and the client router set beside htmx, Turbo, and Django Unicorn on checkable axes, where each alternative is the better fit, and when an SPA is.

.. rubric:: Worked scenarios

:doc:`scenarios`
   Scenarios from task to markup to handler, from neighbouring forms and inline validation to an auto-submitting filter, pagination and infinite scroll, a live stream, a modal wizard that refreshes a list, and a table that loads when it scrolls into view.

.. rubric:: Concepts

:doc:`how-it-works`
   One partial update followed end to end, from the zone in the template to the envelope on the wire to the morph in the browser.

:doc:`zones`
   What a zone buys over the extract-morph default that updates a page with no zone, zone assets, polling, refreshing, the order of answers that cross, the wrapper element, row keys, and the placement rules the checks enforce.

:doc:`layers`
   Modals opened from a link or from a handler, the zone each one loads, and the CSS hooks the runtime leaves behind.

:doc:`done-choreographies`
   The ways a wizard inside a modal refreshes the list on the page beneath it, compared.

:doc:`co-located-js`
   Idioms for co-located JavaScript that survives a partial update, and the one anti-pattern that does not.

:doc:`framework-islands`
   Mounting a Vue or React root into a zone and unmounting it cleanly, through the events and the preservation attribute the runtime ships.

:doc:`sse`
   Streaming patch envelopes to the browser over Server-Sent Events, the WSGI and ASGI contract, and the refresh fan-out pattern.

:doc:`extending`
   The seams that open the protocol to an application, a custom verb, a server-pushed context value, a server-fired event, and a wire format of its own.

.. rubric:: Reference

:doc:`limitations`
   The boundaries the model draws on purpose, from the synchronous zone render to the single active backend, and what to reach for at each one.

:doc:`reference`
   The names most pages use, and where the protocol reference records the rest.

.. seealso::

   :doc:`/content/topics/boundaries/index` for ``loading.djx``, ``error.djx``, the delivery modes of a component that loads later, and streamed pages.
   :doc:`/content/topics/realtime` for topics, replay, presence, and the WebSocket transport.
   :doc:`/content/security/csp-and-nonce` for serving the runtime under a Content Security Policy.

.. toctree::
   :hidden:
   :maxdepth: 1

   comparison
   scenarios
   how-it-works
   zones
   layers
   done-choreographies
   co-located-js
   framework-islands
   sse
   extending
   limitations
   reference
