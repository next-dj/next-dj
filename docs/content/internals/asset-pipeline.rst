.. _internals-asset-pipeline:

Asset pipeline
==============

The asset subsystem discovers assets, collects them per request, deduplicates them, and emits the final HTML through the configured backend.

.. contents::
   :local:
   :depth: 2

Overview
--------

The asset pipeline runs per request and reuses the asset plans described below.
``AssetDiscovery`` walks the page and component trees, builds ``CollectedAsset`` records, and feeds them to the request ``AssetCollector``.
The walk itself happens once per page and once per component, and later renders reuse what it found on disk.

Asset plans
-----------

An asset plan is what ``AssetDiscovery`` remembers about one page path or one component.
It holds the co-located files the walk found, the assets built from the ``styles`` and ``scripts`` lists of the owning module, and the directories the walk read.
A plan caches what the walk read off the disk plus the URLs those module lists resolved to.
The whole mechanism is gated by ``ASSET_DISCOVERY_CACHE``, which defaults to true, and a process that sets it false rebuilds a plan on every render instead of caching one.

The stem probes, the layout walk, and the module import happen once, and every file the plan holds still goes to ``register_file`` on every render, so a backend free to resolve the same file to a different URL per request is asked every time.
The default backend answers those calls from its own ``(logical_name, suffix)`` memo.
The repeat therefore costs it a dictionary lookup, and its answer changes when ``AssetManager.reload`` builds a new backend or when a ``STATIC_ROOT``, ``STATIC_URL``, or ``STORAGES`` change drops the memo through ``forget_urls``.
A module-list entry is resolved once instead, when the plan is built.
The backend answers a co-located file and an authored reference from one memo, keyed apart so a logical name and a reference cannot collide.

The page plan is keyed by the page file path.
The component plan is keyed by the component's ``template_path``, ``module_path``, and ``name``, which is what identifies the component the plan was built for, so a rescan that produces an equal ``ComponentInfo`` reuses the entry and a renamed or moved component gets its own.
A simple component owns no folder and reaches no plan at all, which keeps the entries the cache holds to the components that read the disk.
Both caches are bounded and evict the oldest entry once full, because the working set of a project sits far below the bound and a warm render answers from them without writing anything.

The events below invalidate a plan.

- A settings reload drops the whole asset manager, and the discovery instance with its plans goes with it.
- An ``INSTALLED_APPS`` change moves which page trees the routers report, so ``AssetManager.forget_page_roots`` drops the cached roots and the discovery built from them.
- A registration in the stem, kind, or placeholder registry changes which filenames count as an asset without moving any file, so every plan carries the generation of those registries and is rebuilt when it no longer matches.
  This check runs whatever ``DEBUG`` is set to, because it costs one integer read per registry and no syscall.
- A ``STATIC_ROOT``, ``STATIC_URL``, or ``STORAGES`` change calls ``AssetManager.forget_backend_urls``, which drops the discovery instance outright alongside the script builder and the memo of every configured backend, so no plan survives holding a URL read through the old storage.
- Under ``DEBUG`` each render re-stats the directories the plan was read from and rebuilds when one of them has moved, appeared, or gone away.
  The mtimes are read in nanoseconds and compared for inequality, so a directory restored from an archive with an older timestamp counts as changed too, and one that does not stat at all is recorded as absent rather than as a timestamp.
  A directory whose mtime lies within ten milliseconds of the moment the plan reads it is recorded as unsettled, because a file created in the same filesystem tick moves no mtime, so the next render rebuilds the plan instead of trusting it.
  For a page those directories are the whole walk from the page directory up to its outermost page root, not only the ones that already hold a ``layout.djx``, so a layout added in between is visible on the next request.
  Above the outermost root only the directories of the layouts in the chain are watched, a ``DIRS`` root layout included, so a ``layout.css`` added beside a shared layout reaches the page without a restart.
  The plan also holds the mtime of every layout file in the cut ``layout_chain`` of the page, so switching a ``{% layout root %}`` marker on or off evicts it.
  For a component they are the component folder and the folder holding its module.

The registry generation and the ``DEBUG`` re-stat are a comparison the plan itself carries, and the others discard the discovery instance with every plan in it, so the next render builds a fresh one.
A backend that rejects a file needs no invalidation, because the next render offers the file to it again, the warning repeats, and a fixed backend takes effect at once.
Outside ``DEBUG`` a warm render issues no ``stat`` call at all, because a production process does not mutate co-located files under a running server.
The ``asset_registered`` signal follows the collector rather than the render, so a component mounted several times on one page announces each of its assets once.

Discovery and injection
-----------------------

.. mermaid::

   flowchart LR
       subgraph Request["Request"]
           Walk["Filesystem walk"] --> StemMatch["Match stem and extension"]
           StemMatch --> Discovery["AssetDiscovery"]
           Discovery --> Collector["AssetCollector"]
       end
       Collector --> Dedup["Dedup strategy"]
       Dedup --> Backend["StaticFilesBackend"]
       Backend --> Tags["Render link or script tags"]
       Tags --> HTML["Final HTML"]

