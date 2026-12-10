.. _howto-htmx:

Drive form actions with htmx
============================

Problem
-------

You want a form to submit over htmx and swap only its own region, instead of a full page navigation.

Prerequisites
-------------

The bundled client runtime is injected into every rendered page by default, and it claims the submit of any form carrying ``data-next-action``, which the ``{% form %}`` tag always writes.
htmx drives the form only when that runtime is off the page, so a project that hands its forms to htmx turns the injection off.

.. code-block:: python
   :caption: config/settings.py, the added keys

   NEXT_FRAMEWORK = {
       "NEXT_JS_OPTIONS": {"policy": "disabled"},
   }

The two runtimes never claim the same ``data-next-action`` form.
See :ref:`Runtime script options <topics-assets-js-runtime-script-options>` for the other injection policies.

Solution
--------

Pass ``hx-*`` attributes through the ``{% form %}`` tag.
The tag reserves ``action``, ``method``, the ``data-next-*`` prefix, and the partial parameters ``validate``, ``trigger``, ``debounce``, ``zone``, and ``key``.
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

   {% form "contact_form" hx-boost="true" hx-select="#contact" hx-target="#contact" hx-swap="outerHTML" %}
     <div id="contact">
       {{ form.as_div }}
       <button type="submit">Send</button>
     </div>
   {% endform %}

A submission from this markup takes one of the flows below.

Invalid submission.
   The dispatcher re-renders the full origin page with HTTP 200 and the bound failing form.
   ``hx-select`` extracts ``#contact`` from that page and swaps it into the target, so the entered values and the field errors land in place.
   The ``hx-*`` attributes are part of the re-rendered markup, so the next submission behaves the same way.

Valid submission.
   The handler answers with a redirect, the request machinery follows it before htmx sees the response, and the selected fragment of the destination page lands in the target.

Post explicitly with ``{% action_url %}``
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The ``{% action_url %}`` tag returns the dispatch endpoint for an action name, resolved with the same page scoping as ``{% form %}``.
Assign it to a variable and pass it as ``hx-post`` when explicit htmx wiring is preferred over boosting.

.. code-block:: jinja
   :caption: contact/pages/contact/template.djx

   {% action_url "contact_form" as contact_endpoint %}
   {% form "contact_form" hx-post=contact_endpoint hx-select="#contact" hx-target="#contact" hx-swap="outerHTML" %}
     <div id="contact">
       {{ form.as_div }}
       <button type="submit">Send</button>
     </div>
   {% endform %}

htmx serialises the form on submit, so the hidden ``csrfmiddlewaretoken`` and ``_next_form_origin`` inputs that the tag emits travel with the request.
Keep ``hx-post`` on the ``<form>`` element for that reason.
An ``hx-post`` on an element outside the form would post without those fields and the dispatcher could not validate or re-render.

Address the form from scripts
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The opening tag carries ``data-next-action`` with the action UID, the registry identity that also names the dispatch URL.
Client-side code selects the form through that attribute instead of parsing the ``action`` URL.

.. code-block:: javascript
   :caption: selecting the form element

   const form = document.querySelector('form[data-next-action]');

Distinguish re-render from redirect
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

An invalid submission answers with the headers ``X-Next-Form: invalid`` and ``X-Next-Action: <uid>``.
A successful submission redirects, the redirect is followed transparently, and the final response carries neither header.
An htmx event listener reads the headers to tell the outcomes apart.

.. code-block:: html
   :caption: reacting to a validation failure

   <script>
     document.body.addEventListener("htmx:afterRequest", (event) => {
       const xhr = event.detail.xhr;
       if (xhr.getResponseHeader("X-Next-Form") === "invalid") {
         const uid = xhr.getResponseHeader("X-Next-Action");
         document.querySelector(`form[data-next-action="${uid}"]`).classList.add("has-errors");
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
Only the ``#contact`` region swaps, the entered values stay, and the errors show.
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
