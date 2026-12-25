.. _ref-components:

Components reference
====================

Module summary
--------------

``next.components`` exposes the component discovery, registration, and rendering API.
The names in this reference are grouped by their intended audience.

.. note::

   The Application imports, Framework extension, and Internal infrastructure tiers follow the public-surface rules in :ref:`faq-safe-symbols`.

Application imports
-------------------

These are the names project code uses day-to-day.

.. autodata:: next.components.component
   :no-value:

   The component decorator namespace.
   Inside a ``component.py`` use ``@component.context("key")`` to publish a value for the component template.

.. autodata:: next.components.context
   :no-value:

   The ``@component.context`` decorator, bound from ``ComponentContextManager.context``.
   It registers a context function inside a ``component.py``.

Access declarations
~~~~~~~~~~~~~~~~~~~

``component.login_required()`` and ``component.permission_required(perm, *, obj=None)`` declare the access of the ``component.py`` that calls them, and a component has no ``public()``.
``perm`` takes a name or a tuple of names as on ``page``, while ``obj`` is a string that names a prop or a ``@component.context`` value rather than a ``DObject``, since a component has no URL of its own.
A name neither provides raises ``UnknownAccessObjectError`` at render, which no check catches ahead of time since props are known only at the tag.
A refused request renders the component as an empty string, the way a ``{% has_perm %}`` block without ``else`` renders, with no redirect and no 403.
The component runs none of its contexts past the one the check reads.
An ``obj`` that neither a prop nor a keyed context names runs them all, since a keyless one may return it.
Any component with a ``component.py`` counts as one that decides what it shows, so a zone in its body is :checkcode:`next.partial.E011` and a partial request for it is refused, see :ref:`topics-permissions-zones`.
``decide(info, request, lookup=None)`` of ``next.components.access`` is the one decision every call path asks, the inline render, the shell of a deferred call, a client trip, a token reload, and the error and loading UI.
It answers an ``AccessDecision`` whose ``verdict`` is ``OPEN`` for a component without a rule, ``GRANTED`` for a passed rule, ``DENIED`` with the ``denial`` that says why, or ``PENDING`` when every requirement without an object passed and the rest waits for objects no ``lookup`` reads yet.
The shell of a deferred call refuses a signed-out visitor or a missing model permission at once, and an object requirement then runs in the job, where the context of the component reads the object.

``ComponentModuleImportError`` is raised under ``next.conf.fail_loudly`` for a ``component.py`` that failed to import, with the original exception as ``__cause__`` and the path as ``file_path``, and without it the component renders as an empty string, see :checkcode:`next.components.E013`.

.. autoclass:: next.components.ComponentModuleImportError
   :members:

``ComponentContextConflictError`` is raised at render when a keyless ``@component.context`` returns a prop of the calling tag, a reserved render key, or a ``slot_`` key, with the component as ``component``, the function name as ``function``, and the names as ``keys``, see :ref:`components-merge-guard`.

.. autoclass:: next.components.ComponentContextConflictError
   :members:

``ComponentContextCycleError`` is raised at render when context functions of one ``component.py`` read each other in a circle, before any of them runs.
It is a ``DependencyCycleError`` subclass carrying the chain of keys as ``cycle`` and the path of the ``component.py`` as ``file_path``, see :ref:`topics-context-file-order`.

.. autoclass:: next.components.ComponentContextCycleError
   :members:

.. autofunction:: next.components.get_component

.. autofunction:: next.components.collect_visible_components

.. autofunction:: next.components.load_component_template

.. autofunction:: next.components.render_component

Boundary declarations
~~~~~~~~~~~~~~~~~~~~~

