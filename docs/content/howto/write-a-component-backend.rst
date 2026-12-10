.. _howto-write-a-component-backend:

Write a component backend
=========================

Problem
-------

``FileComponentsBackend`` serves components from page-tree folders and ``DIRS`` roots.
Components kept anywhere else, such as a database table or a package that ships its own markup, need a source of their own.

Solution
--------

Subclass ``next.components.ComponentsBackend`` and implement ``get_component`` and ``collect_visible_components``.
Override the optional hooks whose behaviour the backend takes part in and leave the rest alone.
List the class in ``COMPONENT_BACKENDS`` after the file backend.

The walkthrough builds the smallest such backend, one that serves a flat ``ui_kit`` folder of ``.djx`` files as global components, so each step shows one part of the contract.

Walkthrough
-----------

.. _howto-write-a-component-backend-entry:

Read the settings entry
~~~~~~~~~~~~~~~~~~~~~~~

A backend receives its whole ``COMPONENT_BACKENDS`` entry as the single constructor argument.
Every entry declares ``BACKEND``, ``DIRS``, and ``COMPONENTS_DIR``, and :checkcode:`next.components.E003` reports an entry that omits one of them.
Any additional key reports :checkcode:`next.conf.E001`, because a ``COMPONENT_BACKENDS`` entry has no ``OPTIONS`` mapping, unlike the entries of the other backend families.
A backend therefore reads its roots from ``DIRS`` and any further parameter from a Django setting of its own, as :ref:`topics-extending-settings` describes.

An entry that names a class outside the ``ComponentsBackend`` family, or a path that cannot be imported, is logged and skipped, and the remaining entries still load.
A backend that raises ``ImproperlyConfigured`` from its own ``__init__`` is skipped the same way, and any other exception a constructor raises reaches the caller.
The manager seeds nothing in place of a skipped entry, so a list where nothing survives resolves no component at all.

.. _howto-write-a-component-backend-required:

Answer names
~~~~~~~~~~~~

A backend answers with ``ComponentInfo`` records and never renders.
``ComponentsManager`` owns the render pipeline and shares it across every configured backend, which is why the contract requires only the methods below.

``get_component(name, template_path)``.
   Return the ``ComponentInfo`` this backend holds for ``name`` as seen from ``template_path``, or ``None`` to pass the name on.
   The manager consults backends in configuration order and takes the first record that is not ``None``.

``collect_visible_components(template_path)``.
   Return the mapping of every component name this backend makes visible from ``template_path``.
   The manager merges those mappings in configuration order, and the first backend to claim a name keeps it.

A ``ComponentInfo`` carries the component name, its scope root and scope-relative path, an optional template path, an optional module path, and the simple or composite flag.
The template body is read from a ``.djx`` file at the template path, or from a module-level ``component`` string in the module at the module path.
A backend that stores markup anywhere else materialises it in one of those places before handing the record over.

.. _howto-write-a-component-backend-hooks:

Choose the optional hooks
~~~~~~~~~~~~~~~~~~~~~~~~~

The remaining methods carry defaults that decline.
Leaving a hook alone is a supported answer, and it keeps the backend out of the behaviour that hook feeds.
A backend that resolves names on demand implements the required methods and touches none of these.

``discover()``.
   Populate the backend from its source.
   The framework calls it on every configured backend once during application startup.
   The default does nothing, which suits a backend that resolves names lazily.

``import_component_modules()``.
   Execute the Python module of every known component and return the paths imported.
   It is separate from ``discover`` because ``LAZY_COMPONENT_MODULES`` leaves those modules unexecuted, and a caller that reads decorator state cannot wait for a render.
   The default returns an empty tuple, which is also the right answer for a backend whose components carry no module.

``register_walked_folder(folder, pages_root, scope_relative)``.
   Claim a components folder the page-tree walk found by returning ``True``.
   The walk offers each folder to the backends in configuration order and stops at the first that claims it, so one folder belongs to exactly one backend.
   The default returns ``False`` and leaves page-tree folders to another backend.

``iter_components()``.
   Return every component this backend has registered.
   The system checks read it to report duplicate names and wrong-decorator modules, which the render contract alone cannot answer.
   The default returns an empty iterable and keeps the backend out of those reports.

