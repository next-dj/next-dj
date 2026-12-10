.. _deployment-platforms:

Serverless and platform hosts
=============================

A page with deferred boundaries streams only where the response reaches the client write by write and the server keeps serving other requests meanwhile.
A serverless function or a managed platform often decides these facts outside the project, and the request rarely says which way they went.
This page explains what each fact means, how a deployment states it, and how to verify the result.

.. contents::
   :local:
   :depth: 1

The transport facts
-------------------

``DEFER["SERVER"]`` names the backend that answers the facts once per request, see :doc:`/content/topics/boundaries/streaming`.

``incremental``
   Each write of the response leaves the process at once and reaches the client before the next one.
   A server that is not incremental collects the body first, so a stream would arrive in one piece after the slowest boundary anyway.
   Such a response is assembled inline under the ``buffered`` reason, whatever ``SYNC_WORKERS`` says.
``concurrent``
   The server serves other requests while one response streams.
   A server that is not concurrent would hold its only worker while a slow client reads, so the response is assembled inline under the ``sync_worker`` reason, unless ``DEFER["DELIVERY"]["OPTIONS"]["SYNC_WORKERS"]`` is ``"stream"``.

A page assembled inline loses the early shell and nothing else, see :ref:`topics-boundaries-streaming-server`.

Stating the truth
-----------------

The default probe trusts the server's claims, which can be wrong for a given host, see :ref:`topics-boundaries-streaming-server`.
``DEFER["SERVER"]["OPTIONS"]`` states each fact explicitly, and a stated fact wins over every mark and every claim.

.. list-table::
   :header-rows: 1
   :widths: 60 40

   * - The deployment
     - The setting
   * - A function invoke mode that returns the response only after the handler finished
     - ``"INCREMENTAL": False``
   * - A reverse proxy with response buffering on for the page routes, or a CDN that buffers
     - ``"INCREMENTAL": False``, or turn the buffering off
   * - An adapter that collects the body on some requests only and leaves a key of its own in those
     - list that key in ``"BUFFERED_MARKS"``
   * - A runtime that serves requests on threads and forwards every write, yet reports ``wsgi.multithread`` as false
     - ``"CONCURRENT": True``
   * - A host that runs one request per instance under an ASGI server
     - ``"CONCURRENT": False``

.. code-block:: python
   :caption: config/settings/prod.py, the added keys

   NEXT_FRAMEWORK = {
       "DEFER": {
           "SERVER": {
               "OPTIONS": {"INCREMENTAL": False},
           },
       },
   }

A deployment that buffers every response states ``INCREMENTAL`` and needs nothing else.
``BUFFERED_MARKS`` serves a project whose code runs both behind a buffering adapter and behind a streaming server, where one setting answers for both.
It lists the request keys and the key prefixes that the adapter leaves, per interface, and a request that carries one counts as buffered with the mark as its reason.
A WSGI mark is a key of ``request.META`` and an ASGI mark is a key of the scope, and the documentation or the source of the adapter names the keys it sets.
The default is ``None``, which lists no mark.

.. code-block:: python
   :caption: config/settings/prod.py, the added keys

   NEXT_FRAMEWORK = {
       "DEFER": {
           "SERVER": {
               "OPTIONS": {
                   "BUFFERED_MARKS": {
                       "WSGI": {"KEYS": ["adapter.event"], "PREFIXES": ["adapter."]},
                       "ASGI": {"KEYS": ["adapter.event"]},
                   },
               },
           },
       },
   }

A host whose answer depends on more than a request key takes a ``ServerProbe`` subclass named in ``DEFER["SERVER"]["BACKEND"]``, see :doc:`/content/topics/boundaries/streaming`.

Telling what a deployment got
-----------------------------

The ``X-Next-Stream`` header, the first record of a process for each reason, and the ``page_stream_declined`` signal each name why a page did not stream, see :ref:`topics-boundaries-streaming-observing`.
A reason of the deployment, such as ``buffered`` or ``sync_worker``, logs a ``WARNING``, which a stock logging configuration prints, so the platform logs show it with no setup.

Verifying a stream end to end
-----------------------------

The header and the log describe what the process decided, and only a request from outside shows what the client received.
``curl -N`` turns off its own buffering, and its timing variables show when the first byte arrived and when the body ended.

.. code-block:: bash
   :caption: shell

   curl -sN -o /dev/null \
     -w "first byte %{time_starttransfer}s, total %{time_total}s\n" \
     https://example.com/catalog/

A streamed page answers its first byte long before the total, close to the time of the shell alone.
A first byte that arrives with the total means a layer between the process and the client buffered the body, and that layer is stated through ``"INCREMENTAL": False`` until its buffering is off.
``curl -N`` without ``-o`` prints the shell first and each boundary script as it arrives, which shows the order on a slow page.

.. _deployment-pooler:

Database connections behind a pooler
------------------------------------

A response with deferred boundaries holds the connection of its request thread and one connection per pool thread that runs a job of it, up to ``DEFER["EXECUTOR"]["OPTIONS"]["MAX_WORKERS"]`` per process.
A host that starts one process per request multiplies that by the instances it runs at once, so the connection count follows the instance count rather than the traffic of one instance.
Pool threads start on demand, so the connections open at the peak of load rather than at startup, and with ``CONN_MAX_AGE`` at ``0`` a pool thread opens a fresh one for each boundary it runs.

Sizing the pooler
~~~~~~~~~~~~~~~~~

