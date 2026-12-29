.. _ref-system-checks:

System checks
=============

Module summary
--------------

next.dj contributes Django system checks for every subsystem.
Run them through ``uv run python manage.py check`` and the framework reports configuration mistakes with a code and a hint.
Some of them are deployment checks and answer only to ``uv run python manage.py check --deploy``, see `Check registration`_ for which ones and why.

Check registration
------------------

Each subsystem ``checks`` module registers its checks with ``@register`` on import, and Django imports them all while it loads ``INSTALLED_APPS``.
``next.apps`` imports ``next.apps.checks``, and the manifest of every other area names its own in its ``checks`` field, which ``CHECK_MODULES`` of ``next.apps.areas`` collects and ``NextFrameworkConfig.check_modules`` holds.
The modules are ``next.apps.checks``, ``next.bridge.checks``, ``next.components.checks``, ``next.conf.checks``, ``next.consent.checks``, ``next.deps.checks``, ``next.forms.checks``, ``next.pages.checks``, ``next.partial.checks``, ``next.permissions.checks``, ``next.realtime.checks``, ``next.scripts.checks``, ``next.seo.checks``, ``next.server.checks``, ``next.site.checks``, ``next.assets.checks``, and ``next.urls.checks``, beside ``next.compression.checks``, ``next.router.checks``, ``next.defer.checks``, and ``next.transactions.checks``.

``next.pages.checks``, ``next.forms.checks``, ``next.partial.checks``, ``next.router.checks``, ``next.seo.checks``, and ``next.defer.checks`` are packages rather than single modules, and importing the package imports every submodule that carries a check.
``next.pages.checks.metadata`` is a package inside the pages one and splits the same way.
The address a project imports stays the same either way.

A check function is imported from its area's ``checks`` module, since ``next.checks`` itself exports only the ``NEXT`` and ``SEO`` tags, ``register``, ``CheckCode``, and ``declared_codes``, and imports nothing of the framework beyond ``next.errors``.
Every framework check registers through ``next.checks.register`` rather than Django's, which takes the same tags and ``deploy`` flag and hands Django a check that yields to the check of an unusable setting.
A run that names apps, such as ``manage.py check notes``, keeps only the messages about a file or a class of a named app and the ones about the project as a whole.
A framework check that meets a ``SettingError`` of ``next.errors``, a value outside its shape, a dotted path that does not import, or one that names no subclass, returns no message, since the check of that value already names it.
While it runs, a read of a mistyped top-level value raises such an error too, so a check never reports on the default standing in for it.

A check that reads addresses judges ``ROOT_URLCONF`` and every URLconf of :ref:`NEXT_FRAMEWORK["URLCONFS"] <ref-settings-urlconfs>`, and its message names the URLconf once the project serves several.
A served URLconf that fails to import has no code of its own, and its error leaves ``manage.py check`` as Django lets out the one of a broken ``ROOT_URLCONF``.

.. autodata:: next.apps.areas.CHECK_MODULES
   :no-value:

The codes of those checks live apart, in the codes module each manifest names in its ``codes`` field, which ``CODE_MODULES`` collects.

.. autodata:: next.apps.areas.CODE_MODULES
   :no-value:

The deployment checks carry ``deploy=True``, so ``manage.py check`` alone never runs them and ``manage.py check --deploy`` does.

