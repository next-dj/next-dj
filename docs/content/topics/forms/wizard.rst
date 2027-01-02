.. _topics-forms-wizard:

Form wizards
============

A ``next.forms.FormWizard`` routes a sequence of step forms across requests, stores the draft of each step another step follows, and finalises once on the last step.
Each step is a plain ``django.forms.Form`` or ``django.forms.ModelForm``.

.. contents::
   :local:
   :depth: 2

Mental model
------------

One wizard is one registered action.
Subclassing ``next.forms.FormWizard`` registers the class through the ``__init_subclass__`` hook the moment Python runs the ``class`` statement, exactly like a plain form.
The action name is the ``snake_case`` of the class name, so ``AccessRequestWizard`` becomes ``access_request_wizard``.

The scope rules match plain forms.
A wizard declared in an anchor file, ``page.py`` or ``component.py`` by default, is page-scoped and keyed to that file.
A wizard declared anywhere else is shared and reachable project-wide, and ``Meta.scope`` pins either choice.
See :doc:`actions` for the anchor-file rule and the ``NEXT_FRAMEWORK["FORM_ANCHOR_FILES"]`` setting that names the anchor files.

The access guards also match plain forms.
``Meta.login_required`` and ``Meta.permission_required`` on the wizard class guard its endpoint, and the guard is enforced on every step submission, not only the final one.
A wizard that subclasses a guarded base and declares its own ``Meta`` keeps every access key of the base that its own ``Meta`` does not state, as a form does.
``Meta.transport = "any"`` lets the wizard post through an open WebSocket like any other action, see :ref:`topics-forms-actions-transport`.
See :ref:`topics-forms-actions-guards` for the semantics and the inheritance rule.

A wizard also accepts the dynamic ``check_permissions`` classmethod for a per-request decision.
It is enforced per step POST, before the step form binds, so a denied step writes no storage.
The wizard class itself carries no object-level hook, though a step form built on a ``next.forms`` base does, see `How step forms differ from standalone forms`_.
See :ref:`topics-forms-actions-dynamic-guards` for the hook contract.

.. code-block:: python
   :caption: a per-request gate on the wizard class

   @classmethod
   def check_permissions(cls, request: HttpRequest) -> PermissionOutcome:
       return request.POST.get("policy_acknowledged") == "on"

The hook resolves its parameters through the injector, so a per-request gate reads the request or any registered dependency, and a denial leaves the step draft untouched.

The step pages carry their own authorization alongside both guards.
A step POST authorizes the page its origin names before the wizard binds anything, and a partial step transition authorizes the next step's page before rendering that step's zone.
That check covers the declared access rule of the next step's page, meaning login, permission, and inherited rules, and the guard steps of that page.
A step URL that resolves to another page than the one the step was posted from takes the plain step redirect as well, since the URL follows the posted origin.
A next step that denies the transition is answered with the plain step redirect a client without the runtime follows anyway, so the browser lands on the step URL and meets that page's own response there.
Declare a requirement shared by every step on the wizard action, through ``Meta.login_required`` and ``Meta.permission_required`` or through ``check_permissions``, and keep a requirement specific to one step in a guard step of that step page, a ``@context(..., guard=True)`` callable that reads the step from the URL.

Declaring steps
---------------

Declare the ordered steps under ``Meta.steps`` as a list of ``(name, FormClass)`` tuples.
Each form class is a plain ``django.forms.Form`` or ``django.forms.ModelForm``.

.. code-block:: python
   :caption: access/pages/request/[step]/page.py, auto-registered as ``access_request_wizard``

   from access.models import AccessRequest
   from django import forms
   from django.http import HttpRequest

   from next.forms import FormWizard, redirect_back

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
           url_param = "step"

       def done(self, request: HttpRequest, cleaned_data):
           AccessRequest.objects.create(**cleaned_data)
           return redirect_back(request)

Every step form subclasses ``django.forms`` directly.
A step is not a standalone action, so a plain Django form has nothing to register and nothing to suppress.
The wizard never runs ``get_initial`` or ``on_valid`` on a step, so a plain Django form is the canonical base, see `How step forms differ from standalone forms`_.
A ``next.forms`` base can still serve as a step, but then it must set ``Meta.abstract = True``.
Without the flag ``__init_subclass__`` registers the step as its own form action, and the :checkcode:`next.forms.W005` system check warns about the double role.
The registered step stays a live POST endpoint beside the wizard whatever its base, and a ``ModelForm`` step adds to that a default ``on_valid`` that saves a partial row.
See :ref:`Preventing registration <topics-forms-actions-abstract>` for the ``Meta.abstract`` semantics.

``Meta.steps`` is required.
An empty or missing list triggers the :checkcode:`next.forms.E008` system check and the wizard is not usable.

.. _topics-forms-wizard-files:

