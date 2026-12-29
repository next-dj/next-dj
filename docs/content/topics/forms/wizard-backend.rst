.. _topics-forms-wizard-backend:

Wizard backend
==============

A wizard backend persists per-step draft data between requests, for each step another step follows.
Every wizard in a project shares one backend, chosen once through ``NEXT_FRAMEWORK["FORM_WIZARD_BACKEND"]``.
The default backend stores drafts in the Django session.

.. contents::
   :local:
   :depth: 2

The backend contract
--------------------

``next.forms.FormWizardBackend`` is an abstract base class with the methods below.
Each method receives the ``HttpRequest`` and the wizard storage id.
The storage id is the ``snake_case`` of the wizard class name prefixed with a short hash of the declaring scope, the same tree-relative page path or dotted module the registration uses, so equally named wizards in different apps never share a draft.
Backends treat the id as an opaque string.

A backend stores ``WizardDraft`` values of ``next.forms.drafts``.
A draft holds the ``pass_id`` of one pass through the wizard, a ``version`` that grows by one with each saved step, the time it was last ``touched``, and the ``steps``, the raw posted data of each saved step by field name.
The dispatcher saves a step only when another step follows it, so the step that finishes the pass never reaches the backend, its uploads included.
``encode_draft`` and ``decode_draft`` turn a draft into plain JSON and back, the one codec every bundled backend stores by, and ``decode_draft`` answers ``None`` for anything ``encode_draft`` never wrote.

``load(request, storage_id) -> WizardDraft | None``.
   Returns the stored draft, or ``None`` when the visitor holds none.

``save(request, storage_id, draft) -> bool``.
   Stores ``draft`` only when it is the version right after the stored one, in the same pass, and answers ``False`` otherwise.
   ``False`` means another request moved the draft first, and the wizard reads the draft again and retries, so no update is lost.
   When every retry finds the draft moved again, the step comes back with its typed values and the error ``unsaved``, or ``changed`` when one of those writes altered an earlier answer, so the visitor submits it once more.
   A retry that succeeds keeps the posted step beside the answers the other request stored, and the next step opens with both.

``clear(request, storage_id, pass_id)``.
   Drops the stored draft of ``pass_id`` and keeps one a later pass started.
   The wizard calls it once ``done`` returned, its transaction committed, and the pass is marked as completed.
   It also calls it when a first step is saved over the draft of a completed pass, and never for a repeat.
   A refusal, an exception from ``done``, and a failed commit call nothing, so the draft stays as it was for a retry.

A backend subclasses ``FormWizardBackend`` and implements every one of these methods.
The wizard reads and writes through this contract alone, so the backend choice is invisible to the wizard class.

A backend keeps drafts and takes no part in completing a pass.
The framework claims the completion through the backend of ``FORM_RUN_BACKEND``, under every wizard backend alike, see :ref:`topics-forms-wizard-once`.
A draft that ``clear`` leaves behind does no harm to the next pass, because a first step saved over the draft of a completed pass starts a new pass.

Revalidation
------------

A draft keeps what each step posted, never its ``cleaned_data``.
Every read of a step binds its stored data to the step form again, so ``get_cleaned_data_for_step`` and ``get_all_cleaned_data`` answer what the step validates to now.
Before ``done`` runs, the dispatcher binds every stored step in the order ``get_steps`` declares, validates each, and answers the object check of each again, while the posted last step adds the cleaned data of its own bound form.
A step that no longer validates, because a row it names is gone or a choice was withdrawn, sends the visitor back to it instead of completing.
The merged ``cleaned_data`` ``done`` receives follows that server step order, so a later step overwrites a key an earlier one set whatever order the visitor saved them in.

The session backend
-------------------

``next.forms.SessionFormWizardBackend`` is the default backend.
It stores the drafts of one visitor in ``request.session`` as one table, so durability and worker sharing follow the project's session engine.
A session engine every worker reaches, such as the database engine, shares the drafts across workers.
The claims need a shared cache of their own, since the ``default`` alias of a project without ``CACHES`` is a ``LocMemCache`` inside one process, see :ref:`deployment-checklist-form-claims`.
Because it writes to the session, ``django.contrib.sessions`` must be installed and ``SessionMiddleware`` enabled.
Saving a step on a request without session support raises ``ImproperlyConfigured`` instead of silently dropping the draft, and the :checkcode:`next.forms.W004` system check flags the misconfiguration at startup.
Concurrent requests of one visitor follow the last write of the session store.
Django saves no session with a response of status 500 and above, so a ``done`` that answers one leaves its draft in the session until the next pass replaces it.

The backend reads the key below from ``OPTIONS``.

``MAX_DRAFTS``.
   The most drafts one visitor keeps, an integer from 1, defaulting to ``8``.

Every write prunes the table, first the drafts untouched for ``SESSION_COOKIE_AGE`` seconds and then the least recent ones past ``MAX_DRAFTS``.
A draft holds posted strings alone, so it always fits JSON, and the signed-cookie session engine still carries the whole table in the cookie and runs into its size limit sooner than a database or cache engine.

