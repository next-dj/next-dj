.. _deployment-checklist:

Deployment checklist
====================

Use this checklist before pushing a next.dj project to production.

.. contents::
   :local:
   :depth: 2

Django settings
---------------

- ``DEBUG`` is ``False``.
- ``ALLOWED_HOSTS`` lists every host the project answers on.
- ``SECRET_KEY`` is unique to the environment and not committed.
- ``DATABASES`` uses a production engine and a managed credential store.

The transport and cookie settings below are the hardening set a next.dj project turns on, and :doc:`/content/security/overview` explains what each one defends against.

- ``SECURE_SSL_REDIRECT = True`` redirects every HTTP request to HTTPS.
- ``SECURE_CONTENT_TYPE_NOSNIFF = True`` blocks MIME-type sniffing.
- ``SECURE_HSTS_SECONDS = 31536000`` sends a one-year HSTS header.
- ``SECURE_HSTS_INCLUDE_SUBDOMAINS = True`` extends HSTS to every subdomain.
- ``SECURE_HSTS_PRELOAD = True`` allows submission to the HSTS preload list.
- ``SESSION_COOKIE_SECURE = True`` sends the session cookie only over HTTPS.
- ``CSRF_COOKIE_SECURE = True`` sends the CSRF cookie only over HTTPS.
- ``CSRF_TRUSTED_ORIGINS`` lists every public origin a form may be submitted from.

Run the standard :doc:`Django deployment check <django:howto/deployment/checklist>` through ``manage.py check --deploy``, see `System checks`_.
Resolve every warning before deploying.

next.dj settings
----------------

Tune ``NEXT_FRAMEWORK`` using :doc:`settings` (production-oriented commentary and patterns).
Canonical semantics for each key live in :doc:`/content/ref/settings`.

Page metadata
-------------

- ``NEXT_FRAMEWORK["SITE"]["URL"]`` names the public origin, so the canonical links, the social images, the sitemap locations, and the ``Sitemap:`` line of the robots file stop following the request host, and :checkcode:`next.site.W001` reports it missing.
- ``SITE["INDEXABLE"]`` keeps its ``"auto"`` default in production, where ``DEBUG`` is off, and a staging or preview deployment that shares the production settings answers through a callable that names the production hosts, see :doc:`/content/topics/seo/site`.
- Add ``next.site.middleware.RobotsHeaderMiddleware`` when the form dispatch, the streams, the admin, an API, or the media files must carry ``noindex`` on a closed host too.
- Run ``uv run python manage.py check --deploy --tag seo`` and resolve every warning, and keep a test per key page that pins its head with ``assert_metadata``.

See :doc:`/content/topics/seo/auditing` for the checks and the test helpers.

Sitemap and robots
------------------

Review these when a page root carries a ``sitemap.py``, a ``robots.py``, or a ``robots.txt``.

- ``django.contrib.sitemaps`` is in ``INSTALLED_APPS`` and the Django template backend keeps ``APP_DIRS``, otherwise :checkcode:`next.seo.E003` reports the missing templates.
- ``SITE["URL"]`` is set on every deployment that installs ``django.contrib.sites``, because without it the canonical links, the sitemap, and the robots file all take their origin from the ``Site`` row, and the row ships as ``example.com``.
- ``include("next.seo.urls")`` sits at the root of the URLconf when ``include("next.urls")`` is under a prefix or inside ``i18n_patterns``, otherwise :checkcode:`next.seo.W005` reports the unreachable routes.
- Fetch ``/sitemap.xml`` and ``/robots.txt`` on the deployed host and read the first ``<loc>`` and the ``Sitemap:`` line for the public origin.
- A sitemap over a large table answers a ``QuerySet`` from its items callable, declares ``cache``, and the default cache is shared across every worker.
- A page a CDN caches declares ``cache`` with ``public`` or ``s_maxage``, and the CDN bypasses requests that carry ``X-Next-Request``, see :doc:`/content/howto/cache-pages-on-a-cdn`.
- ``next.middleware.SharedCacheGuardMiddleware`` sits first in ``MIDDLEWARE``, or directly below ``UpdateCacheMiddleware``, or else ``ConditionalGetMiddleware`` sits above every middleware that sets a cookie, which :checkcode:`next.pages.W020` reports, see :doc:`/content/topics/caching`.
- ``CSRF_USE_SESSIONS`` stays off and no CSP nonce is active beside shared pages, since either makes every one of them private, which :checkcode:`next.pages.W019` and :checkcode:`next.static.W013` report.

