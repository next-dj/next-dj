.. _ref-server:

Server reference
================

Module summary
--------------

``next.server`` holds the route observer, the watch-spec helpers, the filesystem roots, and the ASGI development server used by ``manage.py runserver``.
The Django wiring that activates them lives in ``next.apps`` (see :doc:`apps`).

Public API
----------

Autoreload
~~~~~~~~~~

``RouteObserver`` diffs the discovered route set whenever the reloader reports a change it judges, started by the ``autoreload_started`` signal.
Under Watchman it watches ``**/*.djx`` of the page and component roots and judges each ``file_changed`` with no thread of its own, restarting through ``trigger_reload`` when the route set moved.
Under another reloader a thread walks each root once a second and touches a sentinel file registered with the reloader through ``watch_dir``.
A per-tree signature of directory mtimes and directory count gates the rescan, so an unchanged tree reuses the cached route set.
When a page, an intercepting page, or a ``template.djx`` beside a ``page.py`` appears or goes, the server restarts, while an edit to an existing template never restarts.
The sentinel lives in ``<tmp>/next-routes-<pid>``, named after the ``runserver`` process every reloading child shares, created ``0700`` for the user alone, reused by a restarted child, and removed by ``runserver`` on every exit.
``sentinel_directory(pid)`` names that directory and ``remove_sentinel_directory(pid)`` removes it.
See :doc:`/content/internals/autoreload` for what the reloader watches.

.. automodule:: next.server.autoreload
   :members:

Watcher
~~~~~~~

``register_autoreload_watch_spec(path, glob)`` registers one extra directory and glob pair with the watcher.
Call it from your own ``AppConfig.ready`` to have additional trees watched without changing the ``next`` package.
The built-in specs for pages and filesystem components are derived from ``NEXT_FRAMEWORK`` and need no registration.
The ``sitemap.py``, ``robots.py``, ``robots.txt``, and ``scripts.py`` at the top of a page tree carry no spec, since under ``DEBUG`` the SEO and scripts managers read a source again in-process once its mtime moves, so an edit needs no restart.

``iter_all_autoreload_watch_specs`` returns the deduplicated list of built-in watch specs together with every pair registered through ``register_autoreload_watch_spec``.
Each entry is a ``(path, glob)`` tuple handed to the ``watch_dir`` method of Django's reloader.
The function emits the ``watch_specs_ready`` signal on every call so subscribers can inspect the resolved set.

.. automodule:: next.server.watcher
   :members:

Roots
~~~~~

``get_framework_filesystem_roots_for_linking`` returns the sorted unique roots of the configured page trees together with every tree the components backends report through ``watch_roots``, which for the shipped file backend are its ``DIRS`` entries.
Each root is resolved to an absolute path.
Tooling that needs to symlink or scan those directories reads them from here instead of recomputing paths.

.. automodule:: next.server.roots
   :members:

ASGI server
~~~~~~~~~~~

``serve_development(server, *, host, port, static, announce=None, options=None)`` builds the app that ``ASGI_APPLICATION`` names, or ``next.realtime.application`` over Django's handler, calls ``announce`` once the app is mounted, and runs it on ``server``.
``server`` is any object with the ``run(app, **options)`` method of ``ASGIServer``, such as ``UvicornServer()``, and it receives the server-neutral socket options alongside ``host`` and ``port``.
``asgi_server()`` builds the class ``NEXT_FRAMEWORK['DEV_SERVER']`` names, ``UvicornServer`` by default, and answers ``None`` when that default finds no uvicorn.
``server_class(path)`` returns the class a path names and raises :exc:`~django.core.exceptions.ImproperlyConfigured` for a path that does not import or names no ``ASGIServer`` class.
``server_options()`` returns the server-neutral ``max_frame_bytes`` and ``ping_interval`` options the realtime socket needs, and the ``options`` argument overrides them.
``UvicornServer`` maps them onto uvicorn's ``ws_max_size`` and ``ws_ping_interval``, and another ``ASGIServer`` maps them onto its own server or ignores them.
A CLI of a project uses these to serve the same app as ``manage.py runserver`` without a Django command.
``manage.py check`` reports a ``DEV_SERVER`` path that names no ``ASGIServer`` class as :checkcode:`next.server.E001`, and an app listed above ``next`` that ships its own ``runserver`` as :checkcode:`next.server.W001` while an ASGI server is installed.

.. automodule:: next.server.asgi
   :members:

Signals
-------

``watch_specs_ready`` fires after the reloader resolves the full watch-spec list.
The sender is the ``iter_all_autoreload_watch_specs`` function.
The single payload argument is ``specs``, the deduplicated ``(path, glob)`` list passed to the watcher.

.. automodule:: next.server.signals
   :members:
   :no-index:

See :doc:`signals` for the signal index.

See also
--------

.. seealso::

   :doc:`/content/internals/autoreload` for the reloader internals.