``component.defer(mode="stream", *, timeout=None, props=(), tag=WrapperTag.SITE, parallel=True, tokens=None, snapshot=True)`` and ``component.props(*names)`` declare the boundary of the ``component.py`` that calls them, see :doc:`defer`.
``WrapperTag.SITE``, the default ``tag``, leaves the wrapper to the call site, which adopts the root element of the loading UI and of the content inside a table, a list, a ``select``, or an ``svg`` and wraps them in a ``div`` anywhere else, while ``tag=None`` adopts the root everywhere and a ``tag`` of a name fixes the element, see :doc:`defer` and :doc:`/content/topics/boundaries/loading`.
A ``loading.djx`` beside the component makes it a ``stream`` boundary without a declaration, and an ``error.djx`` beside it makes it an error boundary in every render.
``next.components.calls`` renders one guarded or deferred call behind its boundary, ``CallSite`` naming the call, ``ComponentErrorUI`` rendering the error UI of the component, and ``DeferredRender`` rendering the call a deferred job runs.
:doc:`/content/topics/boundaries/loading` covers the modes and the options.

Manager
~~~~~~~

``backends`` is the configured list in consultation order, and ``reload`` rebuilds it from the current ``NEXT_FRAMEWORK``.
A framework settings reload does not rebuild the manager.
It drops the cached backends along with the render pipeline and the router-walk claims, and the next access rebuilds them.
``reload`` is therefore for a caller that swaps ``COMPONENT_BACKENDS`` some other way and wants the list rebuilt on the spot.
``reload(notify=False)`` builds the same list without sending ``component_backend_loaded`` for any of the instances, which is what a caller reloading from inside a receiver of that signal passes to avoid re-entering it.

.. autoclass:: next.components.ComponentsManager
   :members:

.. autodata:: next.components.components_manager
   :no-value:

   The process-wide ``ComponentsManager`` that the template tags and the module-level helpers resolve every component through.

Framework extension
-------------------

These names are used when writing a custom component backend or a custom renderer.

Backends
~~~~~~~~

``ComponentsBackend.get_component`` and ``ComponentsBackend.collect_visible_components`` are the abstract methods every backend implements, and the module-level helpers of the same name above delegate to them through the manager.
The remaining methods carry defaults that decline, and the ``autoclass`` below renders the contract of each.
:doc:`/content/howto/write-a-component-backend` covers what leaving one alone costs a backend.

.. autoclass:: next.components.ComponentsBackend
   :members:

.. autoclass:: next.components.FileComponentsBackend
   :members:

.. autofunction:: next.components.register_components_folder_from_router_walk

The URL router calls this during the page-tree walk and application code does not invoke it directly.
It registers into the live ``components_manager``, which claims the folder on first registration, so a repeated walk over the same folder finds nothing left to do.
The manager offers the folder to each backend in configuration order and stops at the first whose ``register_walked_folder`` answers ``True``.
The system checks perform the same registration through ``ComponentsManager.register_router_walk_folder`` on the manager they read, so a check run sees every page-tree component without waiting for a router walk and without writing into the live manager.

Context pipeline
~~~~~~~~~~~~~~~~

.. autoclass:: next.components.ComponentContextManager
   :members:

.. autoclass:: next.components.ComponentContextRegistry
   :members:

Renderers
~~~~~~~~~

.. autoclass:: next.components.ComponentRenderer
   :members:

.. autoclass:: next.components.ComponentRenderStrategy
   :members:

.. autoclass:: next.components.SimpleComponentRenderer
   :members:

.. autoclass:: next.components.CompositeComponentRenderer
   :members:

.. autoclass:: next.components.ComponentTemplateLoader
   :members:

.. autoclass:: next.components.CachedComponentTemplateLoader
   :members:

.. autoclass:: next.components.renderers.TemplateSource
   :members:

``TemplateSource`` pairs the template ``text`` with the ``path`` of the file that text was read from.
A custom ``COMPONENT_TEMPLATE_LOADER`` subclass overrides ``load_source`` and returns a ``TemplateSource``, which is how the caching subclass knows which file to revalidate.

``ComponentsManager`` wires one loader into its render pipeline, the class named by ``NEXT_FRAMEWORK['COMPONENT_TEMPLATE_LOADER']``.
The default ``CachedComponentTemplateLoader`` keeps the compiled ``Template`` of each component, so a repeated render pays neither the read nor the parse.
Under ``DEBUG`` the entry is revalidated against the mtime of the file the body was read from, and an edit reaches the next render.
With ``DEBUG`` off nothing stats that file, and the compilation stands until eviction drops it.
The cache is bounded at 2048 compiled templates, the bound the visibility resolver also uses, and a ``TEMPLATES`` change drops it whole, because a compiled ``Template`` carries the engine that built it.
Naming ``ComponentTemplateLoader`` instead drops the cache and reads and parses each body on every render, for the same HTML at a higher cost.
A component backend reads template bodies through whichever loader the pipeline holds rather than substituting its own.

