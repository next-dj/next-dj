.. _howto-change-what-a-repeated-submission-does:

Change what a repeated submission does
======================================

Problem
-------

A form that arrives twice from one rendered page runs its action once, see :ref:`topics-forms-actions-repeats`.
The defaults decide what the second press gets, what happens while the store is down, and where the numbers are kept.
The project wants another decision for one of them.

Solution
--------

Subclass the backend of the form runs, override the method that decides, and name the class under ``FORM_RUN_BACKEND``.

.. list-table::
   :header-rows: 1
   :widths: 34 28 38

   * - Question
     - Where it is decided
     - Default
   * - What does a repeat get after the first press
     - ``replays(request, *, same)``
     - The first answer for the same content, a refusal for other content.
   * - What happens while the store fails
     - ``unavailable(error)``
     - The action runs and the error is logged.
   * - How long does a repeat wait for the first press
     - ``OPTIONS["WAIT"]`` or ``wait(slot)``
     - It does not wait.
   * - Where are the numbers and the answers kept
     - ``claim``, ``read``, ``finish``, and ``release``
     - In the Django cache ``OPTIONS["CACHE_ALIAS"]`` names.

A subclass of ``CacheFormRunBackend`` keeps the store and its options, and a subclass of ``FormRunBackend`` brings a store of its own.
The backend serves every form and every wizard of the project.
A single form whose every press is a new action declares ``repeatable`` instead, see :ref:`topics-forms-actions-repeatable`.

Walkthrough
-----------

Refuse every repeat
~~~~~~~~~~~~~~~~~~~

``replays`` returns whether a repeat gets the answer of the first press.
``same`` tells whether it carries the content of the first press.

.. code-block:: python
   :caption: shop/runs.py

   from django.http import HttpRequest

   from next.forms import CacheFormRunBackend

   class RefusingFormRunBackend(CacheFormRunBackend):
       def replays(self, request: HttpRequest, *, same: bool) -> bool:
           return False

.. code-block:: python
   :caption: config/settings.py, the added keys

   NEXT_FRAMEWORK = {
       "FORM_RUN_BACKEND": {
           "BACKEND": "shop.runs.RefusingFormRunBackend",
           "OPTIONS": {"CACHE_ALIAS": "default"},
       },
   }

Every repeat of a finished press is then turned away with the code ``finished``, the reload of a page that answered a POST included.
A form comes back with that error, while an action without a form and a wizard of several steps lead to a page with the reason among its messages.
An option the entry leaves out keeps its default.

Repeat the first answer always
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. code-block:: python
   :caption: shop/runs.py

   from django.http import HttpRequest

   from next.forms import CacheFormRunBackend

   class RepeatingFormRunBackend(CacheFormRunBackend):
       def replays(self, request: HttpRequest, *, same: bool) -> bool:
           return True

A visitor who goes back, changes the text, and sends the form again gets the answer to the first text.
The new text is dropped without a word, so this fits forms whose content nobody edits after the send.

``replays`` is asked for the visitor of the first press alone.
Another visitor with the same number, and a repeat of an answer that is not kept, are refused whatever it returns.

Refuse while the store is down
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

``unavailable`` receives the error of a store that failed before the action ran.
Returning lets the action of a press run without the guard, and raising stops the submission.
A post marked with ``X-Next-Repeat: 1`` of an action that is not ``repeatable`` never runs without the guard and answers ``503``, see :ref:`topics-forms-actions-repeats`.
A press sent over a WebSocket to a ``shared`` store does not run without the guard either, and the client sends it again over HTTP.

.. code-block:: python
   :caption: shop/runs.py

   from next.forms import CacheFormRunBackend

   class RunStoreDownError(Exception):
       pass

   class StrictFormRunBackend(CacheFormRunBackend):
       def unavailable(self, error: Exception) -> None:
           raise RunStoreDownError from error

The exception leaves the view, so without further code the visitor gets a 500.
A middleware turns it into an answer that names the cause.

.. code-block:: python
   :caption: shop/middleware.py

   from collections.abc import Callable

   from django.http import HttpRequest, HttpResponse
   from shop.runs import RunStoreDownError

   class RunStoreDownMiddleware:
       def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
           self.get_response = get_response

       def __call__(self, request: HttpRequest) -> HttpResponse:
           return self.get_response(request)

       def process_exception(
           self, request: HttpRequest, exception: Exception
       ) -> HttpResponse | None:
           if not isinstance(exception, RunStoreDownError):
               return None
           text = "Nothing was sent. Try again in a minute."
           return HttpResponse(text, status=503, headers={"Retry-After": "60"})

A store that fails after the action ran never reaches ``unavailable``, because the work is done and the visitor gets its answer.
That failure is logged.
A cache alias that ``CACHES`` does not configure is a mistake rather than an outage, so it raises under every backend.

