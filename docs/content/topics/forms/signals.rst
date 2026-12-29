.. _topics-forms-signals:

Form signals
============

The forms subsystem emits ``action_registered``, ``action_dispatched``, ``action_hook_failed``, ``action_refused``, ``form_validation_failed``, ``wizard_step_submitted``, ``wizard_completed``, ``form_access_denied``, ``form_backend_loaded``, and ``wizard_backend_loaded`` from ``next.forms.signals``.
Each imports equivalently from the owning module or from the aggregator ``next.signals``.

Every dispatch-time signal (``action_dispatched``, ``action_hook_failed``, ``action_refused``, ``form_validation_failed``, ``wizard_step_submitted``, ``wizard_completed``, ``form_access_denied``) carries shared keyword arguments.
``uid`` is the registry identity of the action, the same value the dispatch URL and the ``data-next-action`` markup attribute carry, or ``None`` when a custom backend stores no uid in its meta.
``request`` is the live ``HttpRequest`` being dispatched.
Read the needed values from it inside the receiver and do not retain the object past the receiver call.

``action_dispatched``, ``wizard_step_submitted``, and ``wizard_completed`` announce a write that is durable.
They are sent once every transaction open around the action commits, together with the success flash and the clearing of a finished wizard draft, and a rollback drops them with the writes.
Every dispatch-time signal goes out through ``send_robust``, so a receiver that raises is logged, the next receiver still runs, and the visitor gets the same answer.
A test inside the transaction that pytest-django or ``TestCase`` wraps it in runs those callbacks through ``django_capture_on_commit_callbacks(execute=True)`` or ``captureOnCommitCallbacks(execute=True)``, see :doc:`/content/topics/testing`.

A submission the action does not carry out for one of the causes below sends the signal of that cause, so an audit of failed submissions connects to each of them.

- ``form_validation_failed`` reports input the form does not accept.
- ``action_refused`` reports a submission the action itself refuses.
- ``form_access_denied`` reports a user who may not run the action.

A login redirect, the static guard of the action, and a wizard redirect of a current page to a missing step send none.
An action that returns while its transaction is marked for rollback sends none either, and only a warning of the logger ``next.forms.dispatch`` names it, see :ref:`topics-forms-actions-undone`.

.. contents::
   :local:
   :depth: 2

Connecting receivers
--------------------

Receivers live in ``signals.py``, which the ``next`` application imports from every installed app outside Django and next.dj at startup, so every receiver is connected before the first request, see :doc:`/content/ref/settings`.

.. _topics-forms-signals-action-registered:

action_registered
-----------------

Fires once per form class, ``FormWizard`` class, or ``@action`` call when the backend stores the action target.
This happens at import time, before any request lands.
It fires again for every declared action, in declaration order, when the form action backends are rebuilt from a change to ``NEXT_FRAMEWORK``, see :doc:`backends`.
The sender is the backend class.

The payload carries ``action_name``, ``uid``, ``form_class``, ``wizard_class``, ``file_path``, ``scope``, and ``handler``.
Exactly one of ``handler``, ``form_class``, or ``wizard_class`` identifies the registered target, except the ``@action(form_class=...)`` path which supplies a handler and a form factory together.
``form_class`` is the form class for a class-bound registration, a factory callable for any dynamic ``form_class`` registration, or ``None`` otherwise.
``wizard_class`` is the ``FormWizard`` subclass for a wizard registration, ``None`` otherwise.
``file_path`` is the absolute path to the file where the class or function was declared.
``scope`` is ``"page"`` for anchor-file declarations (``page.py``, ``component.py``) and ``"shared"`` for all other files.

.. code-block:: python
   :caption: notes/signals.py

   import logging

   from django.dispatch import receiver

   from next.forms.signals import action_registered

   logger = logging.getLogger("notes.actions")

   @receiver(action_registered)
   def record_action(sender, *, action_name, uid, **kwargs) -> None:
       logger.info("registered action %s at uid %s", action_name, uid)

