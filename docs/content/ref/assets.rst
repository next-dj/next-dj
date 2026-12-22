.. _ref-assets:

Assets reference
================

Module summary
--------------

``next.assets`` exposes the asset discovery, the request-scoped collector, and the configured asset backends.
It also exposes the kind, stem, and placeholder registries, the ``next.min.js`` script builder, the staticfiles finder for co-located assets, and the JS context serializer.
``default_stems`` is the process-wide ``StemRegistry`` instance that discovery reads the co-located file names from, and a project registers a stem of its own on it, see :doc:`/content/howto/add-a-custom-stem`.
It also re-exports the dedup strategies ``DedupStrategy``, ``UrlDedup``, ``HashContentDedup``, and ``IdentityDedup`` and the JS context policies ``JsContextPolicy``, ``FirstWinsPolicy``, ``LastWinsPolicy``, ``RaiseOnConflictPolicy``, and ``DeepMergePolicy``, see :doc:`/content/topics/assets/deduplication` and :doc:`/content/topics/assets/js-context`.
``next.assets.runtime`` holds the script builder and the init payload keys, and ``next.assets.nonce`` the CSP nonce every tag carries.
``static_name`` covers the reference shape rule, and ``AssetNotFoundError`` and ``AssetTraversalError`` name the references the pipeline refuses, see :doc:`/content/topics/assets/name-resolution`.

Public API
----------

Collector
~~~~~~~~~

.. automodule:: next.assets.collector
   :members:

Discovery
~~~~~~~~~

.. automodule:: next.assets.discovery
   :members:

Backends
~~~~~~~~

Every renderer takes the URL and the ``request`` and ``nonce`` keywords, ``(self, url, *, request=None, nonce=None)``, and writes the nonce onto the tag it returns whenever one is set.
A registered kind whose renderer on the rendering backend lacks ``request`` fails every page that holds such an asset, and one that lacks ``nonce`` fails every page that carries a nonce.
:checkcode:`next.assets.E009` reports both before the first render.

.. automodule:: next.assets.backends
   :members:

Assets
~~~~~~

.. automodule:: next.assets.assets
   :members:

``CollectedAsset`` is a frozen dataclass with ``url``, ``kind``, ``source_path``, and ``inline``, where ``source_path`` is ``None`` for an inline asset and for one declared by reference.
``url`` and ``inline`` are mutually exclusive, so a URL asset carries a non-empty ``url`` and ``inline=None``, and an inline asset an empty ``url`` and a body.
The manager wraps a ``css`` inline body in a ``<style>`` element and a ``js`` inline body in a ``<script>`` element on injection.

``static_name`` is what the default backend resolves through, and it is exported so a custom backend reads a reference the way core does.
It returns the normalised name a reference holds, ``None`` for a reference that is already a URL, and raises ``AssetTraversalError`` for a name that climbs above the staticfiles root.
``default_kinds`` is the ``KindRegistry`` every backend reads, so ``default_kinds.register`` in ``AppConfig.ready`` adds an asset kind, and ``default_placeholders`` is the ``PlaceholderRegistry`` of the slots a page renders its assets into.

Errors
~~~~~~

.. automodule:: next.assets.errors
   :members:

``AssetNotFoundError`` subclasses ``RuntimeError``, and both ``register_file`` and ``resolve_url`` raise it, so a co-located file and an authored name fail on the same terms.
``AssetTraversalError`` subclasses Django's ``SuspiciousFileOperation``, itself a :exc:`~django.core.exceptions.SuspiciousOperation`, so a reference leaving the static tree answers HTTP 400 instead of rendering a URL outside it.

Manager
~~~~~~~

.. automodule:: next.assets.manager
   :members:

``get_asset_manager()`` returns the process-wide ``AssetManager``, built on first access, and ``next.testing.patching`` uses it to patch a backend directly in tests.
A framework settings reload drops that manager through the ``FRAMEWORK`` source, so the next call builds it from the new ``NEXT_FRAMEWORK``, and ``reset_asset_manager`` drops it on demand.
A caller reads the manager at each use rather than binding it once, since a reload replaces it.
``collect_component_assets`` is the entry point that folds a component's co-located assets into a caller-supplied collector, and a component call and ``next.forms.widgets`` both reach it through the ``Assets`` port.

Ports
~~~~~

.. automodule:: next.assets.ports
   :members:

``AssetsImpl`` binds the collector, the page and component discovery, and the injection entry points to the ``Assets`` port of :doc:`ports`.
Every method reads the manager when it is called, so a render path that holds the port sees whatever the current settings built, and ``AppConfig.ready`` composes the binding once.

Injection
~~~~~~~~~

.. automodule:: next.assets.inject
   :members:

``AssetManager.inject`` delegates to a ``PlaceholderInjector`` bound to the manager, which reads the active backend, the URL rewrite, and the script builder through it.
The injector runs the page script providers of ``next.ports.page_scripts`` in rank order, so the release, the realtime offer, the stream flag, the client router and the third-party scripts reach a page without the assets area naming any of them, see :doc:`ports`.
``InjectionProvider.listed_chunks`` takes the optional chunks a render switches on, ``dev`` under ``DEBUG`` and whatever a provider lists, such as ``ws``.

Runtime
~~~~~~~

See :doc:`/content/topics/assets/js-context` for the runtime script options and the ``NEXT_JS_OPTIONS`` keys.
Every builder method takes a ``nonce`` keyword, and every template takes ``{nonce_attr}`` beside ``{url}`` or ``{payload}``.