Wait for the first press
~~~~~~~~~~~~~~~~~~~~~~~~

The browser shows the answer to the last request it sent.
A visitor without JavaScript who presses again while the answer is slow sees the answer to the second press, and by default it says that the form is being submitted.
With ``WAIT`` the second press waits for the first one and gets its answer.

.. code-block:: python
   :caption: config/settings.py, the added keys

   NEXT_FRAMEWORK = {
       "FORM_RUN_BACKEND": {
           "BACKEND": "next.forms.CacheFormRunBackend",
           "OPTIONS": {"WAIT": 5},
       },
   }

``WAIT`` is the longest wait in seconds, and the pauses between two looks at the store grow.
A waiting press holds a worker, so keep the value short where workers are few.
Override ``wait`` for a rhythm of your own, or for a store that tells of the end by itself.

.. code-block:: python
   :caption: shop/runs.py

   import time

   from next.forms import CacheFormRunBackend

   class SteadyFormRunBackend(CacheFormRunBackend):
       def wait(self, slot: str) -> None:
           for _ in range(25):
               record = self.read(slot)
               if record is None or record.finished:
                   return
               time.sleep(0.2)

``wait`` returns once the press that holds ``slot`` has ended or the time is up.
A press that carries a number calls it ahead of its claim, unless the action is ``repeatable`` or the press only validates.
A wizard step calls it ahead of its transaction when the page names its pass or the step is the last one.
The slot is free for most of these calls, so ``wait`` returns at once then.
The framework claims the slot after the call, and a repeat that still finds the first press running is told so.
No transaction is open during the call.

A press that waited goes on with the session as the first press left it, unless a middleware, a guard, or a wizard page without ``_next_form_pass`` has read the session before the wait.
Django loads a session once per request, so such a press sees the older data, and what it writes replaces the session of the first press.

Keep the numbers in a table
~~~~~~~~~~~~~~~~~~~~~~~~~~~

A subclass of ``FormRunBackend`` implements every abstract method.
The one below keeps the numbers in the database of the project.

.. code-block:: python
   :caption: shop/models.py

   from django.db import models

   class FormRun(models.Model):
       slot = models.CharField(max_length=80, primary_key=True)
       value = models.CharField(max_length=64)
       expires = models.DateTimeField(db_index=True)
       finished = models.BooleanField(default=False)
       owner = models.CharField(max_length=64, blank=True)
       content = models.CharField(max_length=64, blank=True)
       outcome = models.TextField(default="null")
       session = models.TextField(blank=True)

.. code-block:: python
   :caption: shop/runs.py

   import json
   import secrets
   from collections.abc import Mapping
   from datetime import timedelta
   from typing import Any

   from django.db import transaction
   from django.utils import timezone
   from shop.models import FormRun

   from next.forms import FormRunBackend, RunRecord

   def recorded(row: FormRun) -> RunRecord:
       return RunRecord(
           finished=row.finished,
           owner=row.owner,
           content=row.content,
           outcome=json.loads(row.outcome),
           session=row.session,
       )

   class TableFormRunBackend(FormRunBackend):
       def __init__(self, config: Mapping[str, Any] | None = None) -> None:
           super().__init__(config)
           self.lease = self.options.get("LEASE", 300)
           self.timeout = self.options.get("TIMEOUT", 86400)

       def claim(self, slot: str) -> str | RunRecord:
           now, value = timezone.now(), secrets.token_hex(16)
           row = FormRun(slot=slot, value=value, expires=now + timedelta(seconds=self.lease))
           with transaction.atomic():
               FormRun.objects.filter(slot=slot, expires__lte=now).delete()
               FormRun.objects.bulk_create([row], ignore_conflicts=True)
               held = FormRun.objects.filter(slot=slot).first()
           if held is None:
               return RunRecord()
           return value if held.value == value else recorded(held)

       def read(self, slot: str) -> RunRecord | None:
           row = FormRun.objects.filter(slot=slot, expires__gt=timezone.now()).first()
           return None if row is None else recorded(row)

       def finish(
           self, slot: str, value: str, record: RunRecord, at_least: int = 0
       ) -> None:
           seconds = max(self.timeout, at_least)
           kept = {
               "expires": timezone.now() + timedelta(seconds=seconds),
               "finished": True,
               "owner": record.owner,
               "content": record.content,
               "outcome": json.dumps(record.outcome),
               "session": record.session,
           }
           if not FormRun.objects.filter(slot=slot, value=value).update(**kept):
               row = FormRun(slot=slot, value=value, **kept)
               FormRun.objects.bulk_create([row], ignore_conflicts=True)

       def release(self, slot: str, value: str) -> None:
           FormRun.objects.filter(slot=slot, value=value).delete()

       @property
       def shared(self) -> bool:
           return True

