.. _topics-signals:

Signals
=======

next.dj emits :doc:`Django signals <django:topics/signals>` from every subsystem.
A signal is the right integration point when external code needs to react to a framework event without subclassing or monkey patching.
Typical receivers keep an audit trail of form submissions, export metrics, or drop a cache after an action changes the data behind it.
The :repo:`audit-forms <tree/main/examples/audit-forms>` and :repo:`observability <tree/main/examples/observability>` projects show the first two, the second exporting Prometheus metrics, and :doc:`/content/misc/examples` describes both.
This page lists every signal and the moment it fires, and shows the patterns for receiver functions, with the payload of each in :doc:`/content/ref/signals`.

.. contents::
   :local:
   :depth: 2

Import surface
--------------

Every signal lives in the subpackage that emits it.
The aggregator ``next.signals`` re-exports every name so handlers can pull from a single import.

.. code-block:: python
   :caption: through the aggregator

   from next.signals import action_dispatched, page_rendered

.. code-block:: python
   :caption: through the subpackage modules

   from next.forms.signals import action_dispatched
   from next.pages.signals import page_rendered

Both styles are valid.
Use the aggregator when a single module subscribes to events from several subsystems.

Catalog
-------

Every signal the framework emits is listed below with the subsystem that emits it and the moment it fires.
:doc:`/content/ref/signals` holds the canonical payload table, the ``sender`` value and the keyword arguments for each signal.

