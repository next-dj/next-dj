.. _ref-bridge:

Async bridge reference
======================

Module summary
--------------

``next.bridge`` is the async runtime of the kernel, the code that runs an ``async def`` callable to its result from a sync caller.
A page view with an async ``render``, a component with an async ``@component.context`` callable, a sync resolve that meets an async dependency, and a ``Loader`` batch all run through it, with or without deferred boundaries.
It sits in the lowest tier of the kernel and imports only the foundation, so ``next.deps``, ``next.components``, and ``next.views`` import it directly, and a project without a single deferred boundary never loads ``next.defer`` for it.

``drive(work)`` runs ``work``, a coroutine or a factory of one, and answers its result or raises its error with the original traceback.
The coroutine runs on the event loop of the ASGI server when the calling thread is a ``sync_to_async`` thread of a running server loop, and on one process-wide background loop otherwise, so a WSGI process starts one loop thread rather than a loop per call.
Every thread-sensitive call the coroutine makes, a ``sync_to_async`` call and the Django async ORM among them, runs on the calling thread while it waits, so it shares the connection and the transaction of the sync code around it.
Context variables and asgiref ``Local`` values of the caller reach the coroutine, and the values it writes come back when ``drive`` returns.
Calling ``drive`` on a thread that runs an event loop raises ``RuntimeError``, since such code awaits the coroutine directly.
A ``drive`` that outlives its deadline cancels the coroutine and raises ``TimeoutError``, the deadline of the current deferred job inside one and ``BRIDGE["DEADLINE"]`` from the call otherwise, see :doc:`settings`.

.. automodule:: next.bridge
   :members: drive

The runtime
-----------

The submodules are imported by their full path, by the framework areas that need them and by a project that builds on them.

``next.bridge.driver``
   ``drive`` and the run of one coroutine on a loop, the outcome handed back to the request thread by a hop that carries the context of the coroutine with it.
``next.bridge.loop``
   ``BackgroundLoop``, the daemon thread with one event loop that a caller outside a server loop runs coroutines on, started by the first caller, forgotten in a forked child, and stopped as the interpreter exits, and ``server_loop()``, which answers the server loop running the calling thread.
``next.bridge.request``
   ``RequestThreadExecutor``, the executor the waiting request thread serves, and ``wait(future, *, until, cancel=None, serve=True)``, which blocks until the future is done or the instant ``until`` of the bound clock passes, see :ref:`ref-ports-clock`.
   ``RequestThreadExecutor.serve(future, until=None)`` runs the queued hops until the future is done or ``until`` passes, and an ``until`` already past runs only the hops queued by then.
   The thread runs the hops queued for it meanwhile unless ``serve`` is false, a plain wait on a thread no driver serves.
   A wait that runs out calls ``cancel`` to stop the work and raises ``TimeoutError``.
``next.bridge.context``
   ``ContextSnapshot``, the snapshot of a request's context that work deferred from the request restores on its own thread or loop.
``next.bridge.tasks``
   ``StealableTask``, a unit of work that runs at most once on whichever caller claims it first, and ``contextless``, which starts a thread or a loop in an empty context so nothing it holds pins the caller's values.
``next.bridge.deadline``
   ``remaining()``, the seconds left before the deadline of the current job, ``due()``, the instant a blocking wait begun now ends by, and ``deadline(at)``, which runs a block under one.
``next.bridge.workers``
   ``Workers``, the threads the framework runs blocking work on, ``WorkerPool``, which builds them on first use and anew after a reset, and ``shared_pool``, the pool for blocking work that no bounded pool of its own takes, see below.
``next.bridge.hops``
   The one module that reads or writes the private surface of asgiref, see below.
``next.bridge.routes``, ``next.bridge.querysets``, ``next.bridge.atomic``
   The modules that read the private surface of Django, see below.

Worker threads
--------------

The framework never hands work to the default executor of an event loop.
Django keeps a connection per thread, and a thread the framework does not own would keep the connections its calls open, or lose those of other code to a check of the framework.
A ``Workers`` thread runs each call between the connection checks Django runs as a request starts and ends, which close a connection that broke or outlived ``CONN_MAX_AGE``, and it closes every connection as it exits.
A connection a call left inside an atomic block is closed and dropped, so no next call inherits its transaction, and ``next.connections`` logs that once per alias and pool.

Each call starts in an empty context, without the asgiref loop markers a call before it left on the thread.
``WorkerPool.run`` hops as ``sync_to_async`` does, so the call may reach the running loop through ``async_to_sync``.
``WorkerPool.offload`` hands over code that never calls back into a loop, at about the cost of ``asyncio.to_thread``.
Both run the call in a copy of the caller's context.
A cancellation the call raises reaches the awaiting caller as itself, and any other exception outside ``Exception`` as a ``RuntimeError`` caused by it, while the thread serves on.

