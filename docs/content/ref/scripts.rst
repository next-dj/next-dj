.. _ref-scripts:

Scripts and consent reference
=============================

Module summary
--------------

``next.scripts`` discovers the ``scripts.py`` of every page tree and plans which scripts a render writes into the head and which it hands the runtime.
``next.consent`` reads the visitor's consent per category through a pluggable backend and injects it as a ``Consent`` parameter.
:doc:`/content/topics/scripts/index` is the guide.

Scripts
-------

``Script`` is one third-party script and ``Strategy`` the moment it loads.
The scripts are written in the order their ``scripts.py`` declares them.
The ``BLOCKING`` scripts run in that order among themselves, and so do the ``DEFER`` ones.
An ``ASYNC`` script, the default, runs as soon as it arrives.
``ALLOWED_ATTRS`` with any ``data-*`` name is what ``attrs`` may carry.
``ScriptsSourceImportError`` names a ``scripts.py`` that failed to import.

.. automodule:: next.scripts.markers
   :members: Script, Strategy, HEAD_STRATEGIES, ALLOWED_ATTRS, SCRIPT_ATTR, allowed_attr

.. automodule:: next.scripts.errors
   :members:

The manager
~~~~~~~~~~~

``scripts_manager`` walks the routed page trees of the route manager and loads the ``scripts.py`` of each tree once.
Under ``DEBUG`` it loads a file again when its mtime moves.
Its ``render`` answers the head tags and the reserved payload entries of one render.
The source loads through ``load_tree_source`` of ``next.utils``, the loader the SEO sources share.
A ``ScriptsManager`` built without a registry keeps one of its own.
``forget_scripts`` drops every discovered tree, attached to the ``FRAMEWORK`` and ``ROUTES`` sources of ``next.caches``, so ``next.testing.reset_framework`` drops them for a test.
The next render walks the trees again and executes only the ``scripts.py`` files whose mtime moved, the rest kept as read.
A client-rendered ``{% #consented %}`` body leaves a ``GatedNote`` for each script it holds back, and ``render`` turns them into manifest entries in the category of the block.
The asset injector reaches it as the ``scripts`` provider of ``next.ports.page_scripts``, see :doc:`ports`, so ``next.assets`` never imports ``next.scripts``.

.. automodule:: next.scripts.manager
   :members: ScriptsManager, GatedNote, scripts_manager, forget_scripts

Consent
-------

``Consent`` is the frozen value a visitor's choice reads as, ``granted`` holding ``necessary`` always and ``decided`` staying false until the visitor chooses.
``allows(category)`` answers one category, false for a blank one, and reads a name of several space-separated categories as all of them.
A template reads ``consent.marketing`` through ``__getitem__``, which answers the same.
``joint_category(*names)`` builds the space-separated name of a script that waits for several categories.
``get_consent(request)`` answers the consent of a request, read once and kept to the configured categories, and ``consent_categories()`` the configured list with ``necessary`` first.
``NECESSARY`` names that category, and ``UNDECIDED`` is the ``Consent`` of a visitor who has not chosen yet.

.. automodule:: next.consent.markers
   :members:

.. autofunction:: next.consent.get_consent

.. autofunction:: next.consent.consent_categories

Backends
~~~~~~~~

A ``ConsentBackend`` takes its whole ``CONSENT`` entry, exposes ``OPTIONS`` as ``options``, and reads a ``Consent`` off a request, which is the one method a subclass implements.
``client_config()`` answers the entries the backend adds to ``$consent``, nothing by default, and the categories and the choice win over an entry of the same name.
The consent manager reads ``client_config()`` once per backend instance, so its entries depend on the settings alone.
The runtime keeps the choice only in its consent cookie, so a backend that reads something else gets nothing back from the browser.
``CookieConsentBackend`` reads the ``2:<a>|<b>:<seconds>`` cookie the runtime writes.
Its ``cookie()`` answers the name, age, and flags the runtime writes the cookie with, which is the ``cookie`` entry its ``client_config()`` adds.
Under a backend that adds no ``cookie`` entry, the runtime keeps its cookie of the choice under the default name and age.
A backend that raises or answers anything but a ``Consent`` reads as ``UNDECIDED``, and under ``DEBUG`` or ``STRICT_LOADING`` the failure raises instead, see :ref:`topics-failure-containment`.

.. automodule:: next.consent.backends
   :members:

Injection
~~~~~~~~~

``ConsentProvider`` fills a parameter annotated ``Consent`` and follows ``server_mode(request)`` of ``next.consent.manager``, the one answer the tags and the scripts render read as well.
Where the server does not read the cookie, a shared page under ``"auto"`` and every page under ``SERVER_RENDER = False``, it answers ``UNDECIDED``.
Every other read marks the response ``Vary: Cookie``, and under ``True`` a shared page is then sent with ``Cache-Control: private``.

.. automodule:: next.consent.providers
   :members:

Checks
------

``next.scripts.checks`` reads every ``scripts.py`` and the ``{% #consented %}`` blocks of the composed pages, and ``next.consent.checks`` the ``CONSENT`` scope, the category list included.
``next.assets.checks`` owns the checks about the CSP nonce, and :doc:`system-checks` lists every code.

.. automodule:: next.scripts.checks
   :members:

.. automodule:: next.consent.checks
   :members:

Signals
-------

``scripts_registered`` is sent when the registry takes a tree's ``scripts.py``, with the ``root``, ``source``, and ``scripts`` keyword arguments and the ``ScriptsRegistry`` class as sender.
A tree without a ``scripts.py`` sends nothing.
``consent_backend_loaded`` is sent when the consent backend is built, with the ``config`` and ``instance`` keyword arguments.

.. automodule:: next.scripts.signals
   :members:
   :no-index:

.. automodule:: next.consent.signals
   :members:
   :no-index:

See also
--------

.. seealso::

   :doc:`/content/topics/scripts/index` for the guides.
   :doc:`/content/howto/write-a-vendor-adapter` for a vendor built on ``Script``.
   :doc:`client-extras` for the browser side.
   :doc:`settings` for ``CONSENT`` and ``CSP_NONCE``.
   :doc:`template-tags` for ``{% script %}``, ``{% #consented %}``, and ``{% collect_head %}``.
