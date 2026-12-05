.. _ref-static:

Static reference
================

Module summary
--------------

``next.static`` exposes the asset discovery, the request-scoped collector, and the configured static backends.
It also exposes the kind, stem, and placeholder registries, the ``next.min.js`` script builder, the two staticfiles finders, and the JS context serializer.
``default_stems`` is the process-wide ``StemRegistry`` instance that discovery reads the co-located file names from, and a project registers a stem of its own on it, see :doc:`/content/howto/add-a-custom-stem`.
It also re-exports the dedup strategies ``DedupStrategy``, ``UrlDedup``, ``HashContentDedup``, and ``IdentityDedup`` and the JS context policies ``JsContextPolicy``, ``FirstWinsPolicy``, ``LastWinsPolicy``, ``RaiseOnConflictPolicy``, and ``DeepMergePolicy``, see :doc:`/content/topics/static-assets/deduplication` and :doc:`/content/topics/static-assets/js-context`.
``next.static.runtime`` holds the script builder and the init payload keys, and ``next.static.nonce`` the CSP nonce every tag carries.
``static_name`` covers the reference shape rule, and ``StaticAssetNotFoundError`` and ``StaticAssetTraversalError`` name the two references the pipeline refuses, see :doc:`/content/topics/static-assets/name-resolution`.

Public API
----------

Collector
~~~~~~~~~

.. automodule:: next.static.collector
   :members:

Discovery
~~~~~~~~~

.. automodule:: next.static.discovery
   :members:

Backends
~~~~~~~~

Every renderer takes the URL and the ``request`` and ``nonce`` keywords, ``(self, url, *, request=None, nonce=None)``, and writes the nonce onto the tag it returns whenever one is set.
A registered kind whose renderer on the rendering backend lacks ``request`` fails every page that holds such an asset, and one that lacks ``nonce`` fails every page that carries a nonce.
:checkcode:`next.static.E009` reports both before the first render.

.. automodule:: next.static.backends
   :members:

Assets
~~~~~~

.. automodule:: next.static.assets
   :members:

``static_name`` is what the default backend resolves through, and it is exported so a custom backend reads a reference the way core does.
It returns the normalised name a reference holds, ``None`` for a reference that is already a URL, and raises ``StaticAssetTraversalError`` for a name that climbs above the staticfiles root.
``default_kinds`` is the ``KindRegistry`` every backend reads, so ``default_kinds.register`` in ``AppConfig.ready`` adds an asset kind, and ``default_placeholders`` is the ``PlaceholderRegistry`` of the slots a page renders its assets into.

Errors
~~~~~~

.. automodule:: next.static.errors
   :members:

``StaticAssetNotFoundError`` subclasses ``RuntimeError``, and both ``register_file`` and ``resolve_url`` raise it, so a co-located file and an authored name fail on the same terms.
``StaticAssetTraversalError`` subclasses Django's ``SuspiciousFileOperation``, itself a :exc:`~django.core.exceptions.SuspiciousOperation`, so a reference leaving the static tree answers HTTP 400 instead of rendering a URL outside it.

Manager
~~~~~~~

.. automodule:: next.static.manager
   :members:

``default_manager`` is the process-wide static manager handle exported from ``next.static``.
It builds its wrapped ``StaticManager`` lazily on first access.
``reset_default_manager`` drops that wrapped instance so the next access rebuilds it, which keeps the manager consistent when ``NEXT_FRAMEWORK`` changes under ``override_settings``.
``get_static_manager`` returns the live ``StaticManager`` instance behind the lazy ``default_manager`` handle, and ``next.testing.patching`` uses it to patch a backend directly in tests.
``collect_component_assets`` is the entry point that folds a component's co-located assets into a caller-supplied collector, and a component call and ``next.forms.widgets`` both reach it through the ``StaticAssets`` port.

Ports
~~~~~

.. automodule:: next.static.ports
   :members:

``StaticAssetsImpl`` binds the collector, the page and component discovery, and the injection entry points to the ``StaticAssets`` port of :doc:`ports`.
Every method reads the manager when it is called, so a render path that holds the port sees whatever the current settings built, and ``AppConfig.ready`` composes the binding once.

Injection
~~~~~~~~~

.. automodule:: next.static.inject
   :members:

``StaticManager.inject`` delegates to a ``PlaceholderInjector`` bound to the manager, which reads the active backend, the URL rewrite, and the script builder through it.
The injector runs the page script providers of ``next.ports.page_scripts`` in rank order, so the release, the realtime offer, the stream flag, the client router and the third-party scripts reach a page without the static area naming any of them, see :doc:`ports`.
``InjectionProvider.listed_chunks`` takes the optional chunks a render switches on, ``dev`` under ``DEBUG`` and whatever a provider lists, such as ``ws``.

Runtime
~~~~~~~

See :doc:`/content/topics/static-assets/js-context` for the runtime script options and the ``NEXT_JS_OPTIONS`` keys.
Every builder method takes a ``nonce`` keyword, and the three templates take ``{nonce_attr}`` beside ``{url}`` or ``{payload}``.

.. automodule:: next.static.runtime
   :members:
   :exclude-members: csrf_payload_for

The reserved init payload keys and the lazy chunks are described in :doc:`/content/topics/static-assets/js-context`.

The CSRF payload and the header name are built by ``next.csrf``, see :doc:`csrf`.
See :doc:`/content/topics/static-assets/js-context` for the ownership rule and the :checkcode:`next.static.W005` check that reports a collision.

Nonce
~~~~~

