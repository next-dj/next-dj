.. _deployment:

Deployment
==========

A site without streamed boundaries or realtime deploys like any Django project.
:ref:`deployment-adds` lists what streams, realtime, and several processes add to it.

This section covers production deployment of a next.dj project.
The pages assume an existing Django project that runs locally.
They walk through the checklist, the static file pipeline, the server choice, and the recommended settings.
A project that comes straight from the tutorial starts at :ref:`deployment-checklist-tutorial`.

.. rubric:: Preparing a release

:doc:`checklist`
   Pre-flight checklist before shipping.

:doc:`settings`
   Production-tuned values for ``NEXT_FRAMEWORK``.

.. rubric:: Pipeline and server

:doc:`static-files`
   How ``collectstatic`` and the asset pipeline behave in production.

:doc:`wsgi-asgi`
   Choosing a server, wiring next.dj into it, and estimating capacity for realtime streams.

:doc:`platforms`
   Serverless and platform hosts, the facts that decide whether a page streams, and how to verify it.

:doc:`boundaries`
   Server topologies, database connections, proxies, the process lifecycle, rolling deploys, and the failure table of deferred boundaries.

.. _deployment-adds:

What next.dj adds to a Django deployment
----------------------------------------

A site of pages, forms, and zones deploys like any Django project, on the same WSGI server, database, and ``collectstatic`` step.
The additions follow the features a project turns on.

- Streamed boundaries and realtime streams need a threaded WSGI worker or an ASGI server, see :doc:`wsgi-asgi`.
- Realtime over WebSocket needs an ASGI server, see :doc:`/content/howto/stream-over-websockets`.
- Realtime in more than one process needs Redis through ``RedisBroker``, see :doc:`/content/howto/fan-out-across-processes-with-redis`.
- A proxy in front of streams keeps its idle timeout above the heartbeat and its ``send_timeout`` a few seconds above ``DEFER["DEADLINE"]``, see :ref:`deployment-slow-clients`.
- The proxy forwards the framework endpoints under ``/_next/``, see :ref:`deployment-framework-paths`.
- ``manage.py check --deploy`` runs the framework deployment checks beside Django's own, see :doc:`checklist`.

On a host that does not stream, pages with boundaries still work and arrive whole, losing only the early shell, see :doc:`platforms`.

.. _deployment-infrastructure:

What each feature asks of the host
----------------------------------

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Feature
     - What the host provides
   * - Pages, forms, zones, and the client router
     - Any WSGI or ASGI server, as for a plain Django project.
   * - Streamed boundaries
     - A threaded WSGI worker such as ``gthread`` or an ASGI server, and a proxy that forwards each write.
       Elsewhere the page arrives whole, see :doc:`boundaries` and :doc:`platforms`.
   * - Client-trip boundaries
     - Any server, and a shared cache when the token storage keeps its claims in the cache, see :doc:`boundaries`.
   * - Boundary jobs on PostgreSQL
     - Connections for the pool threads of every process, or a pooler, see :ref:`deployment-connections`.
   * - Realtime over SSE
     - Any server, though a WSGI stream holds a thread while it is open, so ASGI suits many open pages, see :doc:`wsgi-asgi`.
   * - Realtime over WebSocket
     - An ASGI server with a WebSocket library, such as ``uvicorn[standard]``, a proxy that forwards ``Upgrade``, and under the default ticket binding a session engine that stores sessions on the server, see :doc:`/content/howto/stream-over-websockets`.
   * - Realtime across processes or hosts
     - Redis, through the ``broker`` extra and ``RedisBroker``, see :doc:`/content/howto/fan-out-across-processes-with-redis`.
   * - Form wizards
     - A session or cache store shared by every worker, see :doc:`checklist`.

The smallest production stack is one WSGI server behind a reverse proxy, with the database and static files a Django project already has.
Streamed pages or realtime add an ASGI server or threaded workers, and realtime in several processes adds Redis.
A serverless host serves pages and client-trip boundaries, while streaming depends on its invoke mode, see :ref:`deployment-serverless`.

.. toctree::
   :hidden:
   :maxdepth: 1

   checklist
   settings
   static-files
   wsgi-asgi
   platforms
   boundaries
