.. _topics-assets-signals:

Asset signals
=============

The asset pipeline emits ``asset_registered``, ``collector_finalized``, ``html_injected``, ``asset_backend_loaded``, and ``asset_unresolved`` from ``next.assets.signals``.

Import either from ``next.assets.signals`` or from the aggregator ``next.signals``.
Receivers in the ``signals.py`` of an app connect at startup, before the first request, since the framework imports that module from every installed app outside Django and next.dj.

.. contents::
   :local:
   :depth: 2

Signals and payloads
--------------------

asset_registered
~~~~~~~~~~~~~~~~

Fires after a co-located file the backend registered lands in the collector, once per asset per collector.
An asset the collector deduplicates away, such as the second use of the same component on one page, emits no signal.
The sender is the backend that registered the file.
The payload carries ``asset``, the ``CollectedAsset`` that registration produced, and ``collector``.

The signal covers that one door.
A module-level ``styles`` or ``scripts`` list, the ``{% use_style %}``, ``{% use_script %}``, and ``{% use_module %}`` tags, and both inline block forms call ``collector.add`` directly and emit nothing, so a receiver counting assets sees the co-located files alone.
Those paths still resolve their reference through the backend first, so the collector holds a public URL whichever door an asset came through.

Registration with the backend is per render.
Discovery asks ``register_file`` for the URL of every discovered file on every render, so a backend free to resolve the same file to a different URL per request is asked every time, and ``asset_registered`` carries the asset that registration produced.

.. note::

   ``asset_registered`` fires once per discovered file inside the render hot path.
   Keep receivers cheap and synchronous, and avoid I/O or database queries in them.

.. code-block:: python
   :caption: count discovered assets per kind

   from collections import Counter

   from django.dispatch import receiver

   from next.assets import CollectedAsset
   from next.assets.signals import asset_registered

   asset_counts: Counter[str] = Counter()

   @receiver(asset_registered)
   def track_asset(asset: CollectedAsset, **kwargs: object) -> None:
       asset_counts[asset.kind] += 1

collector_finalized
~~~~~~~~~~~~~~~~~~~

Fires as the first statement of injection, after template rendering has completed and before any slot is rendered.
Nothing seals the collector at that point, so ``add`` stays callable and an asset a receiver registers still reaches the slot loop that runs next.
The sender is the asset manager.
The payload carries ``collector``, the ``AssetCollector`` of the render, ``page_path``, the file path of the rendered page, and ``request``, the active ``HttpRequest`` or ``None`` for renders outside a request lifecycle.
A standalone zone render never fires this signal because its assets travel in the patch envelope instead of through injection.

.. code-block:: python
   :caption: inspect collected slots per request

   from django.dispatch import receiver

   from next.assets import AssetCollector
   from next.assets.signals import collector_finalized

   @receiver(collector_finalized)
   def count_assets(collector: AssetCollector, **kwargs: object) -> None:
       styles = collector.assets_in_slot("styles")
       scripts = collector.assets_in_slot("scripts")
       print(f"{len(styles)} styles, {len(scripts)} scripts")

html_injected
~~~~~~~~~~~~~

Fires after placeholder replacement completes.
The sender is the asset manager.

``html_before``
   The raw HTML string the manager received before injection.

``html_after``
   The HTML string after every slot token was replaced.

``collector``
   The ``AssetCollector`` this render accumulated into.

``placeholders_replaced``
   A tuple of slot names whose token appeared in ``html_before``.
   The whole ``html_injected`` dispatch is skipped when no receiver is connected, so the tuple is built only on the request paths where a listener is present.

``injected_bytes``
   A signed ``int`` equal to ``len(html_after) - len(html_before)``.
   Negative when injection shortens the document, for example when a slot token is longer than the rendered tags it replaces.
   The preload hint is added before the diff is measured, so under ``AUTO`` an empty collector can still produce a positive value because the preload link grows the document.

``request``
   The active ``HttpRequest`` or ``None``.

asset_backend_loaded
~~~~~~~~~~~~~~~~~~~~

Fires after the asset manager instantiates a configured backend.
The sender is the backend class.
The payload carries ``config`` and ``instance``.

.. note::

   ``asset_backend_loaded`` re-fires whenever the asset manager rebuilds its backend chain.
   Tests that toggle ``ASSET_BACKENDS`` through ``override_settings`` or call ``reset_asset_manager`` trigger the signal again on the next access.
   Make receivers idempotent.

asset_unresolved
~~~~~~~~~~~~~~~~

Fires when the pipeline drops an asset it cannot resolve.
Discovery sends it with ``AssetDiscovery`` as the sender when ``register_file`` or the ``resolve_url`` of a module-level list raises ``OSError`` or ``ValueError``, and the asset is left out of the page.
``NextStaticFilesFinder`` sends it for a ``next/`` path its scan does not hold.
Both senders send it only while a receiver is connected.
The payload carries ``reference``, ``kind``, and ``error``, and the finder sends ``kind`` and ``error`` as ``None``.

Pipeline placement
------------------

See :doc:`/content/internals/asset-pipeline` for where each signal fires relative to discovery and HTML injection.

See also
--------

.. seealso::

   :doc:`backends` for asset backend customisation.
   :doc:`deduplication` for the dedup strategy.
   :doc:`/content/topics/signals` for the full catalog.
   :doc:`/content/ref/signals` for the public API.