.. list-table::
   :header-rows: 1
   :widths: 26 18 56

   * - Signal
     - Subsystem
     - When it fires
   * - ``template_loaded``
     - Pages
     - After a template source is registered on a page.
   * - ``context_registered``
     - Pages
     - After a context function is attached to a page module.
   * - ``metadata_registered``
     - Pages
     - After a ``@page.metadata`` callable is attached to a page module.
   * - ``page_rendered``
     - Pages
     - After the page renders to HTML and the assets are injected.
   * - ``page_access_denied``
     - Pages
     - Once per request a page refuses, on any entry, with the status and the reason of the refusal.
   * - ``component_registered``
     - Components
     - After a single component is registered.
   * - ``components_registered``
     - Components
     - After a batch of components is registered.
   * - ``component_backend_loaded``
     - Components
     - After a component backend is created from its configuration entry.
   * - ``component_rendered``
     - Components
     - After a component is rendered to HTML.
   * - ``provider_registered``
     - Dependencies
     - When a ``RegisteredParameterProvider`` subclass joins the registry.
   * - ``route_registered``
     - URLs
     - After a URL pattern is created for a discovered page.
   * - ``intercept_registered``
     - URLs
     - After the file router publishes an intercepting route over its target page.
   * - ``routes_reloaded``
     - URLs
     - After the route manager rebuilds its pattern set.
   * - ``page_backend_loaded``
     - URLs
     - After a page backend is created from its configuration entry.
   * - ``action_registered``
     - Forms
     - After the backend stores an action target for a name.
   * - ``action_dispatched``
     - Forms
     - After an action handler runs, its work is kept, and its answer is built or fails to render, once per stored wizard step, and once for the last step of a completed pass.
   * - ``action_hook_failed``
     - Forms
     - When a commit hook or a rollback hook of an action raises.
   * - ``action_refused``
     - Forms
     - After the rollback of a ``ValidationError`` from ``on_valid``, ``done``, or a handler that takes a form, when a repeat of a form is turned away, and when a wizard turns away a page that is out of date or could not save its step.
   * - ``form_validation_failed``
     - Forms
     - When a bound form fails validation during dispatch.
   * - ``wizard_step_submitted``
     - Forms
     - After a ``FormWizard`` step validates and is stored, and for the last step once the pass completes.
   * - ``wizard_completed``
     - Forms
     - Once the wizard ``done`` method returned for the final step and the action transaction committed, whatever status its response carries.
   * - ``form_access_denied``
     - Forms
     - When the access rule of the page tree, the origin page, a dynamic permission hook, a registered permission on the bound form, or a ``PermissionDenied`` from the body of the action denies a request, never on the static guard path.
   * - ``form_backend_loaded``
     - Forms
     - After a form action backend is created from its configuration entry.
   * - ``wizard_backend_loaded``
     - Forms
     - After the wizard storage backend is created from its configuration entry.
   * - ``asset_registered``
     - Assets
     - After a file is registered with a backend and added to the collector.
   * - ``collector_finalized``
     - Assets
     - When the asset manager begins injection, after rendering completes.
   * - ``html_injected``
     - Assets
     - After placeholder replacement completes.
   * - ``asset_backend_loaded``
     - Assets
     - After the asset factory instantiates a backend.
   * - ``asset_unresolved``
     - Assets
     - When a reference or a ``next/`` static path resolves to no co-located source.
   * - ``zone_registered``
     - Partial
     - When a compiled page template's named zones are first read.
   * - ``zone_rendered``
     - Partial
     - After a zone body renders for a partial request.
   * - ``patch_op_registered``
     - Partial
     - After a custom patch verb is registered through ``register_patch_op``.
   * - ``field_validated``
     - Partial
     - After a validate-only blur pass runs, always behind the action guard.
   * - ``intercept_access_denied``
     - Partial
     - When the joined access rule of an intercept page refuses a zone GET over its target, or a form or action POST that the intercept serves, a refusal by the rule of the target included.
   * - ``sse_stream_opened``
     - Partial
     - When a patch event stream starts.
   * - ``sse_stream_closed``
     - Partial
     - When a patch event stream ends.
   * - ``partial_backend_loaded``
     - Partial
     - After the partial protocol backend is created from its configuration entry.
   * - ``boundary_failed``
     - Boundaries
     - Once per failure an error boundary contained, before its ``error.djx`` renders.
   * - ``boundary_job_started``
     - Boundaries
     - Right before the body of a deferred job runs, on its thread and in its context, where a tracer opens a span.
   * - ``boundary_job_finished``
     - Boundaries
     - Right after the body of a deferred job returned or raised, where a tracer closes the span it opened.
   * - ``boundary_settled``
     - Boundaries
     - Once per deferred job of a response, as its outcome is spliced into the page.
   * - ``boundary_state_written``
     - Boundaries
     - Once per kind of request state a deferred job wrote, a session, a session key, messages, or a CSRF secret.
   * - ``boundary_token_rejected``
     - Boundaries
     - Once per refused boundary token, with the reason the client is never told.
   * - ``page_stream_opened``
     - Boundaries
     - Before the first byte of a streamed page or streamed partial response.
   * - ``page_stream_closed``
     - Boundaries
     - When the body of a streamed page or streamed partial response ends, or its reader left.
   * - ``page_stream_declined``
     - Boundaries
     - Once per page or partial response whose deferred jobs are assembled inline.
   * - ``boundary_jobs_cut``
     - Boundaries
     - Once per stream cut ``WRITE_GRACE`` past its deadline.
   * - ``boundary_jobs_hung``
     - Boundaries
     - When a response ends while loop-lane jobs still run, which the process keeps as orphans.
   * - ``defer_backend_loaded``
     - Boundaries
     - After a deferred-work backend is created from its configuration entry.
   * - ``batch_started``
     - Dependencies
     - As a ``Loader`` batch call begins.
   * - ``batch_finished``
     - Dependencies
     - As a ``Loader`` batch call ends, with its duration and error.
   * - ``navigation_rendered``
     - Router
     - Once per client router navigation or prefetch the page view rendered, with the cut it chose.
   * - ``zone_shed``
     - Router
     - Once per prefetch or safe zone read refused with ``429`` while the pool queue lags.
   * - ``router_cleared``
     - Router
     - Once per request whose response tells the client router to drop what it holds, after a login, a logout, a changed session key, or a ``router_clear`` call.
   * - ``router_backend_loaded``
     - Router
     - After the ``ROUTER["CUT"]``, ``ROUTER["DIGEST"]``, or ``ROUTER["SHED"]`` backend is built.
   * - ``compression_backend_loaded``
     - Compression
     - Once per compression codec backend the manager builds.
   * - ``coding_negotiated``
     - Compression
     - Once a response or stream negotiates its content coding.
   * - ``response_compressed``
     - Compression
     - Once a buffered body is compressed, with both sizes.
   * - ``broker_backend_loaded``
     - Realtime
     - After the configured realtime broker is created on first use.
   * - ``message_published``
     - Realtime
     - After the broker accepts a publication.
   * - ``publish_failed``
     - Realtime
     - When the broker refuses a publication, which the topic then owes as a gap.
   * - ``message_dropped``
     - Realtime
     - When a full stream queue drops its oldest message.
   * - ``upstream_received``
     - Realtime
     - Before the handler of an upstream event runs, once the topic grant and the access recheck pass.
   * - ``upstream_rejected``
     - Realtime
     - When an upstream event is not delivered to its handler.
   * - ``stream_subscribed``
     - Realtime
     - Right after an SSE or WebSocket stream enters its broker subscription.
   * - ``stream_unsubscribed``
     - Realtime
     - When a subscribed SSE or WebSocket stream leaves its topics.
   * - ``sitemap_backend_loaded``
     - SEO
     - After a sitemap backend is created from its configuration entry.
   * - ``sitemap_items_registered``
     - SEO
     - After an ``@sitemap.items`` callable is registered.
   * - ``permission_registered``
     - Permissions
     - After a permission name is bound or rebound to a predicate.
   * - ``scripts_registered``
     - Scripts
     - When the ``scripts.py`` of a page tree is registered, a tree without one sending nothing.
   * - ``consent_backend_loaded``
     - Consent
     - After the consent backend is created from its configuration entry.
   * - ``watch_specs_ready``
     - Server
     - After the reloader resolves the full list of watch specs.
   * - ``settings_reloaded``
     - Configuration
     - After the settings layer drops its caches.

