.. _topics-assets-overview:

Assets overview
===============

A page receives the CSS and JS of the pages, layouts, and components it renders and nothing else, with no bundler in the build.
The asset pipeline finds those files next to their owners, deduplicates them across the request, and injects link and script tags into placeholder slots inside the layout.

The Notes tutorial shows one stylesheet on its way to the browser.

- The file sits at ``notes/pages/_components/note_card/component.css``.
- It is served at ``/static/next/components/notes/pages/note_card.css``, a logical name built from the page tree and the component rather than from the file name.
- The ``{% collect_styles %}`` tag in the ``<head>`` of the root layout prints its ``<link>`` when ``note_card`` renders.

.. contents::
   :local:
   :depth: 2

How a project uses it
---------------------

A project uses the pipeline in the steps below.

#. A ``component.css`` goes beside ``component.djx`` in a component folder, and a ``template.css`` or ``layout.css`` beside a page or a layout.
#. The root layout places ``{% collect_styles %}`` in its ``<head>`` and ``{% collect_scripts %}`` at the end of its ``<body>``.
#. Each slot receives one tag per file whose owner rendered, however many times the owner rendered.
#. A third-party bundle or a site-wide sheet joins by its staticfiles name through ``{% use_style %}`` or ``{% use_script %}``.
#. ``collectstatic`` publishes the co-located files under ``next/`` through ``NextStaticFilesFinder``.

:doc:`co-located-files` covers the file names, :doc:`template-tags` the tags, and :doc:`/content/deployment/static-files` the production build.

Why co-located, and what it costs
---------------------------------

The file that styles a component lives in the component folder, so deleting the folder deletes its styles and no layout keeps a ``<link>`` to a file nothing renders.
The rejected alternative is a bundler build that emits a manifest of entry points.
A bundle carries the CSS of every component its entry might render, needs a JavaScript toolchain in every build, and keeps a second list of what a page loads beside the templates.

Co-location pays elsewhere.
Each file is a request of its own with no concatenation, minification, or transpilation, and the cascade follows the loading order of the owners described in :doc:`co-located-files`.
Class names stay global, so two components that both style ``.title`` collide.
A project that needs a build step keeps it, see :doc:`/content/howto/use-a-compiled-stylesheet` and :doc:`/content/howto/build-a-custom-asset-backend`.

The pipeline
------------

The parts below make up the pipeline.

Discovery.
   ``AssetDiscovery`` produces ``CollectedAsset`` records from files matching a registered stem and kind, and :ref:`ref-assets` lists their fields.

Collector.
   ``AssetCollector`` accumulates and deduplicates the assets touched by the current render.

Backend.
   An ``AssetBackend`` resolves on-disk paths and authored references into URLs and renders the tags.
   ``StaticFilesBackend`` is the bundled one.

Placeholder slots and template tags.
   ``{% collect_styles %}`` and ``{% collect_scripts %}`` mark the slots the asset manager fills after the page renders.

Asset kinds
-----------

A kind binds a file extension to a placeholder slot and a backend renderer method.
The framework registers the placeholder slots ``head``, ``styles``, and ``scripts`` and the built-in asset kinds at startup through ``register_defaults``.
The built-in kinds are ``css``, ``js``, and ``module``, see :doc:`asset-kinds` for the extension, slot, and renderer of each.

The kind registry is ``next.assets.default_kinds``.
Projects register additional kinds through ``default_kinds.register``.

A single asset from disk to HTML
--------------------------------

A file named ``component.css`` next to ``component.djx`` reaches the browser in one pass.
Discovery records it as a ``css`` ``CollectedAsset`` because ``component`` is a registered stem and ``.css`` is the ``css`` kind extension.
A render that uses the component adds the asset to the collector, which deduplicates it.
After the page renders, the asset manager replaces the ``styles`` slot token emitted by ``{% collect_styles %}`` with the link tags produced by ``render_link_tag`` on the active backend.
``register_file`` resolves the on-disk path to a public URL through Django staticfiles during discovery, so manifest hashing and CDN settings apply to the URL that ``render_link_tag`` formats into the tag.

An asset named in a template tag or in a module-level list takes the second door into the same pipeline, where ``resolve_url`` stands in for ``register_file`` and everything after it is shared, see :doc:`name-resolution`.

The same flow applies to ``component.js`` (kind ``js``, classic script) and ``component.mjs`` (kind ``module``, ECMAScript module), which both land in the ``scripts`` slot emitted by ``{% collect_scripts %}``.
The extension picks the kind, so a file named ``component.js`` never renders through ``render_module_tag``.
:doc:`/content/internals/asset-pipeline` traces the pipeline step by step.

Stems and owners
----------------

A stem is the filename without the extension.
Discovery recognises the stems ``template``, ``layout``, and ``component``, see :doc:`co-located-files`.

The stem registry is ``default_stems``, exported from ``next.assets`` next to ``default_kinds``.
Projects register extra stems through ``default_stems.register``.
See :doc:`custom-stems`.

Hot reload
----------

Discovery re-probes co-located files while ``DEBUG`` is true, so a saved or added asset is picked up on the next page load.
See :doc:`co-located-files` for the reload contract and :doc:`/content/internals/autoreload` for ``page.py``, ``component.py``, and ``.djx`` changes.

See also
--------

.. seealso::

   :doc:`co-located-files` for the filename conventions.
   :doc:`name-resolution` for the rule that decides a name from a URL.
   :doc:`template-tags` for ``{% collect_styles %}`` and ``{% collect_scripts %}``.
   :doc:`asset-kinds` for registering a new kind.
   :doc:`/content/ref/assets` for the public API.
   :doc:`/content/internals/asset-pipeline` for the internal flow.