Internal infrastructure
-----------------------

These classes are implementation details.
They are exported for testing and advanced instrumentation.
Prefer the Application imports tier unless you are building framework tooling.

.. autoclass:: next.components.ComponentInfo
   :members:

The duplicate-name check groups by ``(scope_root, scope_relative, name)``, and the first two are exactly the scope the visibility resolver scores on, so only two components the resolver cannot tell apart collide under :checkcode:`next.components.E001`.
The same name under a deeper route trail of one tree is the documented override and stays silent.

.. autoclass:: next.components.ContextFunction
   :members:

.. autoclass:: next.components.ComponentRegistry
   :members:

.. autoclass:: next.components.ComponentVisibilityResolver
   :members:

.. autoclass:: next.components.ComponentScanner
   :members:

.. autofunction:: next.components.component_extra_roots_from_config

.. autofunction:: next.components.component_watch_roots

``component_watch_roots`` is the single reader of ``ComponentsBackend.watch_roots``, so the autoreload watcher, the link tooling, and the staticfiles finder all observe the same set of trees.

.. autofunction:: next.components.get_component_paths_for_watch

``refresh_component_files`` swaps in the boundary files, the ``loading.djx`` and ``error.djx``, every components backend finds on disk now and answers whether any changed.
The development watcher calls it once per tick, so a render never stats those files.

.. autofunction:: next.components.refresh_component_files

Nodes
-----

``next.components.nodes`` holds the bases of the nodes the ``{% component %}``, ``{% slot %}``, and ``{% set_slot %}`` tags compile to, apart from the tag library.
The tag library reaches ``next.assets``, which imports ``next.components``, so the checks behind :checkcode:`next.pages.W007` and :checkcode:`next.pages.W016` find compiled component tags through ``ComponentTagNode`` rather than importing the library.

.. automodule:: next.components.nodes
   :members:

System checks
-------------

``next.components.checks`` registers the Django system checks for the components subsystem.
They run through ``uv run python manage.py check``.

The module exports the check callables below.

- ``check_component_context_cycles``.
- ``check_component_context_registration_files``.
- ``check_component_context_reserved_parameters``.
- ``check_component_error_self_reference``.
- ``check_component_module_imports``.
- ``check_component_py_no_pages_context``.
- ``check_component_template_loader``.
- ``check_component_token_age``.
- ``check_cross_root_component_name_conflicts``.
- ``check_deferred_component_loading``.
- ``check_duplicate_component_names``.
- ``check_keyless_context_props``.
- ``check_next_components_configuration``.
- ``check_unknown_component_names``.

See :doc:`system-checks` for each check identifier, its condition, and the full autodoc of ``next.components.checks``.

Signals
-------

See :doc:`signals` and :doc:`/content/topics/signals` for the components signals.

The module ``next.components.signals`` exposes the ``django.dispatch.Signal`` instances in the table below.

.. list-table::
   :header-rows: 1
   :widths: 30 25 45

   * - Signal
     - Sender
     - Payload
   * - ``component_registered``
     - ``ComponentRegistry``
     - ``info`` (``ComponentInfo``)
   * - ``components_registered``
     - ``ComponentRegistry``
     - ``infos`` (tuple of ``ComponentInfo``)
   * - ``component_backend_loaded``
     - The component backend class
     - ``instance`` (``ComponentsBackend``), ``config`` (mapping)
   * - ``component_rendered``
     - ``ComponentsManager``
     - ``info`` (``ComponentInfo``), ``template_path`` (``Path`` or ``None``)

See also
--------

.. seealso::

   :doc:`/content/topics/components` for the topic guide.
   :doc:`/content/topics/extending` for custom backends and render hooks.
   :doc:`/content/topics/testing` for rendering components in isolation.
   :doc:`/content/internals/component-pipeline` for the discovery and render pipeline.
