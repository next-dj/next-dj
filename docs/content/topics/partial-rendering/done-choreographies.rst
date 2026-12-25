.. _topics-partial-rendering-done-choreographies:

Wizard done choreographies
==========================

A wizard inside a modal finishes on its last step.
The request is created, the modal closes, and the list on the page beneath it has to refresh.
This page compares the ways to drive that refresh.

The opening and the steps are identical for each of them, see :doc:`scenarios`.
The choreographies differ only in what ``done`` returns, what closes the layer, and how the list gets fresh data.

.. contents::
   :local:
   :depth: 1

Accept and re-GET
-----------------

This is the default.
The wizard closes the layer with a result, and the link that opened the modal re-fetches the zone it named in ``data-next-accepted``.
The wizard does not know the list exists.

The default choreography is the one :doc:`scenarios` walks through, from the ``done`` method that returns a ``layer.close`` and a toast to the re-GET the accepted zone earns.

The list re-renders through its own page view, with its own guards and middleware, on a request that carries the caller's cookies.
The wizard is portable.
It sits on any page without a change, and ``data-next-accepted`` moves with the markup.

The result a ``layer_close(result=...)`` carries reaches the page twice.
The runtime fires ``partial:layer-accepted`` with the result, and the ``Outcome.envelope`` of the request that carried the close holds the same envelope, see :doc:`/content/ref/client`.

Page-addressed morph in the response
------------------------------------

The wizard puts the morph of the list's zone into its own response, so one envelope closes the layer, refreshes the list, and shows the toast.

This addresses a zone of a foreign page through ``morph(zone=, page=)``, the one path the server takes to refresh a host-page zone from a ``done`` step.
The request carries ``X-Next-Origin`` with the path and query string of the page that hosts the layer, and ``return_path(request)`` reads that header back.
``page=`` takes that URL and renders the zone with the query string and the URL kwargs of the host, so a filtered list stays filtered.
``resolve_url_to_match`` answers whether the URL still names a page.
``page=`` also takes the file path of a page, which has no address of its own and renders at the address of the form page.

.. code-block:: python
   :caption: request/[step]/page.py

   from typing import Any

   from access.models import AccessRequest
   from django.http import Http404, HttpRequest, HttpResponse

   from next.forms import FormWizard, resolve_url_to_match, return_path
   from next.partial import Patches, is_partial_request

   class AccessRequestWizard(FormWizard):
       def done(
           self, request: HttpRequest, cleaned_data: dict[str, Any]
       ) -> HttpResponse:
           """Create the access request and patch the host page list in one response."""
           access_request = AccessRequest.objects.create(**cleaned_data)
           patches = Patches(request).layer_close(result={"id": access_request.pk})
           if is_partial_request(request):
               host = return_path(request)
               match = None if host is None else resolve_url_to_match(host, request)
               if match is None or match.page_path is None:
                   raise Http404
               patches.morph(zone="request-list", page=host)
           return patches.toast("Request created", variant="success").response(
               fallback=f"/request/{access_request.pk}/audit/"
           )

The ``is_partial_request`` guard keeps the morph out of a plain POST.
A step submitted inside the layer returns to the host, so the morph renders the list of the page under the modal.
A step submitted outside every layer returns to its own step page, see :ref:`partial-layer-submissions`.

The last step answers with all three operations in one envelope.

.. code-block:: json
   :caption: response body

   {
     "version": "9f3c2e1b",
     "ops": [
       {"op": "layer.close", "result": {"id": 42}},
       {"op": "morph", "target": {"zone": "request-list"},
        "html": "<div data-next-zone=\"request-list\">…</div>"},
       {"op": "toast", "text": "Request created", "variant": "success"}
     ]
   }

A ``morph(page=…)`` re-runs the foreign page's body resolution before rendering its zone.
A ``morph(zone=…)`` against the posted origin re-runs the body resolution of that page the same way.
The page's guards and redirects are honoured either way, so the list never travels in the response when the page would have denied the caller on its own request.
A denial surfaces as ``ForeignPageNotAuthorizedError`` rather than an empty morph.
A foreign page whose body resolves dynamically raises ``DynamicForeignPageError``, since it has no template to render the zone from.

``morph(page=)`` emits no ``context`` patch, while ``morph(zone=)`` against the origin page does whenever the zone has values to ship.
``Next.context`` therefore keeps the values it held for the host page after a page-addressed morph.
An explicit ``.context(...)`` names providers that are validated against the origin page, so it fits when those providers belong to the origin.
Otherwise the page re-GETs the zone, and the zone GET ships the context patch.

Close on poll
-------------

The last step hands the work to a background job, and the modal shows its progress until the job ends.
``done`` closes no layer.
It answers with a morph of the wizard zone in its progress state, and the zone polls the job and closes the layer from its own render through ``close=``, see :ref:`topics-partial-rendering-layers-close-from-state`.

.. code-block:: python
   :caption: request/[step]/page.py

   from typing import Any

   from access.models import AccessRequest, Provisioning
   from django.http import HttpRequest, HttpResponse

   from next import context
   from next.forms import FormWizard
   from next.partial import Patches

   @context("provisioning")
   def provisioning(request: HttpRequest) -> Provisioning | None:
       """Return the provisioning the visitor follows in this wizard, if any."""
       return Provisioning.followed_by(request)


   class AccessRequestWizard(FormWizard):
       def done(
           self, request: HttpRequest, cleaned_data: dict[str, Any]
       ) -> HttpResponse:
           """Create the access request and follow its provisioning in the layer."""
           access_request = AccessRequest.objects.create(**cleaned_data)
           Provisioning.start(request, access_request)
           return Patches(request).morph_zone("access-wizard").response(
               fallback=f"/request/{access_request.pk}/audit/"
           )

