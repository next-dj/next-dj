.. _deployment-static-files:

Static files in production
==========================

Serving next.dj assets in production involves a build step, the staticfiles finder integration, content hashing, asset versioning, and a CDN host.

.. contents::
   :local:
   :depth: 2

Overview
--------

next.dj contributes ``NextStaticFilesFinder``, exported as ``next.assets.NextStaticFilesFinder``.
The finder exposes every co-located asset to Django's :doc:`standard staticfiles pipeline <django:howto/static-files/index>`.
The project lists it in ``STATICFILES_FINDERS`` after Django's own finders, and :checkcode:`next.assets.E011` reports a project that does not.

.. code-block:: python
   :caption: settings.py

   STATICFILES_FINDERS = [
       "django.contrib.staticfiles.finders.FileSystemFinder",
       "django.contrib.staticfiles.finders.AppDirectoriesFinder",
       "next.assets.NextStaticFilesFinder",
   ]

Production deployments use :doc:`collectstatic <django:ref/contrib/staticfiles>` exactly as they would for any other Django project.

Verify the finder
~~~~~~~~~~~~~~~~~

To confirm the finder is active, run the command below with a path that matches a component the project actually ships.

.. code-block:: bash
   :caption: shell

   uv run python manage.py findstatic next/components/notes/pages/note_card.css

If the file is not found, check that ``next`` is in ``INSTALLED_APPS``, that ``STATICFILES_FINDERS`` lists the finder, and that the component named in the path exists.

Build step
----------

Run ``collectstatic`` during the deployment build.

.. code-block:: bash
   :caption: shell

   uv run python manage.py collectstatic --noinput

Django copies every co-located file into ``STATIC_ROOT``.
The default stems are ``component``, ``layout``, and ``template``.
The default kinds are ``css``, ``js``, and ``module``, with the extensions ``.css``, ``.js``, and ``.mjs``.
Files registered under custom stems and custom kinds are copied through the same finder, so an extension added through ``default_kinds.register`` ships with the rest.
Project ``static/`` directories and any directory listed in ``STATICFILES_DIRS`` are copied as well.

.. warning::

   Every application ``static/`` directory and every ``STATICFILES_DIRS`` entry is published space, and in production the web server answers the ``STATIC_URL`` prefix without consulting Django, so keep out of them anything the project does not intend to hand out, see :doc:`/content/security/assets`.

The framework's own ``static/`` directory holds only the built client runtime, so Django's ``AppDirectoriesFinder`` copies ``next/next.min.js``, its chunks and their sourcemaps and no Python module.

Hashed URLs
-----------

The default ``StaticFilesBackend`` resolves every asset URL through Django staticfiles.
Pair it with Django's :doc:`ManifestStaticFilesStorage <django:ref/contrib/staticfiles>` so each URL carries a content hash that changes only when the file content changes.
Stable hashes make long lived browser cache lifetimes safe.

.. code-block:: text
   :caption: rendered output example

   <link rel="stylesheet" href="/static/next/components/note_card.a1b2c3d4e5f6.css">

An asset named from a template or a module list carries the hash on the same terms, because a name is resolved through the same storage, see :doc:`/content/topics/assets/name-resolution`.
A hardcoded public path such as ``/static/site/app.css`` is the one spelling that skips it, so write the name and let staticfiles supply the URL.

Configure the web server or the CDN to honour long ``Cache-Control`` headers on the static origin.

Manifest storage
----------------

For projects that use Django ``ManifestStaticFilesStorage`` the framework cooperates without extra configuration.
``collectstatic`` writes the manifest, the framework reads it at runtime, and the rendered HTML uses the manifested filenames.
When the manifest lacks a runtime bundle, the page still renders, without the runtime or without that chunk, and ``manage.py check --deploy`` reports it as :checkcode:`next.assets.W011`.
A missing chunk leaves the page HTML complete, so the render stays shareable.

The shipped ``next.min.js`` carries no ``sourceMappingURL`` comment, so manifest post-processing finds no reference to rewrite and no map a wheel install leaves out.
``collectstatic`` under manifest storage therefore completes on a wheel install with no ignore pattern and no post-processing exclusion.

