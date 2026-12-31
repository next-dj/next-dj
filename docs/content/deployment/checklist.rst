.. _deployment-checklist:

Deployment checklist
====================

Use this checklist before pushing a next.dj project to production.
`Django settings`_ repeats Django's own checklist, and every later section covers what next.dj adds, which :ref:`deployment-adds` sums up.

.. contents::
   :local:
   :depth: 2

.. _deployment-checklist-tutorial:

Shipping the tutorial project
-----------------------------

The Notes project of the tutorial ships to one host with a threaded WSGI worker behind a reverse proxy.
Set the production keys first.

.. code-block:: python
   :caption: config/settings.py, the production keys

   import os

   DEBUG = False
   SECRET_KEY = os.environ["DJANGO_SECRET_KEY"]
   ALLOWED_HOSTS = ["notes.example.com"]
   CSRF_TRUSTED_ORIGINS = ["https://notes.example.com"]
   STATIC_ROOT = BASE_DIR / "staticfiles"

Then build and start the process on the host.

.. code-block:: bash
   :caption: shell

   uv add gunicorn
   uv run python -c "import secrets; print(secrets.token_urlsafe(32))"
   uv run python manage.py migrate
   uv run python manage.py collectstatic --noinput
   uv run python manage.py check --deploy
   uv run gunicorn config.wsgi:application --worker-class gthread --threads 4 --bind 127.0.0.1:8000

The second command prints a key, which the host keeps as ``DJANGO_SECRET_KEY`` in the environment of every later command, because a new key signs every visitor out.
``check --deploy`` reports the HTTPS settings of `Django settings`_ until the project sets them.
It runs after ``collectstatic``, because :checkcode:`next.assets.W011` looks the runtime bundles up in the static files storage, and a hashing one such as ``ManifestStaticFilesStorage`` knows them only once they are collected.
The proxy terminates TLS, serves ``STATIC_ROOT`` at ``STATIC_URL``, and forwards every other path to port 8000, ``/_next/`` included, see :doc:`wsgi-asgi`.
The ``gthread`` worker streams the boundaries of :doc:`/content/intro/tutorial07`, and ``DEFER["REQUEST_CONCURRENCY"]`` set to its thread count sizes the stream limit, see :ref:`deployment-topologies`.
The SQLite database of the tutorial suits one host, and a second host asks for a database server such as PostgreSQL, see `Database`_.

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

.. _deployment-checklist-access:

Access and security
-------------------

Review these before each release, and read :doc:`/content/security/overview` for what each one defends against.

- Run ``uv run python manage.py permissions`` and read the rule of every page, action, and component it lists, see :doc:`/content/topics/access`.
- Set ``NEXT_FRAMEWORK["LOGIN_REQUIRED"]`` to ``True`` unless most of the site is public, so a page that declares nothing asks for a login, and open the public pages with ``page.public()``, see :doc:`/content/howto/require-login-on-pages`.
- Give every form outside a page tree ``Meta.login_required``, ``Meta.permission_required``, or ``Meta.public``, since dispatch answers ``403`` to it until it states its access, see :doc:`/content/security/actions`.
- Send a Content Security Policy through django-csp or Django's own CSP middleware, and keep ``CSP_NONCE`` on unless pages are cached on a CDN, see :doc:`/content/security/csp-and-nonce`.
- Set ``DEFER["TOKENS"]["OPTIONS"]["SEAL"]`` to ``"next.defer.EncryptedSeal"`` when a client-trip component carries a prop the visitor must not read, leave ``BINDING`` at a value other than ``"none"`` while users sign in, and raise ``EPOCH`` to revoke every outstanding token after an incident, see :ref:`security-boundary-tokens`.
- Cap upload sizes at the proxy and serve uploaded media from an origin of its own, see :doc:`/content/security/file-uploads`.
- Point ``DEFER["TOKENS"]["OPTIONS"]["CACHE_ALIAS"]`` at a cache whose writers are trusted like those of the session cache when ``STORAGE`` is ``CacheStorage`` or ``SpillStorage``, since Django unpickles a cache entry before the token MAC is checked, which :checkcode:`next.defer.W012` reports, see :ref:`security-boundary-tokens`.
- Point the ``CACHE_ALIAS`` of ``NEXT_FRAMEWORK["FORM_RUN_BACKEND"]`` at a cache with trusted writers too, since Django unpickles its entries on read, see :ref:`security-actions-run-store` and `Form claims`_.
  The cache keeps the answers of form actions for ``TIMEOUT`` seconds, 86400 by default, so lower it when those answers should not stay that long.
