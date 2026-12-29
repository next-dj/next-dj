.. _howto-observe-framework-signals:

Observe framework signals
=========================

Problem
-------

You run next.dj in production and want metrics, tracing, or audit records driven by what the framework actually does on every request.
The events worth observing include page renders, component lookups, action dispatches, and asset injection.

Solution
--------

next.dj emits :doc:`Django signals <django:topics/signals>` from every subsystem.
Connect plain receivers in the ``signals.py`` of an app and forward each payload to your metrics store or tracer.
This is the production counterpart of ``SignalRecorder``, which captures the same signals inside tests.

Use :doc:`/content/topics/signals` for the full catalog and the failure contract, and :doc:`/content/ref/signals` for payloads.

Walkthrough
-----------

Wire one receiver per signal group
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Keep handlers thin.
Each receiver reads the payload keyword arguments it needs and leaves the rest in ``**kwargs``.
The framework emits these signals on hot rendering paths, so receivers stay synchronous and fast.

.. code-block:: python
   :caption: obs/signals.py

   from django.dispatch import receiver

   from next.components.signals import component_rendered
   from next.forms.signals import (
       action_dispatched,
       action_hook_failed,
       action_refused,
       form_access_denied,
       form_validation_failed,
   )
   from next.pages.signals import page_access_denied, page_rendered

   from .metrics import incr

   @receiver(page_rendered)
   def on_page_rendered(
       file_path: object = None,
       duration_ms: float | None = None,
       **kwargs,
   ) -> None:
       incr("pages.rendered", str(file_path))
       if duration_ms is not None:
           incr("pages.duration_ms_total", str(file_path), by=int(duration_ms) or 1)

   @receiver(component_rendered)
   def on_component_rendered(info: object = None, **kwargs) -> None:
       name = getattr(info, "name", "<unknown>")
       incr("components.rendered", str(name))

   @receiver(action_dispatched)
   def on_action_dispatched(action_name: str | None = None, **kwargs) -> None:
       incr("forms.action_dispatched", str(action_name))

   @receiver(form_validation_failed)
   def on_form_validation_failed(
       action_name: str | None = None, **kwargs
   ) -> None:
       incr("forms.validation_failed", str(action_name))

   @receiver(action_hook_failed)
   def on_action_hook_failed(
       action_name: str | None = None, event: str | None = None, **kwargs
   ) -> None:
       incr("forms.hook_failed", f"{action_name}:{event}")

   @receiver(action_refused)
   def on_action_refused(
       action_name: str | None = None, error: object = None, **kwargs
   ) -> None:
       code = getattr(error, "code", None)
       incr("forms.action_refused", f"{action_name}:{code}")

   @receiver(form_access_denied)
   def on_form_access_denied(
       action_name: str | None = None,
       layer: str | None = None,
       reason: str | None = None,
       **kwargs,
   ) -> None:
       incr("forms.access_denied", f"{action_name}:{layer}:{reason}")

   @receiver(page_access_denied)
   def on_page_access_denied(
       file_path: object = None,
       status: int | None = None,
       reason: str | None = None,
       **kwargs,
   ) -> None:
       incr("pages.access_denied", f"{file_path}:{status}:{reason}")

The keyword names are fixed by the framework, and :doc:`/content/ref/signals` lists the payload of each signal.

A failed submission reports its cause through a signal of its own, so each counter above measures one thing.
``form_validation_failed`` counts invalid input alone, and an alert on its rate shows a broken form or a bot.
``action_refused`` counts submissions the action refused after its form accepted them, repeats of a form that were turned away, wizard pages that were out of date, and wizard steps whose draft could not be saved.
An audit log of failed submissions connects to both and to ``form_access_denied``.
See :ref:`topics-forms-signals-action-refused` for the payload.
``action_hook_failed`` counts a commit hook or a rollback hook that raised, which no response status shows.

``form_access_denied`` carries ``action_name``, ``uid``, ``request``, ``layer``, and ``reason``.
It fires when the access rule of the page tree, the origin page, a dynamic permission hook, a registered permission on the bound form, or the body of the action denies a request, never on the static ``ActionGuard`` path, which makes it the signal to audit submissions the user may not make.
See :ref:`topics-forms-signals-form-access-denied` for the full contract.