.. list-table::
   :header-rows: 1
   :widths: 40 20 40

   * - Check
     - Codes
     - Why deploy only
   * - ``check_asset_version_moves_between_deploys``
     - :checkcode:`next.partial.W006`
     - Every development checkout has the configuration it describes.
   * - ``check_runtime_bundles_deployed``
     - :checkcode:`next.assets.W011`
     - A source checkout builds the client runtime only on demand.
   * - ``check_shared_broker``
     - :checkcode:`next.realtime.W007`
     - A development server runs on the in-process default broker by design, and the check stays silent while realtime is not in use.
   * - ``check_broker_deployment``
     - The codes of the configured broker class, none for the built-in brokers
     - The ``check_deployment`` hook of a broker class flags settings that work in development but not in production.
   * - ``check_site_url_for_deploy``
     - :checkcode:`next.site.W001`, :checkcode:`next.site.W002`
     - It reads the site settings a deployment runs on, and carries the ``seo`` tag.
   * - ``check_sitemap_on_closed_site``
     - :checkcode:`next.seo.W015`
     - It reads the site settings a deployment runs on, and carries the ``seo`` tag.
   * - ``check_script_deploy``
     - :checkcode:`next.scripts.W003`
     - It reads the script settings a deployment runs on.
   * - ``check_consent_cookie_secure``
     - :checkcode:`next.consent.W001`
     - It reads the consent settings a deployment runs on.
   * - ``check_token_cache``
     - :checkcode:`next.defer.E003`
     - A development server runs one process, where a ``LocMemCache`` behind the token storage is enough.
   * - ``check_form_claims``
     - :checkcode:`next.forms.W024`
     - A development server runs one process, where a ``LocMemCache`` keeps every claim, and the check stays silent while no action is registered.
   * - ``check_form_claim_room``
     - :checkcode:`next.forms.W025`
     - A development server never fills the cache, and the check stays silent while no action is registered.
   * - ``check_connection_budget``
     - :checkcode:`next.defer.W015`
     - The connection count it states matters against the ``max_connections`` of a production server.

:checkcode:`next.pages.E007`, :checkcode:`next.components.E013`, and :checkcode:`next.partial.E007` run on every ``manage.py check``, because the page and component checks already import and compile those modules.

Every next.dj check carries the ``next`` tag.
That tag is the importable string constant ``next.checks.NEXT``, so a project check joins the framework ones by decorating itself with ``@register(NEXT)`` rather than by repeating the literal.
Run ``uv run python manage.py check --tag next`` to execute only the framework checks and skip the built-in Django and third-party ones.
Checks that also concern templates or URL patterns keep their :doc:`Django tags <django:ref/checks>` (``templates``, ``urls``) alongside ``next``, so filtering by those tags still reaches them.

A tagged run reports what a full run reports, and ``--tag next --deploy`` adds the deployment checks to it.
The ``seo`` tag, the importable constant ``next.checks.SEO``, marks every ``next.seo`` check, every page metadata check, the site checks, and :checkcode:`next.urls.E006` for a router that fails to start.
``manage.py check --tag seo`` runs those checks alone, and ``manage.py check --deploy --tag seo`` adds the deployment checks that carry the tag.
Every check that reads registrations discovers the files declaring them itself, rather than relying on a URL check having expanded the router first.

``next.testing.reset_framework`` drops every per-run check cache so the next run rebuilds from the current sources.
The cached state covers the route manager with the ``page.py`` pass memoised on it, the components manager, the collected URL patterns, the page module memo, the context and metadata registries with the settings tier, and the seo sources with their items registry.
It also covers the run memos of ``next.checks.common``, which hold the routed pages, their metadata folds, the composed page templates, and the discovered SEO roots so that the checks of one run share a single pass over the tree.

``next.pages.manager.reset_page_registrations`` and ``next.seo.manager.reset_seo_sources`` are the area resets it calls.
Most of these caches also clear on ``settings_reloaded``, which a ``NEXT_FRAMEWORK`` change through ``override_settings`` triggers.
Tests and scripts that invoke checks directly and mutate the page or component tree in place call ``reset_framework`` explicitly, since the caches otherwise freeze the scanned state for the lifetime of the process.

Silencing a check
~~~~~~~~~~~~~~~~~

Django's ``SILENCED_SYSTEM_CHECKS`` setting takes a list of check ids and drops those messages from every run, framework ids included.
An id is the exact string the message carries, :checkcode:`next.forms.W017` rather than a tag, a module path, or an area label, so one entry silences one condition and leaves every other framework check in place.
Django compares the entry with the id of each message by exact string equality, so a wrong case, a stray space, or a prefix silences nothing.
Django also ignores an entry it does not know and says nothing about it.
next.dj reports an entry that starts with ``next.`` and is no declared code as :checkcode:`next.apps.W003`, so a mistyped framework id shows up on the next ``manage.py check`` rather than staying silent for good.
An entry may be the ``CheckCode`` constant itself, ``W_FORMS_WIZARD_FIELD_COLLISION``, since a code compares and hashes as its id, so it silences the same messages as the literal :checkcode:`next.forms.W017`.
An entry that does not start with ``next.`` is left to Django, which means a mistyped id of a third-party check or of Django itself still silences nothing, and no check reports it.
The :doc:`Django settings reference <django:ref/settings>` documents the setting itself, and :doc:`django:ref/checks` covers the rest of the check framework.