- Set ``NEXT_FRAMEWORK["BOUNDARIES"]["KINDS"]`` to ``"opaque"`` where telling ``forbidden`` from ``not_found`` would reveal that an object exists, since the default ``"detailed"`` puts that kind in the page, see :doc:`/content/topics/boundaries/errors`.
- Rate-limit at the proxy the ``_next/form/`` and ``_next/csrf/`` routes and the requests that carry ``X-Next-Boundary``, since the framework throttles none of them.
- Pair a proxy rule that fences a section of the site with an access declaration in its ``page.py``, because the actions of those pages post to ``/_next/form/<uid>/`` outside the fenced prefix, see :ref:`deployment-framework-paths` and :ref:`security-actions-path-controls`.
- Keep the negative tests of `Access control tests`_ in the suite.

.. _deployment-checklist-fingerprint:

What reveals the framework
--------------------------

An anonymous visitor can tell that a deployment runs next.dj from the answers below.

- ``GET /_next/csrf/`` without headers answers 400 with the text ``X-Next-Request: 1 is required``.
- ``/_next/form/<uid>/`` answers the action endpoint, and ``/_next/routes/<digest>/`` answers the route table while the router is on under the ``"pages"`` scope.
- A document carries the ``next.min.js`` script, the ``Next._init`` payload, and ``data-next-*`` attributes.
- A page in the protocol sends ``Vary`` over the ``X-Next-*`` request headers and answers the refusals of the protocol.
- The uid of a form action is a digest of its scope and its name, so a client that guesses the file and the name of an action finds that it exists, see :ref:`topics-forms-actions-uid`.
  The endpoint of an unknown uid answers 404, and that of an action answers 405 to a ``GET``.

A single page answers as a missing address through ``page.protocol(enabled=False)`` or a guard step that raises ``Http404``, see :doc:`/content/howto/hide-a-page`.
Compare such a page with an address no route matches, with ``DEBUG`` off.
The command prints nothing when the two answers differ in the date alone.