``shared_pool`` starts threads on demand up to the size of the default executor of a loop, retires them as the interpreter exits, and forgets them in a forked child.
A contract test fails on any call in the framework that runs on a default executor, and on a module that starts a thread of its own without saying how that thread treats its database connections.

.. autoclass:: next.bridge.workers.WorkerPool
   :members: run, offload, submit, reset

Deadlines
---------

A deferred job runs under the deadline of its boundary, and code inside it reads the time left through ``remaining()``, ``None`` outside a job or for a boundary without a ``timeout``.
``due()`` answers the instant of the bound clock every blocking wait of the framework ends by, the deadline of the current job inside one and ``BRIDGE["DEADLINE"]`` seconds from now otherwise, ``None`` when the setting is ``None``.

.. autofunction:: next.bridge.deadline.remaining

.. autofunction:: next.bridge.deadline.due

.. autofunction:: next.bridge.deadline.deadline

Context snapshots
-----------------

asgiref 3.12 and later show a ``Local`` value only on a thread one of its own hops carried it to, so the language, the URLconf, and a ``Local`` of the project reach a pool job, a loop job, a ``drive`` coroutine, and a loader batch through a ``ContextSnapshot``.
``context`` is the request's context as captured, and ``thread`` the identity of the thread it was captured on.
``get()`` answers the context restored on the calling thread, ``context`` itself on the capturing thread, and ``None`` until a copy was kept there.
``restore()`` answers the snapshot restored on the calling sync thread through a hop from the server loop of that thread or from the background loop, and keeps the copy for later calls on the thread.
It waits no longer than the instant ``due()`` answers.
``arestore()`` answers the snapshot restored on the running loop through a hop that runs on the thread of that loop, so a busy default executor of the loop never holds it up, and one hop serves every caller on the loop.

.. autoclass:: next.bridge.context.ContextSnapshot
   :members: get, keep, restore, arestore

The asgiref surface
-------------------

``next.bridge.hops`` holds every access to the private surface of asgiref the runtime depends on, the executor a context routes thread-sensitive calls to, the loop markers of a ``sync_to_async`` thread, the executor classes asgiref leaves alone, and the hop that hands a pool unit over as a ``StealableTask``.
Its contract tests pin the asgiref releases the runtime is known to work on.
:checkcode:`next.bridge.E001` reports an installed asgiref the hops cannot use, and :checkcode:`next.bridge.W001` one the contract tests have not run on, both from ``next.bridge.checks``, see :doc:`system-checks`.
The first ``drive`` of a process raises the error of :checkcode:`next.bridge.E001` and logs the warning of :checkcode:`next.bridge.W001` to ``next.bridge.hops``, since a server such as gunicorn or uvicorn runs no system check.
The background loop reports a failure of its own tasks and callbacks to the ``next.bridge`` logger.

The Django surface
------------------

The modules below read a private attribute of Django, each the one place that reads it, with contract tests that pin the Django releases they work on.
Each holds a probe the system check runs and that the first use repeats, raising :exc:`~django.core.exceptions.ImproperlyConfigured` with the same text, since a server runs no system check.

``next.bridge.routes``
   ``raw_route`` and ``raw_regex`` read the route a ``path()`` and the regex a ``re_path()`` was built from, a lazy one still unread, and ``translated_route`` tells a pattern that reads per language.
   ``route_language(translated=...)`` answers the language routes read in, ``None`` while none is translated, so the trie index and the client route table key on the language only for a translated pattern, ``re_path()`` included.
   ``anchored_end`` tells a converter route that matches a whole path from one that matches a prefix.
   :checkcode:`next.bridge.E002` reports a Django without ``_route``, :checkcode:`next.bridge.E003` one whose ``path()`` regex no longer ends with ``\Z``, and :checkcode:`next.bridge.E004` one without ``_regex``.
``next.bridge.querysets``
   ``evaluated`` tells a queryset whose rows are already read from a lazy one, so a deferred job queries only the lazy ones its context holds.
   :checkcode:`next.bridge.E005` reports a Django without ``_result_cache``.
``next.bridge.atomic``
   ``InheritingAtomic`` is a savepoint block that takes the test case mark of the block it opens inside, so a durable block nested in a protected subtree still nests in a test case and production still refuses it.
   :checkcode:`next.bridge.E006` reports a Django without ``_from_testcase``.

See also
--------

.. seealso::

   :doc:`/content/topics/boundaries/async` for the async callables the bridge runs and the thread and transaction rules of a deferred job.
   :doc:`defer` for the pool lane and the deferred boundaries that build on the runtime.
   :doc:`/content/internals/overview` for where ``next.bridge`` sits among the layers.