Put a ``FileField`` or ``ImageField`` on the last step.
The draft stores the posted data of each step another step follows and none of its uploads, so a file on such a step never reaches ``done``.
The last step is never stored, and ``done`` receives its bound form, uploads included, under the ``form`` parameter, see `The done method`_.
The :checkcode:`next.forms.W021` check flags a file field on a static step before the last.
The check reads ``Meta.steps`` alone, so a ``get_steps`` override keeps a step with a file field last in every list it returns.

``Meta.url_param`` names the URL kwarg that carries the active step.
It defaults to ``"step"``, so a route segment of ``[step]`` works with no further configuration.

``Meta.push_steps`` decides whether an advance under partial rendering pushes the next step's URL onto browser history, overriding the project-wide ``PUSH_WIZARD_STEPS`` option for this one wizard, see :doc:`/content/ref/partial-protocol`.
With the push on, Back and Forward go through the steps, as `Routing and back-navigation`_ describes.
A partial advance builds the wizard of the next step on a GET visit of that step URL, so ``self.request`` is the visit and its ``request.POST`` is empty there, see :ref:`topics-forms-validation-rerender-visit`.

Per-step drafts persist through the configured ``FORM_WIZARD_BACKEND``, which the project sets once for every wizard.
The draft bucket is keyed by the URL kwargs other than the step ``url_param``, so ``/orders/1/edit/<step>/`` and ``/orders/2/edit/<step>/`` keep separate drafts.
See :doc:`wizard-backend` for the backend contract and its options.

The ``done`` method
-------------------

``done`` runs once after the last step validates.
It receives ``request``, the merged ``cleaned_data`` of every step, and ``form``, the bound form of the last step.
Each stored step is validated again from its stored data right before ``done``, the posted last step adds its own cleaned data, and the keys from each step form are flattened into one mapping.
A stored step that no longer validates, or whose object check now refuses, sends the visitor back to that step instead of running ``done``.
For a wizard whose steps are ModelForms over a single model, the merged dict maps straight onto a model constructor.
A field declared by two steps takes the value of the later step in the ``get_steps()`` order.
Call ``self.get_cleaned_data_for_step(step)`` when the per-step value matters.
It binds the stored data of the step afresh and returns its cleaned data, or ``None`` when the step has not been submitted or no longer validates.
For the step the request posts it returns the cleaned data of the posted form.

.. code-block:: python
   :caption: finalising the wizard

   def done(self, request: HttpRequest, cleaned_data):
       AccessRequest.objects.create(**cleaned_data)
       return redirect_back(request)

``done`` is required.
The base implementation raises ``NotImplementedError``, so every wizard subclass must override it.
Return any ``HttpResponse``, most often a redirect away from the wizard.

A field declared by two steps is statically flagged by the :checkcode:`next.forms.W017` check, since the merge silently keeps the last value.
A wizard whose steps repeat a field on purpose names it in ``Meta.shared_fields``, a field name or a list of them, and the check passes those fields for that wizard alone.
``Meta.success_message`` works on a wizard too.
The message is flashed once, after ``done`` succeeds, interpolated over the merged step data, with ``get_success_message`` as the dynamic override.
An override reads the answers from its ``cleaned_data`` argument, because the draft of a completed pass can be dropped before the message is worded.
``Meta.success_url`` has no effect on a wizard, because ``done`` returns the response itself and no default ``on_valid`` runs to read the key.
See :ref:`topics-forms-actions-success` for the message contract.

The request that submits the last step claims the pass before it builds the form, so a second press never completes it again, see :ref:`topics-forms-wizard-once`.
An invalid form, a refusal, an exception raised from ``done``, a failed commit, or a transaction marked for rollback gives the claim back, so a retry of the last step reaches ``done`` again with the earlier drafts intact.
A ``transaction.on_commit`` hook registered in ``done`` that raises after the commit changes neither the answer nor the pass.
The pass stays completed, its signals are sent with the status of the answer, and the error goes to ``action_hook_failed``, see :ref:`topics-forms-actions-after-commit`.
Re-check cross-step invariants inside ``done``, since the claim guards against a double run and not against data edited in the store.

.. _topics-forms-wizard-refusal:

Refusing from ``done``
~~~~~~~~~~~~~~~~~~~~~~

A :class:`~django.core.exceptions.ValidationError` raised from the body of ``done`` refuses the submission.
The action transaction rolls back, the errors land on the last step form, and the last step re-renders with the visitor's input through the invalid path, HTTP 200 with ``X-Next-Form: invalid``.

.. code-block:: python
   :caption: refusing a duplicate request

   from access.services import open_request

   def done(self, request: HttpRequest, cleaned_data):
       open_request(**cleaned_data)
       return redirect_back(request)

