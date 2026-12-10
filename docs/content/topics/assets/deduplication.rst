.. _topics-assets-deduplication:

Deduplication
=============

The pipeline emits each asset once per request even when several components reference the same file.
The collector's dedup strategy decides which registrations survive to injection.
Deduplication happens in the collector, before injection, so a ``{% collect_scripts %}`` placed twice in the layout chain prints the deduplicated list twice, see the placement rules in :doc:`template-tags`.

.. contents::
   :local:
   :depth: 2

Overview
--------

The collector holds a dedup strategy.
A strategy reduces a ``CollectedAsset`` to a hashable key.
The collector ignores any asset whose key was already recorded.

The framework ships the strategies below, exported from ``next.assets``.

``UrlDedup``.
   The default.
   Keys URL assets by their URL and kind.
   Keys inline assets by their body and kind.
   One URL registered under two kinds is therefore two keys, so ``{% use_script %}`` and ``{% use_module %}`` on the same URL both survive to injection.
   The key is the resolved URL, so a staticfiles name and a literal path that resolve to the same string collapse to one tag, see :doc:`name-resolution`.

``HashContentDedup``.
   Keys URL assets by the SHA-256 hash of the file at ``source_path``.
   Two files with identical content deduplicate even at different paths.
   Falls back to URL keying when ``source_path`` is absent.
   Inline assets are keyed by their rendered body, identical to ``UrlDedup``.
   The hash is read from disk once per source path and cached for the request.
   An unreadable file raises ``OSError`` out of the render.
   The hash is taken from the co-located source file, not from ``STATIC_ROOT``, so pair the strategy with a deploy that swaps the application tree atomically rather than editing it in place.

``IdentityDedup``.
   Disables deduplication.
   Every registration yields a unique key, so every asset is emitted.
   Switch to it while debugging, to confirm exactly which owners registered which assets.

Choosing a strategy
-------------------

The collector takes the strategy through its constructor.
The asset manager builds the collector per request and reads the strategy dotted path from the first asset backend ``OPTIONS``.

.. code-block:: python
   :caption: config/settings.py

   NEXT_FRAMEWORK = {
       "ASSET_BACKENDS": [
           {
               "BACKEND": "next.assets.StaticFilesBackend",
               "OPTIONS": {
                   "DEDUP_STRATEGY": "next.assets.HashContentDedup",
               },
           }
       ]
   }

The ``DEDUP_STRATEGY`` value is the dotted path to a dedup strategy class.
The manager instantiates it once per request when it builds the collector.
When the key is absent the collector uses ``UrlDedup``.

Inline assets
-------------

Inline ``{% #use_style %}`` and ``{% #use_script %}`` blocks participate in deduplication.
The strategy keys them by the rendered body, so two identical inline blocks collapse to one.
Inline blocks always append.
They never prepend.

Writing a custom strategy
-------------------------

A strategy implements the ``DedupStrategy`` protocol.
The protocol has one method, ``key``, which returns a hashable value.

.. code-block:: python
   :caption: notes/dedup.py

   from collections.abc import Hashable

   from next.assets import CollectedAsset, UrlDedup

   class PathDedup:
       """Deduplicate URL assets by absolute source path."""

       def __init__(self) -> None:
           self._fallback = UrlDedup()

       def key(self, asset: CollectedAsset) -> Hashable:
           if asset.source_path is not None:
               return ("path", str(asset.source_path), asset.kind)
           return self._fallback.key(asset)

Point the backend ``OPTIONS`` at the new strategy.

.. code-block:: python
   :caption: config/settings.py

   NEXT_FRAMEWORK = {
       "ASSET_BACKENDS": [
           {
               "BACKEND": "next.assets.StaticFilesBackend",
               "OPTIONS": {
                   "DEDUP_STRATEGY": "notes.dedup.PathDedup",
               },
           }
       ]
   }

The strategy lives for one request, so it can hold per-request state.

See also
--------

.. seealso::

   :doc:`overview` for the collector trace.
   :doc:`backends` for the backend ``OPTIONS`` surface.
   :doc:`/content/ref/assets` for the public API.