``page_access_denied`` carries ``file_path``, ``request``, ``status``, and ``reason``, one of ``"login"``, ``"permission"``, ``"guard"``, ``"not_found"``, and ``"bad_request"``.
It fires once per request a page refuses, whichever entry asked, the page itself, a zone, a navigation, a boundary reload, or a form action naming the page, which makes it the one signal to audit every refusal.
It is sent with ``send_robust``, so a raising receiver is logged and never turns the refusal into a 500.
The ``request`` value is the live ``HttpRequest`` of the dispatch, so a receiver reads it synchronously and never stores it past the call.

Cover the asset pipeline
~~~~~~~~~~~~~~~~~~~~~~~~

The asset subsystem emits ``asset_registered``, ``asset_unresolved``, ``asset_backend_loaded``, ``collector_finalized``, and ``html_injected``.
The ``html_injected`` payload carries ``injected_bytes``, which is useful as a payload-size metric.
``asset_backend_loaded`` belongs to the backend-load family covered under `Inventory the loaded backends`_ below.

.. code-block:: python
   :caption: obs/signals.py

   from django.dispatch import receiver

   from next.assets.signals import asset_registered, collector_finalized, html_injected

   from .metrics import incr

   @receiver(asset_registered)
   def on_asset_registered(**kwargs) -> None:
       incr("assets", "asset_registered")

   @receiver(collector_finalized)
   def on_collector_finalized(**kwargs) -> None:
       incr("assets", "collector_finalized")

   @receiver(html_injected)
   def on_html_injected(injected_bytes: int | None = None, **kwargs) -> None:
       incr("assets", "html_injected")
       if injected_bytes:
           incr("assets", "injected_bytes_total", by=int(injected_bytes))

Cover the router
~~~~~~~~~~~~~~~~

The URL subsystem emits ``route_registered`` for each route discovered during a file router scan and ``routes_reloaded`` for each rebuild.
``route_registered`` carries ``url_path`` and ``file_path``.
``routes_reloaded`` carries no extra keyword arguments.

.. code-block:: python
   :caption: obs/signals.py

   from django.dispatch import receiver

   from next.urls.signals import route_registered, routes_reloaded

   from .metrics import incr

   @receiver(route_registered)
   def on_route_registered(url_path: str | None = None, **kwargs) -> None:
       incr("urls.route", str(url_path))

   @receiver(routes_reloaded)
   def on_routes_reloaded(**kwargs) -> None:
       incr("urls", "routes_reloaded")

Inventory the loaded backends
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Each settings-driven backend family announces what it built through a signal of its own.
Every one of them carries the same keyword arguments, ``config``, a copy of the settings entry that named the class, and ``instance``, the object the loader built from it, so one receiver serves them all.

.. code-block:: python
   :caption: obs/signals.py

   from functools import partial
   from typing import Any

   from next.signals import (
       asset_backend_loaded,
       broker_backend_loaded,
       component_backend_loaded,
       compression_backend_loaded,
       consent_backend_loaded,
       defer_backend_loaded,
       form_backend_loaded,
       page_backend_loaded,
       partial_backend_loaded,
       router_backend_loaded,
       sitemap_backend_loaded,
       wizard_backend_loaded,
   )

   from .metrics import incr

   BACKEND_LOADED = {
       "assets": asset_backend_loaded,
       "broker": broker_backend_loaded,
       "components": component_backend_loaded,
       "compression": compression_backend_loaded,
       "consent": consent_backend_loaded,
       "defer": defer_backend_loaded,
       "forms": form_backend_loaded,
       "partial": partial_backend_loaded,
       "router": router_backend_loaded,
       "sitemap": sitemap_backend_loaded,
       "urls": page_backend_loaded,
       "wizard": wizard_backend_loaded,
   }

   def on_backend_loaded(
       family: str,
       config: dict[str, Any] | None = None,
       instance: object = None,
       **kwargs,
   ) -> None:
       entry = config or {}
       incr(f"backends.{family}", str(entry.get("BACKEND")))
       incr(f"backends.{family}.built", type(instance).__name__)

   for family, signal in BACKEND_LOADED.items():
       signal.connect(
           partial(on_backend_loaded, family),
           dispatch_uid=f"obs.backend_loaded.{family}",
           weak=False,
       )

