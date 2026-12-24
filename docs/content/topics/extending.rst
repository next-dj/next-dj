.. _topics-extending:

Extending
=========

next.dj exposes the extension mechanisms listed below.
Each section below states what its mechanism replaces and where to register it.
Every class, function, and slot this page tells an extension to subclass, register, or import is documented under :doc:`/content/ref/index`, which makes it public API on the terms :ref:`faq-safe-symbols` states.

.. contents::
   :local:
   :depth: 2

.. _topics-extending-first:

Your first extension
--------------------

The smallest extension is an installed application whose ``deps.py`` registers a named dependency.
This one hands every page the request id that a proxy in front of the project sets.

.. code-block:: python
   :caption: next_requestid/deps.py

   from django.http import HttpRequest

   from next.deps import current_resolver

   @current_resolver().dependency("request_id")
   def request_id(request: HttpRequest) -> str | None:
       return request.headers.get("X-Request-Id")

An adopter adds ``"next_requestid"`` to ``INSTALLED_APPS``, and any page or form handler asks for the value with ``Depends("request_id")``.
The framework imports the ``deps.py`` of every installed application at startup, so the package needs no ``AppConfig.ready`` code.

.. code-block:: python
   :caption: next_requestid/tests/test_deps.py

   from django.test import RequestFactory

   from next import Depends
   from next.deps import current_resolver

   def tagged(request_id: str | None = Depends("request_id")) -> str | None:
       return request_id

   def test_request_id_reads_the_header() -> None:
       request = RequestFactory().get("/", headers={"X-Request-Id": "abc"})
       resolved = current_resolver().resolve_dependencies(tagged, request=request)
       assert tagged(**resolved) == "abc"

The test resolves a callable the way a page render does, so it fails as soon as the dependency is gone or renamed.
`Packaging an extension`_, `Settings of your extension`_, and `Testing your extension`_ below take the package past this first step.

.. _topics-extending-choosing:

Choosing between mechanisms
---------------------------

Find the task, and the row names the mechanism and the page that walks through it.

.. list-table::
   :header-rows: 1
   :widths: 40 35 25

   * - Task
     - Mechanism
     - Walkthrough
   * - Hand every page and handler one shared value
     - Named dependency in ``deps.py``
     - `Your first extension`_
   * - Fill parameters that carry a marker of your own
     - ``RegisteredParameterProvider`` subclass in ``deps.py``
     - :doc:`dependency-injection`
   * - Change how an injected parameter is filled
     - ``DependencyResolver`` subclass under ``DEPENDENCY_RESOLVER``
     - :doc:`dependency-injection`
   * - Add a source of URL patterns
     - ``PageBackend`` subclass under ``PAGE_BACKENDS``
     - :doc:`/content/howto/write-a-page-backend`
   * - Change how a path is matched against the built patterns
     - ``URLResolver`` subclass under ``URL_RESOLVER``
     - `Strategies`_
   * - Change how a component template is read or cached
     - ``ComponentTemplateLoader`` subclass under ``COMPONENT_TEMPLATE_LOADER``
     - `Strategies`_
   * - Read page templates of another file type
     - ``TemplateLoader`` subclass under ``TEMPLATE_LOADERS``
     - :doc:`/content/howto/add-a-custom-template-loader`
   * - Recognise a new asset extension
     - ``default_kinds`` registry
     - :doc:`/content/howto/add-a-new-asset-kind`
   * - Recognise a new asset filename next to a page, layout, or component
     - ``default_stems`` registry
     - :doc:`/content/howto/add-a-custom-stem`
   * - Change how asset tags land in HTML
     - Asset backend under ``ASSET_BACKENDS``
     - :doc:`/content/howto/write-an-asset-backend`
   * - Vary asset URLs by request
     - Request-aware asset backend
     - :doc:`/content/howto/build-a-custom-asset-backend`
   * - Encode the JS context another way
     - Serializer under ``JS_CONTEXT_SERIALIZER``
     - :doc:`/content/howto/override-the-js-context-serializer`
   * - Validate every dispatch
     - Form action backend under ``FORM_ACTION_BACKENDS``
     - :doc:`/content/howto/write-a-form-action-backend`
   * - Log every dispatch or inspect every rendered page
     - Receiver of ``action_dispatched`` or ``page_rendered``
     - :doc:`/content/howto/observe-framework-signals`
   * - Persist wizard drafts elsewhere
     - ``FormWizardBackend`` subclass under ``FORM_WIZARD_BACKEND``
     - `Backends`_
   * - Change the patch wire format, or add a patch verb
     - Partial protocol backend under ``PARTIAL_BACKENDS``, or ``register_patch_op``
     - :doc:`/content/topics/partial-rendering/extending`
   * - Carry realtime topics through another store
     - ``BrokerBackend`` subclass under ``REALTIME["BROKER"]``
     - :doc:`/content/howto/write-a-broker-backend`
   * - Bind tickets to your own identity
     - ``TicketBinding`` subclass under ``REALTIME["TICKET_BINDING"]``
     - :doc:`/content/howto/bind-tickets-to-your-own-identity`
   * - Run boundary jobs on a pool of your own
     - ``BoundaryExecutor`` subclass under ``DEFER["EXECUTOR"]``
     - :doc:`/content/ref/defer`
   * - Admit or shed boundary jobs differently
     - ``Admission`` subclass under ``DEFER["ADMISSION"]``
     - :ref:`ref-defer-admission`
   * - Keep boundary token state in another store
     - ``TokenStorage`` subclass as the ``STORAGE`` of ``DEFER["TOKENS"]``
     - :doc:`/content/howto/replace-the-boundary-token-storage`
   * - Report boundary failures to a tracker
     - Callable under ``BOUNDARIES["REPORTER"]``
     - :doc:`/content/howto/send-boundary-failures-to-sentry-and-tracing`
   * - Serve another response coding
     - ``CompressionBackend`` subclass under ``COMPRESSION["BACKENDS"]``
     - :doc:`/content/topics/compression`
   * - Add a per-page setting a section names once for every page below it
     - ``PageDeclaration``
     - :doc:`/content/howto/add-a-page-declaration`
   * - Add head tags or init payload entries to every page
     - Page script provider on ``page_scripts``
     - `Page script providers`_
   * - Rewrite the HTML of every page
     - Page pass on ``page_passes``
     - `Page passes`_
   * - Act on every page request, its response included
     - Participant through ``register_participant``
     - `Lifecycle participants`_
   * - Change what one subsystem hands another
     - Wrapper set on a port slot from ``AppConfig.ready``
     - `Ports`_
   * - Watch extra directories during development
     - ``register_autoreload_watch_spec``
     - `Autoreload watch specs`_
   * - Validate the settings of your extension
     - System check under check codes of your own
     - :doc:`/content/howto/declare-your-own-check-codes`