Every settings-driven backend family announces its load through a ``*_backend_loaded`` signal carrying the configuration entry and the instance built from it, so a receiver sees what each entry produced.

The forms and asset signals have dedicated topic pages with worked receiver examples, see :doc:`/content/topics/forms/signals` and :doc:`/content/topics/assets/signals`.
The partial-rendering stream signals appear in context in :doc:`/content/topics/partial-rendering/sse`.
The realtime stream signals and their payloads are covered in :ref:`ref-signals-stream-lifecycle`.

The request signals of the router share the sender ``next.router.navigation.Routing``, and :doc:`/content/ref/signals` lists their payloads.
A receiver of ``navigation_rendered`` that counts body morphs and hard loads finds the layouts that never persist, see :doc:`router/layouts`.

.. code-block:: python
   :caption: shop/signals.py

   import logging

   from django.dispatch import receiver

   from next.signals import navigation_rendered

   logger = logging.getLogger(__name__)

   @receiver(navigation_rendered)
   def log_divergence(sender, cut, diverged_at, reason, page_path, **kwargs) -> None:
       if cut != "slot" and reason is not None:
           logger.info("%s cut at %s for %s", page_path, diverged_at, reason)

Receiver patterns
-----------------

Receivers live in the ``signals.py`` of an application.
At startup the ``next`` application imports that module from every installed application outside Django and next.dj, after every ``deps.py`` and ``forms.py``, so the receivers connect once with no ``AppConfig.ready`` code.
:doc:`application-layout` covers when an application declares a signal of its own.

The sweep covers third-party applications as well, the way Django's admin imports every ``admin.py``, so a package whose ``signals.py`` should load only behind a switch of its own keeps its receivers in a module of another name and connects them from its ``AppConfig.ready``.

Django's :func:`~django.dispatch.receiver` connects a callable to a signal.

.. code-block:: python
   :caption: notes/signals.py

   import logging

   from django.dispatch import receiver

   from next.signals import action_dispatched

   logger = logging.getLogger(__name__)

   @receiver(action_dispatched)
   def log_dispatch(sender, **kwargs) -> None:
       logger.info("action dispatched: %s", kwargs["action_name"])

Several receivers can connect to one signal and they run in connection order.

Waiting for the commit
~~~~~~~~~~~~~~~~~~~~~~

A receiver runs inside whatever transaction the sender has open.
``action_dispatched``, ``wizard_step_submitted``, and ``wizard_completed`` are the exception, since the framework already sends them once every transaction around the action commits.
A receiver that sends mail, queues a task, or calls another service schedules that work with :func:`~django.db.transaction.on_commit`, so it never outlives a rolled-back change.

.. code-block:: python
   :caption: notes/signals.py

   from functools import partial

   from django.db import transaction
   from django.db.models.signals import post_save
   from django.dispatch import receiver
   from notes.models import Note
   from notes.services import reindex_note

   @receiver(post_save, sender=Note)
   def reindex(sender, instance, using, **kwargs) -> None:
       transaction.on_commit(partial(reindex_note, instance), using=using)

The call waits for the commit of the outermost transaction and never runs when the transaction rolls back, and a rolled-back savepoint drops only the calls scheduled inside it.
Outside a transaction, in autocommit, it runs at once.
The save, delete, and many-to-many model signals send the database alias as ``using``, and passing it on makes the hook wait on that database rather than on the default one.
Inside a transaction the hook runs after ``send`` has returned, so its return value never reaches the caller and an exception it raises surfaces at the commit, while in autocommit it runs and raises inside ``send``.
A hook registered inside the transaction of a form action is logged instead of raising at the commit, see :ref:`topics-forms-actions-after-commit`.

:func:`~django.db.transaction.on_commit` keeps the hook in the memory of the process until the commit.
A process that dies between the commit and the hook, or a hook that raises, leaves the change stored and the reaction undone, and nothing retries it.
That is an acceptable trade for a reaction that can be rebuilt, such as a cache entry or a search index.
A reaction that may not be lost belongs in an outbox row written inside the same transaction, which a separate process delivers at least once.

Failure contract
~~~~~~~~~~~~~~~~