See :doc:`/content/topics/seo/sitemaps` and :doc:`/content/topics/seo/robots` for the two files.

Wizard drafts
-------------

Review these when the project ships a ``FormWizard``.

- The session or cache store behind the wizard backend is durable and shared across every worker.
- Drafts that hold personal data sit in a signed or encrypted store and expire on their own.
- ``CacheFormWizardBackend`` reads that expiry from its ``TIMEOUT`` option, which falls back to ``SESSION_COOKIE_AGE`` when the option is absent.
- The default ``SessionFormWizardBackend`` keeps drafts in the session, so ``SESSION_COOKIE_AGE`` and the session engine decide how long they survive.

See :doc:`/content/topics/forms/wizard-backend` for the backend trade-offs.

Static files
------------

- Run ``uv run python manage.py collectstatic`` during the build.
- Confirm that ``STATIC_ROOT`` is writable and points at the location your web server expects.
- Test that hashed asset URLs land in HTML.
- Configure caching headers on the static origin.

See :doc:`static-files` for the production specific guidance.

Partial rendering
-----------------

Review these when the project serves partial responses.

- Run ``collectstatic`` before the first worker of the new release accepts traffic, so the version a response stamps names assets the browser can already fetch.
- Plan for the window in a rolling deploy where a client that loaded its page from the old release asks the new one for a zone.
- Set ``STATIC_VERSION`` to a per-release string when no hashing staticfiles storage is configured, or pin the ``VERSION`` option of the ``PARTIAL_BACKENDS`` entry when the partial stamp has to differ from the one the asset URLs carry.
- Confirm the version a deployed response stamps changes between releases, because a version that never moves leaves the guard silent.

A client on the old assets answers HTTP 409 and does one full visit, and a version that never moves leaves the guard silent, which ``manage.py check --deploy`` reports as :checkcode:`next.partial.W006`.

See :doc:`/content/topics/partial-rendering/reference` for the header, the status codes, and the ``VERSION`` option.

Realtime streams
----------------

Review these when the project publishes ``TopicStream`` updates.

- Use a shared broker across workers and hosts, see :ref:`howto-realtime-several-workers`.
  :checkcode:`next.realtime.W007` reports ``MemoryBroker``, and a deployment that truly runs one process lists it in ``SILENCED_SYSTEM_CHECKS``.
- Under ASGI, keep the proxy upgrade enabled and set read and send timeouts above the intended connection lifetime, see :doc:`wsgi-asgi`.
- Keep both heartbeats below the shortest idle timeout of the proxy, see :doc:`/content/ref/realtime`.
- Keep SSE available as the fallback transport and verify a route through the production proxy.
- Keep authorization on the guarded stream page and provide a stable topic authorizer for WebSocket subscriptions, see :doc:`/content/howto/stream-over-websockets`.
- Keep ``ALLOWED_HOSTS``, ``CSRF_TRUSTED_ORIGINS`` and ``SECURE_PROXY_SSL_HEADER`` accurate, because the WebSocket Origin check follows Django's CSRF rule.
- Store sessions on the server, because :checkcode:`next.realtime.W002`, logged by ``WebSocketApp`` at startup, reports the signed-cookie engine under the default ticket binding, see :ref:`topics-realtime-signed-cookie`.
- Set ``REALTIME['GATEWAY_TOKEN']`` from the environment when a gateway outside Python calls the ticket introspection endpoint.
- Run a load test against the shared broker before launch, see :ref:`deployment-capacity`.
- Treat topic delivery as best-effort notification and send an event that must not be lost through an outbox table, see :doc:`/content/howto/deliver-events-durably`.

See :doc:`/content/topics/realtime` and :doc:`/content/howto/stream-over-websockets`.

Database
--------