The mechanisms
--------------

Backend.
   Replace or augment a complete subsystem.
   Used for the subsystems the table under `Backends`_ lists, the :doc:`asset pipeline <assets/index>` and the :doc:`partial patch protocol <partial-rendering/index>` among them.

Registry.
   Add new entries to a global list at startup.
   Used for asset kinds, custom stems, template loaders, :ref:`page declarations <howto-add-a-page-declaration>`, and :doc:`dependency injection <dependency-injection>` providers.

Strategy.
   Swap one algorithm a setting names by dotted path.
   Used for the algorithms and the JS context serializer the table under `Strategies`_ lists.
   The contract a strategy meets is an abstract base class to subclass or a ``Protocol`` a class satisfies by its methods alone, and its settings key declares which.

Signal.
   Observe a lifecycle event without changing it.
   Used for audit, observability, cache invalidation, and cross-app coordination.

Port.
   Replace the implementation one subsystem calls another through, or join a ranked list every page render runs.
   Used for the slots the table under `Ports`_ lists, for :ref:`page script providers <topics-extending-page-scripts>`, and for :ref:`page passes <topics-extending-page-passes>`.

Participant.
   Take part in every page request.
   Used for the client router, deferred boundaries, the partial protocol, and the transaction policy, and open to a project the same way.

Backends
--------

A backend implements a complete subsystem.
Subclass the base class listed for its family and register the dotted path in ``NEXT_FRAMEWORK``.

.. list-table::
   :header-rows: 1
   :widths: 30 35 35

   * - Subsystem
     - Setting
     - Base class
   * - URL routing
     - ``PAGE_BACKENDS``
     - ``next.urls.PageBackend``
   * - Components
     - ``COMPONENT_BACKENDS``
     - ``next.components.ComponentsBackend``
   * - Forms dispatch
     - ``FORM_ACTION_BACKENDS``
     - ``next.forms.FormActionBackend``
   * - Asset pipeline
     - ``ASSET_BACKENDS``
     - ``next.assets.AssetBackend``
   * - Partial protocol
     - ``PARTIAL_BACKENDS``
     - ``next.partial.PartialProtocolBackend``
   * - Form wizard drafts
     - ``FORM_WIZARD_BACKEND``
     - ``next.forms.FormWizardBackend``
   * - Sitemap sections
     - ``SEO["SITEMAP_BACKENDS"]``
     - ``next.seo.SitemapBackend``
   * - Visitor consent
     - ``CONSENT["BACKEND"]``
     - ``next.consent.ConsentBackend``
   * - Realtime broker
     - ``REALTIME["BROKER"]``
     - ``next.realtime.BrokerBackend``
   * - Ticket binding
     - ``REALTIME["TICKET_BINDING"]``
     - ``next.identity.TicketBinding``
   * - Development server
     - ``DEV_SERVER``
     - ``next.server.asgi.ASGIServer``
   * - Response compression
     - ``COMPRESSION["BACKENDS"]``
     - ``next.compression.CompressionBackend``
   * - Boundary job pool
     - ``DEFER["EXECUTOR"]``
     - ``next.defer.BoundaryExecutor``
   * - Boundary job admission
     - ``DEFER["ADMISSION"]``
     - ``next.defer.Admission``
   * - Streaming delivery
     - ``DEFER["DELIVERY"]``
     - ``next.defer.DeliveryPolicy``
   * - Server probe
     - ``DEFER["SERVER"]``
     - ``next.defer.ServerProbe``
   * - Boundary tokens
     - ``DEFER["TOKENS"]``
     - ``next.defer.BoundaryTokenBackend``
   * - Response deadline carrier
     - ``DEFER["DEADLINE_CARRIER"]``
     - ``next.defer.DeadlineCarrier``
   * - Replayed thread state
     - ``DEFER["THREAD_STATE"]``
     - ``next.defer.ThreadState``
   * - Replayed connection state
     - ``DEFER["CONNECTION_STATE"]``
     - ``next.defer.ConnectionState``