``open_request`` writes the request and its audit row, then raises ``ValidationError({"email": "A request for this project is already open."})`` when the person already holds one.
``done`` needs no ``try`` block for it.
A key of the error dict that names a field of the last step form lands on that field.
Any other key, such as ``email`` of the ``identity`` step above, and a message without a key land among the non-field errors of the last step form.
The rollback removes the rows the service wrote, the drafts of the earlier steps stay, and the claim is given back, so the visitor can correct an answer and submit the last step again.
The refusal sends one ``action_refused`` and no ``wizard_step_submitted``, ``wizard_completed``, ``action_dispatched``, or success message.
With ``Meta.atomic = False`` there is no transaction to roll back, so the writes ``done`` made before the refusal stay in the database.
A call to an outside service, such as a payment provider, stays done in every mode.
Only the body of ``done`` is guarded, so a ``ValidationError`` from one of its dependencies raises like any other exception.

``done`` is dependency-injected
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The dispatcher resolves ``done`` through the same injector as an action handler or ``on_valid``.
The classic signature ``done(self, request: HttpRequest, cleaned_data)`` reads ``request`` by its name, the same way a context function does, with or without the ``HttpRequest`` annotation.
``cleaned_data`` and ``form`` are reserved by parameter name, the way ``form`` is on a handler.
``cleaned_data`` always carries the merged step data and ``form`` the bound last step form, and each wins over a provider or a URL kwarg of the same name.
An upload of the last step reaches ``done`` in ``cleaned_data`` and in ``form.files`` alike.
Beyond the reserved names, ``done`` declares markers and named dependencies like any injected callable, and URL kwargs resolve by parameter name.

.. code-block:: python
   :caption: pulling a named dependency into the finaliser

   from next import Depends

   def done(self, request: HttpRequest, cleaned_data, tenant=Depends("active_tenant")):
       AccessRequest.objects.create(tenant=tenant, **cleaned_data)
       return redirect_back(request)

``self.url_kwargs`` still carries the captured URL values for code that prefers an explicit read.
A wizard module falls under the DI annotation rule.
Do not add ``from __future__ import annotations`` to a module whose ``done`` the resolver inspects, see :doc:`/content/topics/dependency-injection`.

The ``done`` return value
~~~~~~~~~~~~~~~~~~~~~~~~~

The return value of ``done`` follows the same coercion as an action handler.

- Any ``HttpResponseBase`` is sent as is, a streamed or file response included.
  A redirect is the usual choice.
- A string becomes an ``HttpResponse`` body with status 200.
- A model instance with a ``get_absolute_url`` method redirects to that URL, the ``CreateView``-style idiom for a finaliser that saves and shows the result.
- ``None`` coerces to a success response that re-renders the origin page.
- Any other value raises ``TypeError`` naming ``done`` and its file.

.. warning::

   Every value ``done`` returns finalises the wizard once its transaction commits, ``None`` and an error status included.
   The stored drafts are cleared and ``wizard_completed`` fires, so a pass that must stay open for a retry raises ``ValidationError`` instead, see `Refusing from done`_.
   The dispatcher coerces ``None`` into a success re-render of the origin page with status 200, which leaves the user on an empty last step with no confirmation, so return an explicit redirect away from the wizard.

How step forms differ from standalone forms
-------------------------------------------

The wizard drives a step through a different path than a standalone form action, which is why a plain Django form is the canonical step base.
The hooks below fire for a standalone ``next.forms`` action and never for a step.

``get_initial`` is not called on POST.
   The dispatcher builds the step form as ``form_class(request.POST, files, **get_form_kwargs(step))``.
   It never calls ``get_initial`` on the step class during validation.
   A GET prefills the step from the saved draft and from the ``initial`` of ``get_form_kwargs`` on the wizard, see `Prefilling a step`_.

``on_valid`` is never called.
   A standalone form runs ``on_valid`` after it validates.
   A step does not.
   The wizard stores the posted data of a step another step follows, advances to the next step, and runs ``done`` once after the final step.
   Put per-step side effects nowhere, and put the single finalising write in ``done``.

A step built on a ``next.forms`` base that defines ``get_initial`` or ``on_valid`` sees neither method run inside the wizard.
Both are silently inert on a step class.
A ``next.forms`` base does give a step the object-level ``has_object_permission`` hook, which the dispatcher enforces after the step binds, at the cost of the ``Meta.abstract`` flag, see :ref:`topics-forms-actions-dynamic-guards`.
The same base gives a step the ``on_invalid`` hook, which answers a step that fails validation and, on the last step form, a refusal from ``done``, see :ref:`topics-forms-actions-on-invalid`.

Rendering
---------

Render the wizard with the same ``{% form %}`` block tag a plain form uses.

.. code-block:: jinja
   :caption: access/pages/request/[step]/template.djx

   {% form "access_request_wizard" %}
     {{ form.as_p }}
     <button type="submit">
       {% if wizard.is_last %}Submit{% else %}Continue{% endif %}
     </button>
   {% endform %}

Inside the block the tag publishes ``form``, the form of the current step, and ``wizard``, the ``FormWizard`` instance with the navigation helpers below.
`Where the form variable comes from`_ says when ``form`` is bound.

