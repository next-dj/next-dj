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
   :caption: config/settings.py

   NEXT_FRAMEWORK = {
       "FORM_ACTION_BACKENDS": [
           {"BACKEND": "notes.backends.AuditedFormActionBackend"},
       ]
   }

The custom backend replaces ``RegistryFormActionBackend`` because it already inherits every default behaviour.

Block a dispatch
~~~~~~~~~~~~~~~~

Return an ``HttpResponse`` before calling ``super().dispatch`` to short circuit.

.. code-block:: python
   :caption: notes/backends.py

   from django.http import HttpResponse, HttpResponseBase

   from next.forms import RegistryFormActionBackend

   class RateLimitedBackend(RegistryFormActionBackend):
       def dispatch(self, request, uid) -> HttpResponseBase:
           if self._over_limit(request):
               return HttpResponse(status=429)
           return super().dispatch(request, uid)

       def _over_limit(self, request) -> bool:
           return False

Read an option
~~~~~~~~~~~~~~

A backend reads its own settings from the ``OPTIONS`` dict of its config entry.
The factory passes the whole config entry to the constructor, so declare ``__init__`` and pull ``OPTIONS`` out of it.

.. code-block:: python
   :caption: notes/backends.py

   from typing import Any

   from next.forms import RegistryFormActionBackend

   class RateLimitedBackend(RegistryFormActionBackend):
       def __init__(self, config: dict[str, Any] | None = None) -> None:
           super().__init__(config)
           options = (config or {}).get("OPTIONS", {})
           self._limit = options.get("RATE_PER_MINUTE", 60)

.. code-block:: python
   :caption: config/settings.py

   NEXT_FRAMEWORK = {
       "FORM_ACTION_BACKENDS": [
           {
               "BACKEND": "notes.backends.RateLimitedBackend",
               "OPTIONS": {"RATE_PER_MINUTE": 30},
           },
       ]
   }

Forward ``config`` to ``super().__init__`` so the registry is set up before you read any option.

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
``ActionOutcomeKind.INVALID`` only ever represents a failed validation.
A valid submission whose handler returns ``None`` leaves the pipeline as a ``RESULT`` outcome.
Its default envelope re-renders the origin without re-entering ``shape_response``, so the 422 override never touches successful submissions.
Override ``render_invalid_page`` instead when only the error HTML changes and the envelope stays as shipped, keeping its keyword-only ``uid`` parameter, which every caller passes.
See :doc:`/content/topics/forms/backends` for the two customisation layers and the ``ActionOutcome`` fields.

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
A from-scratch backend also implements the four abstract methods ``register_action``, ``get_action_url``, ``generate_urls``, and ``dispatch``, which fill and consume ``self._metas``.
The yielded values carry the required ``name``, ``uid``, ``file_path``, and ``scope`` fields, the target, and the access ``guard``, the same ``ActionMeta`` ``get_meta`` returns.

Mount a view of your own
~~~~~~~~~~~~~~~~~~~~~~~~

A backend whose ``generate_urls`` mounts its own view applies ``next.transactions.skip_atomic_requests`` to the final callable, after every decorator, so ``ATOMIC_REQUESTS`` leaves it alone.
The view then opens the transaction itself, the one ``atomic_scope`` names for the action under the ``TRANSACTIONS`` rule and its ``atomic`` choice.

.. code-block:: python
   :caption: notes/backends.py

   from django.http import HttpRequest, HttpResponseBase
   from django.urls import URLPattern, path
   from django.views.decorators.http import require_POST

   from next.forms import FormActionBackend
   from next.requests import RequestKind
   from next.transactions import atomic_scope, request_atomic, skip_atomic_requests

   class CustomBackend(FormActionBackend):
       def generate_urls(self) -> list[URLPattern]:
           view = require_POST(self.dispatch)
           return [path("_custom/form/<str:uid>/", skip_atomic_requests(view))]

       def dispatch(self, request: HttpRequest, uid: str) -> HttpResponseBase:
           meta = self._metas[uid]
           scope = atomic_scope(request, RequestKind.ACTION, meta.atomic)
           with request_atomic(scope):
               return self._run(request, meta)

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
