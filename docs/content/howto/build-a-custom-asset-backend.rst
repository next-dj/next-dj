.. _howto-build-a-custom-asset-backend:

Resolve asset URLs through a custom backend
===========================================

Pick this page when the asset URL must come from an external source such as a Vite manifest.
To change only the tag markup or attributes, see :doc:`/content/howto/write-an-asset-backend`.

Problem
-------

You registered a ``.jsx`` kind, but the asset URL must be resolved through a Vite manifest instead of the Django staticfiles namespace.
The bundled backend cannot do that lookup.

Solution
--------

Subclass ``StaticFilesBackend``.
Override ``register_file`` to resolve the URL your own way and delegate every other kind to the parent.
Register the kind through ``next.assets.default_kinds`` against a bundled renderer and point ``ASSET_BACKENDS`` at the subclass.
The ``kanban`` and ``live-polls`` examples share the backend this page walks through, ``examples/_shared/next_dj_examples_shared/vite.py``.

Walkthrough
-----------

Resolve URLs in ``register_file``
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

``register_file`` is the only abstract method on the backend contract, and it covers co-located files.
The default implementation maps a logical name onto the Django staticfiles namespace.
A custom backend can intercept one kind and resolve it elsewhere, then delegate every other kind to the parent.
References authored in a template tag or a module list travel through ``resolve_url`` instead, which a backend reading a build manifest overrides the same way, see :ref:`topics-assets-name-resolution-backend`.

.. code-block:: python
   :caption: next_dj_examples_shared/vite.py

   import json
   from collections.abc import Mapping
   from pathlib import Path
   from typing import Any

   from django.contrib.staticfiles.storage import staticfiles_storage

   from next.assets import StaticFilesBackend

   class ViteBuildError(RuntimeError):
       """A Vite asset has neither a dev server nor a built file to be served from."""

   class ViteManifestBackend(StaticFilesBackend):
       def __init__(self, config: Mapping[str, Any] | None = None) -> None:
           super().__init__(config)
           opts = dict(self.config.get("OPTIONS") or {})
           self._kind = str(opts.get("KIND", ""))
           self._dist = str(opts.get("DIST", ""))
           self._dev_origin = str(opts.get("DEV_ORIGIN", ""))
           self._vite_root = str(opts.get("VITE_ROOT", ""))
           self._manifest_path = str(opts.get("MANIFEST_PATH", ""))
           self._manifest: dict[str, Any] | None = None

       def register_file(self, source_path: Path, logical_name: str, kind: str) -> str:
           if kind != self._kind:
               return super().register_file(source_path, logical_name, kind)
           entry = self._entry(source_path)
           if self._dev_origin:
               return f"{self._dev_origin}/{entry}"
           built = self._built().get(entry)
           if built is None:
               msg = (
                   f"The Vite manifest does not contain {entry}, so the build is "
                   "stale. Run `npm run build` again."
               )
               raise ViteBuildError(msg)
           return str(staticfiles_storage.url(f"{self._dist}/{built['file']}"))

       def _entry(self, source_path: Path) -> str:
           if self._vite_root:
               try:
                   return str(source_path.relative_to(Path(self._vite_root)))
               except ValueError:
                   pass
           return source_path.name

The constructor reads its own keys from the ``OPTIONS`` mapping, so one class serves any project that names its kind in ``KIND`` and its build directory in ``DIST``.
``register_file`` receives the absolute ``source_path``, the extension-free ``logical_name``, and the registered ``kind``.
Every kind except the configured one falls straight through to ``super().register_file``.
``_entry`` builds the path Vite knows the file by, relative to ``VITE_ROOT``, and falls back to the bare filename for a file outside it.
With ``DEV_ORIGIN`` set the URL points at the Vite dev server, which compiles the source on request.

Read the Vite manifest
~~~~~~~~~~~~~~~~~~~~~~

A production build writes hashed filenames into ``dist/.vite/manifest.json``.
The backend reads that file on the first lookup and keeps it for the life of the backend.
The method below sits inside the ``ViteManifestBackend`` class body shown above, at the same indentation as ``register_file``.