Each base is spelled the way a project imports it, and the reference page of its subsystem documents it.
A deeper module path is public too wherever a reference page documents its module, as :ref:`faq-safe-symbols` states, and a breaking change to either is listed under the breaking changes of the release notes, see :ref:`misc-project-status-stability`.
:doc:`/content/ref/defer` states the contract of every ``DEFER`` base.

A backend always implements the full contract, and a class outside the family of its base is rejected with :class:`~django.core.exceptions.ImproperlyConfigured`.
A custom backend usually subclasses the default so it inherits every default behaviour.
Every base except ``ASGIServer`` is an abstract base class that declares the methods a subclass must implement, and ``ASGIServer`` is a protocol a ``DEV_SERVER`` class satisfies with a ``run(app, **options)`` method.
:doc:`/content/ref/settings` states the shape of each key, the families that load differently, such as ``COMPRESSION["BACKENDS"]`` and the singular ``FORM_WIZARD_BACKEND``, and the check codes a misconfigured entry draws.

Beyond the abstract methods, a base class carries optional hooks whose defaults decline.

``ComponentsBackend`` carries the widest set of hooks beside its abstract methods, and leaving one alone keeps the backend out of the diagnostics that hook feeds.
:doc:`components` states what each hook answers and works through a backend that opts into some of them.

.. code-block:: python
   :caption: registering a custom backend

   NEXT_FRAMEWORK = {
       "FORM_ACTION_BACKENDS": [
           {"BACKEND": "notes.backends.AuditedFormActionBackend"},
       ]
   }

To patch one key of a default backend entry rather than replace it, use ``extend_default_backend``.

.. code-block:: python
   :caption: patching a default entry

   from next.conf import extend_default_backend

   NEXT_FRAMEWORK = {
       "PAGE_BACKENDS": extend_default_backend(
           "PAGE_BACKENDS",
           PAGES_DIR="routes",
       )
   }

Registries
----------

A registry is a process wide map populated at startup.
Register entries in ``AppConfig.ready`` or through a settings key.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Target
     - How to register
   * - Asset kinds
     - ``default_kinds.register(...)`` in ``AppConfig.ready``.
       Import ``default_kinds`` from ``next.assets`` (top-level re-export).
   * - Asset stems
     - ``default_stems.register(...)`` in ``AppConfig.ready``.
       Import ``default_stems`` from ``next.assets`` (top-level re-export).
   * - Placeholder slots
     - ``default_placeholders.register(...)`` in ``AppConfig.ready``.
       Import ``default_placeholders`` from ``next.assets`` (top-level re-export).
   * - Dependency providers
     - Subclass ``RegisteredParameterProvider`` in the ``deps.py`` of an app, which the framework imports at startup.
   * - Named dependencies
     - ``@current_resolver().dependency("name")`` decorator.
       Import ``current_resolver`` from ``next.deps``.
   * - Patch verbs
     - ``register_patch_op("name")`` in ``AppConfig.ready``.
       Import ``register_patch_op`` from ``next.partial``.
   * - Template loaders
     - The ``TEMPLATE_LOADERS`` settings key.
   * - Upstream handlers
     - ``@on(pattern, name)`` in an app's ``realtime.py``, or the modules ``REALTIME["HANDLERS"]`` lists.
       Import ``on`` from ``next.realtime``.

The registry pattern is the right choice when the framework already knows how to consume the values and only needs to learn about a new entry.

The asset-stem registry is the extension point for teaching the asset discovery scanner about a new asset filename next to a page, layout, or component.
Call ``default_stems.register(...)`` from ``AppConfig.ready`` so the new stem is known before the first render discovers assets.

.. code-block:: python
   :caption: notes/apps.py

   from django.apps import AppConfig

   from next.assets import default_stems

   class NotesConfig(AppConfig):
       name = "notes"

       def ready(self) -> None:
           default_stems.register("component", "theme")

App order in ``INSTALLED_APPS``
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Django runs every ``AppConfig.ready`` during application population, in ``INSTALLED_APPS`` order, so an app listed above ``next`` registers before ``NextFrameworkConfig.ready`` runs and an app listed below it registers after.
For the registries on this page that ordering does not change the outcome.
``NextFrameworkConfig.ready`` connects the framework receivers, binds the port slots, imports the ``deps``, ``permissions``, ``forms``, ``realtime``, and ``signals`` modules of every app outside Django and next.dj, so upstream handlers register there, then imports the served URLconfs, every routed ``page.py``, and every ``component.py``, and none of those steps read the kind, stem, placeholder, provider, named-dependency, or patch-verb registries.
Each of those registries is read on the first render, the first dispatch, or the first ``manage.py check``, and the watch specs are resolved when the autoreload watcher starts, all of which happen after application population finishes.
What matters is that the call sits in ``ready`` rather than in request-time code, not where the app sits in the list.

An app whose ``ready`` registers what a URLconf reads as it imports does depend on the order, and it belongs above ``next``.
The Django admin is such an app, because ``admin.site.urls`` lists the models registered by then, and :checkcode:`next.apps.E008` reports an admin below ``next`` whose models have no URL.
With ``LAZY_COMPONENT_MODULES`` on, startup imports no URLconf, and the order is free there as well.