Use this to build an inventory of every action in the project, for example a debug page that lists registered handlers.

Read ``file_path`` and ``scope`` from the payload to group actions by their registration source.

.. code-block:: python
   :caption: grouping by scope

   @receiver(action_registered)
   def group_by_scope(sender, *, action_name, file_path, scope, **kwargs) -> None:
       logger.info("action %s declared in %s (%s scope)", action_name, file_path, scope)

.. _topics-forms-signals-action-dispatched:

action_dispatched
-----------------

Fires after a handler runs and the answer has been built.
It fires as well when that answer fails to render, such as a page that raises in the re-render after the commit, since the action has run.
It also fires once per stored wizard step and once for the last step of a completed pass.
A refusal sends ``action_refused`` instead, and a wizard step that redirects to a missing step sends neither.
A step advance runs no handler and reports ``duration_ms`` as ``0.0``, and the finalising step times the ``done`` call.
The sender is ``FormActionDispatch``.

The payload carries ``action_name``, ``uid``, ``request``, ``form``, ``url_kwargs``, ``duration_ms``, ``response_status``, and ``dep_cache``.

``form``.
   The bound form after the handler returns normally, or ``None`` for a handler-only action registered without a ``form_class``.
   A handler that raises an exception aborts the dispatch and the signal does not fire.

``url_kwargs``.
   A copy of the URL kwargs the dispatcher resolved before invoking the handler.

``duration_ms``.
   Wall-clock time the handler itself took, in milliseconds.
   It does not include form validation or dependency resolution.
   A wizard step advance runs no handler and reports ``0.0``, so receivers averaging handler latency should skip zero-duration wizard events.

``response_status``.
   The status of the answer.
   For an answer that fails to render it is the status of the exception, ``404``, ``403``, or ``400`` for the exceptions Django answers that way and ``500`` for any other.

``dep_cache``.
   A snapshot of the dispatch dependency cache.
   Receivers can read named ``Depends("name")`` values resolved during the dispatch without re-running their providers.
   The dict is a shallow copy taken when the signal fires, so mutating it does not change the live dispatch cache.

A receiver that needs request data reads it from ``request`` directly or from ``dep_cache``, without keeping a reference after it returns.
A receiver that logs the posted data reads it through :func:`next.forms.posted_fields`, which leaves out the CSRF token and the fields of next.dj.

.. code-block:: python
   :caption: notes/signals.py

   from django.dispatch import receiver

   from next.forms.signals import action_dispatched

   SLOW_MS = 250.0

   @receiver(action_dispatched)
   def warn_on_slow_action(sender, *, action_name, duration_ms, **kwargs) -> None:
       if duration_ms > SLOW_MS:
           logger.warning("action %s took %.1fms", action_name, duration_ms)

Reading a named dependency from ``dep_cache`` lets a receiver reuse a value the handler already resolved.

.. code-block:: python
   :caption: reading a cached dependency

   @receiver(action_dispatched)
   def audit_tenant(sender, *, action_name, dep_cache, response_status, **kwargs) -> None:
       tenant = dep_cache.get("current_tenant")
       if tenant is not None:
           AuditLog.objects.create(
               tenant=tenant,
               action=action_name,
               status=response_status,
           )

Filter on ``action_name`` when a receiver should observe only one action.

.. _topics-forms-signals-action-hook-failed:

action_hook_failed
------------------

Fires when a commit hook or a rollback hook of an action raises, once per failing hook, see :ref:`topics-forms-actions-after-commit`.
The sender is ``FormActionDispatch``.
The error is also logged by ``next.transactions.hooks``, and the visitor gets the same answer either way.

The payload carries ``action_name``, ``uid``, ``request``, ``url_kwargs``, ``event``, ``using``, ``hook``, and ``error``.

``event``.
   ``"commit"`` for a :func:`~django.db.transaction.on_commit` hook, ``"rollback"`` for a ``next.transactions.on_rollback`` one.

``using``.
   The database alias whose commit ran the hook, or ``None`` for a rollback hook.

