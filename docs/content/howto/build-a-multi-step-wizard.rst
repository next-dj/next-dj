.. _howto-multi-step-wizard:

Build a multi-step wizard
=========================

Problem
-------

You want a multi-step form that gathers data across several screens and writes one row at the end, without hand-rolling step routing or session juggling.

Solution
--------

Declare a ``next.forms.FormWizard`` with one form per step under ``Meta.steps``.
Put the wizard on a route that captures the step segment.
Implement ``done`` to create the row from the merged cleaned data.

Walkthrough
-----------

Declare the steps and wizard
~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Each data step is an ordinary ``ModelForm`` over the target model, and the final step only confirms the merged request.
The wizard lists them in order.

.. code-block:: python
   :caption: access/pages/request/[step]/page.py

   from typing import Any

   from access.models import AccessRequest
   from django import forms
   from django.http import HttpRequest, HttpResponse, HttpResponseRedirect

   from next.forms import FormWizard

   class IdentityStep(forms.ModelForm):
       class Meta:
           model = AccessRequest
           fields = ["full_name", "email", "team"]

   class ScopeStep(forms.ModelForm):
       class Meta:
           model = AccessRequest
           fields = ["project_slug", "reason", "expires_in_days"]

   class ApprovalStep(forms.Form):
       """Final step that only confirms the merged request."""

   class AccessRequestWizard(FormWizard):
       class Meta:
           steps = [
               ("identity", IdentityStep),
               ("scope", ScopeStep),
               ("approval", ApprovalStep),
           ]

       def done(self, request: HttpRequest, cleaned_data: dict[str, Any]) -> HttpResponse:
           obj = AccessRequest.objects.create(**cleaned_data)
           return HttpResponseRedirect(f"/request/{obj.pk}/audit/")

Subclassing registers the wizard as the ``access_request_wizard`` action, and the default ``Meta.url_param`` of ``"step"`` matches the ``[step]`` route segment with no extra configuration.
Every step form subclasses ``django.forms`` directly because a step is not a standalone action and has nothing to register.
A step built on a ``next.forms`` base registers as its own form action unless it sets ``Meta.abstract = True``, which leaves a live POST endpoint beside the wizard.
On a ``ModelForm`` step that endpoint also saves a partial row outside the wizard flow, because the default ``on_valid`` saves before it redirects.
:doc:`/content/topics/forms/wizard` covers the registration, scope, and ``Meta.steps`` semantics in depth.

Route through the step segment
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The page directory is ``request/[step]/``, so the route captures a ``step`` kwarg that the wizard reads to pick the current step and swaps when it advances.
See :doc:`/content/topics/forms/wizard` for the routing and back-navigation rules.

Render the wizard
~~~~~~~~~~~~~~~~~

The ``{% form %}`` tag publishes ``form`` for the current step and ``wizard`` for navigation.

.. code-block:: jinja
   :caption: access/pages/request/[step]/template.djx

   {% for message in messages %}
     <p role="status">{{ message }}</p>
   {% endfor %}
   {% form "access_request_wizard" %}
     {{ form.as_p }}
     <button type="submit">
       {% if wizard.is_last %}Submit request{% else %}Continue{% endif %}
     </button>
   {% endform %}

A valid step saves its draft and advances, the final step calls ``done``, and an invalid step re-renders with errors.
A page left open in another tab can hold answers that changed since, and the wizard turns it away with a form error or with a message on the step to continue from.
``form.as_p`` prints the form errors, and the loop prints the messages, see :ref:`topics-forms-wizard-passes`.
Per-step drafts persist through the configured wizard backend (see :doc:`/content/topics/forms/wizard-backend`).
The final step is never stored, so it renders without an answer whenever the visitor reaches it, and a field that should not sit in the session, such as an upload or a secret, belongs on it.
A back link or a progress indicator builds on ``wizard.goto`` and ``wizard.step_names``, see the wizard template API in :doc:`/content/topics/forms/wizard`.