``form.as_p`` and Django's other form layouts print the non-field errors.
A template that lays the fields out one by one prints ``{{ form.non_field_errors }}`` itself, because a refusal of ``done`` and a page that is out of date report there.
The page or its layout also prints the messages of ``django.contrib.messages``, which tell a visitor why the wizard sent them to another step, see :ref:`topics-forms-wizard-passes`.

.. code-block:: jinja
   :caption: access/pages/request/[step]/template.djx, fields laid out by hand

   {% for message in messages %}
     <p role="status">{{ message }}</p>
   {% endfor %}
   {% form "access_request_wizard" %}
     {{ form.non_field_errors }}
     {% for field in form %}
       {{ field.label_tag }} {{ field }} {{ field.errors }}
     {% endfor %}
     <button type="submit">Continue</button>
   {% endform %}

Wizard template API
~~~~~~~~~~~~~~~~~~~

The ``wizard`` variable carries the methods used to build progress indicators and navigation.
The zero-argument methods are auto-called by Django templates, so a template writes ``{{ wizard.current_step }}`` without parentheses.

.. list-table::
   :header-rows: 1
   :widths: 25 45 30

   * - Method
     - Returns
     - Notes
   * - ``current_step()``
     - The active step name, read from the URL kwarg and defaulting to the first step.
     - Zero-argument, usable as ``{{ wizard.current_step }}``.
   * - ``step_names()``
     - The ordered step names for this request, after any ``get_steps`` filtering.
     - Zero-argument, iterable as ``{% for name in wizard.step_names %}``.
   * - ``is_first()``
     - ``True`` when the current step is the first step.
     - Zero-argument.
   * - ``is_last()``
     - ``True`` when the current step is the last step.
     - Zero-argument.
   * - ``completed_steps()``
     - The names of steps that already have a saved draft, followed by the step the current POST validated.
     - Zero-argument.
   * - ``first_incomplete_step()``
     - The first step without data, or ``None`` when every step has it, the step the current POST validated counting as complete.
     - Zero-argument.
   * - ``get_all_cleaned_data()``
     - The merged cleaned data of the saved steps ``get_steps`` lists and of the step the current POST validated.
       Inside ``get_form_kwargs`` only the steps before the one being built.
     - Zero-argument.
   * - ``get_cleaned_data_for_step(step)``
     - The cleaned data of ``step`` bound afresh from its stored data, or ``None`` when the step has not been submitted or no longer validates.
       The step the current POST validated returns the cleaned data of its posted form.
     - Takes an argument, so call it from a ``@page.context`` or ``@component.context`` function and publish the result.
   * - ``next_step(step)``
     - The step after ``step``, or after the current step when the argument is omitted, and ``None`` on the last step.
     - Takes an argument, so call it from a ``@page.context`` or ``@component.context`` function and publish the result.
   * - ``goto(step)``
     - The page URL for ``step``, derived from the current page path by swapping the step segment.
     - Takes an argument, so call it from a ``@page.context`` or ``@component.context`` function and publish the result.
       When the current step name does not appear in the path, the last non-empty segment is rewritten instead.

A progress bar reads the step status in Python and iterates the precomputed list in the template.

The ``{% component %}`` call must sit inside the ``{% form %}`` block, because the tag is what publishes ``wizard`` into the template context.
Called from outside the block, the ``wizard`` parameter of ``@component.context`` finds no value and the call raises ``UnansweredParameterError``.

.. code-block:: python
   :caption: access/pages/request/[step]/_components/progress_bar/component.py

   from typing import Any

   from next import component
   from next.forms import FormWizard

   @component.context("steps")
   def steps(wizard: FormWizard) -> list[dict[str, Any]]:
       current = wizard.current_step()
       completed = set(wizard.completed_steps())
       return [
           {
               "key": name,
               "url": wizard.goto(name),
               "status": _status(name, current, completed),
           }
           for name in wizard.step_names()
       ]

   def _status(key: str, current: str, completed: set[str]) -> str:
       if key == current:
           return "current"
       if key in completed:
           return "saved"
       return "pending"

.. code-block:: jinja
   :caption: access/pages/request/[step]/_components/progress_bar/component.djx

   <nav>
     {% for step in steps %}
       <a href="{{ step.url }}" data-status="{{ step.status }}">
         {{ step.key }}
       </a>
     {% endfor %}
   </nav>

The page template calls the component from inside the block, beside the step form shown earlier.

.. code-block:: jinja
   :caption: access/pages/request/[step]/template.djx

   {% form "access_request_wizard" %}
     {% component "progress_bar" %}
     {{ form.as_p }}
     <button type="submit">Continue</button>
   {% endform %}

Routing and back-navigation
---------------------------