One conflict depends on the order too.
``default_kinds`` and ``default_placeholders`` reject a second registration of an existing name with different parameters, and the framework registers ``css``, ``js``, ``module``, ``styles``, and ``scripts`` from its own ``ready``.
An app that reuses one of those names with different parameters fails at startup either way, and its position in ``INSTALLED_APPS`` only decides which ``ready`` call raises.

Autoreload watch specs
~~~~~~~~~~~~~~~~~~~~~~

The development reloader watches the page and component trees by default.
Call ``register_autoreload_watch_spec`` from ``next.server`` to add a directory of your own.
It takes a ``path``, the filesystem root to watch, and a ``glob``, a pattern relative to that root that selects the files whose changes trigger a reload.
See :doc:`/content/ref/server` for the full signature.
Register the spec from ``AppConfig.ready`` so it is in place before the watcher starts.

.. code-block:: python
   :caption: notes/apps.py

   from pathlib import Path

   from django.apps import AppConfig

   from next.server import register_autoreload_watch_spec

   class NotesConfig(AppConfig):
       name = "notes"

       def ready(self) -> None:
           register_autoreload_watch_spec(
               Path(__file__).resolve().parent / "rules",
               "**/*.yaml",
           )

Edits to any ``*.yaml`` file under ``notes/rules`` now restart the development server.
Duplicate ``(path, glob)`` pairs are dropped, so registering the same spec twice is safe.

``register_autoreload_watch_spec`` is how a project adds a tree with a glob of its own, and a custom components backend reaches the watcher instead through its ``watch_roots`` hook.
``iter_all_autoreload_watch_specs`` from ``next.server`` resolves the final spec set and sends the ``watch_specs_ready`` signal with ``sender`` set to the function itself.
Subscribe to that signal to observe or audit the resolved spec set.
See :doc:`/content/internals/autoreload` for the full watcher pipeline.

Strategies
----------

A strategy is a swappable algorithm.
The framework calls the strategy at a well known point in the pipeline.
Some contracts, such as ``next.assets.JsContextSerializer`` and ``next.assets.DedupStrategy``, are protocols a class satisfies by its methods without subclassing, and the rest name a base class to subclass.

.. list-table::
   :header-rows: 1
   :widths: 35 35 30

   * - Strategy
     - Configured through
     - Default
   * - JS context serializer
     - ``JS_CONTEXT_SERIALIZER`` at the top level of ``NEXT_FRAMEWORK``
     - ``None``, which selects ``JsonJsContextSerializer``
   * - Asset dedup
     - ``DEDUP_STRATEGY`` in the first asset backend ``OPTIONS``
     - ``UrlDedup``
   * - JS context conflict policy
     - ``JS_CONTEXT_POLICY`` in the first asset backend ``OPTIONS``
     - ``FirstWinsPolicy``
   * - Form response shaper
     - ``SHAPER`` in each form action backend ``OPTIONS``
     - ``next.partial.FormShaper``
   * - URL resolver
     - ``URL_RESOLVER`` at the top level of ``NEXT_FRAMEWORK``
     - ``next.urls.TrieURLResolver``
   * - Dependency resolver
     - ``DEPENDENCY_RESOLVER`` at the top level of ``NEXT_FRAMEWORK``
     - ``next.deps.DependencyResolver``
   * - Component template loader
     - ``COMPONENT_TEMPLATE_LOADER`` at the top level of ``NEXT_FRAMEWORK``
     - ``next.components.CachedComponentTemplateLoader``
   * - Metadata renderer
     - ``RENDERER`` inside ``NEXT_FRAMEWORK["METADATA"]``
     - ``next.pages.HtmlMetadataRenderer``
   * - Route visibility
     - ``ROUTE_VISIBILITY`` at the top level of ``NEXT_FRAMEWORK``
     - ``next.urls.PageRuleVisibility``
   * - Navigation cut
     - ``CUT`` inside ``NEXT_FRAMEWORK["ROUTER"]``
     - ``next.router.VerifiedCut``
   * - Layout digest
     - ``DIGEST`` inside ``NEXT_FRAMEWORK["ROUTER"]``
     - ``next.router.ChromeDigest``
   * - Prefetch shed
     - ``SHED`` inside ``NEXT_FRAMEWORK["ROUTER"]``
     - ``next.router.LoadShed``
   * - Boundary token storage
     - ``STORAGE`` in the ``DEFER["TOKENS"]`` ``OPTIONS``
     - ``next.defer.InlineStorage``
   * - Boundary token seal
     - ``SEAL`` in the ``DEFER["TOKENS"]`` ``OPTIONS``
     - ``next.defer.SignedSeal``
   * - Boundary token binding
     - ``BINDING`` in the ``DEFER["TOKENS"]`` ``OPTIONS``
     - ``"auto"``, a ``next.defer.SubjectBinding``

Use a strategy when the customisation is a single algorithm rather than a complete subsystem.
``TRANSACTIONS["RULE"]`` and ``BOUNDARIES["REPORTER"]`` name a callable rather than a class, the transaction rule of a page request and the reporter of a contained boundary failure, see :doc:`/content/ref/transactions` and :doc:`/content/howto/send-boundary-failures-to-sentry-and-tracing`.