The cache backend
-----------------

``next.forms.CacheFormWizardBackend`` is the bundled alternative.
It stores the draft table of one visitor in Django's configured cache, under ``next.wizard.`` and a digest of the session key, so the cache never shows the key itself.
Choose it when drafts need their own lifetime separate from the session, or when they should live in a dedicated store such as a Redis alias.
A write holds the table through ``cache.add`` of a lock key for up to ten seconds, so two requests of one visitor never write it at once.
A write the cache delays past that answers ``False``, as another request may have written the table since, and the wizard reads the draft again and retries.
Such a write can still land over the table of that other request, since the Django cache has no conditional write.
A project whose cache stalls that long keeps its drafts in a store that has one, as `Writing a custom backend`_ shows.
While the cache fails a posted step answers a server error, with ``FormStoreError`` under a cache client told to hide its failures, so no visitor reads that the answers are gone.

Because it keys drafts by session, ``SessionMiddleware`` must be enabled, and the backend creates a session on the first saved step.
Saving a step on a request without session support raises ``ImproperlyConfigured`` instead of silently dropping the draft, and the same :checkcode:`next.forms.W004` check applies.

Durability and worker sharing follow whichever cache the project configures.
A local-memory cache loses drafts on restart and does not share them between workers, which suits development and tests only.
A Redis, Memcached, or database cache shares drafts across workers and survives a restart of the application, which suits production.

The backend reads the keys below from ``OPTIONS``.

``CACHE_ALIAS``.
   The cache alias that holds the drafts, defaulting to ``"default"``.
   The claims go to the ``CACHE_ALIAS`` of ``FORM_RUN_BACKEND`` instead, which may name the same cache.

``TIMEOUT``.
   The draft lifetime in seconds, an integer from 0 or ``None`` for no expiry, defaulting to the ``SESSION_COOKIE_AGE`` setting.

``MAX_DRAFTS``.
   The most drafts one visitor keeps, an integer from 1, defaulting to ``8``.

A value off that shape raises ``ImproperlyConfigured`` when the backend is built, and the system check reports it first as :checkcode:`next.conf.E005`.

For an anonymous visitor the backend creates a session on the first saved step, so the draft is keyed by that pre-login session.
A draft started before login stays under the pre-login key unless the login flow rotates the session, in which case the visitor loses the draft.
Start a wizard after login, or carry the draft across the rotation, when continuity matters for anonymous starts.

Trust and tamperability
-----------------------

The dispatcher validates every step again before ``done``, so a draft edited in the store cannot carry a value the step forms refuse.
A store that is shared or writable from another process is still part of the trust boundary, since a draft edited to other valid values completes with them.
Re-check cross-step invariants inside ``done``, which the step forms cannot see one by one.

Sensitive data in drafts
------------------------

.. warning::

   ``save`` writes the posted data of each step another step follows into the store as it arrived.
   The session backend keeps it for the session lifetime, and the cache backend keeps it until ``TIMEOUT``, which defaults to ``SESSION_COOKIE_AGE``.
   A wizard that collects personal data leaves that data in the store for the full lifetime.

   Set a short ``TIMEOUT`` on the cache backend for drafts that hold personal data, prefer an encrypted backend over a plain shared store, and note that the dispatcher clears the draft once ``done`` returns and its transaction commits, so only a draft that never completes lingers.
   The last step never reaches the store, so a secret, a key, or an upload a wizard collects on its last step stays inside the request that submits it.
   See :doc:`/content/deployment/checklist` for the production review.

Draft expiry mid-wizard
-----------------------

A draft can vanish between two steps when the session ends, when the cache backend's ``TIMEOUT`` is short, when the table drops it past ``MAX_DRAFTS``, or when the cache evicts under pressure.
The backend then answers ``None`` and the wizard starts a fresh pass.
The dispatcher does not finalise over the gap.
A step submission while an earlier step has no stored data redirects to the first incomplete step, so the visitor re-enters the lost data instead of triggering ``done`` with a partial draft.
A message with the code ``expired`` tells them why, see :ref:`topics-forms-wizard-passes`.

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
   :caption: config/settings.py, the added keys

   NEXT_FRAMEWORK = {
       "FORM_WIZARD_BACKEND": {
           "BACKEND": "next.forms.CacheFormWizardBackend",
           "OPTIONS": {"CACHE_ALIAS": "wizards", "TIMEOUT": 3600},
       },
   }

System checks read the key, one per condition.
:checkcode:`next.forms.E009` fires when the value is not a dict.
:checkcode:`next.forms.E016` fires when ``BACKEND`` is not a string.
:checkcode:`next.forms.E017` fires when the dotted path cannot be imported.
:checkcode:`next.forms.E018` fires when the imported class is no ``FormWizardBackend``.
:checkcode:`next.conf.E001` fires when ``OPTIONS`` holds a key a bundled backend does not read, such as ``CACHE_ALIAS`` on the session backend.
A subclass may read keys of its own, so no unknown key of it is reported.
:checkcode:`next.forms.E031` fires when the ``CACHE_ALIAS`` of the cache backend names no configured cache, and :checkcode:`next.forms.W020` when it names a ``DummyCache``.
:checkcode:`next.forms.W024` fires under ``--deploy`` when it names a cache of one process or a file cache.