.. code-block:: python
   :caption: next_dj_examples_shared/vite.py, a method of ViteManifestBackend

   def _built(self) -> dict[str, Any]:
       if self._manifest is None:
           path = Path(self._manifest_path)
           if not self._manifest_path or not path.exists():
               where = f"is missing at {path}" if self._manifest_path else "is not set"
               msg = (
                   "There is no Vite manifest and no dev server. "
                   f"The manifest {where} and DEV_ORIGIN is empty. "
                   "Run `npm install && npm run build`, or start `npm run dev` "
                   "and point DEV_ORIGIN at it."
               )
               raise ViteBuildError(msg)
           self._manifest = json.loads(path.read_text())
       return self._manifest

The backend has two resolution modes and no third, a dev server URL when ``DEV_ORIGIN`` is set and a hashed manifest entry otherwise.
A ``.jsx`` source cannot run in a browser, so serving it unbuilt would ship a page that loads and does nothing.
A missing manifest, or a manifest without the file a page asks for, raises ``ViteBuildError`` naming the command that fixes it instead.
The hashed output resolves through ``staticfiles_storage``, so manifest storage, S3 storage, and CDN settings still apply to it.

Register the kind
~~~~~~~~~~~~~~~~~

Register the ``jsx`` kind in ``AppConfig.ready``.
The ``renderer`` points at the bundled ``render_module_tag`` method, so the resolved ``.jsx`` URL renders as a module script.
Register the ``page`` stem too so discovery picks up ``page.jsx`` alongside ``page.css``.

.. code-block:: python
   :caption: kanban/apps.py

   from django.apps import AppConfig

   from next.assets import default_kinds, default_stems

   class KanbanConfig(AppConfig):
       default_auto_field = "django.db.models.BigAutoField"
       name = "kanban"

       def ready(self) -> None:
           default_kinds.register(
               "jsx",
               extension=".jsx",
               slot="scripts",
               renderer="render_module_tag",
           )
           default_stems.register("template", "page")

See :doc:`/content/topics/assets/asset-kinds` for the ``register`` signature.
The ``scripts`` slot means ``{% collect_scripts %}`` in the layout emits the tag.
The manager looks the renderer up on the active backend with ``getattr`` per asset.
A subclass that needs a tag shape the bundled methods do not produce can add its own renderer method and name it here.

Register the backend
~~~~~~~~~~~~~~~~~~~~

List the class in ``ASSET_BACKENDS``.
Every key under ``OPTIONS`` reaches the backend through the ``config`` property.

.. code-block:: python
   :caption: config/settings.py

   VITE_MANIFEST = BASE_DIR / "kanban/static/kanban/dist/.vite/manifest.json"

   NEXT_FRAMEWORK = {
       "ASSET_BACKENDS": [
           {
               "BACKEND": "next_dj_examples_shared.vite.ViteManifestBackend",
               "OPTIONS": {
                   "KIND": "jsx",
                   "DIST": "kanban/dist",
                   "DEV_ORIGIN": os.environ.get("VITE_ORIGIN", ""),
                   "VITE_ROOT": str(BASE_DIR),
                   "MANIFEST_PATH": str(VITE_MANIFEST),
               },
           },
       ],
   }

The origin alone decides the mode, so a stale ``dist/`` never silently changes how ``runserver`` behaves.

Ship the asset
~~~~~~~~~~~~~~

Drop a ``component.jsx`` file next to the ``component.py`` it belongs to.
Discovery finds it because ``component`` is a registered stem and ``.jsx`` is now a registered extension.

.. code-block:: jsx
   :caption: kanban/pages/board/[int:board]/_components/card/component.jsx

   import { useState } from "react";

   export function Card({ id, title, excerpt }) {
     const [dragging, setDragging] = useState(false);
     return <div data-kanban-card={id}>{title}</div>;
   }

Verification
------------

Run ``uv run python manage.py check`` and confirm no warnings.

Run ``npm run build``, leave ``VITE_ORIGIN`` empty, load a board page and inspect the HTML source.
A ``<script type="module">`` tag points at the hashed file the manifest names for each ``.jsx`` asset.
Start ``npm run dev`` with ``VITE_ORIGIN`` pointing at it and reload, and the ``src`` points at the dev server instead.
Delete the manifest, clear ``VITE_ORIGIN``, and reload, and the page fails with ``ViteBuildError`` naming the build command.

See also
--------

.. seealso::

   :doc:`/content/howto/add-a-new-asset-kind` for registering a kind against a bundled renderer.
   :doc:`/content/howto/write-an-asset-backend` for attribute-only and URL rewriting backends.
   :doc:`/content/topics/assets/index` for the asset pipeline overview.
