.. _howto-run-a-job-that-must-not-be-lost:

Run a job that must not be lost
===============================

Problem
-------

An order is stored and its receipt has to go out.
A :func:`~django.db.transaction.on_commit` hook that enqueues the job keeps it in the memory of the process until the commit.
The job is gone when the queue is down at that moment or the process is killed, and nothing retries it.

Solution
--------

Store the job in the database of the order, in the same transaction.
Define it with :doc:`django:topics/tasks` and configure a backend that keeps tasks in the database.
``task.enqueue()`` inside ``done`` or ``on_valid``, without ``on_commit``, then writes a row that commits or rolls back together with the order.

The backends that ship with Django run a task at once or keep nothing that a worker can read, so the project installs one of its own.
This recipe takes `django-tasks-db <https://pypi.org/project/django-tasks-db/>`_.

Walkthrough
-----------

Install the backend
~~~~~~~~~~~~~~~~~~~

Add the package with ``uv add django-tasks-db``, then list its app and name its backend.

.. code-block:: python
   :caption: config/settings.py

   INSTALLED_APPS = [
       "django.contrib.contenttypes",
       "django.contrib.auth",
       "django.contrib.sessions",
       "next",
       "django.contrib.staticfiles",
       "django_tasks_db",
       "shop",
   ]

   TASKS = {
       "default": {"BACKEND": "django_tasks_db.DatabaseBackend"},
   }

Run ``uv run python manage.py migrate`` to create the table of the tasks.

``django.tasks`` ships with Django 6.0 and later.
On Django 5.2 add ``django-tasks-db[compat]``, which brings the ``django-tasks`` backport, list ``django_tasks`` in ``INSTALLED_APPS`` too, and import ``task`` from ``django_tasks``.

Define the task
~~~~~~~~~~~~~~~

A task takes values that serialize to JSON, so it receives the primary key and loads the row itself.

.. code-block:: python
   :caption: shop/tasks.py

   from django.core.mail import send_mail
   from django.tasks import task
   from shop.models import Order

   @task
   def send_receipt(order_id: int) -> None:
       order = Order.objects.get(pk=order_id)
       send_mail(f"Order {order.pk}", "Thank you.", None, [order.email])

Enqueue it inside the action
~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. code-block:: python
   :caption: shop/pages/orders/new/page.py

   from django.http import HttpRequest, HttpResponseRedirect
   from shop.models import Order
   from shop.tasks import send_receipt

   from next.forms import ModelForm

   class OrderForm(ModelForm):
       class Meta:
           model = Order
           fields = ["email"]

       def on_valid(self, request: HttpRequest) -> HttpResponseRedirect:
           order = self.save()
           send_receipt.enqueue(order_id=order.pk)
           return HttpResponseRedirect("/orders/new/")

A wizard enqueues the same way from ``done``.

The action runs in a transaction under the default ``TRANSACTIONS`` rule, see :ref:`topics-forms-actions-transactions`.
The order and the task row are then one unit.
A refusal through ``ValidationError``, an exception, and a process killed before the commit leave neither.
A process killed after the commit leaves both, and a worker runs the job.
With ``atomic=False`` the order is stored before the task row is written, and the guarantee is gone.

Run a worker
~~~~~~~~~~~~

A stored task runs only while a worker process is up, next to the web processes.

.. code-block:: bash

   uv run python manage.py db_worker

A worker that is down delays the jobs and loses none, since they wait in the table.
``uv run python manage.py prune_db_task_results`` removes the rows of tasks that finished at least 14 days ago, and ``--min-age-days`` names another age.

What the recipe does not give
-----------------------------

- ``django.tasks`` does not retry a failed task.
  The row stays marked as failed, and the project decides whether to enqueue it again.
- A worker killed in the middle of a task leaves its row marked as running, and no worker picks it up again.
- A job that runs twice, because the project enqueued it again, repeats its effect, so a job that charges or sends guards itself.
- With several database aliases the guarantee covers the writes on the alias that stores the task row, and that alias is one of ``TRANSACTIONS["ALIASES"]``.
  A row written on another alias commits on its own.

Choosing the tool
-----------------

``transaction.on_commit``.
   A reaction that may be skipped or rebuilt, such as dropping a cache entry or notifying a dashboard.
   An error of the hook leaves the answer of the action alone and reaches ``action_hook_failed``, see :ref:`topics-forms-actions-after-commit`.

A stored task.
   Work that must happen once the change is stored, such as a receipt, a charge, or a call to a partner.

``next.transactions.on_rollback``.
   Taking back a call to another service that the action had to make before it answered, see :ref:`topics-forms-actions-on-rollback`.
   The hook does not run when the process is killed.

Charging in a task after the commit is safer than a refund in ``on_rollback``.
The task exists only for a stored order, while a refund that fails or never runs leaves the money taken.
The answer of the action cannot then report the result of the charge, so the page reads it from the order.

Verification
------------

Stop the worker and submit the form.

- ``DBTaskResult.objects.ready().count()`` of ``django_tasks_db.models`` in ``manage.py shell`` returns ``1``.
- ``uv run python manage.py db_worker --batch`` runs the job and exits.
- A submission that ``on_valid`` refuses after ``enqueue`` leaves the count unchanged.

See also
--------

.. seealso::

   :doc:`deliver-events-durably` for a realtime event that must reach the broker.
   :ref:`topics-forms-wizard-once` for the limits of completing a wizard once.
   :doc:`django:topics/tasks` for the Tasks framework.