A receiver that raises takes the sender down with it, unless the signal is sent robustly.
The signals that announce something already done, or that observe a response on its way, go out through ``Signal.send_robust`` or ``Signal.asend_robust``.
They are, by area:

- Configuration and pages: ``settings_reloaded`` and ``page_access_denied``.
- Forms: ``action_dispatched``, ``action_hook_failed``, ``action_refused``, ``form_validation_failed``, ``form_access_denied``, ``wizard_step_submitted``, and ``wizard_completed``.
- Deferred work: ``boundary_failed``, ``boundary_job_started``, ``boundary_job_finished``, ``boundary_jobs_cut``, ``boundary_jobs_hung``, ``boundary_settled``, ``boundary_state_written``, ``boundary_token_rejected``, ``page_stream_opened``, ``page_stream_closed``, and ``page_stream_declined``.
- Dependency loader: ``batch_started`` and ``batch_finished``.
- Partial rendering: ``field_validated``, ``intercept_access_denied``, ``sse_stream_opened``, and ``sse_stream_closed``.
- Client router: ``zone_shed``, ``router_cleared``, and ``navigation_rendered``.
- Realtime: ``message_published``, ``message_dropped``, ``publish_failed``, ``upstream_received``, ``upstream_rejected``, ``stream_subscribed``, and ``stream_unsubscribed``.

Every other signal is sent with ``Signal.send``, which offers a raising receiver no isolation, so the exception leaves the send and reaches whatever the framework was doing.
An exception from a ``page_rendered`` receiver therefore surfaces as a failed page render, and one from a ``component_rendered`` receiver as a failed component.
Django runs receivers in connection order and stops at the first failure, so a receiver that raises also keeps every receiver behind it from running.

Guard the receiver body against this.
A receiver is an observation point, and its failure should cost an observation rather than a response, so wrap the work in ``try`` and log what it raised instead of letting it out.

.. code-block:: python
   :caption: notes/signals.py

   import logging

   from django.dispatch import receiver
   from notes.metrics import record_timing

   from next.signals import page_rendered

   logger = logging.getLogger(__name__)

   @receiver(page_rendered)
   def record_render(sender, **kwargs) -> None:
       try:
           record_timing("pages.render", kwargs["duration_ms"])
       except (KeyError, OSError):
           logger.exception("page_rendered receiver failed")

A robust send runs every receiver even after one raises.
``settings_reloaded`` re-raises the first error once the chain is done, since a settings reload has to reach every manager that cached something from ``NEXT_FRAMEWORK``, and leaving the managers behind a failed receiver holding stale state would be worse than the error itself.
Every other robust signal logs a raising receiver and drops its error, so an observer never fails the refusal, the committed action, the stream, the navigation, or the publication it watches.
These form signals and ``page_access_denied`` announce a decision or a transaction that is over, so a receiver cannot undo it.
The realtime signals sent from an event loop, and ``message_published`` from ``apublish``, run their synchronous receivers on ``next.bridge.workers.shared_pool``, which runs the connection checks of a request before and after each call, see :doc:`/content/ref/bridge`.
A receiver that raises an exception outside ``Exception`` reaches the sender as a ``RuntimeError`` caused by it.

Disconnecting
~~~~~~~~~~~~~

Call ``signal.disconnect(receiver)`` when a receiver should stop firing.
The same ``dispatch_uid`` passed to ``connect`` can be supplied to ``disconnect`` so a receiver wired by string identifier can also be removed by that identifier.

.. code-block:: python
   :caption: notes/signals.py

   import logging

   from next.signals import action_dispatched

   logger = logging.getLogger(__name__)

   def log_dispatch(sender, **kwargs) -> None:
       logger.info("dispatched")

   action_dispatched.connect(log_dispatch, dispatch_uid="notes.log_dispatch")

The teardown lives wherever the receiver should stop firing, such as a test fixture or a shutdown hook.

.. code-block:: python
   :caption: notes/teardown.py

   from next.signals import action_dispatched

   action_dispatched.disconnect(dispatch_uid="notes.log_dispatch")

Test helpers
------------

``SignalRecorder`` from ``next.testing`` records these signals in a test, and :ref:`topics-testing` covers the recorder and its wrappers.

See also
--------

.. seealso::

   :doc:`/content/topics/forms/signals` for the forms-specific signals.
   :doc:`/content/topics/assets/signals` for the asset-specific signals.
   :doc:`/content/topics/testing` for ``SignalRecorder`` and other helpers.
   :doc:`/content/howto/observe-framework-signals` for metrics, backend inventory, vendor-origin audit, and cache invalidation on a settings reload, with production sized receiver code.
   :doc:`/content/ref/signals` for the public API.