.. code-block:: bash
   :caption: shell

   diff <(curl -si -H 'X-Next-Request: 1' -H 'X-Next-Zone: list' https://notes.example.com/internal/ | grep -iv '^date:') \
        <(curl -si -H 'X-Next-Request: 1' -H 'X-Next-Zone: list' https://notes.example.com/missing/ | grep -iv '^date:')

Page metadata
-------------

- ``NEXT_FRAMEWORK["SITE"]["URL"]`` names the public origin, so the canonical links, the social images, the sitemap locations, and the ``Sitemap:`` line of the robots file stop following the request host, and :checkcode:`next.site.W001` reports it missing.
- ``SITE["INDEXABLE"]`` keeps its ``"auto"`` default in production, where ``DEBUG`` is off, and a staging or preview deployment that shares the production settings answers through a callable that names the production hosts, see :doc:`/content/topics/seo/site`.
- Add ``next.site.middleware.RobotsHeaderMiddleware`` when the form dispatch, the streams, the admin, an API, the media files, or the error pages must carry ``noindex`` on a closed host too.
  Pages and SEO routes set the header on a status below 400 alone, while the middleware stamps every response that passes it, the 404 of a missing address included.
  It stands below a static file middleware whose files stay indexable.
- Run ``uv run python manage.py check --deploy --tag seo`` and resolve every warning, and keep a test per key page that pins its head with ``assert_metadata``.

See :doc:`/content/topics/seo/auditing` for the checks and the test helpers.

Sitemap and robots
------------------

Review these when a page root carries a ``sitemap.py`` or ``SEO["ROBOTS"]`` names a module.

- ``django.contrib.sitemaps`` is in ``INSTALLED_APPS`` and the Django template backend keeps ``APP_DIRS``, otherwise :checkcode:`next.seo.E003` reports the missing templates.
- ``SITE["URL"]`` is set on every deployment that installs ``django.contrib.sites``, because without it the canonical links, the sitemap, and the robots file all take their origin from the ``Site`` row, and the row ships as ``example.com``.
- ``include("next.seo.urls")`` sits at the root of each served URLconf when its ``include("next.urls")`` is under a prefix or inside ``i18n_patterns``, otherwise :checkcode:`next.seo.W005` reports the unreachable routes.
- Fetch ``/sitemap.xml`` and ``/robots.txt`` on the deployed host and read the first ``<loc>`` and the ``Sitemap:`` line for the public origin.
- Compare the body of ``/robots.txt`` on the deployed host with the response of the test client, since a CDN, a proxy, or a static file server that answers first is out of reach of any check, and :checkcode:`next.seo.W018` reports a file under ``WHITENOISE_ROOT`` alone.
- A sitemap over a large table answers a ``QuerySet`` from its items callable, declares ``cache``, and the default cache is shared across every worker.
- A page a CDN caches declares ``cache`` with ``public`` or ``s_maxage``, and the CDN bypasses requests that carry ``X-Next-Request``, see :doc:`/content/howto/cache-pages-on-a-cdn`.
- ``next.middleware.SharedCacheGuardMiddleware`` sits first in ``MIDDLEWARE``, or directly below ``UpdateCacheMiddleware``, since no page reaches a shared cache without it, which :checkcode:`next.pages.E057` and :checkcode:`next.pages.E058` report, see :doc:`/content/topics/caching`.
- ``CSRF_USE_SESSIONS`` stays off and no CSP nonce is active beside shared pages, since either makes every one of them private, which :checkcode:`next.pages.W019` and :checkcode:`next.assets.W013` report.

See :doc:`/content/topics/seo/sitemaps` and :doc:`/content/topics/seo/robots` for the two files.

Wizard drafts
-------------

Review these when the project ships a ``FormWizard``.

- The session or cache store behind the wizard backend is durable and shared across every worker.
- Drafts that hold personal data sit in a signed or encrypted store and expire on their own.
- ``CacheFormWizardBackend`` reads that expiry from its ``TIMEOUT`` option, which falls back to ``SESSION_COOKIE_AGE`` when the option is absent.
- The default ``SessionFormWizardBackend`` keeps drafts in the session, so ``SESSION_COOKIE_AGE`` and the session engine decide how long they survive.

See :doc:`/content/topics/forms/wizard-backend` for the backend trade-offs.

.. _deployment-checklist-form-claims:

Form claims
-----------

A submitted form that carries a number and the last step of a wizard take a claim with ``cache.add`` in the cache that the ``CACHE_ALIAS`` of ``FORM_RUN_BACKEND`` names, so a form sent twice runs its action once, see :ref:`topics-forms-actions-repeats`.
The claim holds only as far as that cache reaches.
Review these for every project with a form, and first of all when it runs in more than one process.

- The cache is one every process reaches, and its ``add`` is atomic, which holds for Redis, Memcached, and the database cache.
- :checkcode:`next.forms.W024` stays silent, since the ``default`` alias of a project without ``CACHES`` is a ``LocMemCache`` that each process keeps for itself.
  A deployment of one process lists the code in ``SILENCED_SYSTEM_CHECKS``.
- ``LEASE`` stays above the slowest action and the slowest wizard ``done``, since a second press after it runs the action again.
- The cache has room for the claims, since an evicted claim lets the action run again.
  :checkcode:`next.forms.W025` reports a cache of Django that keeps no more entries than its default.
- A page whose form must run once without JavaScript declares no ``max_age`` and no stale age, since the form of a page a cache may show again carries no number, see :ref:`topics-caching-forms`.
- The project accepts that actions run without the guard while the cache is down, or refuses them, see :doc:`/content/howto/change-what-a-repeated-submission-does`.

A Redis cache holds the claims without pickle, because every value the framework stores there is plain JSON.

.. code-block:: python
   :caption: config/settings.py, the claims in Redis

   CACHES = {
       "default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"},
       "forms": {
           "BACKEND": "django.core.cache.backends.redis.RedisCache",
           "LOCATION": "redis://127.0.0.1:6379/2",
           "OPTIONS": {
               "serializer": "django.contrib.sessions.serializers.JSONSerializer",
           },
       },
   }

   NEXT_FRAMEWORK = {
       "FORM_RUN_BACKEND": {
           "BACKEND": "next.forms.CacheFormRunBackend",
           "OPTIONS": {"CACHE_ALIAS": "forms"},
       },
   }

A project without Redis keeps the claims in its database.
``manage.py createcachetable`` creates the table, see :doc:`django:topics/cache`.

.. code-block:: python
   :caption: config/settings.py, the claims in the database

   CACHES = {
       "default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"},
       "forms": {
           "BACKEND": "django.core.cache.backends.db.DatabaseCache",
           "LOCATION": "form_claims",
           "OPTIONS": {"MAX_ENTRIES": 100000},
       },
   }

   NEXT_FRAMEWORK = {
       "FORM_RUN_BACKEND": {
           "BACKEND": "next.forms.CacheFormRunBackend",
           "OPTIONS": {"CACHE_ALIAS": "forms"},
       },
   }

