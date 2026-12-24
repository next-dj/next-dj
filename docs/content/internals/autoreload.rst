.. _internals-autoreload:

Autoreload
==========

The development server watches the filesystem and restarts when the route set changes.

.. contents::
   :local:
   :depth: 2

Overview
--------

The autoreload pipeline runs only when ``runserver`` boots with autoreload enabled.
It collects watch specs from every subsystem, registers them with Django, and reacts to filesystem events.

Pipeline
--------

.. mermaid::

   flowchart TB
       Boot[runserver boots] --> Collect[iter_all_autoreload_watch_specs]
       Collect --> Specs[Watch specs]
       Specs --> WatchReady[(watch_specs_ready)]
       Specs --> Watcher[Django autoreload]
       Watcher -- python module change --> ProcessRestart[Django reloader restarts process]
       Boot --> Observer[RouteObserver diffs route set]
       Observer -- changed --> Restart[restarts through the reloader]
       Restart --> Watcher

Startup integration
-------------------

The ``server`` area manifest names ``watch_next_filesystem`` of ``next.server.autoreload`` as the receiver of Django's ``autoreload_started`` signal, and ``NextFrameworkConfig.ready`` connects it with a ``dispatch_uid``, so a second call connects nothing twice.
When the development server starts, the receiver hands the watch specs to the reloader through ``watch_dir`` and starts a ``RouteObserver``.

The observer replaces no Django class.
Under Django's Watchman reloader it watches ``**/*.djx`` of the page and component roots through ``watch_dir`` and connects to ``file_changed``, so a ``.djx`` change runs one pass on the reloader's own thread and restarts through ``trigger_reload`` only when the route set moved.
Under any other reloader a thread polls one walk per root each second and touches a sentinel file the reloader watches.
The sentinel sits in ``<tmp>/next-routes-<pid>``, named after the ``runserver`` process, so a restarted child reuses it, and it is created ``0700`` and refused when another user holds the path.
``runserver`` removes it on every exit, since a child that ends in ``os._exit`` runs no cleanup of its own.

Modules
-------

Runtime
~~~~~~~

``next.server.autoreload``.
   ``watch_next_filesystem`` is the ``autoreload_started`` receiver that hands the watch specs to the reloader and starts a ``RouteObserver``.
   ``RouteObserver`` compares the discovered route set from one pass to the next, judging Watchman's ``file_changed`` events or polling on a thread of its own, and restarts the server when it changed.
   ``sentinel_directory`` and ``remove_sentinel_directory`` name and remove the sentinel directory of a polled reloader.

``next.server.watcher``.
   ``iter_all_autoreload_watch_specs`` returns the deduplicated list of built-in specs plus pairs registered through ``register_autoreload_watch_spec``, as the worked example in :ref:`topics-extending` shows.

``next.server.roots``.
   ``get_framework_filesystem_roots_for_linking`` returns the canonical page and component directory roots for build tooling.

``next.server.signals``.
   ``watch_specs_ready`` fires on every call to ``iter_all_autoreload_watch_specs`` after the spec list is built.
   The sender is the function itself, so a receiver connected with ``sender=iter_all_autoreload_watch_specs`` fires only for that aggregation.

Watch specs
-----------

A watch spec is a tuple of a root path and one glob pattern.
``_iter_default_autoreload_watch_specs`` is an internal helper of ``next.server.watcher`` that builds the built-in set.
User code calls ``iter_all_autoreload_watch_specs`` instead, which wraps the built-in set with the registered extra specs.

The page roots are the trees every configured router reports through ``page_roots``, the trees it serves URLs from.
A tree no router routes is not watched, because no edit under it can change a response.
A backend that does not implement ``page_roots`` reports no tree and is therefore not watched at all.
The system checks walk exactly that set and no tree beyond it.
A ``pages`` directory beside the working directory that no router routes is neither watched nor walked, and :checkcode:`next.pages.W002` names it instead.

Every read of a router here is guarded, and the guard drops a value of the wrong type instead of passing it on.
``runserver`` boots and the staticfiles finder answers a path even when a backend raises from ``page_roots`` or ``components_folder_name``, and equally when it answers the wrong shape.
The failure costs that backend its trees and nothing else.
``collectstatic`` is the exception, since it asks every router for its trees first and stops with the error of one that raises, so it publishes no incomplete set.
A failure of a router read is logged per backend and subject at the ``FailureLog`` rate rather than per tick, see :ref:`topics-failure-containment`.

- Each page root contributes a ``**/page.py`` spec.
- Each page root paired with the name its router returns from ``components_folder_name`` contributes a ``**/<components-folder>/**/component.py`` spec, ``_components`` by default.
  A router that returns ``None`` there contributes no component spec.