``hook``.
   The callable that raised, a :func:`~functools.partial` with its arguments when the code registered one.

``error``.
   The exception it raised.

.. code-block:: python
   :caption: notes/signals.py

   import logging

   from django.dispatch import receiver

   from next.forms.signals import action_hook_failed

   logger = logging.getLogger("notes.hooks")

   @receiver(action_hook_failed)
   def report_hook(sender, *, action_name, event, hook, error, **kwargs) -> None:
       logger.error(
           "%s hook %r of %s failed",
           event,
           hook,
           action_name,
           exc_info=error,
       )

The signal goes out through ``send_robust``, so a receiver that raises stops no other hook.

.. _topics-forms-signals-action-refused:

action_refused
--------------

Fires when an action refuses a submission for a reason its form does not check, in the cases below.

- The body of an ``on_valid``, a wizard ``done``, or a handler that takes a form raises a :class:`~django.core.exceptions.ValidationError`, see :ref:`topics-forms-actions-refusal`.
- A repeat of a form does not get the first answer, with the code ``finished`` or ``running``, see :ref:`topics-forms-actions-repeats`.
- A wizard step comes from a page whose earlier answers changed, whose draft is gone, or whose pass is completed, with the code ``changed``, ``expired``, or ``finished``, see :ref:`topics-forms-wizard-passes`.
- The last step of a wizard arrives while another submission of it is under way, with the code ``running``.
- The draft of a wizard step could not be saved, with the code ``unsaved``.

A repeat that gets the first answer sends no signal.
A ``ValidationError`` from a handler without a form sends none either and answers as a server error.
The sender is ``FormActionDispatch``.

The payload carries ``action_name``, ``uid``, ``request``, ``form``, ``url_kwargs``, ``error``, and ``step``.

``form``.
   The bound form with the errors of the refusal on it.
   It is ``None`` when a wizard sends the visitor to another step instead of showing the posted one again, for an action without a form, and for a repeat whose first press used up the row or the right its form asks for.

``url_kwargs``.
   A copy of the URL kwargs of the posted origin.

``error``.
   The ``ValidationError`` itself.
   A repeat that is turned away has the ``code`` ``"finished"`` or ``"running"``, and a wizard also sets ``"changed"``, ``"expired"``, and ``"unsaved"``.
   Django sets ``code`` on an error with one message only, so a receiver reads it through ``getattr`` and takes the texts from ``error.messages``.

``step``.
   The wizard step the posted URL resolves to, which is the first step for a name the wizard no longer lists.
   It is ``None`` for an action that is no wizard.

.. code-block:: python
   :caption: notes/signals.py

   import logging

   from django.dispatch import receiver

   from next.forms.signals import action_refused

   logger = logging.getLogger("notes.refusals")

   @receiver(action_refused)
   def record_refusal(sender, *, action_name, step, error, **kwargs) -> None:
       logger.info(
           "%s refused at step %s (%s): %s",
           action_name,
           step,
           getattr(error, "code", None),
           " ".join(error.messages),
       )

The signal goes out through ``send_robust`` after the action transaction rolled back, so a row a receiver writes persists.
The answer is built afterwards, so a receiver that raises costs the visitor nothing.

.. _topics-forms-signals-form-validation-failed:

form_validation_failed
----------------------

Fires when the bound form fails validation during dispatch, and never for a refusal, which `action_refused`_ reports.
The sender is ``FormActionDispatch``.

The payload carries ``action_name``, ``uid``, ``request``, ``error_count``, and ``field_names``.
``error_count`` is the total number of error messages, including non-field errors raised from ``clean``.
``field_names`` is a tuple of the keys that failed, with non-field errors appearing under ``__all__``.
For a formset the names carry the row prefix, such as ``form-1-title``, the non-form errors appear under ``__all__``, and a row's own ``clean`` errors under ``form-1-__all__``.
Rows marked for deletion are skipped, as Django's own formset validation skips them.