The database cache has the properties below.

- ``MAX_ENTRIES`` is ``300`` by default.
  A write past it deletes the expired entries first, and when the rest still exceeds the limit it deletes a share of them too, live claims among them.
  Raise it above the number of submissions the project receives in ``TIMEOUT`` seconds and of wizard passes it completes in ``SESSION_COOKIE_AGE`` seconds.
- Django reads each value through ``pickle``, so whoever can write to the table can run code in the worker.
- A wizard takes its claim inside the transaction of the action when both use one database alias, so a killed process gives the claim back at once instead of after ``LEASE``.
  A form takes its claim before that transaction, so a process killed inside its action leaves the claim until ``LEASE`` ends.
- On PostgreSQL a second press of the last step then waits for the transaction of the first one instead of being told at once that the form is being submitted.
  It holds a worker and a connection for that long.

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
- A page loaded from the old release that asks the new one for a zone meets a 409 and loads in full at once, which takes a text the visitor has typed and not sent, and loads again after a growing pause while an old process still answers, see :ref:`ref-partial-protocol-loop-guard`.
- A form whose file or class name a release moves answers 404 to the POST of a tab opened before the deploy, so a long form keeps its file and class name or moves in a release where losing those submissions is acceptable, see :ref:`topics-forms-actions-uid`.
- Set ``ASSET_VERSION`` to a per-release string when no hashing staticfiles storage is configured, or pin the ``VERSION`` option of the ``PARTIAL_BACKENDS`` entry when the partial stamp has to differ from the one the asset URLs carry.
- Confirm the version a deployed response stamps changes between releases, because a version that never moves leaves the guard silent.

``manage.py check --deploy`` reports a version that never moves as :checkcode:`next.partial.W006`.

See :doc:`/content/ref/partial-protocol` for the header, the status codes, and the ``VERSION`` option.

Realtime streams
----------------

Review these when the project publishes ``TopicStream`` updates.

- Use a shared broker across workers and hosts, see :ref:`howto-realtime-several-workers`.
  :checkcode:`next.realtime.W007` reports ``MemoryBroker``, and a deployment that truly runs one process lists it in ``SILENCED_SYSTEM_CHECKS``.