Collector slots
---------------

The collector keeps assets in named slots, one per registered slot, each backed by a placeholder token in templates.
Each slot matches the ``collector slot`` term in :doc:`/content/misc/glossary`.

.. mermaid::

   flowchart TB
       Trigger["Layout, page, or component renders"] --> Route["Route to slot named by KindRegistry.slot(kind)"]
       Route --> Slot["Slot, for example styles or scripts"]
       Slot --> Finalize["collector_finalized"]
       Finalize --> Emit["collect tag for each slot"]
       Emit --> Injected["html_injected"]

Runtime script injection
------------------------

Under the ``AUTO`` script injection policy the injector wraps the rendered page with the ``next.min.js`` runtime through ``NextScriptBuilder``.
The builder owns the markup of every fragment, while the bundle URL comes from ``backend.asset_url``, so a request-aware backend moves the runtime the same way it moves a co-located asset.

.. mermaid::

   flowchart LR
       JsContext["JS context values"] --> Builder["NextScriptBuilder"]
       Builder --> Preload["Preload hint before </head>"]
       Builder --> Runtime["next.min.js script tag"]
       Builder --> Init["Inline Next._init payload"]
       Preload --> Wrapped["Wrapped HTML"]
       Runtime --> Wrapped
       Init --> Wrapped

See :doc:`/content/topics/assets/js-context` for the ``ScriptInjectionPolicy`` values, the injected fragments, and the ``NEXT_JS_OPTIONS`` keys.

Modules
-------

``next.assets.discovery``.
   ``AssetDiscovery`` walks the filesystem and produces ``CollectedAsset`` records.
   Hosts ``StemRegistry`` plus the ``default_stems`` instance and reads the ``default_kinds`` registry from ``next.assets.assets``.
   ``next.assets`` re-exports ``default_stems``, so code that registers a stem imports it from the package.

``next.assets.assets``.
   The ``CollectedAsset`` frozen dataclass and ``KindRegistry`` plus the ``default_kinds`` instance.
   Also holds ``static_name``, the reading of a reference the default backend resolves through, and the helper that stamps the version parameter.

``next.assets.errors``.
   ``AssetNotFoundError``, raised by both asset doors when staticfiles cannot resolve what the project named, and ``AssetTraversalError``, raised for a reference that climbs above the staticfiles root.

``next.assets.collector``.
   ``AssetCollector`` plus the dedup strategies ``UrlDedup``, ``HashContentDedup``, ``IdentityDedup`` and the JS context policies.
   Also holds ``PlaceholderSlot``, ``PlaceholderRegistry``, and the ``default_placeholders`` instance.
   ``next.assets`` re-exports the strategies and the policies.

``next.assets.backends``.
   ``AssetBackend`` abstract base class plus the bundled ``StaticFilesBackend``.
   Instances come from ``load_backends``, the shared loader every backend family uses.

``next.assets.manager``.
   ``AssetManager`` orchestrates discovery and the per-request collector lifecycle.
   Its ``asset_url`` is the single funnel every rendered URL passes, so the configured ``ASSET_VERSION`` is stamped there, after the backend hook has shaped the URL.

``next.seeding``.
   ``seed_collector`` hydrates one collector from the render context and binds it back under ``COLLECTOR_KEY``, and it sits at the root of the package because the page render reaches this area through a port rather than an import.
   The module holds the shared render-context keys and the ``RenderFrame`` that seeds them as well, so the collector travels with the other ambient values of a render.

``next.assets.inject``.
   ``PlaceholderInjector`` renders what a collector holds into the placeholder tokens of a finished page, and the manager delegates its ``inject`` to one.
   It runs every page script provider of ``next.ports.page_scripts`` in rank order and merges what each shares, the head tags placed at ``{% collect_head %}`` or before ``</head>``, the request entries after ``$csrf`` and ``$dev``, the shared entries after ``$chunks``, the needed bundles, the optional chunks, the enclosures, the stylesheet marks, and the passes over the finished HTML.
   The providers that apply are read once per provider list and settings load, and the shared entries are escaped once per value, so a request pays only for the shares it asks for.
   The injector names no feature, so with no provider registered a page still renders its runtime, the context, ``$csrf`` and ``$chunks``, and ``tests/assets/test_bare.py`` holds that in an interpreter that never loads a feature area.

``next.assets.runtime``.
   ``NextScriptBuilder`` and ``ScriptInjectionPolicy`` for the ``Next`` runtime script, and the reserved init payload keys.

``next.assets.nonce``.
   ``resolve_nonce`` reads the CSP nonce of a render once while ``CSP_NONCE`` is on, and marks the render personal when a nonce was minted.
   The injector resolves it on the first tag it writes and hands it to the script builder and to every backend renderer as the ``nonce`` keyword, so a render that writes no tag mints no nonce and stays shareable.