The wizard lives on a route that captures the step segment, such as ``request/[step]/``.
The captured kwarg name matches ``Meta.url_param``.
A route that captures kwargs but not the ``Meta.url_param`` name raises :exc:`~django.core.exceptions.ImproperlyConfigured` at request time instead of silently pinning the wizard to its first step, which also covers shared wizards the static :checkcode:`next.forms.E012` check cannot see.

A valid step joins the data every wizard read sees for the rest of the request, and only then does the dispatcher read the step list.
On a valid step another step follows the dispatcher saves the step data and redirects to the next step's URL.
The redirect reuses the current page path and swaps the step segment, so ``request/identity/`` becomes ``request/scope/``.
On a valid final step the dispatcher merges every stored step with the posted one and calls ``done``, and the final step is never stored.
A direct POST to the final step does not finalise while an earlier step has no stored data.
The dispatcher redirects to the first incomplete step instead and drops the input of the final step, so a partial draft never reaches ``done``.
A redirect of that kind, and a page the wizard turns away, sends neither ``wizard_step_submitted`` nor ``action_dispatched``.
An invalid step re-renders the current step with its errors, and the draft already saved for earlier steps is left untouched.

Back-navigation works through the same URL.
Visiting an earlier step prefills its form from the saved draft, so the user sees the values they entered before, see `Prefilling a step`_.
The final step has no draft, so it renders without an answer each time the visitor reaches it.
The current step is always resolved from the URL kwarg, which keeps the browser back button and bookmarked step URLs working.

A wizard in a layer under ``Meta.push_steps`` goes through its steps inside the layer.
Back fetches the step before it and shows the stored draft, a text typed and not submitted is lost, and Back from the first step closes the layer.
Once the wizard has finished or its layer was closed, the entries of the earlier steps stay in the history and open as pages, so each step renders on its own URL as well, see :ref:`topics-partial-rendering-layers-steps`.
Without ``push_steps`` the wizard keeps one entry, and Back closes the layer from any step.
In a layer without a history entry, such as one under ``data-next-history="off"``, ``push_steps`` changes the address of the layer and adds no step.

A step value the route captures but ``get_steps`` does not list resolves to the first step rather than to a 404, so a stale bookmark or a step dropped by a conditional list lands the visitor at the start.
The captured value is compared as a string, so an ``[int:step]`` segment matches a numeric step name.

Where the form variable comes from
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The ``form`` published inside the ``{% form %}`` block is built differently on a GET than on a failed submission.

- On a GET the wizard returns ``current_form()``, an unbound form prefilled as `Prefilling a step`_ describes.
- On a GET of a stored step that no longer validates, because a row it names is gone or a choice was withdrawn, ``current_form()`` is bound to the stored answers and shows their errors.
- On a validation failure or a refusal the dispatcher injects the bound form of the request, so ``form`` carries the posted values and the errors.

The template variable is the same name in every case.
A template that renders ``{{ form.field.errors }}`` shows nothing on a clean GET and the errors on every other render.

.. _topics-forms-wizard-passes:

Passes and open tabs
--------------------

A pass is one walk of a visitor through the wizard, and it is completed once ``done`` returned and its transaction committed.
The tabs of one visitor on the same wizard URL share one draft, so an answer changed in one tab changes what another tab is about to submit.
The wizard therefore compares every step after the first with the page that posted it, and ``done`` receives the earlier answers that page was rendered from.

The ``{% form %}`` tag writes the hidden field ``_next_form_pass``, which names the pass the page shows and carries a keyed digest of the answers stored for the steps before the current one.
The digest never yields the answers back.
Going back, changing an answer, and continuing passes in one tab, because the next step opens with a digest of the new answer.

A page that is out of date, and a step whose draft could not be saved, are turned away with a :class:`~django.core.exceptions.ValidationError`, whose ``code`` is one of the values below.

.. list-table::
   :header-rows: 1
   :widths: 16 50 34

   * - Code
     - When
     - What the next submission does
   * - ``changed``
     - The earlier answers differ from the ones the page was rendered from, belong to another pass, or no longer list the step.
     - It submits the answers the page shows now.
   * - ``finished``
     - The pass of the page is completed, and this submission is no repeat of its last step, see :ref:`topics-forms-wizard-once`.
     - It belongs to a new pass.
   * - ``running``
     - Another submission of the last step is under way.
     - It is turned away again while that one runs, gets its answer after it, and completes the pass when it failed.
   * - ``expired``
     - The storage holds no draft.
     - It starts a pass from the first step.
   * - ``unsaved``
     - Other requests kept moving the draft, so the step was not saved.
       The step comes back with its input and asks the visitor to submit the answers again.
     - It saves the step again.

The visitor learns the reason in one of the ways below.

- A step whose earlier steps all hold data comes back like an invalid form, HTTP 200 with the typed values kept, the error among ``form.non_field_errors``, and the earlier answers as they are stored now.
- A step behind a gap has no form to show, so the visitor is redirected to the first step that lacks data and reads the text as a warning of ``django.contrib.messages``.
  A step the answers no longer list redirects to the first step the same way.
  So does a later step after ``finished``, because the answers of the completed pass count as gone, unless the visitor has already answered the earlier steps of the next pass.
  The typed values of the refused step are dropped.