Silencing answers a deliberate shape the check cannot recognise as intended, and it is the wrong answer to a defect the check names correctly.
Where a check offers a declared opt-out, the opt-out is the narrower answer, because it clears one object and leaves the check running for the rest of the project.
:checkcode:`next.forms.W017` reports that two static wizard steps declare the same field name and that ``get_all_cleaned_data()`` keeps only the last value.
A wizard that repeats a field on purpose names it in ``Meta.shared_fields``, and the check passes that field for that wizard alone, while a ``SILENCED_SYSTEM_CHECKS`` entry would mute the warning for every wizard of the project.
The :repo:`audit-forms <tree/main/examples/audit-forms>` example repeats one acknowledgement field across the steps of its wizard this way.

A silenced check stays visible in the run.
``manage.py check`` counts the messages it dropped and closes with that number, so the setting hides the text of a message and never the fact that the project runs against the advice of a check.

.. warning::

   Silencing :checkcode:`next.conf.E006` hides the one condition that means the whole ``NEXT_FRAMEWORK`` setting is unusable, so startup and the checks run on the framework defaults while every page view and form action view raises an error until the setting is a dict.

Declaring a code
~~~~~~~~~~~~~~~~

A check builds every message through a ``CheckCode``, a frozen value holding the id.
Its ``level`` is the Django message class the level letter of the id names, ``E`` for ``Error``, ``W`` for ``Warning``, and ``C``, ``D``, and ``I`` for ``Critical``, ``Debug``, and ``Info``.
``emit`` builds the message of that class with the id attached, and ``str`` of a code is its id.
A construction refuses an id that is not a dotted lowercase label, a level letter, and three digits.
A project declares codes of its own under its own label the same way, see :doc:`/content/howto/declare-your-own-check-codes`.

.. autoclass:: next.checks.CheckCode
   :members: level, emit

.. autofunction:: next.checks.declared_codes

``next.testing.code_problems`` holds a codes module to its rules, see :doc:`testing`.

Shared helpers
~~~~~~~~~~~~~~

``next.checks.common`` holds helpers reused across subsystem check modules.
The area checks modules import it directly and the area manifests reach it only through them.
The route manager and the page-tree walk live in ``next.discovery``, outside this package, because production code reads them too, and a checks module imports them from there.
The unknown-key probe behind :checkcode:`next.conf.E001`, ``errors_for_unknown_keys``, and the nested-shape error behind :checkcode:`next.conf.E005`, ``error_for_wrong_shape``, live in ``next.conf.checks``, the lowest layer every area's checks reach, and a checks module imports them from there.
``raw_scope(name)`` answers a ``NEXT_FRAMEWORK`` scope as written, ``None`` where :checkcode:`next.conf.E005` reports its shape, and ``takes_request(func)`` whether a callable setting can take the request alone, read off its signature without a call.
``RunMemo`` holds one value a check run builds once, kept while its key is the same object and dropped when the ``CHECK_RUN`` source of ``next.checks.common`` moves, which ``forget_run_memos`` and ``reset_framework`` do.

``class_problem(dotted, base)`` and ``callable_problem(dotted)`` answer why a dotted path of a setting names no subclass of ``base`` or no callable, which every check of a seam path words its error from.
``instance_problem(dotted, base)`` asks the same and builds the class without arguments, for a setting whose class takes none.
They live in ``next.conf.imports`` beside the imports they probe, so a runtime loader such as the compression manager reads them without the checks layer, and a checks module imports them from there.
``misplaced_errors`` reports each ``page.py`` or ``component.py`` declaration made outside its module kind, and ``misplaced_error`` words the error of one such call.

