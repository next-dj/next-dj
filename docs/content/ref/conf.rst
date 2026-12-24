.. _ref-conf:

Configuration reference
=======================

Module summary
--------------

``next.conf`` merges user ``NEXT_FRAMEWORK`` settings with framework defaults.
It exposes the merged-settings object, the ``DEFAULTS`` mapping and the ``USER_SETTING`` name, the cached import helper, the ``extend_default_backend`` helper, the ``fail_loudly`` predicate that every fail-loud path reads, and the ``settings_reloaded`` signal.

Public API
----------

Settings class
~~~~~~~~~~~~~~

.. automodule:: next.conf.settings
   :members:

The merge policy the class applies lives in ``next.conf.merge``, which is framework-internal.
:ref:`ref-settings-merge` states the rule a project writes settings against.

Merged values are immutable, so appending to ``next_framework_settings.PAGE_BACKENDS``, assigning into it, or mutating a nested list or mapping raises ``TypeError``.
A value of any other type, such as a set inside ``OPTIONS``, is copied rather than frozen, so it stays editable and only the copy handed to you changes.
They remain a ``list`` and a ``dict``, so ``isinstance`` checks, equality against a plain container, and ``json.dumps`` keep working, and only mutation is refused.
The concrete types are ``FrozenList`` and ``FrozenDict`` from ``next.conf.frozen``, which is framework-internal and carries no stability guarantee.
The guard covers ordinary mutation rather than a determined caller, because an unbound call such as ``list.append(value, item)`` still reaches the underlying container.

Rebinding a key on the settings object is refused as well, and by a different exception.
``next_framework_settings.PAGE_BACKENDS = [...]``, or an assignment to any other declared key, raises ``AttributeError`` naming ``settings.NEXT_FRAMEWORK`` as the place to change, where mutating a container a read handed back raises ``TypeError``.

To change a value, change ``settings.NEXT_FRAMEWORK`` and call ``next_framework_settings.reload()``, which Django's ``override_settings`` already does on entry and exit.
A ``NEXT_FRAMEWORK`` value that refers back to itself cannot be frozen and raises :exc:`~django.core.exceptions.ImproperlyConfigured` naming the self-referential value.

To edit a value of your own instead, copy the merged one first.
``list()`` and ``dict()`` thaw the top level, :func:`copy.copy` returns the same kind of shallow plain container that those two build, and :func:`copy.deepcopy` thaws every level below it.
Pickling round-trips a merged value frozen.

Defaults
~~~~~~~~

.. automodule:: next.conf.defaults
   :members:

Scopes
~~~~~~

The nested scopes ``METADATA``, ``REALTIME``, ``SITE``, ``SEO``, and ``CONSENT`` are read through ``next.conf.scopes`` alone.
``scope_value(name, key)`` answers one key of a scope, the entry of ``DEFAULTS`` where the project leaves the key out.
``DEFAULTS`` holds every key of every scope, so the defaults live in one place and a consumer never spells a fallback of its own.
``AUTO`` of ``next.conf.defaults`` is the one ``"auto"`` constant the defaults of ``SITE["INDEXABLE"]``, ``CSRF_DELIVERY``, ``CONSENT["SERVER_RENDER"]``, ``TRANSACTIONS["SAFE"]``, and ``TRANSACTIONS["UNSAFE"]`` hold and the site, consent, and transactions areas compare against.

.. automodule:: next.conf.scopes
   :members:

Scope shapes and typed readers
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

``next.conf.shapes`` is the one machinery that describes the shape of a nested scope.
A ``Shape`` holds the predicate a key must pass and the words an error names the key by, and a ``Section`` is a nested mapping of shapes.
A section owned by a backend other than its default may hold keys of its own, so the walk names no unknown key there, and still checks every key the framework reads.