- Apply every migration before starting the new process.
- Run ``uv run python manage.py migrate --plan`` to confirm the migration set.
- Take a snapshot before applying destructive or high-risk schema changes.
- Budget the PostgreSQL connections against ``max_connections``, as :checkcode:`next.defer.W015` states under ``--deploy``.
  One process may hold ``DEFER["REQUEST_CONCURRENCY"]`` plus ``DEFER["EXECUTOR"]["OPTIONS"]["MAX_WORKERS"]``, multiplied by the worker processes of every host.
- Put a transaction pooler such as PgBouncer in front of the database, set ``OPTIONS['pool']``, or lower ``MAX_WORKERS`` when the sum does not fit, see :ref:`deployment-pooler`.
- Raise ``CONN_MAX_AGE`` above ``0`` or pool the connections, since at ``0`` each boundary a pool thread runs opens a connection of its own.

Server
------

Read :doc:`boundaries` for the topologies, the connection formula, the proxy settings, the process lifecycle, the rolling deploy, and the failure table of deferred boundaries.

- Pick WSGI or ASGI based on whether the project uses streaming responses, SSE, or WebSockets.
- Configure the worker count based on the expected concurrency and a load run, see :ref:`deployment-capacity`.
- Set ``DEFER["REQUEST_CONCURRENCY"]`` to the threads of a threaded WSGI worker, since the stream limit and the connection budget start from it, see :ref:`deployment-topologies`.
- Share ``SECRET_KEY`` and ``DEFER["TOKENS"]["OPTIONS"]["EPOCH"]`` between every process of a rolling release, and rotate the key through ``SECRET_KEY_FALLBACKS`` in two releases, see :doc:`boundaries`.
- Set the worker timeout above the slowest expected handler.
- Let one layer compress responses, the application through ``CompressionMiddleware`` or the proxy with ``COMPRESSION["ENABLED"]`` set to ``False``, see :ref:`deployment-compression`.
- Keep ``next.middleware.CompressionMiddleware`` listed while ``COMPRESSION["STREAMS"]`` is ``"middleware"``, which :checkcode:`next.compression.W003` checks.
- Check that a page with deferred boundaries streams behind the proxy, with ``curl -N``, see :doc:`platforms`.
- Set the proxy ``send_timeout`` to a few seconds above ``DEFER["DEADLINE"]``, since a streamed page asks nginx not to buffer it and a client that stops reading holds the stream slot, the worker thread under WSGI, and its connections, see :ref:`deployment-slow-clients`.

See :doc:`wsgi-asgi` for the server choice.

Monitoring
----------

- Forward ``page_rendered`` and ``action_dispatched`` to your metrics pipeline.
- Forward ``form_validation_failed`` to alerting when failure rate exceeds the baseline.
- Track ``routes_reloaded`` if the project routes through a dynamic router.
- Forward ``sse_stream_opened``, ``sse_stream_closed``, and ``zone_rendered`` when the project uses partial rendering.
- Forward ``page_stream_closed`` and ``page_stream_declined`` when pages have deferred boundaries, see :doc:`/content/howto/send-boundary-failures-to-sentry-and-tracing`, and alert on ``timeouts``, ``shed``, and ``cut``, since a page whose boundaries all timed out still answers 200, see :doc:`/content/topics/boundaries/streaming`.
- Handle the ``next.defer`` and ``next.boundaries`` loggers at ``WARNING``, where timeouts, shed jobs, cut streams, absorbed statuses, and deployments that never stream are logged.
- Point the error tracker at :data:`~django.core.signals.got_request_exception`, which every deferred job that raised outside its error boundaries reaches, and at ``BOUNDARIES["REPORTER"]`` or ``boundary_failed`` for the failures an ``error.djx`` contained, see :doc:`/content/topics/boundaries/errors`.
- Forward ``message_published``, ``upstream_received``, ``upstream_rejected``, ``stream_subscribed``, and ``stream_unsubscribed`` when the project publishes realtime streams, and watch the Redis connection count and the ``4401`` close rate beside them, see :ref:`deployment-capacity`.

.. _deployment-kill-switch:

Switching boundaries off in an incident
---------------------------------------

