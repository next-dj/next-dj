.. _topics-forms-wizard-backend:

Wizard backend
==============

A wizard backend persists per-step draft data between requests.
Every wizard in a project shares one backend, chosen once through ``NEXT_FRAMEWORK["FORM_WIZARD_BACKEND"]``.
The default backend stores drafts in the Django session.

.. contents::
   :local:
   :depth: 2

The backend contract
--------------------

``next.forms.FormWizardBackend`` is an abstract base class with three methods.
Each method receives the ``HttpRequest`` and the wizard storage id.
The storage id is the ``snake_case`` of the wizard class name prefixed with a short hash of the declaring scope, the same tree-relative page path or dotted module the registration uses, so equally named wizards in different apps never share a draft.
Backends treat the id as an opaque string.

``load(request, storage_id) -> dict``.
   Returns the ``{step: cleaned_data}`` mapping for the wizard, in the order the steps were first saved.
   That iteration order is the merge order of ``get_all_cleaned_data``, which walks the mapping as it comes and lets a later step overwrite a key an earlier one set.
   A backend therefore returns the steps in save order rather than in the order ``Meta.steps`` declares them, or the merged value of a shared key changes with the storage.

``save_step(request, storage_id, step, data)``.
   Persists the cleaned data for a single step.

``clear(request, storage_id)``.
   Drops every stored step for the wizard.

A backend subclasses ``FormWizardBackend`` and implements all three methods.
The wizard reads and writes through this contract alone, so the backend choice is invisible to the wizard class.

The session backend
-------------------

``next.forms.SessionFormWizardBackend`` is the default backend.
It stores drafts in ``request.session`` under one key per wizard, so durability and worker sharing follow the project's session engine.
Database-backed and cache-backed sessions share drafts across workers out of the box, which makes the default safe under a multi-worker server.
Because it writes to the session, ``django.contrib.sessions`` must be installed and ``SessionMiddleware`` enabled.
Saving a step on a request without session support raises ``ImproperlyConfigured`` instead of silently dropping the draft, and the :checkcode:`next.forms.W004` system check flags the misconfiguration at startup.

The backend reads no ``OPTIONS`` keys, and the draft lives as long as the session does.

Drafts grow the session with each saved step.
A database-backed or cache-backed session absorbs that growth, while the signed-cookie session engine carries the whole session in the cookie and runs into its size limit quickly.
Prefer the cache backend for a wizard with large drafts when the project uses cookie-backed sessions.

The value codec
~~~~~~~~~~~~~~~

Sessions serialise to JSON, and a step's ``cleaned_data`` routinely holds values JSON cannot carry.
The backend encodes values through a typed codec instead of asking the step forms to avoid them.

- ``date``, ``datetime``, ``time``, ``Decimal``, and ``UUID`` values encode to tagged strings and decode back to their original types.
- A model instance, such as a ``ModelChoiceField`` value, encodes to its model label and primary key, and decodes by refetching the row.
- Strings, numbers, booleans, and ``None`` pass through unchanged.
- Lists, tuples, and string-keyed dicts encode recursively, and a tuple decodes as a list.

The model round-trip has three consequences.
The decoded instance is a fresh fetch, not a snapshot, so it reflects edits made to the row between steps.
A row deleted between steps decodes to ``None``, so ``done`` must not assume the value survived the draft.
An unsaved instance has no primary key to store, so encoding it raises ``next.forms.UnstorableWizardValueError`` at save time.

A value the codec does not recognise raises ``UnstorableWizardValueError``, an ``ImproperlyConfigured`` subclass that names the offending type and keeps the value on ``.value``.
The error suggests the fix.
Configure ``CacheFormWizardBackend`` or a custom ``FormWizardBackend`` for cleaned data that does not fit JSON.

The cache backend
-----------------

``next.forms.CacheFormWizardBackend`` is the bundled alternative.
It stores drafts in Django's configured cache, namespaced by the session key and the wizard storage id.
Choose it when drafts need their own lifetime separate from the session, when they should live in a dedicated store such as a Redis alias, or when large or non-JSON draft values must stay out of the session.