The dispatcher only builds the payload and sends the signal when at least one receiver is connected, so an unused signal costs nothing.

.. code-block:: python
   :caption: notes/signals.py

   from django.dispatch import receiver

   from next.forms.signals import form_validation_failed

   @receiver(form_validation_failed)
   def count_failures(sender, *, action_name, error_count, field_names, **kwargs) -> None:
       logger.info(
           "validation failed for %s: %d errors on %s",
           action_name,
           error_count,
           ", ".join(field_names),
       )

The signal fires once per submission that fails validation, so log volume scales with the failure rate rather than the request rate.

A failing ``FormWizard`` step sends the same signal, with ``action_name`` set to the wizard's action name and ``error_count`` and ``field_names`` read off the step form that failed.
The payload names no step, so a receiver that needs to know which one failed pairs this signal with ``wizard_step_submitted``.

.. _topics-forms-signals-wizard-step-submitted:

wizard_step_submitted
---------------------

Fires after a ``FormWizard`` step validates during dispatch.
The sender is the wizard class, so a receiver connected with ``sender=MyWizard`` fires for that wizard only.

The payload carries ``step``, ``cleaned_data``, ``uid``, and ``request``.
``step`` is the step name from ``Meta.steps``.
``cleaned_data`` is a copy of the validated cleaned data for that step.

.. code-block:: python
   :caption: access/signals.py

   import logging

   from access.wizards import AccessRequestWizard
   from django.dispatch import receiver

   from next.forms.signals import wizard_step_submitted

   logger = logging.getLogger("access.wizard")

   @receiver(wizard_step_submitted, sender=AccessRequestWizard)
   def log_step(sender, *, step, cleaned_data, **kwargs) -> None:
       logger.info("step %s submitted for %s", step, sender.__name__)

The signal fires once per stored step, and for the last step once the pass completes, so a finished wizard emits one event per step.
A step that is refused or redirects to a missing step sends no event.
Connect without ``sender`` to observe every wizard and read the class from the ``sender`` argument.

.. _topics-forms-signals-wizard-completed:

wizard_completed
----------------

Fires once the wizard ``done`` method returned for the final step and the action transaction committed, whatever status its response carries.
The sender is the wizard class, so a receiver connected with ``sender=MyWizard`` fires for that wizard only.

The payload carries ``cleaned_data``, ``uid``, and ``request``.
``cleaned_data`` is the merged mapping passed to ``done``, flattening the keys of every step form.

.. code-block:: python
   :caption: access/signals.py

   from django.dispatch import receiver

   from next.forms.signals import wizard_completed

   @receiver(wizard_completed)
   def log_completion(sender, *, cleaned_data, **kwargs) -> None:
       logger.info("wizard %s completed", sender.__name__)

The signal fires once per completed wizard, together with the clearing of its drafts.
A refusal through ``ValidationError``, an exception raised from ``done``, a failed commit, and a transaction marked for rollback skip the signal and keep the saved drafts for a retry, see :ref:`topics-forms-wizard-refusal`.

.. _topics-forms-signals-form-access-denied:

form_access_denied
------------------

Fires when the access rule of the page tree, the origin page, a dynamic permission hook, a registered permission checked on the bound form, or the body of the action denies a request, never on the static ``ActionGuard`` path and never for a login redirect.
The sender is ``FormActionDispatch``.
See :ref:`topics-forms-actions-dynamic-guards` for the hooks themselves and :doc:`/content/topics/pages` for the page-level check.

The payload carries ``action_name``, ``uid``, ``request``, ``layer``, and ``reason``.
``layer`` is one of the values below.

- ``"page"`` when the access rule of the page tree or a guard step of the owner or of the origin page refused the user.
- ``"view"`` for a ``check_permissions`` denial.
- ``"object"`` for a ``has_object_permission`` denial or a registered ``Meta.permission_required`` permission refused on the bound form, see :ref:`topics-permissions`.
- ``"handler"`` when the body of a handler, an ``on_valid``, or a wizard ``done`` raised :exc:`~django.core.exceptions.PermissionDenied`.