.. automodule:: next.checks.common
   :members:

Subsystem checks
----------------

Pages
~~~~~

The package splits by subject, one submodule per group of codes.

- ``access`` covers a ``public()`` beside a requirement of the same ``page.py``, an access declaration bound to a file that is neither a ``page.py`` of a page tree nor a ``component.py``, and a ``render()`` that refuses a visitor while its page hosts a form action or a zone and declares no guard step (:checkcode:`next.pages.E060`).
- ``contexts`` covers the ``@context`` callables of a routed ``page.py``.
- ``layouts`` covers the page-body placeholder and the root marker of a ``layout.djx``.
- ``groups`` covers the parenthesised directory names and the route groups they spell.
- ``gating`` covers what a layout, a loading UI, or the metadata reads from a deferred callable (:checkcode:`next.pages.W028`), and the status a callable without ``guard=True`` raises once a boundary defers or reloads it (:checkcode:`next.pages.W033`).
- ``intercepts`` covers the intercepting routes, whose zone checks live in ``next.partial.checks.intercepts``.
- ``loaders`` covers the ``TEMPLATE_LOADERS`` entries.
- ``metadata`` covers the ``METADATA`` settings scope and the metadata of every routed ``page.py``, split further under `Metadata and responses`_ below.
- ``modules`` covers what a ``page.py`` declares.
- ``processors`` covers the context processors a render runs.
- ``protocol`` covers a ``page.protocol()`` call outside a ``page.py`` (:checkcode:`next.pages.E061`), and tells the other checks which pages are outside the protocol.
- ``responses`` covers the response declarations of every routed ``page.py`` and the CSRF delivery, see `Metadata and responses`_ below.
- ``structure`` covers the shape of a tree on disk.

Every check of a directory name or of what a directory holds reads the tree through ``walk``, which lists each directory once per run.
A directory with no visible file outside ``__pycache__`` at any depth counts as absent there, so a removed ``(1x)/`` or ``[id]/`` draws no code even while its bytecode stays on disk.
A hidden file such as ``.gitkeep`` is no content either, and a directory that cannot be listed counts as present.
A symbolic link to a directory counts as content of the directory that holds it, whatever its target holds.

``composed`` carries no check and holds the one walk of the composed page templates that :checkcode:`next.pages.W007` and the partial checks share, a ``RunMemo`` that ``forget_run_memos`` drops.

.. automodule:: next.pages.checks
   :members:

Metadata and responses
~~~~~~~~~~~~~~~~~~~~~~

The ``metadata`` package of ``next.pages.checks`` reports a declaration the framework cannot render as intended, on every ``manage.py check``.
``scope`` owns the ``METADATA`` settings scope, ``titles`` parses every title template under every language, ``shape`` what each routed ``page.py`` declares and folds to, ``head`` the links, icons, names, and viewport, ``crumbs`` the breadcrumb a ``page.py`` of a route group declares, ``ld`` the JSON-LD graph, and ``templates`` whether a composed page renders ``{% metadata %}``.
``pages`` and ``links`` carry no check and hold the page pass and the URL predicates the checking submodules share.
Every check reads the static fold, the settings tier, and the ``metadata`` dicts of the chain, so a ``@page.metadata`` callable is validated for its shape and never called.

``next.pages.checks.responses`` reads the ``cache`` and ``headers`` of every routed ``page.py``, the ``CSRF_DELIVERY`` setting, and the composed template of every page a shared cache may hold.
A page that declares a shared ``cache`` needs ``next.middleware.SharedCacheGuardMiddleware`` in ``MIDDLEWARE`` (:checkcode:`next.pages.E057`), first or directly below ``UpdateCacheMiddleware`` (:checkcode:`next.pages.E058`).
A page that requires a login or a permission, falls under the default login, runs a guard step, or loads a ``DObject`` row at its admission answers each visitor by who they are, so a shared ``cache`` on it is :checkcode:`next.pages.E059`.
The shared-page warnings walk the composed templates through the ``composed`` memo the partial checks share, and those about the forms of such a page live in ``next.forms.checks.csrf``.
See :doc:`/content/howto/cache-pages-on-a-cdn` for shared pages from the project side.