.. code-block:: jinja
   :caption: request/[step]/template.djx

   {% zone "access-wizard" poll=provisioning.poll_interval close=provisioning.outcome %}
     {% if provisioning %}
       <p>Provisioning request {{ provisioning.request_id }}, {{ provisioning.percent }}%</p>
     {% else %}
       {% form "access_request_wizard" validate="blur" %}…{% endform %}
     {% endif %}
   {% endzone %}

``Provisioning`` stands for a model of the job.
``followed_by`` returns the provisioning ``done`` started for the visitor until the visitor has seen it end.
``poll_interval`` returns ``"2s"`` while the job runs, and ``outcome`` returns ``None`` until the job ends and the mapping of its result afterwards.
The morph answers the last step with the zone in its progress state, so the layer stays open and the zone starts polling.
The first tick after the job ends carries ``data-next-close``, the runtime accepts the layer with the outcome as its result, and the opening link re-GETs ``request-list`` as in `Accept and re-GET`_.
The layer closes with no client script and no operation from the server.

The comparison
--------------

.. list-table::
   :header-rows: 1
   :widths: 19 27 27 27

   * - Dimension
     - Accept and re-GET
     - Page-addressed morph through ``page=``
     - Close on poll
   * - Round trips after the last step
     - Two, the close and then the list GET
     - One
     - One poll GET per interval until the job ends, then the list GET
   * - Coupling
     - ``done`` does not know the list, the opening link binds them
     - ``done`` names the zone of a foreign page
     - ``done`` does not know the list, and the zone decides the close from its own state
   * - List authorization
     - The list's own view, on a request with its cookies and middleware
     - The ``morph(page=)`` call re-runs the host page's body resolution before its zone renders
     - The list's own view, as in accept and re-GET
   * - Protocol surface
     - No new headers or addressing
     - Adds ``X-Next-Origin`` and the ``page=`` addressing of the builder
     - The ``close=`` option of the zone and its ``data-next-close`` attribute, no operation
   * - Wizard reuse
     - Drops onto any page, ``data-next-accepted`` moves with it
     - ``done`` hard-codes the zone or branches on the origin
     - Drops onto any page, ``data-next-accepted`` moves with it
   * - UX atomicity
     - A one-GET gap between close and list
     - Close, list, and toast apply in one envelope
     - The progress stays in the modal until the job ends, then a one-GET gap between close and list
   * - Without the runtime
     - A 303 to ``fallback``, and the list zone never renders because ``done`` builds no morph of it
     - A 303 to ``fallback``, because ``done`` builds the foreign morph only for a partial request
     - A 303 to ``fallback``, and the page there shows the state of its own render with no polling

The recommendation is accept and re-GET as the default.
The deciding argument is not the round trip but the authorization and the decoupling.
The re-GET keeps the list's rights where they live, in the list's view, and leaves the wizard portable.
Reach for the page-addressed morph when the one extra GET is genuinely visible and the wizard is dedicated to one host page.
Reach for close on poll when the last step starts work that ends after the response and the visitor waits for it in the modal.

A wizard that also runs on its own page
---------------------------------------

Every choreography here assumes the wizard sits in a layer.
A wizard whose steps also open as a standalone page has no layer to close there, and ``layer_close`` answering a form outside every layer closes nothing, so the toast would show over a finished form that never leaves.
The last step submitted inside a layer returns to the host, while one submitted on its own page returns to that step page, see :ref:`partial-layer-submissions`.
``done`` closes the layer in the first case and redirects with a flash message in the second.

.. code-block:: python
   :caption: request/[step]/page.py

   from typing import Any

   from access.models import AccessRequest
   from django.contrib import messages
   from django.http import HttpRequest, HttpResponse
   from django.shortcuts import redirect

   from next.forms import FormWizard, form_origin, return_path
   from next.partial import Patches

   class AccessRequestWizard(FormWizard):
       def done(
           self, request: HttpRequest, cleaned_data: dict[str, Any]
       ) -> HttpResponse:
           """Create the access request, closing its layer or leaving its page."""
           access_request = AccessRequest.objects.create(**cleaned_data)
           origin = form_origin(request)
           if origin is not None and return_path(request) != origin.origin:
               return (
                   Patches(request)
                   .layer_close(result={"id": access_request.pk})
                   .toast("Request created", variant="success")
                   .response()
               )
           messages.success(request, "Request created")
           return redirect(f"/request/{access_request.pk}/audit/")

The redirect reaches the audit page under the runtime as a ``visit`` and without it as a plain redirect, and the page shows the message once.
A ``Patches`` answer that a request without the runtime receives degrades the same way, because ``response`` turns its queued toasts into messages before the 303 to ``fallback``, see :ref:`partial-toasts-without-runtime`.

See also
--------

.. seealso::

   :doc:`scenarios` for the full modal wizard scenario.
   :doc:`/content/ref/partial-protocol` for the ``layer.close`` and ``morph`` verbs, the ``data-next-close`` attribute, and the ``X-Next-Origin`` header.