``reason`` is ``"raised"`` when a hook or the body of the action raised :exc:`~django.core.exceptions.PermissionDenied`, ``"denied"`` when a hook returned ``False`` or a registered permission was refused, or ``"response"`` when a hook returned an ``HttpResponse`` short-circuit.
A ``"page"`` denial is always ``"denied"``, see :ref:`topics-permissions-tree`, and a ``"handler"`` denial is always ``"raised"``.

The dispatcher builds the payload and sends the signal only when at least one receiver is connected, so an audit receiver adds no cost to an allowed request.

.. code-block:: python
   :caption: notes/signals.py

   import logging

   from django.dispatch import receiver

   from next.forms.signals import form_access_denied

   logger = logging.getLogger("notes.access")

   @receiver(form_access_denied)
   def audit_denial(sender, *, action_name, layer, reason, request, **kwargs) -> None:
       logger.warning(
           "access denied for %s at %s layer (%s) for user %s",
           action_name,
           layer,
           reason,
           request.user,
       )

A receiver runs inside the dispatch, so keep it cheap.
It runs outside any transaction the dispatch opened, after a denial on the bound row or from the body of the action has rolled back, so a row it writes and a :func:`~django.db.transaction.on_commit` hook it registers persist.

.. _topics-forms-signals-form-backend-loaded:

form_backend_loaded
-------------------

Fires once for every ``FORM_ACTION_BACKENDS`` entry the loader builds into a backend instance.
An entry the loader skips, because its path does not import or its constructor answers ``ImproperlyConfigured``, sends nothing.
The sender is the resolved backend class, so a receiver connected with ``sender=RegistryFormActionBackend`` observes that family only.

The payload carries ``config`` and ``instance``.
``config`` is a copy of the settings entry, ``BACKEND`` and any ``OPTIONS`` included.
``instance`` is the backend the loader built from it.
The signal fires at load time, outside any request, so it carries neither ``uid`` nor ``request``.

.. code-block:: python
   :caption: notes/signals.py

   import logging

   from django.dispatch import receiver

   from next.forms.signals import form_backend_loaded

   logger = logging.getLogger("notes.backends")

   @receiver(form_backend_loaded)
   def record_backend(sender, *, config, instance, **kwargs) -> None:
       logger.info("loaded form action backend %s from %s", sender.__name__, config)

The manager loads its backends lazily and rebuilds them on every change to ``NEXT_FRAMEWORK``, leaving an override included, so a receiver connected from ``AppConfig.ready`` sees the first load as well as every rebuild.
See :doc:`backends` for the loader itself.

.. _topics-forms-signals-wizard-backend-loaded:

wizard_backend_loaded
---------------------

Fires when the single backend named by ``FORM_WIZARD_BACKEND`` is built.
The sender is the resolved backend class, so a receiver connected with ``sender=SessionFormWizardBackend`` observes that backend only.

The payload carries ``config``, a copy of the settings entry, and ``instance``, the backend built from it.
It fires on first use and again after a settings reload drops the cached instance and the next access rebuilds it.
The signal fires at load time, outside any request, so it carries neither ``uid`` nor ``request``.

.. code-block:: python
   :caption: access/signals.py

   from django.dispatch import receiver

   from next.forms.signals import wizard_backend_loaded

   @receiver(wizard_backend_loaded)
   def record_wizard_store(sender, *, config, **kwargs) -> None:
       logger.info("wizard drafts stored by %s", sender.__name__)

A misconfigured ``FORM_WIZARD_BACKEND`` raises out of the loader instead of being skipped, so a missing signal means the family never built at all.
See :doc:`wizard-backend` for the configuration and the draft contract.

See also
--------

.. seealso::

   :doc:`actions` for handler patterns.
   :doc:`validation-rerender` for the failure pipeline.
   :doc:`/content/topics/signals` for the full catalog and testing helpers.
   :doc:`/content/ref/signals` for the public API.