Some strategies are configured at the top level of ``NEXT_FRAMEWORK`` rather than inside a backend ``OPTIONS`` mapping, and the metadata renderer inside the ``METADATA`` scope.
``URL_RESOLVER``, ``ROUTE_VISIBILITY``, ``DEPENDENCY_RESOLVER``, ``COMPONENT_TEMPLATE_LOADER``, and ``METADATA["RENDERER"]`` each hold a single dotted path, and ``next.backends.resolve_setting_class`` reads each against the base class its key declares, the last one through its ``scope`` argument.
A value that is not a string is dropped by the settings merge for the top-level keys, which leaves the default in place, and :checkcode:`next.conf.E005` reports it on ``manage.py check``, while a non-string ``METADATA["RENDERER"]`` reaches the loader and is reported as :checkcode:`next.pages.E056`.

``URL_RESOLVER`` names a ``django.urls.resolvers.URLResolver`` subclass, and the framework builds one instance of that class around the lazy list of page and form-action patterns.
Swap it to change how a request path is matched against those patterns, for example to trade the default trie for a different index.
A path that cannot be imported, and a class that is not a ``URLResolver`` subclass, both raise :class:`~django.core.exceptions.ImproperlyConfigured` while the URL configuration is built.

``DEPENDENCY_RESOLVER`` names a ``next.deps.DependencyResolver`` subclass, and that class performs every injection the framework makes, from page views and ``@context`` callables to form actions and component renderers.
The framework holds one resolver singleton and adopts the named class by building an instance of it, so the subclass runs its own ``__init__`` and ``current_resolver()`` returns the resolver in force.
Widening the public ``skips`` predicate is the usual reason to subclass, because it decides which parameters a compiled injection plan carries at all.
See :doc:`dependency-injection` for the resolver contract and :doc:`/content/ref/settings` for what a swap takes with it.

``COMPONENT_TEMPLATE_LOADER`` names a ``next.components.ComponentTemplateLoader`` subclass, and the components manager builds one instance of it, which reads ``component.py`` through the one module loader every render shares.
The loader decides where a component body comes from and how long a compiled template is reused, so the shipped ``CachedComponentTemplateLoader`` is the subclass to start from when only the caching policy changes.

``METADATA["RENDERER"]`` names a ``next.pages.MetadataRenderer`` subclass, whose ``render(resolved)`` turns the ``ResolvedMetadata`` of one response into the markup ``{% metadata %}`` writes into the head.
The resolve has already read the request and the settings, so the renderer sees neither and cannot lose a policy.
Subclass ``HtmlMetadataRenderer`` and extend its ``sections`` or override a ``render_<name>`` hook to add a tag while keeping every stock one, see :doc:`/content/ref/metadata` for the contract.
A path that does not import or names no concrete subclass is :checkcode:`next.pages.E056` and raises :class:`~django.core.exceptions.ImproperlyConfigured` on every render, while a renderer whose constructor raises falls back to ``HtmlMetadataRenderer``.

Signals
-------

A signal is an observation point.
Connect a receiver to react to a framework event, and declare the receiver in the ``signals.py`` of the package, which the framework imports at startup.

The signals below serve an extension author most often.

- The ``*_backend_loaded`` signal of a family carries the instance the loader built, so a test of a backend the package ships asserts that an adopter's entry loads it, as `Testing your extension`_ shows.
- ``settings_reloaded`` fires once the framework drops its settings caches, so a package drops there what it derived from ``NEXT_FRAMEWORK``.
- ``provider_registered`` fires when a provider class enters the provider registry, so a package confirms that its marker is served.
- ``page_rendered`` and ``action_dispatched`` observe every page render and every form dispatch without replacing a backend.

:doc:`signals` shows the receiver patterns, and :doc:`/content/ref/signals` holds the sender and payload of every signal.

.. _topics-extending-ports:

Ports
-----

A port is the narrow surface one subsystem calls another through.
``next.ports`` declares each as a ``Protocol`` beside a slot object that holds the one implementation, and the caller imports the slot rather than the subsystem behind it, so the two areas stay decoupled while the call still lands on real code.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Slot
     - What it answers
   * - ``action_owners_slot``
     - Answers the ``page.py`` of every directory whose files declare an action.
   * - ``deferrals_slot``
     - Takes the deferred component calls of a render with no sink of its own, and runs and splices their jobs once it ends.
   * - ``form_routes_slot``
     - Answers the URL patterns of every form backend.
   * - ``page_scan_slot``
     - Executes every routed ``page.py`` and answers the ones that loaded.
   * - ``page_views_slot``
     - Builds the view a routed page answers with, or ``None`` for a page with no body.
   * - ``pending_answer_slot``
     - Answers a keyed form submission whose first run under the same key is still under way with the envelope that changes nothing.
   * - ``route_access_slot``
     - Builds page backends and managers, answers the URL pattern parser, and the kwargs of a page trail.
   * - ``router_stamp_slot``
     - Sets ``X-Next-Router: clear`` on the response of a form or an action that ended or changed the session, with the client router on or off.
   * - ``zone_marking_slot``
     - Opens the active-link pass over the zone HTML an action response renders, for the page the form lives on or for the path a ``morph_url`` names.
   * - ``seo_routes_slot``
     - Answers the sitemap and robots routes the lazy urlpatterns append, the sitemap routes while a backend serves a sitemap and the robots route while ``SEO["ROBOTS"]`` names a module.
   * - ``server_load_slot``
     - Answers the backlog of the deferred work of the process, which the prefetch shed of the client router reads.
   * - ``template_pass_slot``
     - Rewrites the nodes of a framework template while it compiles.
   * - ``assets_slot``
     - Creates a collector, discovers page and component assets, and injects the placeholder tags.

