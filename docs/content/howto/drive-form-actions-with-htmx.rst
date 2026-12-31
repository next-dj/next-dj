.. _howto-htmx:

Drive form actions with htmx
============================

Problem
-------

You want a form to submit over htmx and swap only its own region, instead of a full page navigation.

Prerequisites
-------------

The project serves htmx 2.x, and the root layout loads it with a ``<script>`` tag in ``<head>``.

The bundled client runtime stays on.
A handler that cancels the submit of a form owns that form, because the runtime listens on the document and leaves a cancelled submit alone.
htmx cancels the submit on the element it processed, so htmx owns that form whichever of the two scripts loads first.
The client router treats a click that htmx cancelled the same way.
A form that htmx has not processed posts through the runtime.

Solution
--------

Pass ``hx-*`` attributes through the ``{% form %}`` tag.
The tag reserves ``action``, ``method``, the ``data-next-*`` prefix, the partial parameters ``validate``, ``debounce``, ``zone``, and ``key``, and it refuses ``trigger``.
Every ``hx-*`` attribute lands on the ``<form>`` element unchanged.
Boost the form with ``hx-boost`` and carve its region out of the response with ``hx-select``.
Verified with django-htmx 1.19 and later.

The dispatcher answers an invalid submission with the complete origin page, not a fragment, so ``hx-select`` carves the form region out of it.

Walkthrough
-----------

Boost the form
~~~~~~~~~~~~~~

A boosted form submits to its own ``action`` attribute over AJAX, and the tag has already pointed ``action`` at the dispatch endpoint.

.. code-block:: jinja
   :caption: contact/pages/contact/template.djx

   {% form "contact_form" id="contact" hx-boost="true" hx-replace-url=request.get_full_path hx-sync="this:drop" hx-select="#contact" hx-target="#contact" hx-swap="outerHTML" %}
     {{ form.as_div }}
     <button type="submit">Send</button>
   {% endform %}

The ``id`` stands on the form itself, so htmx replaces the hidden fields together with the visible ones.
One of them is ``_next_form_number``, the number that runs the action once, see :ref:`topics-forms-actions-repeats`.
With the ``id`` on an element inside the form the number of the first message would stay, and the server would turn every later message away as a repeat.

``hx-replace-url=request.get_full_path`` keeps the address of the page.
htmx pushes the request URL of a boosted element into the history, so without the attribute the address bar holds the dispatch URL after an invalid submission, and a reload of that URL answers 405.
``hx-push-url="false"`` is no substitute, since some releases of htmx 2, 2.0.10 among them, push that URL on a boosted form in spite of it.

``hx-sync="this:drop"`` drops a second press while the first request is in flight.
The number of the form keeps a second press from running the action again either way, and the attribute spares its request.
On a page a cache may show again the number is empty, and htmx sends it as it stands, so there the attribute is the only guard, see :ref:`topics-caching-forms`.

A submission from this markup takes one of the flows below.

Invalid submission.
   The dispatcher re-renders the full origin page with HTTP 200 and the bound failing form.
   ``hx-select`` extracts the ``#contact`` form from that page and swaps it into the target, so the entered values and the field errors land in place.
   The new ``<form>`` carries the same ``hx-*`` attributes and htmx processes it, so the next submission behaves the same way.

Valid submission.
   The handler answers with a redirect, the request machinery follows it before htmx sees the response, and the selected fragment of the destination page lands in the target.

Post explicitly with ``{% action_url %}``
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The ``{% action_url %}`` tag returns the dispatch endpoint for an action name, resolved with the same page scoping as ``{% form %}``.
Assign it to a variable and pass it as ``hx-post`` when explicit htmx wiring is preferred over boosting.

.. code-block:: jinja
   :caption: contact/pages/contact/template.djx

   {% action_url "contact_form" as contact_endpoint %}
   {% form "contact_form" id="contact" hx-post=contact_endpoint hx-sync="this:drop" hx-select="#contact" hx-target="#contact" hx-swap="outerHTML" %}
     {{ form.as_div }}
     <button type="submit">Send</button>
   {% endform %}

