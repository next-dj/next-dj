.. _security-assets:

Asset security
==============

The asset pipeline carries the security properties of origin control, content hashing, integrity attributes, and CSP nonces.

.. contents::
   :local:
   :depth: 2

Origin control
--------------

The framework never edits ``STATICFILES_FINDERS``.
The project lists ``NextStaticFilesFinder`` there itself.
That finder publishes only the co-located assets of page and component trees under the ``next/`` namespace.
The framework's own application ``static/`` directory holds the built client runtime and no Python module, so Django's ``AppDirectoriesFinder`` hands ``collectstatic`` nothing beyond those bundles.
Each application ``static/`` directory and each ``STATICFILES_DIRS`` entry is published on Django's own terms, and in production the web server answers the ``STATIC_URL`` prefix without consulting Django at all.
Treat those directories as published space and keep out of them anything the project does not intend to hand out, see :doc:`/content/deployment/static-files`.

An asset backend decides the URL a tag carries and sits in no serving path, so a backend that refuses a reference drops a tag from the HTML while the file behind it stays reachable at its own URL.
An empty ``ASSET_BACKENDS`` falls back to the bundled ``StaticFilesBackend``, and ``manage.py check`` reports :checkcode:`next.assets.W001` so the missing chain stays visible.

An asset reference that is no staticfiles name passes through to the rendered tag byte for byte, so a database column or a request value that reaches ``{% use_script %}`` or ``{% use_module %}`` loads whatever origin it names and is a script injection sink.
Constrain such a value to a known set of references the project ships, and map the stored key to that set rather than rendering the stored string.

A reference shaped like a staticfiles name is confined to the staticfiles root, and one that climbs above it with ``..`` raises ``AssetTraversalError`` rather than resolving.
The error subclasses Django's ``SuspiciousFileOperation``, itself a :exc:`~django.core.exceptions.SuspiciousOperation`, so the request answers HTTP 400 and the attempt is logged under ``django.security``, see :doc:`/content/topics/assets/name-resolution`.

Escaping the rendered tag
-------------------------

A finished ``<link>`` or ``<script>`` tag is spliced into the document past the template engine, so the engine never gets the chance to escape what the tag carries.
``StaticFilesBackend`` therefore escapes the URL itself before formatting it into the ``css_tag``, ``js_tag``, and ``module_tag`` templates, and a reference carrying ``"`` or ``>`` renders as text inside the attribute instead of closing it.

The escaping belongs to the renderer method, so a backend that overrides ``render_link_tag``, ``render_script_tag``, or ``render_module_tag`` takes the job on with it.
Run an interpolated value through :func:`django.utils.html.escape` when the override builds its own markup, as the SRI recipe below does.

Content hash
------------

The default ``StaticFilesBackend`` resolves asset URLs through Django staticfiles.
Pair it with ``ManifestStaticFilesStorage`` so each URL carries a content hash slice.
A change in the file content changes the URL, which forces every browser cache miss.
The hash is computed once at ``collectstatic`` and never checked at request time, so integrity of the served bytes comes from `Subresource Integrity`_ below.

Run ``uv run python manage.py collectstatic`` during deployment.
Combined with ``ManifestStaticFilesStorage`` the framework cooperates with the standard Django manifest pipeline.

Subresource Integrity
---------------------

Subresource Integrity (SRI) attributes let the browser verify the file contents before executing scripts or applying stylesheets.
A custom backend overrides the renderer methods to add the ``integrity`` and ``crossorigin`` attributes.

.. code-block:: python
   :caption: notes/backends.py

   import base64
   import hashlib
   from urllib.parse import urlsplit

   from django.contrib.staticfiles.storage import staticfiles_storage
   from django.http import HttpRequest
   from django.utils.html import escape

   from next.assets import StaticFilesBackend
   from next.assets.runtime import nonce_attr

   class SriBackend(StaticFilesBackend):
       def render_link_tag(
           self,
           url: str,
           *,
           request: HttpRequest | None = None,
           nonce: str | None = None,
       ) -> str:
           integrity = self._integrity_for(url)
           return f'<link rel="stylesheet" href="{escape(url)}" integrity="{integrity}" crossorigin{nonce_attr(nonce)}>'

       def _integrity_for(self, url: str) -> str:
           base_path = urlsplit(staticfiles_storage.base_url).path
           relative_path = urlsplit(url).path.removeprefix(base_path)
           with staticfiles_storage.open(relative_path) as asset:
               digest = hashlib.sha384(asset.read()).digest()
           return "sha384-" + base64.b64encode(digest).decode("ascii")