``NextFrameworkConfig.ready()`` binds every slot in the table, ahead of every step that imports user code.
A slot holds one implementation, and the last ``set`` wins, so a second package that replaces the same slot silently discards the first.
A reusable package therefore wraps the implementation it finds rather than replacing it.
It reads the bound one with ``get()`` from the ``ready()`` of an application listed after ``next`` in ``INSTALLED_APPS``, and sets a wrapper that delegates to it.

.. code-block:: python
   :caption: next_audit/apps.py

   from django.apps import AppConfig
   from next_audit.audit import record_injection

   from next.ports import assets_slot

   class AuditedAssets:
       def __init__(self, inner) -> None:
           self.inner = inner

       def __getattr__(self, name: str):
           return getattr(self.inner, name)

       def inject(self, html: str, collector, *, page_path, request) -> str:
           rendered = self.inner.inject(
               html, collector, page_path=page_path, request=request
           )
           record_injection(page_path, len(rendered) - len(html))
           return rendered

   class NextAuditConfig(AppConfig):
       name = "next_audit"

       def ready(self) -> None:
           assets_slot.set(AuditedAssets(assets_slot.get()))

``__getattr__`` hands every method the wrapper leaves alone to the inner implementation, so the wrapper keeps the whole contract of the ``Protocol``.
Two packages that both wrap compose in ``INSTALLED_APPS`` order, each around the one listed before it.
A project that owns the whole seam may instead subclass the shipped implementation, such as ``next.assets.ports.AssetsImpl``, and ``set`` an instance of it, which suits a project but not a package another package may sit beside.

A port differs from a backend in who reads it.
A backend family is named in ``NEXT_FRAMEWORK``, while a slot is bound once at startup and nothing rebinds it, which is why replacing one is a startup decision rather than a configuration key.
Reach for a port only when no backend, strategy, or protocol covers the seam, because the protocols are narrower than the subsystems behind them and a replacement takes on whatever the shipped implementation was doing for every caller.
See :doc:`/content/ref/ports` for the shipped implementation and the method contract of each.

.. _topics-extending-page-scripts:

Page script providers
---------------------

A page script provider adds tags to the head of every page, entries to its init payload, and declared bundles to its scripts.
The release, the realtime offer, the stream flag, the client router and the third-party scripts are providers themselves, and the asset injector knows none of them by name.
A provider implements ``next.ports.PageScripts``, a ``name``, a ``priority``, the payload ``keys`` it writes, ``applies`` and ``share``, and registers on ``next.ports.page_scripts`` from the ``ready()`` of its application.

.. code-block:: python
   :caption: notes/scripts.py

   import json

   from next.ports import ScriptRender, ScriptShare

   class BuildScripts:
       name = "notes-build"
       priority = 600
       keys = frozenset({"$build"})

       def applies(self) -> bool:
           return True

       def share(self, render: ScriptRender, /) -> ScriptShare:
           return ScriptShare(
               head='<meta name="notes-build" content="7">',
               shared=f'"$build":{json.dumps("7")}',
           )

.. code-block:: python
   :caption: notes/apps.py

   from django.apps import AppConfig
   from notes.scripts import BuildScripts

   from next.ports import page_scripts

   class NotesConfig(AppConfig):
       name = "notes"

       def ready(self) -> None:
           page_scripts.register(BuildScripts())

Every page that loads the runtime now carries ``"$build":"7"`` after the shipped entries, and its head carries the meta tag after theirs.
``shared`` holds entries that are the same for every request of one configuration, already encoded, and the injector escapes them once.
A value of one request goes in ``entries`` instead, which the page context serializer encodes.
The ``keys`` keep page context from writing ``$build``, and ``applies`` is read once per settings load, so a provider that a setting turns off answers ``False`` there and costs a page nothing.
The shipped providers rank from 100 to 500, so a ``priority`` above 500 places a provider after all of them, and a provider registered under a shipped ``name`` replaces it.
See :doc:`/content/ref/ports` for every part a ``ScriptShare`` carries.

.. _topics-extending-page-passes:

Page passes
-----------

A page pass rewrites the HTML of every page render before the collector is final, so the assets its added markup needs still reach the placeholders.
It implements ``next.ports.PagePass``, a ``name``, a ``priority``, and a call that takes the HTML, the collector, and the request, and registers on ``next.ports.page_passes`` from the ``ready()`` of its application.

.. code-block:: python
   :caption: notes/passes.py

   from django.conf import settings
   from django.http import HttpRequest

   from next.assets import AssetCollector

   class StagingBanner:
       name = "notes-staging-banner"
       priority = 100

       def __call__(
           self, html: str, collector: AssetCollector, request: HttpRequest | None, /
       ) -> str:
           if not getattr(settings, "STAGING", False):
               return html
           return html.replace("</body>", '<p class="staging">Staging</p></body>', 1)

.. code-block:: python
   :caption: notes/apps.py

   from django.apps import AppConfig
   from notes.passes import StagingBanner

   from next.ports import page_passes

   class NotesConfig(AppConfig):
       name = "notes"

       def ready(self) -> None:
           page_passes.register(StagingBanner())

Passes run from the lowest ``priority`` up, and a pass registered under a name already taken replaces it.
The partial area registers ``layers`` at priority 0, so a ``priority`` above 0 runs a project pass after it.
A pass runs on every page render, so it returns the HTML unchanged as early as it can.