- A partial request receives the same steps as an envelope, with the status 409, ``X-Next-Form: running``, and a ``Retry-After`` for ``running``.
  A partial answer that moves the wizard to another step turns every pending message of ``django.contrib.messages`` into a toast, a plain advance included.
  A zone that prints the messages itself shows them there, and no toast follows.

Each case sends ``action_refused`` with the code in ``error``, see :ref:`topics-forms-signals-action-refused`.
A project without ``MessageMiddleware`` still redirects, and the visitor then reads no reason.
The texts go through ``gettext``, so a translation in the project replaces them.

.. note::

   Keep a summary of the earlier answers inside the ``{% form %}`` block.
   A partial answer redraws the form with its hidden field, so a summary outside of the form and its zone can lag behind the answers the field stands for.

.. _topics-forms-wizard-once:

Completing a pass once
~~~~~~~~~~~~~~~~~~~~~~

The last step claims its pass before its form is built, in the store ``FORM_RUN_BACKEND`` names, the one every form uses, whatever backend stores the drafts.
The claim holds for ``LEASE`` seconds, and a form that is invalid or refused gives it back at once.
A step that only its own answer makes the last one claims the pass once its form is valid.
Within the lease one pass completes once, provided every process shares that store, see :ref:`deployment-checklist-form-claims`.

A pass whose transaction committed stays marked as completed for ``SESSION_COOKIE_AGE`` seconds, or for the ``TIMEOUT`` of the store when that is longer.
A body ``done`` answered with, such as a page or a string, is kept for the ``TIMEOUT`` of the store under a slot of its own, and a repeat after that reads ``finished``.

A last step pressed while the first press runs reads ``running``, whatever rule of its form that press has broken.
The last step sent again with the same content gets the answer of ``done``, as any form does, see :ref:`topics-forms-actions-repeats`.
Its form is not built for that, so a name the first press has taken costs the repeat nothing.

A last step with other content, an earlier step of the completed pass, and a repeat whose answer is not kept read ``finished``.
Such a repeat reads it even when the first press used up the right or the row that the form of the last step asks for, through ``get_form_kwargs`` or ``has_object_permission``.
It gets the reason as a message on a page of the wizard rather than a 403 or a 404.

A ``done`` whose transaction commits ends the pass whatever status it answers with, unlike an action of a plain form, which an error status leaves open.
A ``done`` that signs the visitor in or out, or answers with a streaming response such as a ``FileResponse``, ends the pass too, and its answer is not kept.
A file sent as a plain ``HttpResponse`` is kept like any other body.

A ``done`` that returns while its transaction is marked for rollback completes nothing, see :ref:`topics-forms-actions-undone`.
The visitor gets the response of ``done``, the draft stays, and the next press of the last step runs ``done`` again.

``Meta.repeatable`` raises ``TypeError`` on a wizard, since a visitor who wants a second completion starts a new pass.
``self.pass_id`` names the pass inside ``done``, a key for outside services that stays the same when a refused ``done`` is sent again, see :ref:`topics-forms-actions-outside-key`.

The pass is marked as completed first and its draft is dropped after that, both after the commit.
A failure of either step is logged, and the visitor gets the answer of ``done``.
A draft that could not be dropped is never completed again, because the next press of that pass is told ``finished``.
A repeat never touches the stored draft, so the first step of the next pass is what drops one left behind, and it raises while the storage still refuses the write.
A completed pass drops its own draft alone, so answers the visitor started in another pass stay and prefill the next visit.

The guarantee has the limits below.

- The rule and the guards of the page, the static guard of ``Meta``, and ``check_permissions`` of the wizard are asked before the claim.
  A repeat whose first press used up the permission they ask for is denied instead of getting the answer of ``done``.
  A permission a pass uses up belongs in ``has_object_permission`` of the last step form, which a repeat with the same content is not asked.
- ``get_steps`` runs before the claim too, so one that raises for a row ``done`` has used up answers a repeat with that error.
  A row a pass uses up is loaded in ``get_form_kwargs`` of the last step instead.
- While the store of ``FORM_RUN_BACKEND`` fails, ``done`` runs without a claim and the error is logged, so a second press can run ``done`` again.
  A backend whose ``unavailable`` raises refuses the submission instead, see :doc:`/content/howto/change-what-a-repeated-submission-does`.
- A ``done`` that runs longer than ``LEASE`` loses its claim, and a second press then runs ``done`` again, so ``LEASE`` stays above the slowest ``done``.
- A process killed inside ``done`` leaves its claim until ``LEASE`` ends, so the visitor reads ``running`` until then and the next press completes the pass.
  A claim in a database cache on the alias of the action rolls back with the transaction, so the next press completes the pass at once, see :ref:`deployment-checklist-form-claims`.