``global_component_roots()``.
   Return the scope roots whose root-scope components resolve from every template.
   The cross-root name check reads it to tell a shared root from a page tree.
   The default returns an empty iterable.

``watch_roots()``.
   Return the trees the development watcher, the link tooling, and the staticfiles finder observe.
   A backend that computes its roots from somewhere other than its config entry names them here, which is the only way they reach autoreload.
   The default returns an empty iterable, so a backend that leaves it alone contributes no watched tree.

``refresh_files()``.
   Swap in the ``loading.djx`` and ``error.djx`` files of the components of this backend and answer whether any changed.
   The development watcher calls it on every tick, so a render never looks at the disk for those files.
   The default answers ``False``.

``version``.
   A property holding a counter that moves on every change to the components of this backend.
   Every page plan is stamped with it, and a backend that changes its components and leaves the counter alone keeps serving page plans built from the old set.
   The default ``0`` suits a backend whose components never change.

Write the backend
~~~~~~~~~~~~~~~~~

The backend below implements the required methods, populates itself in ``discover``, and opts into ``iter_components`` and ``global_component_roots`` so the system checks see its components.
Each read of the folder moves ``version``, so a project that calls ``discover`` again after the folder changes retires the page plans built from the earlier set.

.. code-block:: python
   :caption: notes/backends.py

   from pathlib import Path
   from typing import Any

   from next.components import ComponentInfo, ComponentsBackend

   class UiKitBackend(ComponentsBackend):
       """Serve a flat folder of .djx files as global components."""

       def __init__(self, config: dict[str, Any]) -> None:
           self._root = Path(config["DIRS"][0])
           self._components: dict[str, ComponentInfo] = {}
           self._version = 0

       def discover(self) -> None:
           self._components = {
               djx.stem: ComponentInfo(
                   name=djx.stem,
                   scope_root=self._root,
                   scope_relative="",
                   template_path=djx,
                   module_path=None,
                   is_simple=True,
               )
               for djx in sorted(self._root.glob("*.djx"))
           }
           self._version += 1

       @property
       def version(self) -> int:
           return self._version

       def get_component(self, name: str, template_path: Path) -> ComponentInfo | None:
           return self._components.get(name)

       def collect_visible_components(
           self, template_path: Path
       ) -> dict[str, ComponentInfo]:
           return dict(self._components)

       def iter_components(self) -> list[ComponentInfo]:
           return list(self._components.values())

       def global_component_roots(self) -> list[Path]:
           return [self._root]

Register the backend
~~~~~~~~~~~~~~~~~~~~

Register it after the default backend so page-tree and ``DIRS`` components resolve first and this one answers the names they do not hold.

.. code-block:: python
   :caption: config/settings.py, the COMPONENT_BACKENDS key

   from pathlib import Path

   BASE_DIR = Path(__file__).resolve().parent.parent

   NEXT_FRAMEWORK = {
       "COMPONENT_BACKENDS": [
           {
               "BACKEND": "next.components.FileComponentsBackend",
               "DIRS": [],
               "COMPONENTS_DIR": "_components",
           },
           {
               "BACKEND": "notes.backends.UiKitBackend",
               "DIRS": [str(BASE_DIR / "ui_kit")],
               "COMPONENTS_DIR": "_components",
           },
       ]
   }

Only the ``COMPONENTS_DIR`` value of the first entry takes effect, because the URL router reads the folder name it skips from that entry alone.
The ``component_backend_loaded`` signal fires once per backend instance with ``config`` and ``instance``, so a receiver can inspect what was built.

Verification
------------

Run ``uv run python manage.py check`` and confirm it reports no ``next.components`` or ``next.conf`` error.

Save ``<span class="badge">{{ text }}</span>`` as ``ui_kit/badge.djx``, restart the development server, and call ``{% component "badge" text="New" %}`` from a page template.
The page renders the badge from the ``ui_kit`` folder.

See also
--------

.. seealso::

   :ref:`topics-components` for component scope, discovery, and the file backend.
   :doc:`/content/ref/components` for the ``ComponentsBackend`` and ``ComponentInfo`` reference.
   :doc:`/content/internals/component-pipeline` for how the manager consults backends.
   :doc:`/content/howto/write-a-page-backend` for the matching recipe on the page side.