Finalise the wizard
~~~~~~~~~~~~~~~~~~~

``done`` receives the merged cleaned data of every step, so for ModelForm steps over one model the dict maps straight onto the constructor.
The ``create`` call in the wizard above is the whole finaliser.
``done`` redirects to a result page rather than back to the wizard, because a successful finish clears the stored drafts and the wizard route would render an emptied final step.
The result page here is the per-request audit page of the ``audit-forms`` example, and any routed page outside the ``[step]`` segment works.
:doc:`/content/topics/forms/wizard` documents the ``done`` contract and its return-value coercion.
A second press of the final button does not run ``done`` again and gets the same answer, provided every process shares the cache of the claims, see :ref:`topics-forms-wizard-once`.

Refuse a pass that cannot finish
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A rule the step forms cannot check alone, such as one open request per person and project, refuses from ``done`` with a :class:`~django.core.exceptions.ValidationError`.

.. code-block:: python
   :caption: access/pages/request/[step]/page.py, the finaliser with a refusal

   from django.core.exceptions import ValidationError

   class AccessRequestWizard(FormWizard):
       ...

       def done(self, request: HttpRequest, cleaned_data: dict[str, Any]) -> HttpResponse:
           open_requests = AccessRequest.objects.filter(
               email=cleaned_data["email"], project_slug=cleaned_data["project_slug"]
           )
           if open_requests.exists():
               raise ValidationError({"email": "You already have an open request for this project."})
           obj = AccessRequest.objects.create(**cleaned_data)
           return HttpResponseRedirect(f"/request/{obj.pk}/audit/")

The refusal rolls back every write ``done`` made before it and re-renders the final step with the message among its non-field errors, since ``email`` belongs to the first step.
``form.as_p`` shows it, and a template that lays out its fields by hand renders ``{{ form.non_field_errors }}`` itself.
The drafts of the earlier steps stay, so the visitor goes back to the first step, changes the address or the project, and submits the final step again.
A ``done`` that returns any response, an error status included, ends the pass and clears the drafts, so a ``ValidationError`` is the way to answer the visitor and keep them.

Verification
------------

Walk the flow once.
Fill the first step, advance through the rest, and confirm the final submission creates one row.
Use the browser back button on an earlier step and confirm the values you entered reappear.
Open the wizard in two tabs, change an answer of an earlier step in one, and confirm that the other is told about it on its next submission.

A test asserts the same flow with ``NextClient``.
The dispatcher resolves the ``origin`` path against the URLconf, the ``[step]`` segment yields the current step, and the next-step redirect derives from the same path.
``post_action(..., origin=...)`` fills the ``_next_form_origin`` field the ``{% form %}`` tag would emit.
It posts no ``_next_form_pass``, so the wizard compares no page with the draft here.
A test of two tabs reads that field from each page with ``hidden_fields`` of ``next.testing`` and posts it back.

.. code-block:: python
   :caption: tests/test_wizard.py

   from access.models import AccessRequest

   from next.testing.client import NextClient

   def post_step(client, step, data):
       return client.post_action("access_request_wizard", data, origin=f"/request/{step}/")

   def test_wizard_flow(db) -> None:
       client = NextClient()
       post_step(client, "identity", {"full_name": "Ada", "email": "ada@example.com", "team": "core"})
       post_step(client, "scope", {"project_slug": "atlas", "reason": "audit", "expires_in_days": 7})
       post_step(client, "approval", {})
       assert AccessRequest.objects.filter(email="ada@example.com").exists()

Each ``post_step`` targets one step through its ``origin`` path.
The final step's submission triggers ``done`` and the row appears.

See also
--------

.. seealso::

   :doc:`/content/topics/forms/wizard` for the wizard topic guide.
   :doc:`/content/topics/forms/wizard-backend` for the wizard backend.
   :doc:`/content/topics/forms/modelforms` for the ModelForm steps.
   :doc:`use-modelform-for-crud` for the single-form CRUD pattern.