.. _topics-extending-participants:

Lifecycle participants
----------------------

A participant takes part in the requests a page view answers, beside the client router, deferred boundaries, the partial protocol, and the transaction policy, which are participants themselves.
It implements ``next.lifecycle.Participant``, a ``name`` and the methods that protocol declares, and registers once from the ``ready()`` of its application.
``share`` returns a ``next.lifecycle.Share`` naming only the points the participant needs for one page, kind of request, and method, and the page view runs them on every request of that page.

.. code-block:: python
   :caption: notes/lifecycle.py

   from django.http.response import HttpResponseBase

   from next.lifecycle import Gate, PageCall, PageFacts, Share
   from next.requests import RequestKind

   def _served_by(call: PageCall, response: HttpResponseBase) -> HttpResponseBase:
       response["X-Served-By"] = "notes"
       return response


   _DOCUMENT = Share(finish=_served_by)


   class ServedBy:
       name = "notes.served-by"

       def claim(self) -> None:
           return None

       def gate(self, kind: RequestKind) -> Gate | None:
           return None

       def share(self, facts: PageFacts) -> Share | None:
           return _DOCUMENT if facts.kind is RequestKind.PAGE else None

.. code-block:: python
   :caption: notes/apps.py

   from django.apps import AppConfig
   from notes.lifecycle import ServedBy

   from next.lifecycle import register_participant

   class NotesConfig(AppConfig):
       name = "notes"

       def ready(self) -> None:
           register_participant(ServedBy())

``Share`` holds these optional points.
``around`` wraps the serve after admission, ``block`` wraps the render, ``serve`` answers the kind in place of the page render, ``respond`` turns the HTML into a response, and ``finish`` passes every response on its way out.
The innermost participant naming ``serve`` or ``respond`` is the one that answers.
A ``Gate`` returned from ``gate`` runs before the page is read.
Its ``pick`` names the page whose access is asked, its ``visit`` names the URL that access asks as a GET visit, its ``refuse`` shapes an access refusal, and its ``preempt`` answers an admitted request without a render.
The ``pick`` points run before the access check and the ``preempt`` points after it.
Every request to a page outside the protocol is ``RequestKind.BARE``, so a participant that acts on those documents too names that kind in ``share``.
A gate with ``serves`` set answers its kind with no page template.
``share`` and ``gate`` run once per page or kind, not per request, and a ``share`` that returns ``None`` keeps a page on the bare render, so a participant decides there whether it applies rather than on every request.
A participant registered after ``next`` runs its blocks inside the framework's and its finish first, and registering one under a name already taken puts it in that place.
See :ref:`internals-request-lifecycle-participants` for the steps every request runs.

.. _topics-failure-containment:

Failure containment
-------------------

Project and third-party code runs inside the framework on every request, a ``@page.metadata`` callable, a callable ``cache``, a sitemap items callable, a ``rules`` callable, a backend, a serializer, or a settings callable.
Every area applies one policy when such code raises, and the pages that document each callable state only what its failure answers, a 404, a 503, a ``noindex``, or a fallback value.

- ``Http404``, ``PermissionDenied``, ``SuspiciousOperation``, ``BadRequest``, and the ``MultiPartParserError`` of a malformed upload raised inside a view pass through in every mode, so Django answers 404, 403, or 400 as from any view.
  Code that runs outside any view, such as URL resolution or a middleware, contains them like any other failure.
- Under ``DEBUG`` or ``NEXT_FRAMEWORK["STRICT_LOADING"]``, which ``next.conf.fail_loudly`` reads together, any other exception propagates with a note naming the source and the fix, so the technical error page points at the failing line.
- Otherwise the failure is contained.
  The caller answers its documented fallback, the render is marked degraded, and the failure is logged with its traceback.

A degraded render is sent with ``Cache-Control: private, no-store``, whatever its ``cache`` declares, because the page lacks what the failing source would have added, perhaps a ``noindex``.
A fallback the framework keeps in place of a broken serializer, tag template, or consent backend lasts until the configuration changes, and every render that uses it is degraded, not only the first.
A contained failure does not mark the page ``noindex`` in turn, since a callable that fails on every page would otherwise drop the whole site from search for as long as it fails.

A failure is logged on its first occurrence and then at most once every ten minutes while it keeps recurring, and other pages call this the FailureLog rate.
The record that ends a quiet period carries the number of occurrences left out in its message and in its ``suppressed`` attribute.
A log key names a source such as a file, a route, or a setting, never request data, and the keys a log holds are bounded.
A reload of the framework settings, or ``next.testing.reset_framework()``, makes every failure log again.

A backend answer read on every route observer pass or static lookup goes through ``BackendReadLog`` instead, which drops an answer that raises or has the wrong type and never re-raises, under ``DEBUG`` included.

The framework applies the policy through ``FailureLog``, which stays framework-internal, so an extension that runs project code follows the rules above with its own logging, see :ref:`internals-failure-log`.
No public call marks a render degraded either.
A failure an extension lets out of code the framework contains, such as a JS context serializer, a consent backend, or a component render, marks the render degraded as above.
A failure the extension contains itself leaves the render unmarked, so the extension keeps the response out of shared caches on its own, for example with :func:`~django.utils.cache.add_never_cache_headers` in the ``finish`` point of a participant.

.. _topics-extending-packaging:

Packaging an extension
----------------------