htmx serialises the form on submit, so the hidden ``csrfmiddlewaretoken``, ``_next_form_origin``, and ``_next_form_number`` inputs that the tag emits travel with the request, and so do ``_next_form_key`` of a tag with ``key=`` and ``_next_form_record`` of a ``ModelForm`` or a model formset.
Keep ``hx-post`` on the ``<form>`` element for that reason.
An ``hx-post`` on an element outside the form would post without those fields and the dispatcher could not validate or re-render.
A page that defers its CSRF token renders no ``csrfmiddlewaretoken`` input, so Django refuses the htmx request with 403, see :doc:`/content/security/csrf-and-forms`.

Process the elements the runtime brings
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

htmx processes the elements present when the document loads and the elements it swaps in itself.
It does not process a page the client router swaps in or an element a patch brings, so the runtime would post that form.
Register a mount callback that hands each such element to htmx.

.. code-block:: javascript
   :caption: contact/pages/layout.js, beside the root layout

   Next.partial.onMount("[hx-boost],[hx-post]", (el) => htmx.process(el));

A project that writes ``hx-get`` or another request attribute on such an element adds it to the selector.

Keep the router off a boosted region
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

htmx cancels the click on a boosted link, so the router does not navigate it.
The router still prefetches the link on hover, a request htmx never uses.
``data-next-router="off"`` on the boosted region stops the prefetch.

.. code-block:: jinja
   :caption: contact/pages/layout.djx, a boosted region

   <nav hx-boost="true" data-next-router="off">
     <a href="/about/">About</a>
   </nav>

Address the form from scripts
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The opening tag carries ``data-next-action`` with the action UID, the registry identity that also names the dispatch URL.
Client-side code selects the form through that attribute instead of parsing the ``action`` URL.
Every form of one action carries the same UID, so ``querySelectorAll`` returns all of them.

.. code-block:: javascript
   :caption: selecting the forms of one action, ``uid`` read from ``X-Next-Action``

   const forms = document.querySelectorAll(`form[data-next-action="${uid}"]`);

Distinguish re-render from redirect
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

An invalid submission answers with the headers ``X-Next-Form: invalid`` and ``X-Next-Action: <uid>``.
A successful submission redirects, the redirect is followed transparently, and the final response carries neither header.
An htmx event listener reads the headers to tell the outcomes apart.
``htmx:afterSettle`` fires on the form the answer put in place, so ``event.detail.elt`` marks that form among several of one action.

.. code-block:: html
   :caption: reacting to a validation failure

   <script>
     document.body.addEventListener("htmx:afterSettle", (event) => {
       const { xhr, elt } = event.detail;
       if (xhr.getResponseHeader("X-Next-Form") === "invalid") {
         elt.classList.add("has-errors");
       }
     });
   </script>

Branch on ``request.htmx`` with django-htmx
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The django-htmx middleware coexists with the dispatcher and annotates every request, so ``on_valid`` and action handlers branch on ``request.htmx``.

.. code-block:: python
   :caption: config/settings.py, the MIDDLEWARE list

   MIDDLEWARE = [
       # ...
       "django_htmx.middleware.HtmxMiddleware",
   ]

.. code-block:: python
   :caption: contact/pages/contact/page.py

   from django import forms
   from django.http import HttpRequest, HttpResponseRedirect

   from next.forms import Form

   class ContactForm(Form):
       name = forms.CharField(max_length=100)
       email = forms.EmailField()

       def on_valid(self, request: HttpRequest) -> HttpResponseRedirect:
           if request.htmx:
               return HttpResponseRedirect("/contact/thanks-fragment/")
           return HttpResponseRedirect("/contact/thanks/")

Verification
------------

Submit the form with an invalid value in the browser.
Only the ``#contact`` form swaps, the entered values stay, and the errors show.
A ``NextClient`` test asserts the server side of the same flow.

.. code-block:: python
   :caption: tests/test_contact_htmx.py

   from next.testing.client import NextClient

   def test_invalid_submit_signals_rerender() -> None:
       client = NextClient()
       resp = client.post_action(
           "contact_form",
           {"name": "Ada", "email": "nope"},
           origin="/contact/",
           headers={"hx-request": "true"},
       )
       assert resp.status_code == 200
       assert resp["X-Next-Form"] == "invalid"
       assert 'value="Ada"' in resp.content.decode()

See also
--------

.. seealso::

   :doc:`/content/topics/forms/templates` for attribute passthrough and the reserved names.
   :doc:`/content/topics/forms/validation-rerender` for the re-render contract and the headers.
   :doc:`test-a-page-with-actions` for the testing pattern.