- Each extra component root from ``COMPONENT_BACKENDS`` contributes a ``**/component.py`` spec.

Only Python entrypoints are watched.
``.djx`` templates and co-located assets are deliberately omitted from the specs.
Templates are re-read on render, and under ``DEBUG`` the page and component layers invalidate their cached compilation against the source mtime, so a saved edit shows up on the next request, while with ``DEBUG`` off it takes a restart.
The reloader never restarts on an edit to an existing template, only on a template that appears or goes beside a ``page.py``.
The tree-top sources, ``sitemap.py`` and ``scripts.py``, are omitted as well, because they reload in process without restarting ``runserver``.
While ``DEBUG`` is on, every SEO route compares the modification times of the SEO sources with the ones they were loaded at, every page render does the same for ``scripts.py``, and a file that appeared, went, or moved is read again on that request, see :doc:`seo-pipeline`.

``iter_all_autoreload_watch_specs`` appends the specs registered through ``register_autoreload_watch_spec``.
It deduplicates the combined list by resolved path and glob, then emits ``watch_specs_ready`` with the final list.

Reload decisions
----------------

The kinds of change below reach the running development server.

Python module change.
   Django's reloader restarts the process.
   The framework re-imports every page and component at boot.

Route set change.
   ``RouteObserver`` diffs the discovered route set on each ``.djx`` change Watchman reports, or once a second under a polled reloader.
   A per-tree signature of directory mtimes and directory count gates the rescan, so an unchanged tree reuses the cached route set.
   A page directory that appears or goes, an intercepting page that appears or goes, and a ``template.djx`` that appears or goes beside a ``page.py`` restart the process even when no watched Python source changed.
   The first pass runs when the reloader starts, so a page created right after counts.

Boundary files.
   A ``loading.djx`` or ``error.djx`` that appears or goes beside a component moves the mtime of its directory.
   Each pass compares the directory signatures of the page trees and of the component roots, and calls ``refresh_component_files`` only when they changed shape, so a render never stats those files.

A scan that raises ``OSError``, ``ImportError``, or ``ValueError`` costs that pass its route-set comparison.
The observer logs the reason at debug level, keeps the set collected by the previous pass, and the reloader carries on watching ``.py`` files, so a tree that cannot be walked never stops the development server.

The route set diff is taken by ``RouteObserver`` from the configured page roots.
A custom router that builds routes from another source rebuilds them through ``route_manager.reload``, which is the public API covered in :doc:`/content/howto/reload-routes-from-code`.

Router lifetime
~~~~~~~~~~~~~~~

Reading the page roots builds one router per ``PAGE_BACKENDS`` entry, and a router answers about the disk it probed while it was built.
With ``DEBUG`` off the routers are held until the configuration behind them changes, so a static lookup and an observer pass stop paying for a build per read.
A settings reload, a change of ``BASE_DIR``, and ``route_manager.reload`` each build them again.
A build that dropped an entry is held by nothing, so a router that failed while the apps were still loading is tried again on the next read rather than staying out of the watch list for good.

With ``DEBUG`` on nothing is held.
Every read builds the routers again, which is what makes a page tree created, moved, or removed under the development server reach the very next pass, whether it comes from ``DIRS``, from an application, or from ``BASE_DIR``.
A page created inside a tree that is already watched needs no rebuild at all, because the observer rescans the watched trees on every pass and notices the new route.

What is held whatever ``DEBUG`` is set to is the resolution of the trees the routers report.
A root symlink re-pointed at another release therefore reaches the watcher only after a restart or a reconfigure.

Memos and reloads
~~~~~~~~~~~~~~~~~

An in-process reload drops what it invalidates through the sources of ``next.caches``, see :ref:`internals-process-state`.
``route_manager.reload`` moves ``ROUTES`` before it sends ``routes_reloaded``, and a settings reload moves ``SETTINGS`` and ``FRAMEWORK`` before it sends ``settings_reloaded``, so a receiver of either signal already reads fresh memos.
A memo of a file read keeps the mtime stamp it was read under and revalidates against it while ``DEBUG`` is on, so a template edit needs no source at all.

Extension points
----------------

- Register extra ``(path, glob)`` pairs from ``AppConfig.ready`` through ``register_autoreload_watch_spec``.
- Build an in-process cache of route data on ``next.caches`` with ``depends=(ROUTES,)``, so a router rebuild drops it, or subscribe to ``routes_reloaded`` for work beyond a drop.
- Subscribe to ``watch_specs_ready`` for diagnostic logging during development.

See also
--------

.. seealso::

   :doc:`/content/topics/file-router` for the hot reload semantics.
   :doc:`/content/howto/reload-routes-from-code` for the public API.
   :doc:`/content/ref/apps` for the startup wiring.