A reusable extension ships as an ordinary Django application.
The framework imports its ``deps.py``, ``permissions.py``, ``forms.py``, ``realtime.py``, and ``signals.py`` at startup like those of any installed app, so the providers, named dependencies, predicates, shared forms, upstream handlers, and receivers declared there need no code of their own, see :doc:`/content/ref/settings`.

.. code-block:: python
   :caption: next_audit/apps.py

   from django.apps import AppConfig

   from next.assets import default_stems

   class NextAuditConfig(AppConfig):
       name = "next_audit"

       def ready(self) -> None:
           default_stems.register("component", "audit")

Register through ``ready`` rather than at module import, because the app registry is not populated when the module body runs.
Everything else a package registers imperatively goes there, the asset kinds and stems, the patch verbs, the autoreload watch specs, and a port wrapper.
What a package cannot register for its adopter is a backend or a strategy, since both are named by a dotted path in ``NEXT_FRAMEWORK``, so the package documents the path and the adopter adds the entry.

Position the app relative to ``next`` in ``INSTALLED_APPS`` by what it registers.

.. code-block:: python
   :caption: config/settings.py

   INSTALLED_APPS = [
       "next",
       "next_audit",
   ]

For every registry on this page the position does not change the outcome, as *App order in* ``INSTALLED_APPS`` above explains.
A port wrapper is a case that does, because ``NextFrameworkConfig.ready()`` binds every port slot and the wrapper reads that binding, so a package that wraps a port has to be listed after ``next``.
A package whose ``ready`` registers what a URLconf reads as it imports, as the Django admin does, is listed above ``next``.
A package that reuses an existing kind or placeholder name with different parameters fails at startup either way, and its position only decides which ``ready`` call raises.

Declare the dependency on next.dj under its distribution name, with the release the extension was developed against as its lower bound.

.. code-block:: toml
   :caption: pyproject.toml

   [project]
   name = "next-audit"
   dependencies = ["next.dj>=X.Y"]

Replace ``X.Y`` with that release, which keeps an adopter from installing the extension beside a framework that lacks the names it imports.
The adopter's deployment pins an exact next.dj release, as :doc:`/content/misc/project-status` advises while the framework is in Alpha, so the extension leaves the ceiling to that pin.
The extension runs its own test suite against every release it claims to support, and reads the release notes of an upgrade for the breaking changes they list.
An extension that imports only what :doc:`/content/ref/index` documents meets a breaking change only where the release notes list one, see :ref:`misc-project-status-stability`.

.. _topics-extending-settings:

Settings of your extension
--------------------------

``NEXT_FRAMEWORK`` holds the keys the framework declares, and an unknown key fails ``manage.py check`` as :checkcode:`next.conf.E001`.
An extension therefore reads a Django setting of its own, such as ``NEXT_AUDIT``, through ``django.conf.settings``.
A backend the extension ships reads its own keys from the ``OPTIONS`` of the entry that names it, the way the shipped backends do.
Validate either shape with a system check of the extension under check codes of its own, as :doc:`/content/howto/declare-your-own-check-codes` shows, so a mistake fails ``manage.py check`` rather than a request.

.. _topics-extending-testing:

Testing your extension
----------------------

The ``next.testing`` helpers serve an extension suite as they serve a project suite, see :doc:`/content/ref/testing`.
``override_next_settings`` installs the entry an adopter writes, and ``capture_signals`` records what the framework announces while it loads.

.. code-block:: python
   :caption: next_audit/tests/test_backends.py

   from next_audit.backends import AuditedFormActionBackend

   from next.forms.manager import form_action_manager
   from next.signals import form_backend_loaded
   from next.testing import capture_signals, override_next_settings

   def test_adopter_entry_loads_the_audited_backend() -> None:
       entry = {"BACKEND": "next_audit.backends.AuditedFormActionBackend"}
       with (
           override_next_settings(FORM_ACTION_BACKENDS=[entry]),
           capture_signals(form_backend_loaded) as loaded,
       ):
           (backend,) = form_action_manager.backends
       assert isinstance(backend, AuditedFormActionBackend)
       assert loaded.first_for(form_backend_loaded).kwargs["instance"] is backend

The process-wide ``form_action_manager`` rebuilds its backends from the overridden entry on the next access, with every action the project declares registered on them, and rebuilds the earlier configuration when the override ends.
``override_dependency`` and ``override_provider`` replace one named dependency or one provider for a block, ``capture_framework_signals`` records every framework signal for a test that asserts nothing unexpected fired, and ``reset_framework`` drops every framework memo between tests.

Worked examples
---------------

The repository ``examples/`` tree shows named dependencies, parameter providers, signal receivers, asset kinds and stems, a patch verb, a form action backend, a components backend, and a template loader inside complete projects.
Port wrappers, page script providers, page passes, participants, page declarations, and check codes have no example project, and their sections above and their how-to guides carry the code.
:doc:`/content/misc/examples` lists each folder, a one-line focus, links to GitHub, and the sections of this manual that explain the same techniques.

See also
--------

.. seealso::

   :doc:`signals` for the observation points.
   :doc:`dependency-injection` for the provider registry and custom markers.
   :doc:`/content/howto/extend-a-default-backend` for the helper details.
   :doc:`/content/ref/conf` for the configuration surface.
   :doc:`/content/ref/system-checks` for every check id this page names.
   :doc:`/content/internals/index` for how each subsystem composes.