Because it keys drafts by session, ``SessionMiddleware`` must be enabled, and the backend creates a session on the first saved step.
Saving a step on a request without session support raises ``ImproperlyConfigured`` instead of silently dropping the draft, and the same :checkcode:`next.forms.W004` check applies.

Durability and worker sharing follow whichever cache the project configures.
A local-memory cache loses drafts on restart and does not share them between workers, which suits development and tests only.
A Redis, Memcached, or database cache shares drafts across workers and survives a restart, which suits production.
The wizard does not care which cache is in use.

Stored values must be picklable for any cache backend that serialises its entries.
Keep step fields to values the cache serialiser accepts, such as strings, numbers, booleans, and the dicts and lists built from them.

The backend reads two keys from ``OPTIONS``.

``CACHE_ALIAS``.
   The cache alias to read and write, defaulting to ``"default"``.

``TIMEOUT``.
   The draft lifetime in seconds, an integer from 0 or ``None`` for no expiry, defaulting to the ``SESSION_COOKIE_AGE`` setting.

A value off that shape raises ``ImproperlyConfigured`` when the backend is built, and the system check reports it first as :checkcode:`next.conf.E005`.

For an anonymous visitor the backend creates a session on the first saved step, so the draft is keyed by that pre-login session.
A draft started before login stays under the pre-login key unless the login flow rotates the session, in which case the visitor loses the draft.
Start a wizard after login, or carry the draft across the rotation, when continuity matters for anonymous starts.

Trust and tamperability
-----------------------

.. warning::

   Each step is validated once, in isolation, when it is submitted.
   The stored draft then lives in the configured store, the session for the default backend or the cache for the alternative, and ``done`` receives the merged ``cleaned_data`` without re-running any validation.
   A store that is shared, writable from another process, or otherwise reachable is part of the trust boundary.

   For a sensitive flow, use a signed or encrypted backend so a tampered draft is rejected, and re-check cross-step invariants inside ``done`` rather than trusting the merged dict.

Sensitive data in drafts
------------------------

.. warning::

   ``save_step`` writes each step's cleaned data into the store as-is.
   The session backend keeps it for the session lifetime, and the cache backend keeps it until ``TIMEOUT``, which defaults to ``SESSION_COOKIE_AGE``.
   A wizard that collects personal data leaves that data in the store for the full lifetime.

   Set a short ``TIMEOUT`` on the cache backend for drafts that hold personal data, prefer an encrypted or signed backend over a plain shared store, and note that the dispatcher clears the draft after a successful ``done``, so only a draft that never completes lingers.
   See :doc:`/content/deployment/checklist` for the production review.

Draft expiry mid-wizard
-----------------------

A draft can vanish between two steps when the session ends, when the cache backend's ``TIMEOUT`` is short, or when the cache evicts under pressure.
The backend reads a missing entry as an empty mapping.
The dispatcher does not finalise over the gap.
A final-step submission while an earlier step has no stored data redirects to the first incomplete step, so the visitor re-enters the lost data instead of triggering ``done`` with a partial draft.

.. warning::

   A stored step can still carry a hole.
   With the session backend a model value whose row was deleted between steps decodes to ``None``, so the step counts as complete while the field is empty.
   A naive ``Model.objects.create(**cleaned_data)`` then raises a database integrity error instead of a friendly message.
   Validate cross-step invariants at the top of ``done`` rather than trusting every stored value.

Configuration
-------------

``NEXT_FRAMEWORK["FORM_WIZARD_BACKEND"]`` is a single dict in the same shape as the other framework backends.
It carries a ``BACKEND`` dotted path and an optional ``OPTIONS`` dict.
The framework default points at the session backend with empty options.

.. code-block:: python
   :caption: framework default

   NEXT_FRAMEWORK = {
       "FORM_WIZARD_BACKEND": {
           "BACKEND": "next.forms.SessionFormWizardBackend",
           "OPTIONS": {},
       },
   }

A project value replaces the default dict whole rather than merging into it, so the key carries its own ``BACKEND`` alongside any ``OPTIONS``.
See :ref:`ref-settings-merge` for the rule and the shape every other key follows.
Switch to the cache backend to point drafts at a dedicated cache alias and shorten their lifetime through ``OPTIONS``.

