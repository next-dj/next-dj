.. _topics-assets-overview:

Assets overview
======================

The asset pipeline finds CSS, JS, and module files that live next to pages and components.
It deduplicates them across the request and injects link and script tags into placeholder slots inside the layout.

.. contents::
   :local:
   :depth: 2

The pipeline
------------

Four parts make up the pipeline.

Discovery.
   ``AssetDiscovery`` produces ``CollectedAsset`` records from files matching a registered stem and kind.

Collector.
   ``AssetCollector`` accumulates and deduplicates the assets touched by the current render.

Backend.
   An ``AssetBackend`` resolves on-disk paths and authored references into URLs and renders the tags.
   ``StaticFilesBackend`` is the bundled one.

Placeholder slots and template tags.
   ``{% collect_styles %}`` and ``{% collect_scripts %}`` mark the slots the asset manager fills after the page renders.

CollectedAsset
--------------

``CollectedAsset`` is a frozen dataclass with four fields.

``url``.
   The public URL of the asset.

``kind``.
   The asset kind, such as ``css``, ``js``, or ``module``.

``source_path``.
   The path of the co-located file on disk, or ``None`` for an inline asset and for one declared by reference.

``inline``.
   The pre-rendered inline body, or ``None`` for URL assets.
   The manager wraps a ``css`` inline body in a ``<style>`` element and a ``js`` inline body in a ``<script>`` element on injection.

``url`` and ``inline`` are mutually exclusive.
A URL asset carries a non-empty ``url`` and a ``None`` ``inline``.
An inline asset carries an empty ``url`` and a non-empty ``inline`` body.

Asset kinds
-----------

A kind binds a file extension to a placeholder slot and a backend renderer method.
The framework registers three placeholder slots, ``head``, ``styles``, and ``scripts``, and three asset kinds at startup through ``register_defaults``.
Those three kinds are ``css``, ``js``, and ``module``, see :doc:`asset-kinds` for the extension, slot, and renderer of each.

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
See :doc:`co-located-files` for the reload contract and :doc:`/content/topics/components` for ``page.py``, ``component.py``, and ``.djx`` changes.

Production build
----------------

``collectstatic`` publishes co-located assets under the ``next/`` namespace through ``NextStaticFilesFinder``, which the project lists in ``STATICFILES_FINDERS``, see :ref:`ref-assets` and :doc:`/content/deployment/static-files`.

See also
--------

.. seealso::

   :doc:`co-located-files` for the filename conventions.
   :doc:`name-resolution` for the rule that decides a name from a URL.
   :doc:`template-tags` for ``{% collect_styles %}`` and ``{% collect_scripts %}``.
   :doc:`asset-kinds` for registering a new kind.
   :doc:`/content/ref/assets` for the public API.
   :doc:`/content/internals/asset-pipeline` for the internal flow.