``next.serializers``.
   ``JsonSerializer`` protocol plus ``DjangoJsonSerializer`` and ``PydanticJsonSerializer``, at the root of the package because the partial and realtime areas write through it too.
   The collector encodes every context value through ``encode`` with the serializer of its key, or the one ``JSON_SERIALIZER`` names.
   The injector writes the framework keys and the ``entries`` of the providers through ``BUILTIN``, which no setting replaces.

``next.assets.finders``.
   ``NextStaticFilesFinder`` exposes co-located page and component assets to Django staticfiles, so ``collectstatic`` copies them into ``STATIC_ROOT``.
   The finder enumerates page-tree and component files through ``scan_colocated_assets``, which visits sorted paths and resolves each name through the same ``PathResolver`` as discovery, with the key of the deepest page root containing the file, and returns the mapping with its collisions as a ``ColocatedScan``.
   The routers hand the resolver ``(root, key)`` pairs through ``next.discovery.get_page_root_keys_for_watch``, and a root with no key names nothing.
   The finder holds the mapping it discovered and rebuilds it when the stem or kind registry moves, when the framework settings reload, when the reported page or component trees change, or, while ``DEBUG`` is true, when the mtime of any directory of a page tree, of a component root, or of a folder directly in one moves.
   A directory scanned in the tick of its own mtime is held as unsettled, so the next lookup walks the trees again.
   :ref:`ref-assets` covers the finder from the user side, and :doc:`/content/deployment/static-files` the ``collectstatic`` setup.

``next.assets.defaults``.
   ``register_defaults`` registers the built in ``css``, ``js``, and ``module`` kinds and the ``head``, ``styles``, and ``scripts`` slots.

Asset kinds
-----------

Each kind maps an extension to a placeholder slot and a backend renderer method.
The renderer name is a plain string the injector looks up with ``getattr`` on the active asset backend per asset, so a backend supplies a renderer by exposing a method of that name.
:doc:`/content/topics/assets/asset-kinds` lists the bundled kinds and their renderer methods.

Dedup
-----

The collector holds one dedup strategy for the request.
The strategy is selected by the dotted path under the ``DEDUP_STRATEGY`` key of the first asset backend ``OPTIONS``, instantiated once per request, defaulting to ``UrlDedup`` when the key is absent.
One render holds one collector, so it holds one strategy and one JS context policy, and the first entry of ``ASSET_BACKENDS`` selects both for the whole pipeline.
``AssetManager.default_backend`` is the first entry, and it is the only one the render path uses.
A later entry is built and receives ``asset_backend_loaded`` and ``forget_urls``, and renders nothing.
:doc:`/content/topics/assets/deduplication` covers the bundled strategies and the custom-strategy protocol.

Signals
-------

The pipeline fires the signals below.

- ``asset_registered`` fires once per co-located file the collector accepts from a backend registration.
  Module-level ``styles`` and ``scripts`` lists, every ``{% use_style %}`` and ``{% use_script %}`` form, void or block, and the ``{% use_module %}`` tag call ``collector.add`` directly and do not emit it.
  Those paths still resolve their reference through the backend first, so the collector holds a public URL whichever door an asset came through.
- ``collector_finalized`` once per request, after the page passes of ``inject`` and before any slot is rendered.
  Nothing freezes the collector, so a receiver that calls ``add`` still reaches the rendered output.
- ``html_injected`` once per request after the manager replaces the placeholder slots.
- ``asset_backend_loaded`` once per backend instance when the manager builds it, including the staticfiles backend it seeds when no entry survives.
- ``asset_unresolved`` while a receiver is connected, when discovery drops an asset whose registration or module-list resolution raised ``OSError`` or ``ValueError``, and when ``NextStaticFilesFinder`` misses a ``next/`` path.

A standalone zone render runs the same discovery but ships the collected assets in the patch envelope, so ``collector_finalized`` and ``html_injected`` fire only on full-page renders.

Extension points
----------------

- Subclass ``StaticFilesBackend`` to change the rendered output, keeping each renderer's ``request`` and ``nonce`` keywords, which ``manage.py check`` verifies.
- Override ``AssetBackend.resolve_url`` to look an authored reference up somewhere other than Django staticfiles, and keep core's reading of a reference with ``next.assets.static_name``.
- Override ``AssetBackend.forget_urls`` when a backend memoises resolved URLs somewhere other than the base memo, and the manager drives it over every configured backend whenever ``STATIC_ROOT``, ``STATIC_URL``, or ``STORAGES`` changes.
- Implement the ``DedupStrategy`` protocol and point ``DEDUP_STRATEGY`` at it.
- Call ``default_kinds.register`` in ``AppConfig.ready`` to recognise a new extension.
- Call ``default_stems.register`` in ``AppConfig.ready`` to recognise a new filename.
- Subscribe to ``collector_finalized`` to inspect the collected set.

See also
--------

.. seealso::

   :doc:`/content/topics/assets/index` for the topic subtree.
   :doc:`request-lifecycle` for where the pipeline runs.