.. code-block:: python
   :caption: config/settings.py

   NEXT_FRAMEWORK = {
       "FORM_WIZARD_BACKEND": {
           "BACKEND": "next.forms.CacheFormWizardBackend",
           "OPTIONS": {"CACHE_ALIAS": "wizards", "TIMEOUT": 3600},
       },
   }

Four system checks read the key, one per condition.
:checkcode:`next.forms.E009` fires when the value is not a dict.
:checkcode:`next.forms.E016` fires when ``BACKEND`` is not a string.
:checkcode:`next.forms.E017` fires when the dotted path cannot be imported.
:checkcode:`next.forms.E018` fires when the imported class is no ``FormWizardBackend``.

Writing a custom backend
------------------------

A custom backend subclasses ``FormWizardBackend`` and implements the three methods.
The constructor receives the backend config dict, which lets a backend read its own options.
Point ``FORM_WIZARD_BACKEND["BACKEND"]`` at the class to use it.

.. code-block:: python
   :caption: access/wizard_backend.py, a Redis-backed wizard store

   import json
   from typing import Any

   import redis
   from django.core.serializers.json import DjangoJSONEncoder
   from django.http import HttpRequest

   from next.forms import FormWizardBackend

   class RedisFormWizardBackend(FormWizardBackend):
       """Wizard draft store backed by a Redis hash per visitor."""

       def __init__(self, config: dict[str, Any] | None = None) -> None:
           options = (config or {}).get("OPTIONS", {})
           url = options.get("URL", "redis://localhost:6379/0")
           self._client = redis.Redis.from_url(url)

       def _key(self, request: HttpRequest, storage_id: str) -> str | None:
           if request.session.session_key is None:
               return None
           return f"next_wizard:{request.session.session_key}:{storage_id}"

       def load(self, request: HttpRequest, storage_id: str) -> dict[str, Any]:
           key = self._key(request, storage_id)
           if key is None:
               return {}
           raw = self._client.hgetall(key)
           return {step.decode(): json.loads(data) for step, data in raw.items()}

       def save_step(
           self, request: HttpRequest, storage_id: str, step: str, data: dict[str, Any]
       ) -> None:
           if request.session.session_key is None:
               request.session.create()
           key = self._key(request, storage_id)
           self._client.hset(key, step, json.dumps(data, cls=DjangoJSONEncoder))

       def clear(self, request: HttpRequest, storage_id: str) -> None:
           key = self._key(request, storage_id)
           if key is not None:
               self._client.delete(key)

.. code-block:: python
   :caption: config/settings.py

   NEXT_FRAMEWORK = {
       "FORM_WIZARD_BACKEND": {
           "BACKEND": "access.wizard_backend.RedisFormWizardBackend",
           "OPTIONS": {"URL": "redis://localhost:6379/1"},
       },
   }

The framework reads ``FORM_WIZARD_BACKEND`` on first use, caches the instance for the process, and resets the cache when settings reload, so the constructor runs once.
The test isolation helper :func:`next.testing.reset_form_registration_state` resets it between cases.
The example stores plain JSON values only, so a date or a ``Decimal`` comes back as a string and a step with typed or model values needs the codec of ``SessionFormWizardBackend``.
A signed-cookie store or an external draft service follows the same shape, reading its own options from ``OPTIONS``.

Building the instance sends ``wizard_backend_loaded``.
The sender is the resolved backend class, and the payload carries ``config``, a copy of the settings entry, and ``instance``, the backend the loader built from it.
It fires on first use and again after a settings reload drops the cache and the next access rebuilds the instance, so a receiver observes every backend the process ever serves with.
See :ref:`topics-forms-signals-wizard-backend-loaded` for the receiver contract.

.. note::

   The lazy instance is internal and application code never touches it directly.

See also
--------

.. seealso::

   :doc:`wizard` for the wizard class that consumes the backend.
   :doc:`backends` for the analogous form action backend contract.
   :doc:`/content/howto/build-a-multi-step-wizard` for a step-by-step recipe.
   :doc:`/content/ref/forms` for the public backend API.