A transaction pooler in front of the database absorbs those connections.
One instance may hold ``REQUEST_CONCURRENCY`` plus ``MAX_WORKERS`` connections, and the client limit of the pooler is at least that sum multiplied by the instance count.
A smaller ``MAX_WORKERS`` keeps the count down on such a host, and ``PARALLEL`` set to ``False`` keeps every job on the request thread with a single connection.
Under transaction pooling Django needs ``DISABLE_SERVER_SIDE_CURSORS`` set to ``True``, see :doc:`django:ref/databases`.
A ``ConnectionState`` replays its state with transaction-local statements, which a transaction pooler keeps on the right server connection.

Checks of the budget
~~~~~~~~~~~~~~~~~~~~

A pool configured in ``OPTIONS['pool']`` of the alias is checked against the same budget by :checkcode:`next.defer.W006` and against the deadline by :checkcode:`next.defer.W009`.
An alias without one gets the same budget under ``--deploy`` from :checkcode:`next.defer.W015`, which names the number per process.
The framework cannot see how many processes run, so the multiplication is left to the operator.

.. _deployment-serverless:

Serverless functions
--------------------

A serverless platform runs the project as a function that serves WSGI or ASGI requests from several instances at once.
An instance starts cold, stays warm between requests, and is frozen while it idles.
The practices below fit that model.

Every instance answers on its own
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A request reaches whichever instance is free, so nothing may depend on an earlier request having reached the same one.
A ``page.py`` or ``component.py`` registers its form actions only when it runs, so the framework runs every routed ``page.py`` and every ``component.py`` as it starts, and again before the first request after the routes or the framework settings change.
An instance therefore answers a form posted from a page it never rendered, and a UID no file declares is a 404.
The dispatch therefore needs no earlier ``GET`` and no warm-up call, see :doc:`/content/topics/forms/backends`.
State that must outlive a request belongs in the database or the cache backend, never in a module global of the process.

Cold start
~~~~~~~~~~

A new instance imports the project before its first response, which covers the settings, the installed apps, and the URL configuration with every page module.
That import is the cold start, and its cost grows with the number of pages and the weight of what they import.
Keep heavy third-party imports out of module scope in ``page.py`` files that most requests never reach.
A warm instance pays the import once, so a project with steady traffic meets it rarely.

Platform route rules
~~~~~~~~~~~~~~~~~~~~

A platform rule keyed on a path prefix, such as edge authentication or an IP allowlist, guards the pages under that prefix and not their form actions.
Every action posts to ``/_next/form/<uid>/``, so the platform forwards ``/_next/`` to the function and the access lives in ``page.py``, see :ref:`deployment-framework-paths`.

Region
~~~~~~

Each request to the database crosses the distance between the function and the server, and a page with several queries or deferred boundaries crosses it many times.
Deploy the function to the region of the database through the region setting of the platform.

Connections through a transaction pooler
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A transaction pooler, such as PgBouncer in transaction mode or the pooler of a managed Postgres service, owns the connections to the database server.
The function holds only a client connection to the pooler, which the pooler assigns to a server connection for the length of one transaction.
A client connection is cheap for the database, so keeping it open is safe.

Set ``CONN_MAX_AGE`` above ``0`` together with ``CONN_HEALTH_CHECKS``.
A warm instance then reuses its client connection and skips a new TLS handshake on every request and every deferred block.
A connection that died while the instance was frozen fails the health check on the first query of the next request, and Django opens a fresh one before that query runs.
``CONN_MAX_AGE`` at ``0`` gives that up and opens a connection per request, and per boundary on a pool thread.

A transaction pooler keeps no session state between transactions, so the rules below follow as well.

- Set ``DISABLE_SERVER_SIDE_CURSORS`` to ``True``, since a server-side cursor lives in one session.
- Keep prepared statements off, since a prepared statement lives in one session as well.
  Django sets ``prepare_threshold`` to ``None`` for psycopg 3 by default, so leave ``OPTIONS["prepare_threshold"]`` unset or set it to ``None`` explicitly.

.. code-block:: python
   :caption: config/settings/prod.py, the added keys

   import os

   DATABASES = {
       "default": {
           "ENGINE": "django.db.backends.postgresql",
           "NAME": "postgres",
           "USER": os.environ["DB_USER"],
           "PASSWORD": os.environ["DB_PASSWORD"],
           "HOST": os.environ["DB_HOST"],
           "PORT": os.environ["DB_PORT"],
           "CONN_MAX_AGE": 300,
           "CONN_HEALTH_CHECKS": True,
           "DISABLE_SERVER_SIDE_CURSORS": True,
           "OPTIONS": {"prepare_threshold": None},
       },
   }

Deferred blocks run on the worker threads of the executor, and each thread holds a connection of its own.
The client connections of one instance therefore reach ``REQUEST_CONCURRENCY`` plus ``MAX_WORKERS``, and the pooler limit has to cover that sum for every instance that runs at once.
Keep ``DEFER["EXECUTOR"]["OPTIONS"]["MAX_WORKERS"]`` small on such a host.
:checkcode:`next.defer.W015` reports the per-process figure under ``manage.py check --deploy`` when the alias has no ``OPTIONS["pool"]``.
The sizing rules follow in `Sizing the pooler`_, and :doc:`django:ref/databases` describes the Django side.

See also
--------

.. seealso::

   :doc:`boundaries` for the connection budget across server topologies and the PgBouncer rules.