Apply the same pattern to ``render_script_tag`` and ``render_module_tag``.

The URL reaching a renderer is the one the page prints, so it may carry a query and a host that the stored file does not.
``NEXT_FRAMEWORK["ASSET_VERSION"]`` appends a ``v`` parameter to every rendered URL, and a per-request ``asset_url`` hook can prefix a CDN host, so the recipe splits both off with ``urlsplit`` before it strips the prefix and opens the file.

The integrity attribute belongs to the server-rendered tag, so it covers a full page render.
An asset a patch envelope brings for the first time is built by the client runtime from a fixed attribute set that carries no ``integrity`` and no ``crossorigin``, see :doc:`/content/topics/partial-rendering/limitations`.
A deployment that must verify every byte through SRI serves the assets of a partial-rendered page on the full render, for example by declaring them on the layout rather than co-locating them with a zone.

Content Security Policy
-----------------------

A strict Content Security Policy denies inline ``<script>`` and ``<style>`` unless they carry a nonce.
``NEXT_FRAMEWORK["CSP_NONCE"]``, ``True`` by default, has the framework read the nonce django-csp or Django's own CSP middleware minted for the request.
The framework passes that nonce to every renderer as the ``nonce`` keyword and to the runtime script builder, so the collected assets, the ``next.min.js`` tag, its preload hint, the inline ``Next._init`` payload, the inline ``use_script`` and ``use_style`` blocks, and the third-party scripts all carry it.
A custom renderer writes it through ``nonce_attr(nonce)``, as the SRI backend above does, and a custom tag template through ``{nonce_attr}``.
:doc:`csp-and-nonce` covers the policy and the runtime side.

Co-located JS
-------------

A component script runs in the global browser context of the page, beside every other script the page loads, third-party ones included.
Whatever one of those scripts reads, the others read too.
That covers the DOM, ``window.Next.context`` with every value a context function marked ``serialize=True``, and the CSRF token the runtime seeds from ``$csrf``.

An API key, a signing secret, or a value scoped to another user therefore never reaches a component script or a ``serialize=True`` value, and a call that needs one goes through a form action or a view that keeps it on the server.
The CSRF token is readable by design, because it stops requests that other origins forge and not a script the page already runs, see :doc:`csrf-and-forms`.
Session and authentication state stay in cookies flagged ``HttpOnly``, so no script reads them.

Inline init payload
-------------------

The runtime injects serialised JS context through an inline ``<script>`` that calls ``Next._init``.
The framework escapes ``<``, ``>``, ``&``, U+2028, and U+2029 in that payload, so a serialised value that contains ``</script>`` cannot break out of the tag.
The remaining risk is visibility, since serialised values appear in the page source, not tag breakout.
Never mark a secret ``serialize=True``.

Cross origin resource sharing
-----------------------------

CORS is a Django middleware concern.
The framework does not add CORS headers on its own.
Configure ``django-cors-headers`` or an equivalent middleware when the static origin serves cross site requests.
Keep ``/_next/csrf/`` out of any CORS policy that admits another origin with credentials, because that policy hands the origin a CSRF token, see :ref:`security-csrf-and-forms-token-endpoint`.

Common pitfalls
---------------

Inline script without nonce under strict CSP.
   The browser drops the script.
   Add the nonce attribute or move the script into a co-located file.

Mixed content on a CDN host.
   A ``https://`` page that loads a ``http://`` CDN asset triggers mixed content blocking.
   Serve the CDN assets over HTTPS in production.

Long lived service worker.
   A service worker that caches by path keeps stale assets when the hash changes.
   Key the cache on the full URL, which already carries the content hash in the filename.

See also
--------

.. seealso::

   :doc:`/content/topics/assets/backends` for backend customisation.
   :doc:`/content/deployment/static-files` for the production pipeline.
   :doc:`/content/topics/assets/js-context` for ``NEXT_JS_OPTIONS``, ``ScriptInjectionPolicy``, and CSP-related templates.
   :ref:`Runtime script options <topics-assets-js-runtime-script-options>` for the ``MANUAL`` policy and the script builder.
