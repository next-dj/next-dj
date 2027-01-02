.. _topics-partial-rendering-reference:

Partial rendering quick reference
=================================

Most pages that update in place use only the names below.
The full tables of the protocol live under the API reference, and the last section of this page says where each one is.

The names most pages use
------------------------

.. list-table::
   :header-rows: 1
   :widths: 36 64

   * - Name
     - What it does
   * - ``{% zone "name" %}`` and ``{% endzone %}``
     - Declares a zone, a slice of the template the server can render on its own, see :doc:`zones`.
   * - ``data-next-target="name"``
     - On a ``GET`` form or a link, names the zone the request re-renders, so a filter or a pagination link swaps only that zone.
   * - ``data-next-key``
     - On a repeated row, pairs the row with the node already on screen, so a morph keeps it instead of duplicating it.
   * - ``Patches(request).morph_zone("name").response()``
     - In an action handler, re-renders a zone and answers with the envelope, or with a ``303`` redirect when the request came without the runtime.
   * - ``Patches(request).refresh(zone="name")``
     - Asks the browser to fetch the zone again with its own cookies, the operation a realtime ``publish`` carries, see :ref:`topics-partial-rendering-zones-refresh`.
       ``within="1s"`` lets the refreshes of one zone inside a second share a GET.
   * - ``Next.partial.refresh("name")``
     - Asks for the same from a script, with ``{ within: "1s" }`` as the window.
   * - ``is_partial_request(request)``
     - Tells a handler whether the runtime sent the request, so it can answer with a patch or with the page cycle.
   * - ``in_layer(request)``
     - Tells a handler or a context function whether the request came from inside a layer, see :ref:`ref-partial-in-layer`.

Where the full tables live
--------------------------

:doc:`/content/ref/partial-protocol`
   The envelope fields, the patch verbs, the request and response headers with their ``Vary``, the status codes, the ``{% more %}`` options and pagers, the accepted value of every ``data-next-*`` attribute, the ``partial:error`` kinds, and the ``PARTIAL_BACKENDS`` settings.

:doc:`/content/ref/partial`
   The Python API of ``next.partial``, the ``Patches`` builder, the zone helpers, the stream classes, and the protocol backend.

:doc:`/content/ref/client`
   The ``window.Next`` runtime, its events, the author and the reader of every ``data-next-*`` attribute, and the router surface.

:doc:`/content/ref/template-tags`
   The ``{% zone %}``, ``{% form %}``, and ``{% more %}`` tags with their parameters.

.. seealso::

   :doc:`scenarios` for each of these names in the context of a task.
   :doc:`how-it-works` for one partial update followed end to end.