- Under ASGI, keep the proxy upgrade enabled and set read and send timeouts above the intended connection lifetime, see :doc:`wsgi-asgi`.
- Keep every heartbeat below the shortest idle timeout of the proxy, see :doc:`/content/ref/realtime`.
- Keep SSE available as the fallback transport and verify a route through the production proxy.
- Under uvicorn, set ``--timeout-graceful-shutdown``, since one open SSE stream keeps the server from stopping without it, see :doc:`wsgi-asgi`.
- Close the database connection in a stream source that queries, see :doc:`/content/topics/partial-rendering/sse`.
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
- Keep the clocks of the servers in step, with NTP for example, since the runtime orders two crossed action replies by the time the servers stamp, see :ref:`topics-partial-rendering-zones-replies`.
- Set the worker timeout above the slowest expected handler.
- Let one layer compress responses, the application through ``CompressionMiddleware`` or the proxy with ``COMPRESSION["ENABLED"]`` set to ``False``, see :ref:`deployment-compression`.
- Keep ``next.middleware.CompressionMiddleware`` listed while ``COMPRESSION["STREAMS"]`` is ``"middleware"``, which :checkcode:`next.compression.W003` checks.
- Check that a page with deferred boundaries streams behind the proxy, with ``curl -N``, see :doc:`platforms`.
- Set the proxy ``send_timeout`` to a few seconds above ``DEFER["DEADLINE"]``, since a streamed page asks nginx not to buffer it and a client that stops reading holds the stream slot, the worker thread under WSGI, and its connections, see :ref:`deployment-slow-clients`.

See :doc:`wsgi-asgi` for the server choice.

Monitoring
----------

- Forward ``page_rendered`` and ``action_dispatched`` to your metrics pipeline.
- Forward ``form_validation_failed`` to alerting when failure rate exceeds the baseline, since it counts invalid input alone.
- Forward ``action_refused`` to a counter of its own by ``action_name``, since a rise shows that a service refuses valid submissions or that visitors work with outdated wizard pages.
- Forward ``form_access_denied`` and ``boundary_token_rejected`` to the security log, and alert on a spike of ``403`` answers and of WebSocket ``4403`` closes, which show a client trying actions, boundaries, or topics it was never granted.
- Track ``routes_reloaded`` if the project routes through a dynamic router.
- Forward ``sse_stream_opened``, ``sse_stream_closed``, and ``zone_rendered`` when the project uses partial rendering.
- Forward ``page_stream_closed`` and ``page_stream_declined`` when pages have deferred boundaries, see :doc:`/content/howto/send-boundary-failures-to-sentry-and-tracing`, and alert on ``timeouts``, ``shed``, and ``cut``, since a page whose boundaries all timed out still answers 200, see :doc:`/content/topics/boundaries/streaming`.
- Handle the ``next.defer`` and ``next.boundaries`` loggers at ``WARNING``, where timeouts, shed jobs, cut streams, absorbed statuses, and deployments that never stream are logged.
- Point the error tracker at :data:`~django.core.signals.got_request_exception`, which every deferred job that raised outside its error boundaries reaches, and at ``BOUNDARIES["REPORTER"]`` or ``boundary_failed`` for the failures an ``error.djx`` contained, see :doc:`/content/topics/boundaries/errors`.
- Forward ``message_published``, ``message_dropped``, ``publish_failed``, ``upstream_received``, ``upstream_rejected``, ``stream_subscribed``, and ``stream_unsubscribed`` when the project publishes realtime streams, and watch the Redis connection count and the ``4401`` close rate beside them, see :ref:`deployment-capacity`.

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
- :checkcode:`next.forms.W024` reports a cache that can hand one form claim to two requests, or a wizard draft store that one process keeps for itself.
- :checkcode:`next.forms.W025` reports a cache of the form claims that drops live entries past a small count.
- :checkcode:`next.partial.W006` reports an asset version that never moves.
- :checkcode:`next.assets.W011` reports a client runtime bundle or lazy chunk the static files storage cannot serve.
- :checkcode:`next.site.W001` reports a missing ``SITE["URL"]``.
- :checkcode:`next.site.W002` reports a missing ``SITE["URL"]`` while ``ALLOWED_HOSTS`` holds ``'*'``.
- :checkcode:`next.seo.W015` reports a closed site that still mounts ``/sitemap.xml``.
- :checkcode:`next.scripts.W003` reports a script over plain HTTP.
- :checkcode:`next.consent.W001` reports an insecure consent cookie.
- :checkcode:`next.realtime.W007` reports a process-local realtime broker in a project that uses realtime.
- :checkcode:`next.defer.W015` reports the connections one process may hold on a PostgreSQL alias without ``OPTIONS['pool']``, to be multiplied by the worker processes.