``resolve_nonce(request)`` answers the nonce of one render, read once per request while ``CSP_NONCE`` is ``True``.
``nonce_minted(request)`` answers whether a nonce was minted for the request, by a framework tag or by a template reading it, and the page response is made private once it is, so no shared cache keeps it.
``nonce_minted`` and ``CSP_NONCE_ATTR`` live in ``next.csrf`` beside the other request-scoped render flags, and ``next.static.nonce`` re-exports them, see :doc:`csrf`.
``resolve_nonce`` keeps its answer on the request through ``memoised_nonce`` and ``memoise_nonce`` of ``next.csrf``, so the nonce is resolved once per request.
``request_nonce`` reads django-csp's ``request.csp_nonce`` or Django's own ``get_nonce``, and ``nonce_active()`` answers whether ``CSP_NONCE`` is on and one of the two middlewares, or a subclass of one, is installed.
The injector hands the nonce to the script builder and to every backend renderer as the ``nonce`` keyword, see :doc:`/content/security/csp-and-nonce`.

.. automodule:: next.static.nonce
   :members:

JS context serializer
~~~~~~~~~~~~~~~~~~~~~

.. automodule:: next.static.serializers
   :members:

Defaults
~~~~~~~~

.. automodule:: next.static.defaults
   :members:

Staticfiles finders
~~~~~~~~~~~~~~~~~~~

.. automodule:: next.static.finders
   :members:

``NextStaticFilesFinder`` is the Django staticfiles finder for co-located assets.
It maps assets such as ``template.css``, ``layout.js``, ``component.css``, and any registered stems to their source files under the ``next/`` staticfiles namespace.
The ``layout`` and ``template`` files of a page tree are named after the key of the tree, see :ref:`topics-static-name-resolution-colocated`.
Discovery on a request takes its layouts from the cut ``layout_chain`` of the page, while the finder walks every ``layout.djx`` under the roots, so a layout above every root serves no asset on either side, which :checkcode:`next.static.W015` reports.
For page-tree assets the finder visits paths sorted, keeps the first file when two share a name, and logs a warning for the other, while a component collision keeps one file silently.
``scan_page_tree_assets`` returns that mapping as a ``PageTreeScan``, and ``manage.py check`` reads it for :checkcode:`next.static.E010`.
It surfaces every such asset to ``collectstatic`` for production output, to ``manage.py findstatic``, and to the staticfiles view that serves files directly while ``DEBUG`` is true.
Asset URLs themselves come from ``staticfiles_storage.url``, not from the finder.

Staticfiles asks the finder once per referenced asset, so the mapping is held rather than walked again for every lookup.
It is rebuilt when a stem or kind registration changes which filenames count, when the page or component trees the routers report change, and, while ``DEBUG`` is true, when the mtime of any directory inside those trees moves.
That last check is what picks up an asset added at runtime, and it is skipped when ``DEBUG`` is false, where only a reconfiguration moves what the walk finds.
The ``next.min.js``, ``next.scripts.min.js``, ``next.stream.min.js``, ``next.ws.min.js``, ``next.csrf.min.js``, ``next.poll.min.js``, and ``next.dev.min.js`` bundles and their sourcemaps sit outside that held mapping and are read from disk on each lookup, one stat for a find and one read of their folder for a listing, so a checkout that builds the runtime while the server runs serves it without a restart.

``NextAppDirectoriesFinder`` replaces Django's ``AppDirectoriesFinder`` in the same list.
The framework ships its runtime bundle inside ``next/static``, which is also the ``next.static`` Python package, so the stock finder treats every framework module as an app static file and ``collectstatic`` copies them into ``STATIC_ROOT``.
The subclass drops the framework app from the scan, and ``NextStaticFilesFinder`` serves ``next/next.min.js``, ``next/next.scripts.min.js``, ``next/next.stream.min.js``, ``next/next.ws.min.js``, ``next/next.csrf.min.js``, ``next/next.poll.min.js``, ``next/next.dev.min.js``, and their sourcemaps instead.
A project with its own app-directories finder subclasses ``NextAppDirectoriesFinder`` rather than Django's class, and ``manage.py check`` refuses one that does not as :checkcode:`next.static.E004`.

The finder is appended to ``STATICFILES_FINDERS`` automatically by ``NextFrameworkConfig.ready`` through ``next.apps.staticfiles.install``.
The install step is idempotent and skips the entry when it is already present.
You do not need to list it in ``STATICFILES_FINDERS`` yourself.
The dotted path is ``next.static.NextStaticFilesFinder``.
Confirm it is active by running ``manage.py findstatic next/components/note_card.css``.

Replacing the finder means adding one rather than swapping one out.
``next.apps.staticfiles.install`` appends the framework entry whenever it is absent, and its ``setting_changed`` receiver appends it again after an override rewrites the list, so the shipped finder cannot be configured away.
A project that needs a different mapping subclasses ``NextStaticFilesFinder``, overrides ``find`` or ``list``, and lists the subclass in ``STATICFILES_FINDERS`` ahead of the framework entry.
An overriding ``find`` answers ``[]`` on a miss whatever ``find_all`` says, because ``django.contrib.staticfiles.finders.find`` wraps any other answer in a list and reads a returned ``None`` as one more match, which turns a missing file into a 500 from the staticfiles view rather than a 404.
Staticfiles consults the finders in list order and the first match answers a lookup, so the subclass decides every path it claims while ``collectstatic`` still collects from both.

Signals
-------

See :doc:`signals` and :doc:`/content/topics/static-assets/signals` for the static signals (``asset_registered``, ``collector_finalized``, ``html_injected``, ``static_backend_loaded``).

See also
--------

.. seealso::

   :doc:`/content/topics/static-assets/index` for the topic subtree.
   :doc:`/content/internals/static-pipeline` for the internal flow.
   :doc:`/content/deployment/static-files` for production ``collectstatic`` configuration and the finder setup.