``misfits(scope, section, defaults)`` walks a scope against its section and answers a ``Misfit`` for every value outside its shape and every key the section does not know.
``pick(scope, key, usable, defaults)`` reads one value, answers its default when the scope leaves the key out, and raises ``SettingShapeError`` for a value the predicate refuses.
The system checks :checkcode:`next.conf.E001` and :checkcode:`next.conf.E005` report the misfits.
The readers below walk the same shapes at their first read and raise ``SettingShapeError`` for a value outside its shape.
A key the section does not know raises nothing there.

The typed readers below read one scope each, again once the merged mapping moves.

- ``router_settings()`` of ``next.conf.router`` returns ``RouterSettings``, and ``router_enabled()`` answers ``ROUTER["ENABLED"]``.
- ``compression_settings()`` of ``next.conf.compression`` returns ``CompressionSettings``.
- ``boundary_settings()`` of ``next.conf.boundaries`` returns ``BoundarySettings``.
- ``loader_settings()`` of ``next.conf.loader`` returns ``LoaderSettings``.
- ``bridge_settings()`` of ``next.conf.bridge`` returns ``BridgeSettings``.

``next.conf.transactions`` holds the shape of ``TRANSACTIONS`` and its atomic modes.
``next.conf.defer`` reads ``DEFER`` one value at a time, ``defer_option(*path)`` answering the value at a path, and ``defer_count`` and ``defer_seconds`` the typed forms.
A string choice of these scopes is a ``StrEnum`` that equals the string a project writes.

.. autoclass:: next.conf.router.RouterScope
   :no-special-members:

.. autoclass:: next.conf.router.PrefetchMode
   :no-special-members:

.. autoclass:: next.conf.router.PressMode
   :no-special-members:

.. autoclass:: next.conf.router.ForeignMode
   :no-special-members:

.. autoclass:: next.conf.router.InterceptMode
   :no-special-members:

.. autoclass:: next.conf.router.LinkPass
   :no-special-members:

.. autoclass:: next.conf.router.Eagerness
   :no-special-members:

.. autoclass:: next.conf.compression.StreamOwner
   :no-special-members:

.. autoclass:: next.conf.compression.TopicMode
   :no-special-members:

.. autoclass:: next.conf.shapes.Shape

.. autoclass:: next.conf.shapes.Section

.. autoclass:: next.conf.shapes.Misfit

.. autofunction:: next.conf.shapes.misfits

.. autofunction:: next.conf.shapes.pick

Helpers
~~~~~~~

.. automodule:: next.conf.helpers
   :members:

Import utilities
~~~~~~~~~~~~~~~~

.. autofunction:: next.conf.imports.import_class_cached

``import_callable`` is the one reading of a dotted path that names a callable, such as a ``SITE["URL"]`` rule, and answers ``None`` for a path that does not import or names no callable, so the system checks report the value rather than the read raising.

.. autofunction:: next.conf.imports.import_callable

``import_target`` and ``import_backend_class`` import a dotted path with any failure of the module folded into ``ImportError``, so a raising module neither aborts a check run nor the request that loads it.
``class_fault`` answers why an imported object is no concrete subclass of a base, and ``class_problem`` and ``callable_problem`` combine the import and the test into the reason a system check reports.
``instance_problem`` also builds the class without arguments and answers why the constructor raises.

``next.conf.imports.clear_import_cache`` is framework-internal.
``import_class_cached`` follows the ``FRAMEWORK`` source of ``next.caches``, so ``next_framework_settings.reload()`` drops the cached imports by moving it, and the helper clears them by hand.

Signals
-------

See :doc:`signals` for the ``settings_reloaded`` signal.

``settings_reloaded`` runs every receiver, logs every later error through ``next.conf.signals`` with the receiver named, and re-raises the first one, see :ref:`topics-signals`.

See also
--------

.. seealso::

   :doc:`settings` for the full ``NEXT_FRAMEWORK`` key catalog.
   :doc:`/content/topics/extending` for the helper patterns.