``router_backend_loaded`` carries as its ``config`` the one ``ROUTER`` key the backend was built from, ``CUT``, ``DIGEST``, or ``SHED``, mapped to its dotted path, so its entry names no ``BACKEND`` and the receiver counts ``None`` for it.
``config["BACKEND"]`` is the dotted path the settings entry named, and ``type(instance).__name__`` is the class that was actually built, which differ whenever a family falls back to its default entry.
The sender is the resolved backend class rather than the manager, so ``sender=`` filtering works per family and a receiver can narrow to one implementation.

.. code-block:: python
   :caption: obs/signals.py

   from django.dispatch import receiver

   from next.components import FileComponentsBackend
   from next.signals import component_backend_loaded

   from .metrics import incr

   @receiver(component_backend_loaded, sender=FileComponentsBackend)
   def on_default_components_backend(**kwargs) -> None:
       incr("backends.components", "default")

``page_backend_loaded`` and ``component_backend_loaded`` are skipped by a reload that passes ``notify=False``, so a count taken from them is a count of announced loads rather than of every rebuild.

Audit the vendor origins of each tree
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A Content Security Policy lists every origin a page loads scripts from, and ``scripts.py`` is where a tree names its vendors.
``scripts_registered`` fires each time the registry takes a tree's ``scripts.py``, so a receiver can keep the origins of every tree current and compare them with the policy.

.. code-block:: python
   :caption: obs/signals.py

   import logging
   from pathlib import Path
   from urllib.parse import urlsplit

   from django.dispatch import receiver

   from next.signals import scripts_registered

   logger = logging.getLogger("obs.csp")

   VENDOR_ORIGINS: dict[Path, frozenset[str]] = {}
   ALLOWED_ORIGINS = frozenset({"https://www.googletagmanager.com"})

   @receiver(scripts_registered, dispatch_uid="obs.csp.vendor_origins")
   def on_scripts_registered(root: Path, source, scripts, **kwargs) -> None:
       origins = frozenset(
           f"{parts.scheme}://{parts.netloc}"
           for script in scripts
           if script.src is not None and (parts := urlsplit(script.src)).netloc
       )
       VENDOR_ORIGINS[root] = origins
       for origin in sorted(origins - ALLOWED_ORIGINS):
           logger.warning("%s loads %s, which script-src does not list", source.path, origin)

``root`` keys the tree, ``source.path`` names the file to fix, and ``scripts`` holds the ``Script`` values it declares.
A staticfiles name has no origin of its own and loads from ``'self'``, so the receiver skips it.
The signal fires again after a settings or router reload and, under ``DEBUG``, after an edit of the file, so the mapping follows the tree.
A tree without a ``scripts.py`` sends nothing, and a file that fails to import arrives with ``source.error`` set and no scripts.

Invalidate a cache on a settings reload
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

``settings_reloaded`` fires after ``NextFrameworkSettings`` drops its caches, which is the moment anything a receiver memoised from ``NEXT_FRAMEWORK`` goes stale.
The signal carries no keyword arguments, so a receiver that holds its own memo drops it and lets the next read rebuild from the merged settings.

.. code-block:: python
   :caption: obs/signals.py

   from django.dispatch import receiver

   from next.conf.signals import settings_reloaded

   from .metrics import reset_backend_labels

   @receiver(settings_reloaded)
   def on_settings_reloaded(**kwargs) -> None:
       reset_backend_labels()

Every receiver runs even when one raises, so a receiver that drops a cache never loses its turn to a receiver that failed before it.
The first error reaches the caller that asked for the reload once the whole chain has run.

Connect receivers at startup
~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The ``next`` application imports ``obs/signals.py`` at startup, so the ``@receiver`` decorators run once with no ``AppConfig.ready`` code, see :doc:`/content/ref/apps`.

Verification
------------

Walk a page that renders components and submits a form, then read your metrics store.
The ``pages.rendered``, ``components.rendered``, and ``forms.action_dispatched`` counters all move.

In a test, assert the same wiring with ``SignalRecorder`` from ``next.testing``, which records every framework signal without a production backend.

See also
--------

.. seealso::

   :doc:`/content/topics/signals` for every signal name and payload.
   :doc:`/content/topics/testing` for capturing signals with ``SignalRecorder``.