Sitemap and robots
~~~~~~~~~~~~~~~~~~

``next.seo.checks`` reads the ``sitemap.py`` at the top of every page root, loaded through the same discovery the routes run, the module ``SEO["ROBOTS"]`` names, loaded through the manager, and the ``SEO`` settings scope.
The package splits into ``sources`` for the modules themselves and a site closed to search that still mounts a sitemap, ``sitemaps`` for what a ``sitemap.py`` lists, ``robots`` for the robots groups, ``routes`` for the addresses the routes answer and the files a static root puts before them, and ``backends`` for ``SEO``.
``roots`` carries no check and holds ``loaded_seo_roots``, which answers ``seo_manager.roots()``, the discovery the routes already hold, so a check run executes no ``sitemap.py`` or robots module again and leaves the items registry as the runtime filled it.

A route manager that fails to start is :checkcode:`next.urls.E006`, reported once, and every SEO check then answers nothing.
Every check carries the ``seo`` tag beside ``next``, and needs neither a request nor a database.
No check calls a callable ``SITE["INDEXABLE"]`` or ``SITE["URL"]``, which read as open and are judged by their signature alone, while a ``SITEMAP_BACKENDS`` backend is asked for ``sections(None)``.

The checks call the helpers the routes call, ``SitemapOptions``, ``listed_trails``, and ``is_excluded`` of ``next.seo.sitemaps`` and ``declared_rules`` of ``next.seo.robots``, so a check reports what the runtime serves.
See :doc:`seo` for the check callables.

.. automodule:: next.seo.checks
   :members:

Site
~~~~

``next.site.checks`` validates the ``SITE`` scope and warns at deploy about a missing origin, and louder about one ``ALLOWED_HOSTS = ["*"]`` hands to any client.

.. automodule:: next.site.checks
   :members:
   :no-index:

Scripts and consent
~~~~~~~~~~~~~~~~~~~

