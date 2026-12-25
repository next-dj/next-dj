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
``Meta.success_url`` has no effect on a wizard, because ``done`` returns the response itself and no default ``on_valid`` runs to read the key.
See :ref:`topics-forms-actions-success` for the message contract.

``done`` runs once per run, because the request that submits the last step claims the completion through the backend, and a second submission of that step goes back to the first step.
A refusal, an exception raised from ``done``, or a failed commit gives the claim back, so a retry of the last step reaches ``done`` again with the earlier drafts intact.
The session backend follows the last write of the session store for concurrent tabs of one visitor, while ``CacheFormWizardBackend`` holds a lock for each write, see :doc:`wizard-backend`.
Re-check cross-step invariants inside ``done``, since the claim guards against a double run and not against data edited in the store.

.. _topics-forms-wizard-refusal:

Refusing from ``done``
~~~~~~~~~~~~~~~~~~~~~~

A :class:`~django.core.exceptions.ValidationError` raised from the body of ``done`` refuses the run.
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
The refusal sends one ``form_validation_failed`` and no ``wizard_step_submitted``, ``wizard_completed``, ``action_dispatched``, or success message.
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
   The stored drafts are cleared and ``wizard_completed`` fires, so a run that must stay open for a retry raises ``ValidationError`` instead, see `Refusing from done`_.
   The dispatcher coerces ``None`` into a success re-render of the origin page with status 200, which leaves the user on an empty last step with no confirmation, so return an explicit redirect away from the wizard.

How step forms differ from standalone forms
-------------------------------------------

The wizard drives a step through a different path than a standalone form action, which is why a plain Django form is the canonical step base.
The hooks below fire for a standalone ``next.forms`` action and never for a step.

``get_initial`` is not called on POST.
   The dispatcher builds the step form as ``form_class(request.POST, files, **get_form_kwargs(step))``.
   It never calls ``get_initial`` on the step class during validation.
   Prefilling a step instead flows through the saved draft, which the wizard injects as ``initial`` when it builds the unbound form for a GET.
   Pass cross-step values through ``get_form_kwargs`` on the wizard, not through ``get_initial`` on the step.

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

Inside the block the tag publishes the variables below.
``form`` is the current step's form, unbound on a GET and prefilled from the saved draft when the step was visited before.
``wizard`` is the ``FormWizard`` instance, which exposes the navigation helpers below.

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
     - The merged cleaned data of every saved step and of the step the current POST validated.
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
A redirect of that kind, and a final step that loses the claim, sends neither ``wizard_step_submitted`` nor ``action_dispatched``.
An invalid step re-renders the current step with its errors, and the draft already saved for earlier steps is left untouched.

Back-navigation works through the same URL.
Visiting an earlier step prefills its form from the saved draft, so the user sees the values they entered before.
The final step has no draft, so it renders empty each time the visitor reaches it.
The current step is always resolved from the URL kwarg, which keeps the browser back button and bookmarked step URLs working.

A step value the route captures but ``get_steps`` does not list resolves to the first step rather than to a 404, so a stale bookmark or a step dropped by a conditional list lands the visitor at the start.
The captured value is compared as a string, so an ``[int:step]`` segment matches a numeric step name.

Where the ``form`` variable comes from
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The ``form`` published inside the ``{% form %}`` block is built differently on a GET than on a validation failure.

- On a GET the wizard returns ``current_form()``, an unbound form prefilled with the saved draft as its ``initial`` data.
- On a validation failure the dispatcher injects the bound failing form directly, so ``form`` carries the rejected values and the field errors.

The template variable is the same name in both cases.
A template that renders ``{{ form.field.errors }}`` shows nothing on a clean GET and the validation errors on a re-render.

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
``get_all_cleaned_data()`` merges the same steps, while inside ``get_steps`` it merges every stored step and the step the current POST validated, since no step list exists yet.
A ``get_steps`` that adds a step after the posted one by its answer stores the posted step and advances to the added step.
One whose answer opens a gap before the posted step redirects to the gap and drops the posted input.

Cross-step inputs
-----------------

Override ``get_form_kwargs`` to pass extra constructor arguments into a step form.
The hook receives the name of the step being built and returns a dict of keyword arguments for that step's form constructor.
Read the merged cleaned data through ``self.get_all_cleaned_data()``, or one step's data through ``self.get_cleaned_data_for_step(step)``, to derive the kwargs.

.. code-block:: python
   :caption: seeding the approval step from an earlier choice

   def get_form_kwargs(self, step=None):
       if step == "approval":
           return {"reviewer_pool": teams_for(self.get_all_cleaned_data().get("team"))}
       return {}

A step form that accepts ``reviewer_pool`` reads it in its own ``__init__`` to build a field choice list.
The default ``get_form_kwargs`` returns an empty dict, so steps that need nothing extra require no override.

Signals
-------

The wizard emits ``wizard_step_submitted`` after each stored step validates, and for the final step once the run completes.
It emits ``wizard_completed`` once ``done`` returned and the action transaction committed, whatever status the response of ``done`` carries.
Both are sent with the wizard class as the sender, so a receiver connected with ``sender=MyWizard`` observes one wizard only.
The drafts are cleared at the same moment, so a run that must stay open for a retry refuses through ``ValidationError``, see `Refusing from done`_.
See :doc:`signals` for the payloads and the receiver-wiring pattern.

System checks
-------------

:checkcode:`next.forms.E008` guards the steps declaration, and :checkcode:`next.forms.E009` with :checkcode:`next.forms.E016` to :checkcode:`next.forms.E018` guard the wizard backend configuration.
:checkcode:`next.forms.E012` errors when a page-scoped wizard's page path has no ``[url_param]`` directory, so the route never captures the step kwarg and the wizard cannot advance past its first step.
Add a ``[step]`` route segment or point ``Meta.url_param`` at the captured kwarg.
:checkcode:`next.forms.E033` errors when a static step is a formset class, because the wizard merges the cleaned data of its steps as dicts and a formset cleans a list.
Serve the formset as an action of its own, or build it inside the form of the step.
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