.. code-block:: python
   :caption: config/settings.py

   STORAGES = {
       "staticfiles": {
           "BACKEND": "django.contrib.staticfiles.storage.ManifestStaticFilesStorage",
       },
   }

Asset versioning
----------------

``ManifestStaticFilesStorage`` is the recommended way to make a browser revalidate after a deploy.
It addresses each file by its content, so only a file that changed gets a new URL while everything else stays in the client cache.

``NEXT_FRAMEWORK["ASSET_VERSION"]`` serves a project that cannot run the manifest.
It sets a ``v`` query parameter on every URL the pipeline renders, co-located files, named assets, ``{% asset %}`` values, and the ``next.min.js`` runtime alike.

.. code-block:: python
   :caption: config/settings.py

   import os

   NEXT_FRAMEWORK = {
       "ASSET_VERSION": os.environ["BUILD_ID"],
   }

The key defaults to ``None``, which leaves every URL untouched.
A global version invalidates every asset at once, including a vendor bundle nobody changed, so the two mechanisms are redundant together and a project on the manifest leaves the key unset.

Either mechanism also feeds the asset version a partial response stamps, so a deploy that moves the URLs moves the guard that asks an open tab to reload with them.
A project that runs neither stamps the same version on every deploy, and ``manage.py check --deploy`` reports that as :checkcode:`next.partial.W006`.

.. warning::

   The version value comes from outside the process, a build identifier or a commit hash, and is never generated at startup.
   Several workers would each invent their own, so a client would refetch one file once per worker, and a rolling deploy would hold that state for the whole window.

A single ``{% asset %}`` call overrides the project value with its own ``version`` argument, and ``version=""`` renders that one URL with no version at all.
A backend that returns a signed URL carries its own version, because a signature covers the query string and an appended parameter invalidates it.

CDN
---

A single CDN host in front of the static origin belongs in ``STATIC_URL``.

.. code-block:: python
   :caption: config/settings.py

   STATIC_URL = "https://cdn.example.com/static/"

Every path the project renders then agrees for free, a co-located asset, a named asset, and Django's own ``{% static %}`` alike, and no per-URL code runs.
Configure the CDN to pull from the static origin, and keep ``STATIC_ROOT`` and the ``collectstatic`` step unchanged.

Reserve the ``asset_url`` backend hook for a rewrite that genuinely varies per request, such as a per-tenant prefix.
A hook that prepends one constant host rewrites what the pipeline renders and nothing else, which splits a page between two hosts as soon as a template calls ``{% static %}`` or a third-party application renders an image.
See :ref:`Tenant URL prefix <howto-asset-backend-tenant-prefix>` for the per-request case the hook exists for.

Pre compressed files
--------------------

For Brotli or gzip support, generate the compressed files during the build.

.. code-block:: bash
   :caption: shell

   uv run python manage.py collectstatic --noinput
   find ./staticfiles -type f \( -name "*.css" -o -name "*.js" \) -exec brotli -f -k {} \;

The ``./staticfiles`` path stands for the directory configured as ``STATIC_ROOT``.
Configure the web server or CDN to serve the pre compressed copies based on the ``Accept-Encoding`` header.

Service workers
---------------

A service worker that caches assets must invalidate when the content hash changes.
Read the rendered URL and key the cache on the full path, which already carries the content hash in the filename.

System checks
-------------

Run ``uv run python manage.py check --deploy`` before shipping.

The framework asset checks validate the backend chain, the registered asset kinds, the inline asset bodies, the JS context serializer, and the finder wiring on every ``manage.py check``, so the build catches a malformed backend long before the deploy step.
``--deploy`` adds the framework deployment checks, among them :checkcode:`next.assets.W011` for a runtime bundle the storage cannot serve, and Django's ``caches.W002`` for a file-based cache inside ``STATIC_ROOT``, see :doc:`checklist`.

See also
--------

.. seealso::

   :doc:`/content/topics/assets/index` for the topic subtree.
   :doc:`/content/topics/assets/name-resolution` for the rule that decides a name from a URL.
   :doc:`/content/howto/use-a-compiled-stylesheet` for shipping a bundler output.
   :doc:`/content/howto/write-an-asset-backend` for the backend recipe.