Writing a custom backend
------------------------

A custom backend subclasses ``FormWizardBackend`` and implements every method of `The backend contract`_.
The constructor receives the backend config dict, which lets a backend read its own options.
Point ``FORM_WIZARD_BACKEND["BACKEND"]`` at the class to use it.

.. code-block:: python
   :caption: access/wizard_backend.py, a Redis-backed wizard store

   import hashlib
   import json
   from collections.abc import Callable
   from typing import Any

   import redis
   from django.conf import settings
   from django.http import HttpRequest

   from next.forms import FormWizardBackend
   from next.forms.drafts import WizardDraft, decode_draft, encode_draft

   def _decoded(raw: bytes | None) -> WizardDraft | None:
       return None if raw is None else decode_draft(json.loads(raw))

   class RedisFormWizardBackend(FormWizardBackend):
       """Wizard draft store backed by one Redis key per visitor and wizard."""

       def __init__(self, config: dict[str, Any] | None = None) -> None:
           options = (config or {}).get("OPTIONS", {})
           url = options.get("URL", "redis://localhost:6379/0")
           self._client = redis.Redis.from_url(url)

       def load(self, request: HttpRequest, storage_id: str) -> WizardDraft | None:
           if request.session.session_key is None:
               return None
           return _decoded(self._client.get(self._key(request, storage_id)))

       def save(self, request: HttpRequest, storage_id: str, draft: WizardDraft) -> bool:
           if request.session.session_key is None:
               request.session.create()
           key = self._key(request, storage_id)
           return self._replace(key, draft.follows, json.dumps(encode_draft(draft)))

       def clear(self, request: HttpRequest, storage_id: str, pass_id: str) -> None:
           if request.session.session_key is None:
               return
           key = self._key(request, storage_id)
           self._replace(
               key, lambda stored: stored is not None and stored.pass_id == pass_id
           )

       def _key(self, request: HttpRequest, storage_id: str) -> str:
           visitor = hashlib.sha256(request.session.session_key.encode()).hexdigest()
           return f"wizard:{visitor}:{storage_id}"

       def _replace(
           self,
           key: str,
           allows: Callable[[WizardDraft | None], bool],
           value: str | None = None,
       ) -> bool:
           """Write `value`, or drop the key without one, if `allows` takes the stored draft."""
           with self._client.pipeline() as pipe:
               try:
                   pipe.watch(key)
                   if not allows(_decoded(pipe.get(key))):
                       return False
                   pipe.multi()
                   if value is None:
                       pipe.delete(key)
                   else:
                       pipe.set(key, value, ex=settings.SESSION_COOKIE_AGE)
                   pipe.execute()
               except redis.WatchError:
                   return False
           return True

.. code-block:: python
   :caption: config/settings.py, the added keys

   NEXT_FRAMEWORK = {
       "FORM_WIZARD_BACKEND": {
           "BACKEND": "access.wizard_backend.RedisFormWizardBackend",
           "OPTIONS": {"URL": "redis://localhost:6379/1"},
       },
   }

The framework reads ``FORM_WIZARD_BACKEND`` on first use, caches the instance for the process, and resets the cache when settings reload, so the constructor runs once.
:func:`next.testing.reset_framework` drops it between cases, the same way a settings reload does.
The example stores the draft through ``encode_draft``, so it holds the same plain JSON the bundled backends write.
``WATCH`` makes the comparison and the write one step, so ``save`` answers ``False`` when another request moved the draft in between, and ``clear`` never drops a later pass.
The key carries a digest of the session key, and the expiry removes a draft the visitor abandoned.
``load`` creates no session, so a visitor who only opens the first step gets none.
A signed-cookie store or an external draft service follows the same shape, reading its own options from ``OPTIONS``.

Building the instance sends ``wizard_backend_loaded``.
The sender is the resolved backend class, and the payload carries ``config``, a copy of the settings entry, and ``instance``, the backend the loader built from it.
It fires on first use and again after a settings reload drops the cache and the next access rebuilds the instance, so a receiver observes every backend the process ever serves with.
See :ref:`topics-forms-signals-wizard-backend-loaded` for the receiver contract.

.. note::

   A wizard reaches the instance on its own, and code that needs it outside a wizard asks ``wizard_backend_manager`` of ``next.forms.wizard``, see :ref:`ref-forms`.

See also
--------

.. seealso::

   :doc:`wizard` for the wizard class that consumes the backend.
   :doc:`backends` for the analogous form action backend contract.
   :doc:`/content/howto/build-a-multi-step-wizard` for a step-by-step recipe.
   :doc:`/content/ref/forms` for the public backend API.
