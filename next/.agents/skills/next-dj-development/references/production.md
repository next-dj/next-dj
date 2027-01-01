# Production

Read this file before you deploy a next.dj project, choose a server, tune `NEXT_FRAMEWORK`, or replace a framework default with your own class.

The deployment checklist of Django applies unchanged. This file covers what next.dj adds: streamed pages, co-located assets, realtime and its own settings.

## Contents

- [Checklist](#checklist)
- [Production settings](#production-settings)
- [Choose the server](#choose-the-server)
- [Static files](#static-files)
- [What check --deploy reports](#what-check---deploy-reports)
- [Compression and shared caches](#compression-and-shared-caches)
- [Transactions](#transactions)
- [Proxy](#proxy)
- [Extension points](#extension-points)
- [Gotchas](#gotchas)
- [Verify](#verify)

## Checklist

1. Write the production settings below and read every secret from the environment.
2. Choose WSGI with threads or ASGI, and size the database connections for it.
3. Run `manage.py permissions` and read the access of every page and action.
4. Run `manage.py collectstatic --noinput`, and keep the files of the previous release until its open pages are closed.
5. Run `manage.py check --deploy --fail-level WARNING` with the production settings and resolve every message. It reads the collected files, so before `collectstatic` it reports `next.assets.W011`.
6. Run `manage.py migrate` and start the new workers.
7. Configure the proxy: TLS, static files, `/_next/` and no buffering.
8. Open the index, one page with a parameter and one form through the public address in a browser, and read its console.

## Production settings

`config/settings/prod.py`:

```python
import os

from config.settings.base import *

DEBUG = False
SECRET_KEY = os.environ["DJANGO_SECRET_KEY"]
ALLOWED_HOSTS = ["notes.example.com"]
CSRF_TRUSTED_ORIGINS = ["https://notes.example.com"]
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_SSL_REDIRECT = True
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True

STATIC_ROOT = BASE_DIR / "staticfiles"
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {
        "BACKEND": "django.contrib.staticfiles.storage.ManifestStaticFilesStorage",
    },
}

NEXT_FRAMEWORK = {
    **NEXT_FRAMEWORK,
    "STRICT_CONTEXT": True,
    "STRICT_LOADING": True,
    "SITE": {"URL": "https://notes.example.com", "NAME": "Notes"},
}
```

- `STRICT_LOADING` turns a missing component, a `component.py` that does not import and a failing `@page.metadata` into a 500 that monitoring sees. Without it the page is sent with a hole and a log line. A failing `@context` or `@component.context` answers 500 either way.
- `STRICT_CONTEXT` lets every error of a context processor from the `PAGE_BACKENDS` options answer 500. Without it a `TypeError`, `ValueError`, `AttributeError` or `KeyError` is logged and the processor is skipped.
- `SITE["URL"]` is the origin of canonical links, social images, the sitemap and `robots.txt`. Without it they follow the `Host` header. `SITE["INDEXABLE"]` follows `DEBUG`, so a staging site with these settings needs `"INDEXABLE": False`.
- `SECURE_PROXY_SSL_HEADER` is safe only behind a proxy that overwrites this header. The CSRF check and the WebSocket origin check both need it there, and without the header `SECURE_SSL_REDIRECT` loops.
- `check --deploy` still reports `security.W004`, because browsers remember HSTS. Let the user choose the HSTS settings, or silence the code.

The package `config/settings/` replaces `config/settings.py`, so delete the file, add an empty `__init__.py`, and name a `config.settings.dev` that imports `base` in `manage.py` and `pytest.ini` ([split the settings](https://next-dj.readthedocs.io/en/stable/content/howto/split-settings-per-environment.html)). `base.py` holds the shared values. Its `BASE_DIR` needs one more `.parent` than a single `settings.py`. Put `"LOGIN_REQUIRED": True` into its `NEXT_FRAMEWORK`, so development, tests and production agree on access. A page or an action of a page tree that declares nothing then requires a login, and `page.public()` opens a page. Export `DJANGO_SETTINGS_MODULE=config.settings.prod` for the deployed process and for every command below.

## Choose the server

The server decides whether a slow block streams and how many live pages one process holds.

| Server | Page with a `loading.djx` | SSE stream | WebSocket |
| --- | --- | --- | --- |
| gunicorn `sync` worker | assembled whole, no loading state | blocks the worker | no |
| gunicorn `gthread` worker | streams | holds one thread | no |
| uvicorn, or gunicorn with `uvicorn_worker.UvicornWorker` | streams | shares the event loop | yes |

Without realtime take `gthread`. With realtime take ASGI. Async page code runs under both. The `UvicornWorker` class comes from the separate package `uvicorn-worker`.

```bash
uv run gunicorn config.wsgi:application --worker-class gthread --threads 8 --workers 4
uv run uvicorn config.asgi:application --workers 4 --ws-max-size 65536 --timeout-graceful-shutdown 30
```

The counts are placeholders for a load test. Keep `--timeout-graceful-shutdown`, because uvicorn waits for every open response before it stops, and the SSE stream of an open page does not end by itself. Under `gthread` set `"DEFER": {"REQUEST_CONCURRENCY": 8}` in `NEXT_FRAMEWORK` to the number of threads, because WSGI does not report it and the stream limit is derived from it.

One process may hold `REQUEST_CONCURRENCY` plus `DEFER["EXECUTOR"]["OPTIONS"]["MAX_WORKERS"]` database connections. Multiply by the processes of all hosts and compare with `max_connections`.

For WebSocket install `uvicorn[standard]` and wrap the application.

`config/asgi.py`:

```python
import os

from django.core.asgi import get_asgi_application

from next.realtime import application as realtime_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.prod")
application = realtime_application(get_asgi_application())
```

Realtime with more than one process also needs `RedisBroker`, see [realtime.md](realtime.md).

## Static files

`collectstatic` copies co-located CSS and JavaScript only when `next.assets.NextStaticFilesFinder` stands in `STATICFILES_FINDERS`, see [project-setup.md](project-setup.md). Confirm it with a file of your project:

```bash
uv run python manage.py findstatic next/components/notes/pages/note_card.css
```

The type map of nginx has no entry for `.mjs`. It sends such a file as `text/plain`, a browser refuses to run the module, and only its console reports that. Add the type in the `http` block:

```nginx
include /etc/nginx/mime.types;
types { text/javascript mjs; }
```

`ManifestStaticFilesStorage` hashes the names, and the same hashes tell an open tab after a deploy that its page is old. The next request or stream message shows that, and the tab loads the new release by itself. When an old process answers that load during a rolling deploy, the tab tries again after a growing pause, and only these repeated loads wait while a form holds unsaved text. A project that cannot use a manifest sets `NEXT_FRAMEWORK["ASSET_VERSION"]` to a build id from the environment. Never generate it at startup, because every worker would invent its own.

## What check --deploy reports

A plain `check` leaves these out:

| Code | Meaning | Fix |
| --- | --- | --- |
| `next.site.W001` | no public origin | set `SITE["URL"]` |
| `next.partial.W006` | the asset version never changes | manifest storage or `ASSET_VERSION` |
| `next.assets.W011` | the client runtime is not in the static storage | run `collectstatic` with the production `STORAGES` |
| `next.realtime.W007` | the broker lives in one process | `RedisBroker`, or silence it for a single process |
| `next.forms.W024` | the cache that keeps a form or a wizard sent twice from running twice lives in one process, as the default `CACHES` of Django does | `"FORM_RUN_BACKEND": {"BACKEND": "next.forms.CacheFormRunBackend", "OPTIONS": {"CACHE_ALIAS": "forms"}}` with a shared cache such as Redis under `CACHES["forms"]`, or silence it for a single process |
| `next.forms.W025` | the same cache drops live entries past 300 | a larger `OPTIONS["MAX_ENTRIES"]` in `CACHES`, or Redis |
| `next.defer.W015` | the connections one PostgreSQL alias may need | a pooler, `OPTIONS["pool"]` or fewer `MAX_WORKERS` |

`next.defer.W015` states a number for you to compare. List it in `SILENCED_SYSTEM_CHECKS` once the budget fits.

## Compression and shared caches

Let one layer compress. When pages stream, that is the application, because it flushes every block. With `gzip on` nginx compresses a page that arrives plain and holds the loading state until the whole page is there. It passes on an already compressed page without a delay.

`config/settings/base.py`:

```python
MIDDLEWARE = [
    "next.middleware.SharedCacheGuardMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "next.middleware.CompressionMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]
```

- `CompressionMiddleware` stands directly below `SecurityMiddleware`, so everything below it reads the plain body. Remove `GZipMiddleware`. Add `next.dj[zstd,brotli]` for better codecs than gzip.
- If the proxy has to compress, set `"COMPRESSION": {"ENABLED": False}` instead and expect no loading states.
- `SharedCacheGuardMiddleware` is needed only when a page declares a public `cache`. Without it such a page is sent as private. A CDN must also bypass requests that carry `X-Next-Request`, because they answer with a fragment.

## Transactions

A form action and any other POST to a page run in one transaction on the default database. A GET runs in autocommit unless the database sets `ATOMIC_REQUESTS`. Change it where the default is wrong:

| Case | Write |
| --- | --- |
| the response of an action needs the answer of an outside service, such as a payment | `atomic = False` in `Meta`, or `@action(..., atomic=False)`. Mail and other calls go to a task, see [architecture.md](architecture.md) |
| a page that writes on GET | `page.transaction(atomic=True)` in `page.py` |
| many posts that rarely write | `atomic="writes"`, which opens the transaction at the first write |
| the whole project | `NEXT_FRAMEWORK["TRANSACTIONS"]` with `SAFE`, `UNSAFE` and `ALIASES` |

With `atomic=False` wrap the writes that belong together in `transaction.atomic()` yourself. `page.transaction()` does not reach the actions of the page.

## Proxy

- Forward every path under `/_next/`. Form actions post to `/_next/form/<uid>/`, so a rule for `/staff/` does not cover the forms of `/staff/`. State access in the page or in `Meta`.
- Forward `/_next/ws/` with the `Upgrade` and `Connection` headers.
- Do not buffer responses. nginx respects the `X-Accel-Buffering: no` header that next.dj sends. Behind a layer that always buffers set `"DEFER": {"SERVER": {"OPTIONS": {"INCREMENTAL": False}}}`, and pages arrive whole.
- Keep the read timeout above the heartbeat of a live stream, 25 seconds by default.
- Rate-limit `/_next/form/` there, because next.dj throttles nothing.

## Extension points

Subclass the shipped class and name it in the setting. A signal receiver is enough to observe.

| Need | Setting or mechanism | How-to page |
| --- | --- | --- |
| change one option of a default backend | `next.conf.extend_default_backend` | [extend-a-default-backend](https://next-dj.readthedocs.io/en/stable/content/howto/extend-a-default-backend.html) |
| react to a render or a dispatch | a receiver in `signals.py` | [observe-framework-signals](https://next-dj.readthedocs.io/en/stable/content/howto/observe-framework-signals.html) |
| limit, audit or validate every form post | `FORM_ACTION_BACKENDS` | [write-a-form-action-backend](https://next-dj.readthedocs.io/en/stable/content/howto/write-a-form-action-backend.html) |
| pages from a database table | `PAGE_BACKENDS` | [write-a-page-backend](https://next-dj.readthedocs.io/en/stable/content/howto/write-a-page-backend.html) |
| components from another source | `COMPONENT_BACKENDS` | [write-a-component-backend](https://next-dj.readthedocs.io/en/stable/content/howto/write-a-component-backend.html) |
| other asset tags or URLs per tenant | `ASSET_BACKENDS` | [write-an-asset-backend](https://next-dj.readthedocs.io/en/stable/content/howto/write-an-asset-backend.html) |
| a new asset extension such as `.vue` | `default_kinds.register` in `ready()` | [add-a-new-asset-kind](https://next-dj.readthedocs.io/en/stable/content/howto/add-a-new-asset-kind.html) |
| page bodies in another format | `TEMPLATE_LOADERS` | [add-a-custom-template-loader](https://next-dj.readthedocs.io/en/stable/content/howto/add-a-custom-template-loader.html) |
| other types in the JavaScript context and in patches | `JSON_SERIALIZER` | [override-the-json-serializer](https://next-dj.readthedocs.io/en/stable/content/howto/override-the-json-serializer.html) |
| report contained failures to a tracker | `BOUNDARIES["REPORTER"]` | [send-boundary-failures-to-sentry-and-tracing](https://next-dj.readthedocs.io/en/stable/content/howto/send-boundary-failures-to-sentry-and-tracing.html) |
| realtime over another message system | `REALTIME["BROKER"]` | [write-a-broker-backend](https://next-dj.readthedocs.io/en/stable/content/howto/write-a-broker-backend.html) |

`extend_default_backend` keeps the rest of the default entry:

```python
from next.conf import extend_default_backend

NEXT_FRAMEWORK = {
    "PAGE_BACKENDS": extend_default_backend(
        "PAGE_BACKENDS",
        OPTIONS={"context_processors": ["notes.context_processors.tenant"]},
    ),
}
```

## Gotchas

- `NEXT_FRAMEWORK` replaces a top-level key whole. Missing sub-keys of `DEFER`, `REALTIME` or `SITE` still read their defaults, but a backend list such as `PAGE_BACKENDS` comes from you alone, every key of its entries included. A second settings module that assigns `"REALTIME"` drops what the base module put there.
- Moving a form class to another file or renaming it changes its endpoint, so a tab opened before the deploy gets 404 on submit.
- A page whose blocks all timed out still answers 200. Watch the `next.defer` and `next.boundaries` loggers at `WARNING`.
- An unknown key fails the check as `next.conf.E001`, so settings of your own do not go into `NEXT_FRAMEWORK`.

## Verify

```bash
uv run python manage.py check --deploy --fail-level WARNING --settings=config.settings.prod
curl -N --compressed https://notes.example.com/
curl -s -o /dev/null -D - -H "Accept-Encoding: gzip" https://notes.example.com/ | grep -iE "content-encoding|vary"
```

The second command on a public page with a `loading.djx` prints the loading state first and the block later. `--compressed` asks for the same encoding as a browser, which is what reveals a proxy that compresses. If everything arrives at once, read the `next.defer` logger, which names the reason when the application decided so. Without such a record a proxy compresses or buffers the response.

## Read more

- [Deployment checklist](https://next-dj.readthedocs.io/en/stable/content/deployment/checklist.html)
- [WSGI and ASGI](https://next-dj.readthedocs.io/en/stable/content/deployment/wsgi-asgi.html)
- [Deferred boundaries in production](https://next-dj.readthedocs.io/en/stable/content/deployment/boundaries.html), connections, rolling deploys and failures
- [Extending](https://next-dj.readthedocs.io/en/stable/content/topics/extending.html), the full list of extension points
- [Settings reference](https://next-dj.readthedocs.io/en/stable/content/ref/settings.html)