``next.scripts.checks`` reads every ``scripts.py``, the consent categories, and the composed pages that render ``{% #consented %}``, and ``next.consent.checks`` the rest of the ``CONSENT`` scope.
``next.assets.checks`` owns :checkcode:`next.assets.W012` for the tag templates the nonce reaches and :checkcode:`next.assets.W013` for the shared pages a nonce makes private, since the nonce is a static option.

.. automodule:: next.scripts.checks
   :members:
   :no-index:

.. automodule:: next.consent.checks
   :members:
   :no-index:

URLs
~~~~

.. automodule:: next.urls.checks
   :members:

Components
~~~~~~~~~~

.. automodule:: next.components.checks
   :members:

Forms
~~~~~

The package splits into ``actions`` for the registered form classes and ``@action`` handlers, ``caches`` for the caches that hold form claims and wizard drafts (:checkcode:`next.forms.E031`, :checkcode:`next.forms.W020`, :checkcode:`next.forms.W024`, :checkcode:`next.forms.W025`), ``config`` for the ``NEXT_FRAMEWORK`` keys the subsystem reads, ``FORM_RUN_BACKEND`` among them (:checkcode:`next.forms.E037` to :checkcode:`next.forms.E040`, and :checkcode:`next.forms.E041` for a backend that does not build), ``csrf`` for how a form receives its token on a page a shared cache may hold and for an action route no CSRF check guards (:checkcode:`next.forms.E030`), ``protocol`` for the actions and forms of a page outside the protocol (:checkcode:`next.forms.E032`), ``tags`` for the action names the ``{% form %}`` tags of a template spell (:checkcode:`next.forms.E027`), ``widgets`` for the component widget a field carries, the component it names (:checkcode:`next.forms.W002`) and the kind of value it binds (:checkcode:`next.forms.W003`), and ``wizards`` for the ``FormWizard`` subclasses.
``sources`` carries no check and holds the page-tree pass every reader shares, because a page-scoped registration exists only once its ``page.py`` has run.
It also lists the forms the ``widgets`` checks read, see :ref:`topics-forms-field-components-checks`.

.. automodule:: next.forms.checks
   :members:

Assets
~~~~~~

``next.assets.checks`` owns :checkcode:`next.assets.E007` for the injection policy, :checkcode:`next.assets.E008` for a tag template ``.format`` cannot fill, :checkcode:`next.assets.E012` for two co-located page-tree or component files that share one static name, :checkcode:`next.assets.W011` for a runtime bundle the storage cannot serve, :checkcode:`next.assets.W014` for a page tree that has no static key, and :checkcode:`next.assets.W015` for the co-located assets of a layout above the page tree root.
It also reports a ``JSON_SERIALIZER`` path that names no usable class as :checkcode:`next.conf.E004`.

.. automodule:: next.assets.checks
   :members:

Partial rendering
~~~~~~~~~~~~~~~~~

The package splits into ``backends`` for the ``PARTIAL_BACKENDS`` entries, ``forms`` for where a form action meets partial rendering, ``intercepts`` for the intercept bodies and zones, ``more`` for the ``{% more %}`` tags of a composed page, ``ops`` for the custom patch verbs, ``templates`` for the composed-template compile, and ``zones`` for the ``{% zone %}`` tags of a composed page.
``nodes`` holds the node walk the zone and form checks share, and both read the one-compile-per-page walk of ``next.pages.checks.composed``.
The identifiers the package emits are declared in ``next.partial.codes``, which no submodule of the package re-exports.

.. automodule:: next.partial.checks
   :members:

Permissions
~~~~~~~~~~~

``next.permissions.checks`` reads the registered predicates, ``AUTHENTICATION_BACKENDS``, and every permission name the project writes, the literal name of a ``{% has_perm %}`` tag in a composed page or a component template, the ``permission_required()`` declarations of every ``page.py`` and ``component.py``, and the guard of every form action.
It also owns :checkcode:`next.permissions.W002` and :checkcode:`next.permissions.W003` for the ``LOGIN_REQUIRED`` setting.
``next.forms.checks.actions`` holds :checkcode:`next.forms.W018` for an action nothing guards, :checkcode:`next.forms.W019` for an action outside every page tree that states no access, :checkcode:`next.forms.E021` for an action of a ``component.py`` whose permission names a context, :checkcode:`next.forms.E022` for a ``page.py`` without a body whose declaration binds neither a page nor an action, and :checkcode:`next.forms.W012` for a directory with no page and no action.
``next.partial.checks.zones`` holds :checkcode:`next.partial.E011` for a zone under a ``{% has_perm %}`` or in the body of a component that decides what it shows, beside the other zone placement checks.

.. automodule:: next.permissions.checks
   :members:

Development server
~~~~~~~~~~~~~~~~~~

``next.server.checks`` validates ``DEV_SERVER`` and warns when an app above ``next`` ships the ``runserver`` that runs.

.. automodule:: next.server.checks
   :members:

Compression
~~~~~~~~~~~

``next.compression.checks`` validates the ``COMPRESSION`` scope, its backend and exclude paths, the codings, levels, windows and libraries of its codecs, the place of ``CompressionMiddleware`` in ``settings.MIDDLEWARE``, the ``SameSite`` cookie settings compression meets, and a ``page.compress()`` call made outside a ``page.py``.
It builds the backends itself, the way the compression manager does, so the check and the request path read one configuration.

.. automodule:: next.compression.checks
   :members:

Transactions
~~~~~~~~~~~~

``next.transactions.checks`` validates the ``TRANSACTIONS`` scope every next.dj view reads, reusing the shape predicates and the ``RULE`` import of ``next.transactions``, so the check and the request path cannot disagree.
It also reports a ``page.transaction()`` outside a ``page.py`` and an ``@action(atomic=...)`` or a ``Meta.atomic`` that applies nothing (:checkcode:`next.transactions.E001`), through the same shape test the request path reads, and a database alias with ``ATOMIC_REQUESTS`` set under a ``TRANSACTIONS`` choice that stops following it (:checkcode:`next.transactions.W001`).

.. automodule:: next.transactions.checks
   :members:

Router
~~~~~~

``next.router.checks`` is a package whose submodules split by subject.
``settings`` validates the keys and the seam paths of ``ROUTER`` and its ``SPECULATION`` value, ``layouts`` the layout placeholders the slot markers wrap and the page keys a layout reads, ``paths`` the root layouts that read the request path, ``prefixes`` the ``EXCLUDE`` prefixes no route serves, ``scope`` the routes that are no page under a ``SCOPE`` of ``"all"`` and the pages the route table cannot own under ``"pages"``, ``scripts`` the inline scripts of page templates, and ``pages`` the pages that forbid every store and the ``page.router()`` calls that apply nothing.
The layout, path, prefix, scope, script, and store checks run while the router is on.

.. automodule:: next.router.checks
   :members:

Deferred boundaries
~~~~~~~~~~~~~~~~~~~

``next.defer.checks`` validates the ``DEFER`` backends and token settings, the props and the placement of client-trip calls, the bundles a page needs under the ``disabled`` script policy, the CSP nonce of a stream, the middleware that buffers a stream, and ``durable=True`` in code a deferred job runs.
``next.defer.checks.settings`` validates the shape of the ``DEFER`` scope and ``next.defer.checks.backends`` its backend paths, ``next.defer.checks.tokens`` the token seams, ``next.defer.checks.calls`` the props and the placement of client-trip calls, ``next.defer.checks.streams`` the bundles, the nonce and the buffering of a stream, and ``next.defer.checks.jobs`` the job code.
``next.defer.checks.connections`` holds the request-lane checks, the per-connection and thread-local sources no replay backend covers and the size and timeout of a PostgreSQL connection pool.
``next.defer.checks.declarations`` reports a ``page.defer()``, ``component.defer()``, or ``component.props()`` call made off its module, after running every ``page.py`` and ``component.py``, and ``next.pages.checks.gating`` the reads and the guards a page boundary splits off its shell.

.. automodule:: next.defer.checks
   :members:

Realtime
~~~~~~~~

``next.realtime.checks`` validates the ``REALTIME`` settings mapping, the ticket binding, the broker capabilities, the ``@on`` handlers that ``REALTIME['HANDLERS']`` imports, and a routed introspection endpoint (:checkcode:`next.realtime.E042`), and at deploy it flags a process-local broker (:checkcode:`next.realtime.W007`) and passes the broker ``OPTIONS`` to the ``check_deployment`` hook of the broker class.
The broker ``OPTIONS`` codes come from the ``check_options`` classmethod of the configured ``BrokerBackend`` class, which the check calls with the ``OPTIONS`` mapping.

.. automodule:: next.realtime.checks
   :members:

Apps
~~~~

``next.apps.checks`` reports the template engine wiring and a silenced id no check declares, and it holds the checks of the wiring a response leaves the server by.
Django's ``get_token`` must set the request state a read token is told by (:checkcode:`next.apps.E003`), and ``CSRF_HEADER_NAME`` must be a ``META`` key a request header sets (:checkcode:`next.apps.E004`).
An admin that stands below ``next`` in ``INSTALLED_APPS`` and lost the URLs of its models by that is reported as :checkcode:`next.apps.E008`.

.. automodule:: next.apps.checks
   :members:

Configuration
~~~~~~~~~~~~~

.. automodule:: next.conf.checks
   :members:

Bridge
~~~~~~

``next.bridge.checks`` validates the ``BRIDGE`` scope and reports an asgiref release or a Django surface the async runtime relies on that it cannot use, the URL patterns, the querysets, and the atomic blocks among them.

.. automodule:: next.bridge.checks
   :members:

Dependency injection
~~~~~~~~~~~~~~~~~~~~

The layer contributes the checks of ``next.deps.checks``, listed under `next.deps`_, among them :checkcode:`next.deps.E008` for a parameter no provider answers and :checkcode:`next.deps.E009` for a ``DUrl`` or ``DQuery`` type no text reads as, while a bad marker graph and an unregistered ``Depends`` name have no code.

.. automodule:: next.deps.checks
   :members:

.. note::

   Expect a cycle and an unregistered ``Depends`` name at **runtime**.
   A cycle raises ``DependencyCycleError``, and a ``Depends`` name nothing registered raises ``UnknownDependencyError`` with a ``Did you mean`` hint.
   A parameter no provider answers at a site the check cannot see raises ``UnansweredParameterError`` at call time rather than receiving ``None``.
   The exception reaches every injection site, which a check walking the page tree cannot.
   Troubleshooting lives in :doc:`/content/topics/dependency-injection` and :doc:`/content/faq/troubleshooting`.

Check code reference
--------------------

An id reads ``next.<area>.<level letter><number>``, as in :checkcode:`next.assets.W016`.
The area is the label of the next.dj area whose checks emit the code, the letter is ``E`` for an error or ``W`` for a warning, and the number has three digits.
Each area numbers its errors and its warnings from ``001`` apart from one another.
A code keeps its number when its condition is refined, and the id of a removed code is never reused.
One code stands for one condition, so silencing it through ``SILENCED_SYSTEM_CHECKS`` never takes an unrelated failure down with it.

Every code is declared once, as a ``CheckCode`` constant in ``next/<area>/codes.py``, with the condition written as the docstring under the constant.
The tables below render from those docstrings, one table per area, errors first and then warnings, each in the order of its numbers.
A code in one of these tables is reached from prose with ``:checkcode:`` and the id, and every row is an anchor a link can target.
To find the module that builds a message, open ``next/<area>/codes.py`` of the area in the id, then search the area package for the constant, since a few codes, such as the broker ``OPTIONS`` codes of ``next.realtime``, are built outside its ``checks`` module.

The areas are `next.apps`_, `next.assets`_, `next.bridge`_, `next.components`_, `next.compression`_, `next.conf`_, `next.consent`_, `next.defer`_, `next.deps`_, `next.forms`_, `next.pages`_, `next.partial`_, `next.permissions`_, `next.realtime`_, `next.router`_, `next.scripts`_, `next.seo`_, `next.server`_, `next.site`_, `next.transactions`_, and `next.urls`_.

``next.apps``
~~~~~~~~~~~~~

.. check-codes:: apps

``next.assets``
~~~~~~~~~~~~~~~

.. check-codes:: assets

``next.bridge``
~~~~~~~~~~~~~~~

.. check-codes:: bridge

``next.components``
~~~~~~~~~~~~~~~~~~~

.. check-codes:: components

``next.compression``
~~~~~~~~~~~~~~~~~~~~

.. check-codes:: compression

``next.conf``
~~~~~~~~~~~~~

.. check-codes:: conf

``next.consent``
~~~~~~~~~~~~~~~~

.. check-codes:: consent

``next.defer``
~~~~~~~~~~~~~~

.. check-codes:: defer

``next.deps``
~~~~~~~~~~~~~

.. check-codes:: deps

``next.forms``
~~~~~~~~~~~~~~

.. check-codes:: forms

``next.pages``
~~~~~~~~~~~~~~

.. check-codes:: pages

``next.partial``
~~~~~~~~~~~~~~~~

.. check-codes:: partial

``next.permissions``
~~~~~~~~~~~~~~~~~~~~

.. check-codes:: permissions

``next.realtime``
~~~~~~~~~~~~~~~~~

.. check-codes:: realtime

``next.router``
~~~~~~~~~~~~~~~

.. check-codes:: router

``next.scripts``
~~~~~~~~~~~~~~~~

.. check-codes:: scripts

``next.seo``
~~~~~~~~~~~~

.. check-codes:: seo

``next.server``
~~~~~~~~~~~~~~~

.. check-codes:: server

``next.site``
~~~~~~~~~~~~~

.. check-codes:: site

``next.transactions``
~~~~~~~~~~~~~~~~~~~~~

.. check-codes:: transactions

``next.urls``
~~~~~~~~~~~~~

.. check-codes:: urls

See also
--------

.. seealso::

   :doc:`/content/intro/install` for the first ``manage.py check`` run.
   :doc:`/content/faq/troubleshooting` for symptoms that map to individual ``next.*`` codes.