- A process killed after the commit and before the pass is marked as completed leaves the pass open once ``LEASE`` ends, so one more press can complete it again.
- A page a shared cache may store carries no ``_next_form_pass`` while nothing is stored, because every visitor would post the same pass.
  ``SessionFormWizardBackend`` reads the session, which keeps the page private, so the case concerns a backend that stores drafts elsewhere.
- A first step the browser may show again, through ``max_age`` or a stale age of its page, keeps its age and carries no ``_next_form_pass`` until an answer is stored, under every backend.
  A page that shows stored answers or carries the field goes out without its age, see :ref:`topics-caching-forms`.
- A page without ``_next_form_pass`` carries an empty ``_next_form_number`` instead, which the client runtime fills, and a pass completes once under that number.
  Once a draft is stored, such a page completes the pass of the draft under both names, so sent twice it completes once.
- A POST without a pass and without a number, from a hand-written form, a script, or such a page without JavaScript, is not compared with the draft, and its last step claims the pass that is stored.
  A one-step wizard stores nothing, so each such POST completes it again.
- When a transaction the project opened around the request rolls back after ``done``, the pass stays claimed until ``LEASE`` ends, and the next press after that runs ``done`` again.
  A claim kept in a database cache of the same transaction rolls back with it.
- A commit hook the project registered before the action, in a transaction it opened around the request, still raises and drops the hooks after it, those that mark the pass completed and drop its draft included.
  The next press after ``LEASE`` then runs ``done`` again over rows already committed.
- With ``Meta.atomic = False``, or with ``"writes"`` before the first write, a ``transaction.on_commit`` hook of ``done`` runs while ``done`` is running.
  Its error fails ``done`` and gives the claim back, although the rows written before it are stored, so the hook takes ``robust=True``.
- With several database aliases the first one may have committed before the second fails.
  The pass is given back, and a retry runs ``done`` over the rows the first alias keeps.

A write that must never happen twice also keeps a unique value of the pass in the database, such as the segment of `Independent passes`_, and ``done`` refuses when the value exists.

Independent passes
~~~~~~~~~~~~~~~~~~

The draft is keyed by the URL kwargs beside the step, so a segment that names the pass gives each tab a draft of its own.
The visitor then fills in several orders at once, and no tab turns another away.

.. code-block:: text
   :caption: the page tree

   shop/pages/orders/new/page.py
   shop/pages/orders/[uuid:pass_id]/[step]/page.py
   shop/pages/orders/[uuid:pass_id]/[step]/template.djx

The entry page picks the value and redirects to the first step, so a link to ``/orders/new/`` starts a pass.

.. code-block:: python
   :caption: shop/pages/orders/new/page.py

   import uuid

   from django.http import HttpResponseRedirect

   from next.urls import page_reverse

   def render() -> HttpResponseRedirect:
       pass_id = uuid.uuid4()
       return HttpResponseRedirect(
           page_reverse("orders/[uuid:pass_id]/[step]", pass_id=pass_id, step="address")
       )

The wizard needs no change, and ``done`` takes ``pass_id`` by its name like any URL kwarg.
Each pass keeps a draft until it completes, and a visitor with more than ``MAX_DRAFTS`` of them loses the least recent one, see :doc:`wizard-backend`.
A duplicated tab carries the same address and shares the draft with its origin.

Conditional steps
-----------------

Override ``get_steps`` to choose the step list from the data gathered so far.
The hook reads the accumulated data through ``self.get_all_cleaned_data()`` and returns the same ``[(name, FormClass), ...]`` shape as ``Meta.steps``.

.. code-block:: python
   :caption: dropping the approval step for low-risk requests

   def get_steps(self):
       steps = self.static_steps()
       if self.get_all_cleaned_data().get("expires_in_days", 0) <= 7:
           steps = [(name, form_class) for name, form_class in steps if name != "approval"]
       return steps

When ``get_steps`` is not overridden it returns ``static_steps()``, a copy of ``Meta.steps``, and an override starts from that classmethod instead of repeating the declaration.
The navigation helpers, the current-step resolution, and the final-step detection all read from ``get_steps``, so a conditional list flows through routing without extra wiring.
``done`` receives the merged data of the steps ``get_steps()`` lists at finish time only, in step order, so a step an edited answer dropped does not leak into ``done``.
``get_all_cleaned_data()`` merges the same steps.
Inside ``get_steps`` it starts from the stored steps ``Meta.steps`` declares and the step the current POST validated.
A step the override adds or gives another form class changes what can be read, so ``get_steps`` runs again with that step, until the list settles.
The hook therefore writes nothing and answers from the data alone.
A ``get_steps`` that adds a step after the posted one by its answer stores the posted step and advances to the added step.
One whose answer opens a gap before the posted step redirects to the gap and drops the posted input.

Cross-step inputs
-----------------