.. automodule:: next.assets.runtime
   :members:

The reserved init payload keys and the lazy chunks are described in :doc:`/content/topics/assets/js-context`.

The CSRF payload and the header name are built by ``next.csrf``, see :doc:`csrf`.
See :doc:`/content/topics/assets/js-context` for the ownership rule and the :checkcode:`next.assets.W005` check that reports a collision.

Nonce
~~~~~

``resolve_nonce(request)`` answers the nonce of one render, read once per request while ``CSP_NONCE`` is ``True``.
``nonce_minted(request)`` answers whether a nonce was minted for the request, by a framework tag or by a template reading it, and the page response is made private once it is, so no shared cache keeps it.
``nonce_minted`` lives in ``next.csrf`` beside the other request-scoped render flags, and ``next.assets.nonce`` re-exports it, see :doc:`csrf`.
``resolve_nonce`` keeps its answer on the request through ``memoised_nonce`` and ``memoise_nonce`` of ``next.csrf``, so the nonce is resolved once per request.
``request_nonce`` reads django-csp's ``request.csp_nonce`` or Django's own ``get_nonce``, and ``nonce_active()`` answers whether ``CSP_NONCE`` is on and one of those middlewares, or a subclass of one, is installed.
The injector hands the nonce to the script builder and to every backend renderer as the ``nonce`` keyword, see :doc:`/content/security/csp-and-nonce`.

.. automodule:: next.assets.nonce
   :members:

JS context serializer
~~~~~~~~~~~~~~~~~~~~~

.. automodule:: next.assets.serializers
   :members:

Defaults
~~~~~~~~

.. automodule:: next.assets.defaults
   :members:

Staticfiles finder
~~~~~~~~~~~~~~~~~~

.. automodule:: next.assets.finders
   :members:

``NextStaticFilesFinder`` is the Django staticfiles finder for co-located assets.
It maps assets such as ``template.css``, ``layout.js``, ``component.css``, and any registered stems to their source files under the ``next/`` staticfiles namespace.
The ``layout`` and ``template`` files of a page tree are named after the key of the tree, see :ref:`topics-assets-name-resolution-colocated`.
Discovery on a request takes its layouts from the cut ``layout_chain`` of the page, while the finder walks every ``layout.djx`` in the directories the routers enter, so a layout above every root serves no asset on either side, which :checkcode:`next.assets.W015` reports.
The finder visits page-tree and component sources in a stable order, keeps the first file when two share a name, and logs a warning for the other.
``scan_colocated_assets`` returns that mapping with the collisions as a ``ColocatedScan``, and ``manage.py check`` reads it for :checkcode:`next.assets.E012`.
It surfaces every such asset to ``collectstatic`` for production output, to ``manage.py findstatic``, and to the staticfiles view that serves files directly while ``DEBUG`` is true.
Asset URLs themselves come from ``staticfiles_storage.url``, not from the finder.

Staticfiles asks the finder once per referenced asset, so the mapping is held rather than walked again for every lookup.
It is rebuilt when a stem or kind registration changes which filenames count, when the framework settings reload, when the page or component trees the routers report change, and, while ``DEBUG`` is true, when the mtime of any directory of a page tree, of a component root, or of a folder directly in one moves.
That last check is what picks up an asset added at runtime, and it is skipped when ``DEBUG`` is false, where only a reconfiguration moves what the walk finds.
The client runtime bundles are not part of that mapping.
They are app static files of the ``next`` application under ``next/static/next/``, a directory that holds no Python module, so Django's ``AppDirectoriesFinder`` serves them as ``next/next.min.js`` and its chunks.

The project lists the finder in ``STATICFILES_FINDERS`` beside Django's own finders, and the framework never edits that setting.

.. code-block:: python
   :caption: config/settings.py

   STATICFILES_FINDERS = [
       "django.contrib.staticfiles.finders.FileSystemFinder",
       "django.contrib.staticfiles.finders.AppDirectoriesFinder",
       "next.assets.NextStaticFilesFinder",
   ]

``manage.py check`` reports :checkcode:`next.assets.E011` when ``django.contrib.staticfiles`` is installed and no entry is ``NextStaticFilesFinder`` or a subclass of it.
Confirm it is active by running ``manage.py findstatic next/components/notes/pages/note_card.css``.

A project that needs a different mapping subclasses ``NextStaticFilesFinder``, overrides ``find`` or ``list``, and lists the subclass in place of the framework entry.
An overriding ``find`` answers ``[]`` on a miss whatever ``find_all`` says, because ``django.contrib.staticfiles.finders.find`` wraps any other answer in a list and reads a returned ``None`` as one more match, which turns a missing file into a 500 from the staticfiles view rather than a 404.
Staticfiles consults the finders in list order and the first match answers a lookup.

Signals
-------

See :doc:`signals` and :doc:`/content/topics/assets/signals` for the asset signals (``asset_registered``, ``collector_finalized``, ``html_injected``, ``asset_backend_loaded``, ``asset_unresolved``).

See also
--------

.. seealso::

   :doc:`/content/topics/assets/index` for the topic subtree.
   :doc:`/content/internals/asset-pipeline` for the internal flow.
   :doc:`/content/deployment/static-files` for production ``collectstatic`` configuration and the finder setup.