``DEFER["DELIVERY"]["OPTIONS"]["STREAM"]`` set to ``False`` assembles every page inline, and ``DEFER["EXECUTOR"]["PARALLEL"]`` set to ``False`` keeps every job on the request thread.
Both take effect when the processes restart, and a project policy that reads a shared flag switches streaming off without one.
Client-trip boundaries answer to the proxy and to ``EPOCH`` instead, see :doc:`/content/howto/switch-boundaries-off-in-an-incident`.

System checks
-------------

Run the framework system checks as part of CI and as part of the deployment script.

.. code-block:: bash
   :caption: shell

   uv run python manage.py check --deploy

A clean exit is required for the deployment to proceed.

The ``--deploy`` flag is what matters here, because the framework registers its deployment checks for that flag alone and a plain ``check`` never runs them.
A plain ``check`` already reports :checkcode:`next.pages.E007` for a ``page.py`` that raises on import, :checkcode:`next.components.E013` for a ``component.py`` that does, and :checkcode:`next.partial.E007` for a composed page template that does not compile, and the deployment run repeats them.
``manage.py check --deploy`` adds these framework messages.

- :checkcode:`next.defer.E003` reports a boundary token storage whose ``CACHE_ALIAS`` names a ``LocMemCache``.
- :checkcode:`next.partial.W006` reports an asset version that never moves.
- :checkcode:`next.static.W011` reports a client runtime bundle or lazy chunk the static files storage cannot serve.
- :checkcode:`next.site.W001` reports a missing ``SITE["URL"]``.
- :checkcode:`next.site.W002` reports a missing ``SITE["URL"]`` while ``ALLOWED_HOSTS`` holds ``'*'``.
- :checkcode:`next.seo.W014` reports a closed site that still publishes crawler documents.
- :checkcode:`next.scripts.W003` reports a script over plain HTTP.
- :checkcode:`next.consent.W001` reports an insecure consent cookie.
- :checkcode:`next.realtime.W007` reports a process-local realtime broker in a project that uses realtime.
- :checkcode:`next.realtime.W008` reports a Redis subscription pool left at the redis-py default of 100 connections.
- :checkcode:`next.defer.W015` reports the connections one process may hold on a PostgreSQL alias without ``OPTIONS['pool']``, to be multiplied by the worker processes.
- :checkcode:`next.defer.W014`, which every ``check`` runs, reports boundary tokens bound to nobody in a project running ``AuthenticationMiddleware``.

See :ref:`ref-system-checks` for the full catalog.

Several deployments
-------------------

One code base can ship as several deployments, such as a public site and a back office, each with a settings module of its own over a shared base, its own ``INSTALLED_APPS``, and its own ``ROOT_URLCONF``.
The file router walks the page trees of the installed applications alone, so ``manage.py routes --settings=config.settings.backoffice`` lists exactly what that deployment serves.
CI runs ``manage.py check --deploy --settings=...`` once per deployment, where Django reports a relation declared by a string into an application the settings leave out as ``fields.E300`` and ``fields.E307``, see :doc:`django:ref/checks`.
A deployment that no CI step checks is the one whose missing application reaches production first, and :doc:`/content/howto/split-settings-per-environment` covers the settings package the deployments build on.

Access control tests
--------------------

Keep at least one negative test per guarded action in the suite, an anonymous POST that redirects to ``LOGIN_URL`` and an unauthorised POST that answers ``403``.
A guard dropped in a refactor breaks no test that posts as the owner, so the denial assertion is the only thing that fails when the protection disappears.
Run the suite with CSRF enforcement on at least one client as well.

See :ref:`howto-test-actions` for the three guard layers and the status each one produces.

Smoke tests
-----------

Hit at least three URLs after the deploy.

- The site index ``/``.
- One captured URL such as ``/notes/<existing-id>/``.
- One action endpoint through a simulated POST.

The smoke tests confirm that the file router is included, the database is reachable, and the dispatcher resolves URLs.

See also
--------

.. seealso::

   :doc:`static-files` for static file handling.
   :doc:`settings` for production settings.
   :doc:`/content/security/index` for the security checklist.
