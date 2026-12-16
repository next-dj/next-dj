.. _topics-partial-rendering-how-it-works:

How a partial request flows
===========================

A partial update is one request and one response laid over the ordinary page cycle.
The server authors every DOM operation, the client applies it, and the browser sends zone names rather than selectors or swap strategies.
The server writes every address a patch carries, the raw ``css`` selector target included.
This page follows one update end to end, a catalogue page narrowing its result list as the user types.

.. contents::
   :local:
   :depth: 1

The zone in the template
------------------------

A ``{% zone %}`` block marks the slice of a page template the server can re-render on its own.

.. code-block:: jinja
   :caption: catalog/template.djx

   {% zone "catalog-results" %}
     {% for product in page_obj %}
       <p data-next-key="{{ product.pk }}">{{ product.title }}</p>
     {% endfor %}
   {% endzone %}

The tag wraps the body in ``<div data-next-zone="catalog-results">``, which is the address the server patches later.
A zone is an optimisation rather than required markup, and :doc:`zones` covers what the default without one costs.

The request
-----------

An interaction issues a partial request instead of a full navigation.
A form submit, an auto-submitting filter, a paginating link, a deferred component entering the viewport, and a Server-Sent Events message all reach the same pipeline.

.. code-block:: http
   :caption: request

   GET /catalog/?q=ban HTTP/1.1
   X-Next-Request: 1
   Accept: application/vnd.next.patches+json, text/html;q=0.9
   X-Next-Zone: catalog-results

``X-Next-Request`` is the switch the server reads to choose a partial response over the full page, and ``X-Next-Zone`` names the zones to render, comma-joined for a batch.
:ref:`ref-partial-protocol-request-headers` lists the other headers of the namespace.

The envelope
------------

The server renders the named zone alone and serializes the result through the configured ``PARTIAL_BACKENDS`` backend.

.. code-block:: json
   :caption: response body

   {
     "version": "9f3c2e1b",
     "ops": [
       {"op": "morph", "target": {"zone": "catalog-results"},
        "html": "<div data-next-zone=\"catalog-results\">…</div>"}
     ],
     "assets": [],
     "form": null
   }

Every operation and every address is authored by the server, so the client is never asked to do anything the server did not name.
``version`` is the asset version the envelope was built under.
The client compares it against the version it already holds and answers with one full reload when the two disagree, see :doc:`/content/ref/partial-protocol`.
:doc:`/content/ref/partial-protocol` lists the verbs, the addresses, the manifest fields, and the headers in tables.

The view branches into that zone response before the page renders, so the layout chain is never rendered and no markup is produced only to be dropped.
The addressed bodies still render against the page context, and only the ``@context`` callables the bodies read run for the batch, see :ref:`topics-context-zone-render`.
Data that is expensive to produce guards itself with ``zone_requested``, which keeps it off the full render too, see :doc:`/content/ref/partial`.
See :doc:`/content/internals/request-lifecycle` for where the view branches.

.. note::

   The HTML a patch carries is inserted as written and is not sanitized.
   The client removes every executable ``<script>`` element and nothing else, so a data block of a type such as ``application/json``, ``text/template``, or ``text/html`` arrives as written.
   Escape user content on the server before it reaches a patch, including content that project code later inserts from such a block.

The apply
---------

The client resolves ``catalog-results`` inside the page that GET fetched and morphs the live wrapper against the new markup.
The morph reconciles the subtree in place, so focus, the caret, and a field the user is editing survive the update, and a row matched by ``data-next-key`` keeps its own state.
After the operations apply, ``next:mounted`` fires on every touched node, and before a node detaches ``next:removed`` fires on it.

Without the runtime the same URL answers with the whole document, so the filter stays a plain GET form and the page reloads.

See also
--------

.. seealso::

   :doc:`scenarios` for the same flow shown as concrete tasks.
   :doc:`/content/ref/partial-protocol` for the verbs, headers, and attributes in tables.
   :doc:`/content/ref/client` for the ``window.Next`` runtime that applies the envelope.
