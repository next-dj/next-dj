.. _internals-page-discovery:

Page discovery
==============

The framework discovers pages from the filesystem, registers them, evaluates context, and composes the final body with the ancestor layout chain.

.. contents::
   :local:
   :depth: 2

Overview
--------

Discovery runs lazily on the first URL access and again whenever the autoreload watcher fires.
The result is a set of Django URL patterns plus the context functions and layout chains attached to each ``page.py``.

Pipeline
--------

.. mermaid::

   flowchart LR
       Walk[Filesystem walk] --> Dispatcher[FilesystemTreeDispatcher]
       Dispatcher --> Pairs["(url_path, page.py) pairs"]
       Pairs --> Manager[Page]
       Manager --> ContextReg[Context registry]
       Manager --> RenderReq[Render request]
       ContextReg --> RenderReq
       RenderReq --> Loaders[Template loaders]
       Loaders --> LayoutCompose[Layout composition]
       LayoutCompose --> InheritedCtx[Inherited page.py context]
       InheritedCtx --> PageCtx[Page @context functions]
       PageCtx --> Processors[Context processors]
       Processors --> Output[Final HTML body]

Modules
-------

``next.pages.loaders``.
   Holds the ``TemplateLoader`` contract, the loaders ``TEMPLATE_LOADERS`` names, the layout walk, and the page module memo.
   Each loader claims a ``page.py`` path through ``can_load`` and produces its body string through ``load_template``.

``next.pages.manager``.
   A package whose ``__init__`` defines the ``Page`` coordinator that loads templates, collects context, composes layouts, renders, and builds the page ``URLPattern``.
   The process-wide singleton is exposed as ``next.pages.page`` and the class as ``next.pages.Page``.
   The package also implements the ``@context`` decorator.
   ``Page`` takes its methods from one mixin per concern, each in its own submodule below.

``next.pages.manager.containment``.
   Holds ``PageContainment``, how a page contains a failure of its callables in the boundary that holds it.

``next.pages.manager.render``.
   Holds ``ContextRender``, how a page builds its render context, plain or inside its page boundaries, and the ``Built`` pair of a context and its start time.

``next.pages.manager.gating``.
   Holds ``PageGating``, how a page with a ``loading.djx`` plans its gates and builds its shell context, its guards first.

``next.pages.manager.bodies``.
   Holds ``PageBodies``, how a page resolves its body, the static source or what ``render()`` returns, and ``BodyResolution``, the verdict the routed views read.

``next.pages.manager.registrations``.
   Holds ``PageRegistrations``, what a ``page.py`` registers on the page manager, its context and its metadata.

``next.pages.manager.templates``.
   Holds ``PageTemplateCache``, the per-page composed source, compiled ``Template``, and layout skeleton layers, each with the mtime snapshot that dates it.
   See `Composed-template cache`_ below for the layers and their staleness rule.

``next.pages.manager.patterns``.
   Builds the ``URLPattern`` the file router mounts a page view under, from the view factory ``next.urls`` passes in, and sizes the page-keyed memos by the pages the patterns mount.

``next.views.pages``.
   Builds the routed views above the pages area, the static one that serves a compiled composed template and the resolving one that runs ``render()`` per request.
   Each carries ``next_page_path`` and stamps the partial ``Vary`` set on the full-page branch.