The access checks run under a plain ``check`` as well, and a release resolves each of them.

- :checkcode:`next.forms.W018` reports actions in a page tree that no access declaration covers, once the project declares access anywhere.
- :checkcode:`next.forms.W019` reports actions outside every page tree that state no access, which dispatch refuses with ``403``.
- :checkcode:`next.pages.E060` reports a ``render()`` that refuses a visitor on a page that declares no guard step, so its actions, zones, and reloads skip that refusal.
- :checkcode:`next.pages.W033` reports a deferred ``@context`` callable whose body can raise a status after the shell went out.
- :checkcode:`next.defer.W004` reports a client-trip component call under a template condition that no access rule repeats.
- :checkcode:`next.defer.W014` reports boundary tokens bound to nobody in a project running ``AuthenticationMiddleware``.
- :checkcode:`next.defer.W012` reports a cache token storage that leaves ``CACHE_ALIAS`` unset, so its claims land in the ``default`` cache.
- :checkcode:`next.permissions.W001` reports a guard that names a permission no model defines and no ``add_perm()`` registers.

See :ref:`ref-system-checks` for the full catalog.

Several deployments
-------------------

One code base can ship as several deployments, such as a public site and a back office, each with a settings module of its own over a shared base, its own ``INSTALLED_APPS``, and its own ``ROOT_URLCONF``.
The file router walks the page trees of the installed applications alone, so ``manage.py routes --settings=config.settings.backoffice`` lists exactly what that deployment serves.
CI runs ``manage.py check --deploy --settings=...`` once per deployment, where Django reports a relation declared by a string into an application the settings leave out as ``fields.E300`` and ``fields.E307``, see :doc:`django:ref/checks`.
A deployment that no CI step checks is the one whose missing application reaches production first, and :doc:`/content/howto/split-settings-per-environment` covers the settings package the deployments build on.

Several hosts in one deployment
-------------------------------

Review these when a middleware sets ``request.urlconf`` by host, see :doc:`/content/howto/serve-a-subdomain-from-its-own-urlconf`.

- ``NEXT_FRAMEWORK["URLCONFS"]`` names every URLconf the middleware can pick, and ``manage.py routes`` lists each page under the URLconf it belongs to and under no other.
- ``ALLOWED_HOSTS`` names every host, and ``SITE["URL"]`` is a callable that answers the origin of the request.
- Every URLconf with a ``pages()`` include also includes ``next.urls`` in a plain list, which :checkcode:`next.urls.W001` and :checkcode:`next.urls.W002` report.
- Fetch the index, ``/sitemap.xml``, and ``/robots.txt`` on each host after the deploy.

Access control tests
--------------------

Keep at least one negative test per guarded action in the suite, an anonymous POST that redirects to ``LOGIN_URL`` and an unauthorised POST that answers ``403``.
A guard dropped in a refactor breaks no test that posts as the owner, so the denial assertion is the only thing that fails when the protection disappears.
Run the suite with CSRF enforcement on at least one client as well.

See :ref:`howto-test-actions` for the guard layers and the status each one produces.

Smoke tests
-----------

Hit at least the URLs below after the deploy.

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
