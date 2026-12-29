.. _howto-form-backend:

Write a form action backend
===========================

Problem
-------

You want every form dispatch to run an extra step such as audit logging or rate limiting, wired into the dispatch pipeline itself.

Solution
--------

Subclass ``next.forms.RegistryFormActionBackend``, override ``dispatch``, and register the dotted path in ``NEXT_FRAMEWORK["FORM_ACTION_BACKENDS"]``.

Walkthrough
-----------

Write the backend.

.. code-block:: python
   :caption: notes/backends.py

   from django.http import HttpRequest, HttpResponseBase
   from notes.models import AuditEntry

   from next.forms import RegistryFormActionBackend

   class AuditedFormActionBackend(RegistryFormActionBackend):
       """Registry backend that writes an audit row per dispatch."""

       def dispatch(self, request: HttpRequest, uid: str) -> HttpResponseBase:
           action_name = self.action_name(uid)
           response = super().dispatch(request, uid)
           AuditEntry.objects.create(
               action_name=action_name,
               response_status=response.status_code,
           )
           return response

The override calls ``super().dispatch`` to run the standard validation and handler pipeline.
The return type is ``HttpResponseBase`` rather than ``HttpResponse``, because a guarded origin page can answer the submission with a streaming response of its own.
An unknown UID raises ``Http404`` from the parent dispatch, so no audit row is written.

Register the backend.

.. code-block:: python
   :caption: config/settings.py, the added keys

   NEXT_FRAMEWORK = {
       "FORM_ACTION_BACKENDS": [
           {"BACKEND": "notes.backends.AuditedFormActionBackend"},
       ]
   }

The custom backend replaces ``RegistryFormActionBackend`` because it already inherits every default behaviour.

Block a dispatch
~~~~~~~~~~~~~~~~

Return a response before calling ``super().dispatch`` to short circuit.
The backend below pauses every submission while a cache key is set, a switch an operator flips during an incident, and reads the cache alias from the ``OPTIONS`` of its entry.

.. code-block:: python
   :caption: notes/backends.py

   from typing import Any

   from django.core.cache import caches
   from django.http import HttpRequest, HttpResponse, HttpResponseBase

   from next.forms import RegistryFormActionBackend

   PAUSE_KEY = "forms-paused"

   class PausableBackend(RegistryFormActionBackend):
       def __init__(self, config: dict[str, Any] | None = None) -> None:
           super().__init__(config)
           options = (config or {}).get("OPTIONS", {})
           self.cache_alias = options.get("CACHE_ALIAS", "default")

       def dispatch(self, request: HttpRequest, uid: str) -> HttpResponseBase:
           if caches[self.cache_alias].get(PAUSE_KEY):
               return HttpResponse("Submissions are paused.", status=503, headers={"Retry-After": "300"})
           return super().dispatch(request, uid)

.. code-block:: python
   :caption: config/settings.py, the added keys

   NEXT_FRAMEWORK = {
       "FORM_ACTION_BACKENDS": [
           {
               "BACKEND": "notes.backends.PausableBackend",
               "OPTIONS": {"CACHE_ALIAS": "default"},
           },
       ]
   }

The factory passes the whole config entry to the constructor, so ``__init__`` forwards it to ``super().__init__`` before it reads any option.
``cache.set("forms-paused", True)`` in ``manage.py shell`` pauses every action of the site, and deleting the key resumes them.
The lookup runs per request through ``caches``, which hands each thread its own cache connection.
:doc:`rate-limit-form-actions` counts submissions in the same place.

.. seealso::

   :ref:`ref-forms-overridable-surface` lists every member a backend subclass overrides and the contract each one keeps.

Change the invalid envelope
~~~~~~~~~~~~~~~~~~~~~~~~~~~

The default backend answers an invalid submission with HTTP 200, the re-rendered origin page, and the ``X-Next-Form``/``X-Next-Action`` headers.
Override ``shape_response`` to change the envelope without touching the HTML, for example for a client that expects 422 on validation errors.

.. code-block:: python
   :caption: notes/backends.py

   from django.http import HttpRequest, HttpResponse

   from next.forms import ActionOutcome, ActionOutcomeKind, RegistryFormActionBackend

   class UnprocessableBackend(RegistryFormActionBackend):
       def shape_response(self, request: HttpRequest, outcome: ActionOutcome) -> HttpResponse:
           response = super().shape_response(request, outcome)
           if outcome.kind is ActionOutcomeKind.INVALID:
               response.status_code = 422
           return response

``outcome.kind`` discriminates the pipeline outcomes, so the handler-result and wizard-advance envelopes stay default.
``ActionOutcomeKind.INVALID`` represents a form that comes back with errors, from its validation, from a refusal of the action, or from a repeat that is turned away.
A repeat of a form whose first press is still under way is an ``ActionOutcomeKind.RUNNING`` of its own, see :ref:`topics-forms-actions-repeats`.
A valid submission whose handler returns ``None`` leaves the pipeline as a ``RESULT`` outcome.
Its default envelope re-renders the origin without re-entering ``shape_response``, so the 422 override never touches successful submissions.
Override ``render_invalid_page`` instead when only the error HTML changes and the envelope stays as shipped, keeping its keyword-only ``uid`` parameter, which every caller passes.
The ``request`` it receives is a GET visit of the origin, so an override reads the submitted values from ``form.data`` rather than ``request.POST``.
See :doc:`/content/topics/forms/backends` for the customisation layers and the ``ActionOutcome`` fields.