``next.pages.placeholder``.
   Owns the ``{% template %}`` grammar, the single and the paired ``{% #template %}...{% /template %}`` spellings, and the Django-lexer scan that locates the region in a layout source.
   It also owns the ``{% layout root %}`` marker spelling and the scan that decides whether a layout is a root, and ``opens_html_document``, which tells whether a source writes an ``<html`` tag in text outside a ``{% comment %}``.
   Composition and the layout checks read the same spellings from here, which is why a placeholder inside ``{% verbatim %}`` or ``{% comment %}`` is left alone.

``next.pages.registry``.
   Stores ``PageContextEntry`` records and resolves context for a request.

``next.pages.context``.
   Defines the ``Context`` marker and the context-injection providers.

``next.pages.processors``.
   Discovers and imports the context processor callables listed in each page backend's ``OPTIONS.context_processors`` and in the first ``TEMPLATES`` entry that names ``next.templates.NextTemplates``.
   Processors are applied after all ``@context`` functions finish, so a processor that returns the same key as a context function overrides it.

``next.pages.scan``.
   Walks the routed page tree once per check run and yields the existing ``page.py`` paths, plus the keyed ``serialize=True`` context keys the static reserved-key check reads.

``next.pages.paths``.
   Memoises the path facts of one ``page.py``, its module path, its template path, and its ancestor chain, in a bounded cache the composition lifecycle clears.

``next.pages.metadata``.
   Folds the settings tier and the ``metadata`` dicts and ``@page.metadata`` callables of the ancestor chain into one ``Metadata`` value and resolves it per response, see `Metadata resolution`_ below.
   ``dicts`` holds the input shapes, ``markers`` the frozen values, ``Replace``, and the merge strategy of each field, ``normalize`` the strict normaliser compiled from the ``dicts`` annotations, ``shapes`` the validators it compiles to, ``scope`` the memoised read of the ``METADATA`` scope with its options and the settings tier, ``titles`` the safe title template, ``fold`` the strategy-driven merge, ``chain`` the ancestor walk and its memo, ``registry`` the callable per file, ``resolve`` the request-time stage, ``hreflang`` the translated alternates and their memo, ``ld`` the JSON-LD node base and the breadcrumb list, ``head`` the head parser the tests read, ``backends`` the renderer contract and the configured renderer, and ``nodes`` the ``{% metadata %}`` and ``{% breadcrumbs %}`` nodes.

``next.pages.responses``.
   Reads the ``cache`` and ``headers`` of the chain once per module reload into a ``ResponsePolicy``, decides the CSRF delivery of the render before it runs, and stamps the headers, the cache, and the ``X-Robots-Tag`` on the response, taking a shared cache back to ``private`` when the response turns personal.

``next.pages.errors``.
   Defines the exceptions the area raises.
   ``PageModuleImportError`` is what a broken ``page.py`` raises on the request path, ``PageContextShapeError`` is what a keyless ``@context`` answering a non-mapping raises during the context merge, ``PageContextCycleError`` is what callables reading each other in a circle raise before any of them runs, and the ``PageMetadata*`` errors name a metadata declaration the schema, the title template, or the one-form rule refuses, and a self URL resolved without a request.

``next.pages.ports``.
   Holds ``PageScanImpl``, which binds the page-tree scan to the ``PageScan`` port so discovery reaches the scan without an import that would close the cycle.

``next.pages.checks``.
   Registers the Django system checks for the pages subsystem, listed with their identifiers in :doc:`/content/ref/system-checks`.

``next.discovery``.
   Reports the page roots of each page backend and the components folder name each root carries, which ``next.server.watcher`` turns into the ``(path, glob)`` watch specs the autoreloader consumes.

Groups and intercepts
---------------------

The walk that discovery shares with the router reports a group-free URL trail with each page.
A directory named ``(name)`` is a route group, so its page serves the URL of its parent and its subdirectories route as if they sat in the parent.
A group page with no body source is not routed, yet its declarations still fold into every page below the group, because the context, access, metadata, and layout chains climb file-system ancestors and a group is one of them.
A group has no trail of its own, so a ``page.py`` in a group directory gives no breadcrumb while its other metadata still folds.

An intercept directory, named with a ``(.)``, ``(..)``, or ``(...)`` marker, is walked with its trail seeded to the page it targets and is never routed.
Discovery reports each page under it through ``on_intercept`` as an ``InterceptPage``, and the router imports its module like a routed page.
The layout chain of an intercept page climbs its own file-system ancestors, and its access chain climbs them too and joins the rule of its target.
Its context and metadata follow the line of its target, then the pages from the marked directory down to it.
The ``on_skipped_dir`` callback receives each skipped directory with a ``scope_trail``, the raw file-system trail of the directory that holds it, groups kept.
Component scope reads that trail, so the ``_components`` folder of a group is visible below the group only, and the folder of an intercept directory is visible to the pages inside it.
The folder at the root of the tree stays global.
:doc:`url-router` describes the walk and the intercept table.

Render path
-----------

1. The router loads the page module through the mtime-keyed memo once, while it builds the URL pattern, and the generated view closes over that module.
   A page whose module raised at build time is the exception, and its view re-reads the memo on every request so a fixed file recovers without a restart.
2. The body source produces the page body string.
3. The framework composes the ancestor layout chain, the innermost layout wrapping the page body first and each outer layout wrapping the result.
   Each layout substitutes the wrapped content into ``{% template %}``.
4. ``Page.build_render_context`` assembles the template scope, see `Context resolution`_ below.
5. The composed template string renders against the assembled scope.
6. The asset manager replaces the ``{% collect_styles %}`` and ``{% collect_scripts %}`` placeholder tokens with the rendered tags accumulated by the request-scoped ``AssetCollector``.

When the body source is a ``render`` function that returns an ``HttpResponseBase``, the response is returned verbatim and steps 3 through 6 do not run.

Composed-template cache
-----------------------

``Page`` holds a ``PageTemplateCache`` whose layers short-circuit layout composition.
The ``composed`` and ``compiled`` layers back ``composed_template_for``, read by the canonical full-page render of a page without ``render()``, by the form re-render after a validation failure, by the standalone zone render, and by direct ``Page.render`` calls such as ``next.testing.render_page``.
A page whose body comes from ``render()`` resolves that body per request and caches only the layout chain around it.

``composed``.
   Maps a ``page.py`` path to its already-composed template string.

``compiled``.
   Maps a ``page.py`` path to the compiled Django ``Template`` built from the composed source, carrying an ``Origin`` so a compile error names the page path.
   Writing the source registry drops the compiled entry with it.

``composed_sources``.
   Snapshots the modification time of every file that contributed to the composition, including the page body source and each ancestor ``layout.djx``, and of every directory the layout walk visited.
   The directories are tracked because a ``layout.djx`` that appears or disappears moves no mtime of a file the snapshot already holds.
   Only the directories inside the page tree are tracked, so an unrelated write to a shared parent such as the home directory evicts nothing.
   For a page under nested roots the tracked directories run up to the outermost root, so a ``layout.djx`` created between the two roots evicts the entry.
   Outside ``DEBUG`` the layouts above the tree are held between walks and stat'd again for an edit, so a ``layout.djx`` created above the tree joins the chain after the next reload.
   Under ``DEBUG`` every walk probes those directories again, so a new layout above the tree joins the next composition that an edit inside the tree triggers.
   The directories above the tree stay unwatched, since a write to a shared parent such as the home directory would otherwise evict every entry.
   The watched directories also stop at a root layout, and so do the layout files of the snapshot.
   An edit or a new ``layout.djx`` further out than the root layout therefore evicts nothing, while switching the marker on or off changes the mtime of the layout itself and evicts the entry.

``skeleton``.
   Maps a ``page.py`` path whose body comes from ``render()`` to its layout chain with an empty body slot, filled with the resolved body on each request.
   No dynamic body enters the composed-source registry.
   Its own snapshot lives in ``skeleton_sources``, so an eviction on the composed side never reads as freshness here.

The snapshot is taken on every composition, and only the check reading it is gated on ``DEBUG`` through ``next.utils.template_edits_watched``, read per call so an override takes effect at once and sees the sources of a composition built before it.
The dev watcher deliberately ignores ``.djx``, so under ``DEBUG`` this is the only mechanism that makes a template edit visible without a restart, and with ``DEBUG`` off a warm read performs no stat and holds the composition for the life of the process.

On each cache read ``composed_is_stale`` or ``skeleton_is_stale`` compares the current mtimes against the snapshot.
A change to any contributing path evicts the entry, the composition step rebuilds the template string, and the new snapshot is stored.
A tracked path that no longer stats counts as a change, so a deleted ``layout.djx`` evicts the entry exactly like an edited one.

A filesystem stamps mtimes from a coarse clock, so a write landing in the tick a snapshot shares leaves the mtime it recorded unchanged.
The snapshot therefore never trusts a recent mtime, the way Git treats a racily clean index entry, through ``next.stamps.snapshot``.
An mtime within ``RACY_MTIME_WINDOW_NS``, ten milliseconds, of the moment it is read is recorded as a token, a unique negative number drawn per read that no stat and no other snapshot ever equals.
A cache holding such a snapshot compares through ``next.stamps.fresh``, which reads the current mtime raw, so a token never passes and two unsettled reads never pass as equal.
The composed and skeleton snapshots, the layout stamps of an asset plan, and the layouts held above a page tree all compare this way.
The next read finds the entry stale and composes again, and once the sources age past the window the new snapshot holds their real mtimes.
A ``layout.djx`` created in the same tick as the snapshot thus reaches the next request, and the check on a warm read stays one ``stat`` per tracked path.

The memos keyed by the mtime of a single file store the same stamp, taken before the read, and serve an entry only when it equals the raw mtime of the current stat.
The layout texts, the layout root scans, and the page module memo work this way, and an ancestor chain holding a token is never revalidated.
An unsettled entry is read, lexed, or executed again on every call and stored again, until its mtime ages past the window and the stored stamp is the mtime itself.
A ``page.py`` still in that window also compiles from its source, bypassing ``__pycache__``, since a same-size rewrite in one tick keeps both fields a ``.pyc`` is validated by.
A layout rewritten as a root in the tick of its last read therefore cuts the chain on the next request, and a warm hit costs one ``stat`` and no clock read.

``Page.clear_template_caches`` drops all of them in one call.
A rewrite whose mtime is set back to a settled value stays invisible to these memos, which is why ``next.testing.reset_framework`` calls it between renders of a file rewritten in place.
The same call runs ``forget_layout_texts``, which drops the memos that ``layout_chain`` and composition share.
They keep the source of each layout and the answer to whether it is a root, under the mtime of the file.
A layout is therefore read and lexed once for the root check, the composition, and the snapshot, until its mtime moves.

Layout composition
------------------

The framework reads each ancestor ``layout.djx`` from disk and replaces its ``{% template %}`` region with the wrapped content.
Django's own lexer locates that region, so a placeholder written inside ``{% verbatim %}`` or ``{% comment %}`` is text the composition leaves alone.
The innermost layout wraps the page body, the outermost layout wraps everything.
The chain comes from ``layout_chain``, which ends after the first layout that opens with the ``{% layout root %}`` marker, so a root layout is the outermost wrapper of its pages.
``layout_chain(file_path, cut=False)`` returns the whole ancestry instead, and ``resolved=True`` tells it no symlink sits on the path.
The layout checks read the cut chain, so they judge only the layouts some page renders, see :doc:`/content/ref/system-checks`.
A layout source is decoded as UTF-8 with an optional byte order mark, which is dropped, so a layout saved by an editor that writes one still opens with its marker.
Composition is string substitution, not Django template inheritance, so no page needs an explicit ``{% extends %}``.

The user-facing rules for layout discovery, the placeholder contract, and the context a segment ``page.py`` passes down live in :doc:`/content/topics/layouts`.

Body source priority
--------------------

``PageBodies.resolve_page_body`` in ``next.pages.manager.bodies`` picks the highest priority body source, a ``render()`` first and otherwise the static body that ``PageBodies._load_static_body`` reads from the ``template`` attribute or the first loader that claims the page.
See :doc:`/content/topics/pages` for the full priority order and the :checkcode:`next.pages.W003` conflict warning.

Context resolution
------------------

``Page.build_render_context`` assembles the template scope in this order.

1. URL kwargs from the matched route are seeded into the context dict.
   They travel the render pipeline as one ``url_kwargs`` mapping beside the framework arguments, so no route name collides with ``file_path``, ``dep_cache`` or ``reads``.
2. ``PageContextRegistry.collect_context`` runs in the sub-steps below.

   a. Inherited context.
      Every ``@context(..., inherit_context=True)`` callable registered in an ancestor ``page.py``, bounded at 64 levels, the outermost file first and each file in the order of ``file_order`` of ``next.deps.order``.
      Each resolves against the values its own file gives and the ones the outer files published, and the page's own file is left out of this pass.
      A key an outer file owns skips the nearer callable unless it is a guard step, or a guard step, a ``DObject`` row, or a running callable of its file reads it, and its value then stays in its file.
   b. Page-level context.
      The ``@context`` callables declared in the current ``page.py``, its inheritable ones first as one block and once, then the others, each block ordered by what its callables read, evaluated after inherited values are in place so the page can shadow any inherited key.
      :ref:`topics-context-file-order` states the rule, and :checkcode:`next.pages.E063` and :checkcode:`next.pages.W034` report the reads no order can serve.

   A ``reads=`` that names keys runs only the callables those keys need in both sub-steps, the order unchanged, and a render of zones passes the keys its zones read, see :ref:`topics-context-zone-render`.

3. Context processors merge ``OPTIONS.context_processors`` from each page backend entry with ``OPTIONS.context_processors`` from the **first** ``TEMPLATES`` entry that names ``next.templates.NextTemplates``.
   The page backend paths are concatenated ahead of the Django paths.
   Deduplication by dotted path keeps the first occurrence, so a path shared by both sources runs once with the page backend taking precedence.
   Each surviving processor returns a dict that updates the merged scope, so a later processor overrides an earlier key on a collision.
4. Component-level context functions run on demand as each ``{% component %}`` tag is evaluated during rendering.

The dependency resolver shares one cache between the inherited and page-level sub-steps of a single ``collect_context`` call, so a value resolved at an ancestor is not recomputed for the page.
On a regular GET that cache does not extend to components, and each component render starts its own cache.
A cache that spans the page and its components exists on a render after a form action, where the visit of the page carries a cache of its own and each component reads a copy.
Within one page view a single cache serves ``render()`` when the page has one, the context build, and the metadata thunk, and it is never stored on the request, so a ``Depends`` value resolves once across them.

The canonical description is in :doc:`/content/topics/context`.
This page focuses on which module performs each step.

Metadata resolution
-------------------

The render context carries a ``MetadataThunk`` under a reserved key, which ``{% metadata %}`` and ``{% breadcrumbs %}`` read, and the metadata runs in stages, chain, fold, resolve, and render.
The chain reads the ``page.py`` modules this page loads, through the same ``AncestorStamps`` the context and the response policy use, so an edit to one ``page.py`` rebuilds only the chains that pass through it.
:doc:`seo-pipeline` covers the stages, their memos, and the renderer.

Extension points
----------------

- Register a new template loader in ``NEXT_FRAMEWORK["TEMPLATE_LOADERS"]``.
- Subscribe to ``page_rendered`` to observe every render, and to ``template_loaded`` to observe every composed template written to the registry.
- Add a context processor for global template variables.
- Name a ``MetadataRenderer`` subclass in ``NEXT_FRAMEWORK["METADATA"]["RENDERER"]`` to change the head markup ``{% metadata %}`` writes.

``Page`` is not an extension point.
``next.pages.manager`` builds the ``page`` singleton at import time and no settings key swaps the class, so a subclass has no registration path and nothing would route requests through it.

See also
--------

.. seealso::

   :doc:`/content/topics/pages` for the topic guide.
   :doc:`/content/topics/layouts` for layout composition.
   :doc:`request-lifecycle` for the surrounding request pipeline.