.. code-block:: python
   :caption: config/settings.py, the added keys

   NEXT_FRAMEWORK = {
       "FORM_RUN_BACKEND": {
           "BACKEND": "shop.runs.TableFormRunBackend",
           "OPTIONS": {"LEASE": 300, "TIMEOUT": 86400},
       },
   }

``shared`` states that every process of the site meets a claim any other one took, as one table does.
It is ``False`` on ``FormRunBackend``, so a store of its own overrides it, and the WebSocket ``hello`` tells the client through ``tunnel.repeats`` whether a form may be sent once more, see :ref:`ref-realtime-protocol`.

A store keeps the promises below.

``claim(slot)``.
   Takes a free slot in one step that two processes cannot both win, and returns the value of the claim, a string no other claim has.
   A held slot returns its record instead, a bare ``RunRecord()`` while the first press runs.
   The unique key of the table makes the insert that step.
   The ``atomic`` block confines a database error to a savepoint, or the action of a wizard, whose transaction is open by then, could no longer write.

``read(slot)``.
   Returns the record that holds the slot, and ``None`` for a free or an expired one.

The lease.
   A claim nobody finished ends after a time, or a killed process would block its form for good.

``finish(slot, value, record, at_least=0)``.
   Replaces the claim of ``value`` with ``record``, and leaves the slot alone when another request took it after the lease.
   The record stays for the time of the backend, or for ``at_least`` seconds when that is longer, as a wizard asks for its passes.
   The method also comes for a slot nobody claimed, which takes it, as the body a ``done`` answered with is kept under one.
   The method runs a second time for one ``value`` when the action returned a ``TemplateResponse``, whose body exists only after the view.
   It also runs again without the ``outcome`` when the first call raises, so a store that cannot take an answer still tells a repeat ``finished``.

``release(slot, value)``.
   Frees the slot while ``value`` holds it.

``slot`` is a key of 78 ASCII characters, ``value`` is what ``claim`` returned, and ``outcome`` is plain JSON or ``None``.
``session`` is the key of a session without a user that the action started, and empty for none.
A store that drops it costs the visitor that session on a repeat, and one that keeps it is guarded like the session store, see :ref:`security-actions-run-store`.
One backend instance serves every thread, so it keeps no state of a request.
An error of ``claim`` or ``read`` goes to ``unavailable``, and an error of ``finish`` or ``release`` is logged.

A form claims its number before the transaction of its action, and a wizard claims its pass inside it.
The rows outlive their use, so a periodic job deletes those whose ``expires`` has passed.

Verification
------------

Read the hidden fields of a rendered form and send them twice.
The test below checks ``RefusingFormRunBackend`` on a page ``/orders/new/`` whose ``OrderForm`` saves an ``Order`` and redirects.

.. code-block:: python
   :caption: tests/test_repeated_order.py

   from shop.models import Order

   from next.signals import action_refused
   from next.testing import (
       NextClient,
       capture_signals,
       find_form,
       hidden_fields,
       override_next_settings,
   )

   def test_a_second_press_is_refused(db, django_capture_on_commit_callbacks) -> None:
       client = NextClient()
       html = client.get("/orders/new/").content.decode()
       data = {**hidden_fields(find_form(html)), "email": "ada@example.com"}
       backend = {"BACKEND": "shop.runs.RefusingFormRunBackend", "OPTIONS": {}}
       with override_next_settings(FORM_RUN_BACKEND=backend):
           with django_capture_on_commit_callbacks(execute=True):
               first = client.post_action("order_form", data, origin="/orders/new/")
           with capture_signals(action_refused) as refusals:
               client.post_action("order_form", data, origin="/orders/new/")
       assert first.status_code == 302
       assert [event.kwargs["error"].code for event in refusals.events] == ["finished"]
       assert Order.objects.count() == 1

The first press counts as finished once its transaction commits, which the ``db`` fixture never does.
``django_capture_on_commit_callbacks`` stands in for the commit, and without it every backend refuses the second press with the code ``running``.

``post_action`` sends no number of its own, so a test that leaves ``hidden_fields`` out runs the action on every call.
``manage.py check`` reports a ``BACKEND`` that does not import as :checkcode:`next.forms.E039`, a class outside the family as :checkcode:`next.forms.E040`, and a class that leaves an abstract method open or whose constructor raises as :checkcode:`next.forms.E041`.

See also
--------

.. seealso::

   :ref:`topics-forms-actions-repeats` for what a repeat gets by default.
   :doc:`/content/ref/settings` for the options of the cache backend.
   :ref:`deployment-checklist-form-claims` for the caches that fit.
   :doc:`/content/ref/forms` for the classes.