Override ``get_form_kwargs`` to pass extra constructor arguments into a step form.
The hook always receives the name of the step being built and returns a dict of keyword arguments for that step's form constructor.
Read the merged cleaned data through ``self.get_all_cleaned_data()``, or one step's data through ``self.get_cleaned_data_for_step(step)``, to derive the kwargs.
Inside the hook ``get_all_cleaned_data()`` merges the steps before the one being built, so each step may take its choices from every answer before it.

.. code-block:: python
   :caption: seeding the approval step from an earlier choice

   def get_form_kwargs(self, step):
       if step == "approval":
           return {"reviewer_pool": teams_for(self.get_all_cleaned_data().get("team"))}
       return {}

A step form that accepts ``reviewer_pool`` reads it in its own ``__init__`` to build a field choice list.
An ``instance`` for a ``ModelForm`` step reaches the form as a copy, so the object the wizard holds keeps the values the database has, whatever the visitor typed.
``done`` writes ``cleaned_data`` to the row, or saves its ``form`` when the last step is the ``ModelForm``.
The default ``get_form_kwargs`` returns an empty dict, so steps that need nothing extra require no override.
A GET of a step the visitor opens before the earlier ones runs the hook too, so the hook handles the ``None`` that ``get_cleaned_data_for_step`` answers for a missing step.

Prefilling a step
~~~~~~~~~~~~~~~~~

An ``initial`` dict among the returned kwargs prefills the step, and a stored answer wins over it field by field.

.. code-block:: python
   :caption: suggesting a reason until the visitor writes one

   def get_form_kwargs(self, step):
       if step == "scope":
           identity = self.get_cleaned_data_for_step("identity") or {}
           return {"initial": {"reason": f"Access for {identity.get('team', '')}"}}
       return {}

The suggestion shows on the first visit of the step.
A later visit shows what the visitor submitted, and a field they cleared stays empty.
A value that must follow an earlier answer on every visit is set by the ``__init__`` of the step form, which runs after both sources are merged.

Signals
-------

The wizard emits ``wizard_step_submitted`` after each stored step validates, and for the final step once the pass completes.
It emits ``wizard_completed`` once ``done`` returned and the action transaction committed, whatever status the response of ``done`` carries.
Both are sent with the wizard class as the sender, so a receiver connected with ``sender=MyWizard`` observes one wizard only.
The drafts are cleared at the same moment, so a pass that must stay open for a retry refuses through ``ValidationError``, see `Refusing from done`_.
A step that fails validation sends ``form_validation_failed``, and a refusal of ``done`` or of an outdated page sends ``action_refused`` with the name of the step.
See :doc:`signals` for the payloads and the receiver-wiring pattern.

System checks
-------------

:checkcode:`next.forms.E008` guards the steps declaration, and :checkcode:`next.forms.E009` with :checkcode:`next.forms.E016` to :checkcode:`next.forms.E018` guard the wizard backend configuration.
:checkcode:`next.forms.E012` errors when a page-scoped wizard's page path has no ``[url_param]`` directory, so the route never captures the step kwarg and the wizard cannot advance past its first step.
Add a ``[step]`` route segment or point ``Meta.url_param`` at the captured kwarg.
:checkcode:`next.forms.E033` errors when a static step is a formset class, because the wizard merges the cleaned data of its steps as dicts and a formset cleans a list.
Serve the formset as an action of its own, or build it inside the form of the step.
:checkcode:`next.forms.E031`, :checkcode:`next.forms.W020`, and the deployment checks :checkcode:`next.forms.W024` and :checkcode:`next.forms.W025` report a cache that cannot hold the claims or the drafts.
:checkcode:`next.forms.W004` warns when wizards are registered and the configured backend needs Django sessions while ``django.contrib.sessions`` is not installed.
:checkcode:`next.forms.W005` warns when a static ``Meta.steps`` form class is also registered as a standalone action, which the plain-Django-form step pattern avoids.
:checkcode:`next.forms.W021` warns when a static step before the last declares a ``FileField`` or ``ImageField``, whose uploads the draft does not keep.
:checkcode:`next.forms.W017` warns when two static steps declare the same field name, where ``get_all_cleaned_data()`` keeps the last value and ``get_cleaned_data_for_step`` gives per-step access, unless ``Meta.shared_fields`` of the wizard names the field.
The static-step checks read ``static_steps()``, so a ``get_steps`` override is not visible to them.
See :doc:`/content/ref/system-checks` for their conditions, and run ``uv run python manage.py check`` after editing a wizard or its backend.

See also
--------

.. seealso::

   :doc:`wizard-backend` for the backend contract and the session-backed default.
   :doc:`overview` for auto-registration and scope.
   :doc:`modelforms` for standalone ModelForm actions and the hooks a wizard step bypasses.
   :doc:`signals` for the wizard signals.
   :doc:`/content/howto/build-a-multi-step-wizard` for a step-by-step recipe.
   :doc:`/content/topics/file-router` for the ``[step]`` route segment.