.. warning::

   ``FormActionBackend.shape_response`` asks the backend's response shaper first, which builds the patch envelope of a partial request, so this override restamps patch envelopes too.
   Gate the status change on ``not is_partial_request(request)`` from ``next.partial`` to keep the partial wire contract at 200.

Surface actions to the system checks
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The forms system checks collect action metadata from every configured backend through ``iter_actions()``, which yields one ``ActionMeta`` per stored action.
A subclass of ``RegistryFormActionBackend`` inherits a working implementation.
A from-scratch backend overrides the hook so its actions participate in checks such as :checkcode:`next.forms.W002` and :checkcode:`next.forms.W008`.

.. code-block:: python
   :caption: notes/backends.py

   from collections.abc import Iterable
   from typing import Any

   from next.forms import FormActionBackend
   from next.forms.backends import ActionMeta

   class CustomBackend(FormActionBackend):
       def __init__(self, config: dict[str, Any] | None = None) -> None:
           super().__init__(config)
           self._config = config or {}
           self._metas: dict[str, ActionMeta] = {}

       def iter_actions(self) -> Iterable[ActionMeta]:
           yield from self._metas.values()

The fragment shows only the storage and the hook.
A from-scratch backend also implements the abstract methods ``register_action``, ``get_action_url``, ``generate_urls``, and ``dispatch``, which fill and consume ``self._metas``.
The yielded values carry the required ``name``, ``uid``, ``file_path``, and ``scope`` fields, the target, the access ``guard``, and the ``repeatable`` flag, the same ``ActionMeta`` ``get_meta`` returns.

Mount a view of your own
~~~~~~~~~~~~~~~~~~~~~~~~

A backend whose ``generate_urls`` mounts its own view wraps it as the bundled view is wrapped, in ``csrf_enforced``, ``require_http_methods(["GET", "POST"])``, and ``login_not_required``, see :ref:`the duties of a from-scratch backend <topics-forms-backends-duties>` for every security duty it owes.
It applies ``next.transactions.skip_atomic_requests`` to the final callable, after every decorator, so ``ATOMIC_REQUESTS`` leaves it alone.
A ``dispatch`` that delegates to ``FormActionDispatch.dispatch`` opens no transaction of its own, since the pipeline opens the one ``atomic_scope`` names once the access checks pass.
Only a backend that runs the handler itself opens that transaction, through ``request_atomic(atomic_scope(request, RequestKind.ACTION, meta.atomic))``.
It wraps that block as ``block_hooks(request_atomic(scope), failed)`` of ``next.transactions``, so ``on_rollback`` works in the handler and a commit hook that raises leaves the answer alone, see :doc:`/content/ref/transactions`.
Entered with ``as block``, it tells through ``block.undone`` whether the handler returned over work that is rolled back, and the backend then sends no success signal and no success message.
Such a backend claims no number of a form either, so a form sent twice runs its handler twice.

.. code-block:: python
   :caption: notes/backends.py

   from django.contrib.auth.decorators import login_not_required
   from django.http import HttpRequest, HttpResponseBase, HttpResponseNotFound
   from django.urls import URLPattern, path
   from django.views.decorators.http import require_http_methods

   from next.forms import FormActionBackend
   from next.forms.backends import csrf_enforced
   from next.forms.dispatch import FormActionDispatch
   from next.forms.transport import ACTION_KIND
   from next.transactions import skip_atomic_requests

   class CustomBackend(FormActionBackend):
       def generate_urls(self) -> list[URLPattern]:
           guarded = require_http_methods(["GET", "POST"])(csrf_enforced(self.dispatch))
           view = login_not_required(guarded)
           view.next_access_kind = ACTION_KIND
           view = skip_atomic_requests(view)
           return [path("_custom/form/<str:uid>/", view)]

       def dispatch(self, request: HttpRequest, uid: str) -> HttpResponseBase:
           meta = self._metas.get(uid)
           if meta is None:
               return HttpResponseNotFound()
           return FormActionDispatch.dispatch(self, request, meta.name, meta)

Verification
------------

Submit a form, then query the audit table.
The row appears with the correct action name and response status.

Run the system checks.

.. code-block:: bash
   :caption: shell

   uv run python manage.py check

A ``FORM_ACTION_BACKENDS`` value that is not a list or a tuple fires :checkcode:`next.forms.E028`.
An entry that is not a dict fires :checkcode:`next.forms.E013`, and an entry whose ``BACKEND`` is not a string fires :checkcode:`next.forms.E014`.
A dotted path that cannot be imported fires :checkcode:`next.forms.E015`.
A backend class outside the ``FormActionBackend`` family fires :checkcode:`next.forms.E003`.
An ``OPTIONS["SHAPER"]`` that names no buildable ``ResponseShaper`` class fires :checkcode:`next.forms.E024`.

See also
--------

.. seealso::

   :doc:`/content/topics/forms/backends` for the topic guide.
   ``examples/audit-forms`` for a worked audit backend.
