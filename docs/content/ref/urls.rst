.. _ref-urls:

URLs reference
==============

Module summary
--------------

``next.urls`` exposes the page backends ``PageBackend`` and ``FilePageBackend``, and ``RouteVisibility`` with its default ``PageRuleVisibility``, the seam ``ROUTE_VISIBILITY`` names for the rows of the route table a visitor gets, see :ref:`topics-router-visibility`.
It re-exports ``PageRoot`` from :doc:`utils`, the labelled page tree a backend reports from ``page_roots`` for the system checks to walk and for the development watcher to observe, and ``TreeMount``, one address of such a tree.
It also exposes the ``RouteManager`` that builds and owns them.
The ``URLPatternParser`` for bracket-segment parsing is part of the public surface, together with the ``URLParameterError`` base and its ``DuplicateURLParameterError``, ``InvalidURLParameterError``, and ``ReservedURLParameterError`` refusals.
``ParameterValueError`` is the ``400`` a ``DUrl`` or ``DQuery`` parameter raises for a value its type cannot read.
``UndeclaredUrlconfError`` refuses a ``pages()`` tree that no served URLconf mounts, see :ref:`ref-urls-served`.

It also exposes the ``page_reverse``, ``page_reverse_in``, ``page_reverse_lazy``, and ``with_query`` reverse helpers, the ``get_multi_values`` query reader, the Django integration name ``app_name``, and ``pages``, which places one application page tree from a ``urls.py``.
The ``TrieURLResolver`` that dispatches URL resolution through a route trie completes the routing surface.
The parameter providers and the dependency markers ``DUrl`` (captured path segments) and ``DQuery`` (query string parameters) round out the public surface.

Public API
----------

Backends
~~~~~~~~

``FilePageBackend`` routes the ``PAGES_DIR`` tree of every installed application that is not Django's own or ``next`` from each point where a served URLconf includes ``next.urls``, and leaves out each tree a ``pages()`` include of any served URLconf claims, see :ref:`ref-urls-served`.

``page_roots`` reports every tree the router serves, the ``pages()`` trees of every served URLconf included, as ``PageRoot`` values.

.. list-table::
   :header-rows: 1
   :widths: 20 80

   * - Field
     - Meaning
   * - ``path``
     - The directory of the tree.
   * - ``label``
     - The name a report gives the tree, such as ``App 'notes'``.
   * - ``key``
     - The name the co-located ``layout`` and ``template`` assets of the tree are published under, such as ``blog/pages``.
       ``None`` serves none of them and draws :checkcode:`next.assets.W014`, see :ref:`topics-assets-name-resolution-colocated`.
   * - ``mounts``
     - A ``TreeMount`` per ``pages()`` include of the tree, in the order the served URLconfs list them, and an empty tuple for a tree ``next.urls`` routes.

``key`` and ``mounts`` default, so ``PageRoot(path=..., label=...)`` from a custom backend reports a tree of ``next.urls``.

``TreeMount`` is one address of a tree, the include of one URLconf it answers under.

.. list-table::
   :header-rows: 1
   :widths: 20 80

   * - Field
     - Meaning
   * - ``urlconf``
     - The URLconf that holds the include, as ``ROOT_URLCONF`` or ``URLCONFS`` names it.
   * - ``route``
     - The full route from the top of that URLconf the tree starts at, in Django :func:`~django.urls.path` syntax.
   * - ``trail``
     - The same route as a trail, ``[name]`` for each named group.
   * - ``namespace``
     - The namespaces of the enclosing includes and of the tree itself, joined by a colon as :func:`~django.urls.reverse` reads them.
   * - ``kwargs``
     - The names of the URL kwargs the enclosing includes pass, captured and extra ones alike.

``route_trail(trail)`` returns the trail a page at the tree-relative ``trail`` routes by at that address, the include route first.
The walk builds the ``trail`` field from a :func:`~django.urls.path` segment by its converters and from a :func:`~django.urls.re_path` segment the way Django reverses it, a named group becoming ``[name]`` and a pattern Django cannot reverse becoming a catch-all.
A tree under a prefix Django cannot reverse lists no static page in the sitemap.

Every page view the file router generates carries a ``next_page_path`` attribute naming the page source, including the synthesised ``page.py`` location of a virtual ``template.djx`` route.
The form dispatcher reads it when it resolves a posted origin URL back to the page that re-renders after a validation failure.

.. automodule:: next.urls.backends
   :members:

Placing a tree
~~~~~~~~~~~~~~

``pages(app, subdir=None, *, namespace=None)`` returns the ``(urlconf_module, app_name, namespace)`` triple :func:`~django.urls.include` returns, so ``path("staff/", pages("audit"))`` places the ``PAGES_DIR`` tree of ``audit`` under ``/staff/``.
Without ``subdir`` it places the tree named by the ``PAGES_DIR`` of the first ``FilePageBackend`` of ``route_manager``, the router that builds every ``pages()`` tree, and raises ``ImproperlyConfigured`` when ``PAGE_BACKENDS`` lists no file router.
``app`` is the label or the dotted name of an installed application, resolved when the call runs, so an unknown one raises ``LookupError`` while the URLconf imports.
``subdir`` is one plain directory name, and a missing one, one holding a separator, or ``""``, ``"."``, or ``".."`` raises ``ImproperlyConfigured`` at the same point.
The application name of the triple is the application label, and the namespace defaults to it, so a second tree of the same application passes ``namespace=`` to keep its names apart.

The include target builds its patterns on first read through the first ``FilePageBackend`` of ``route_manager``, with the same walk, skip names, component registration, and ``route_registered`` signal as ``next.urls``, wraps them in the ``URL_RESOLVER`` class, and rebuilds them when the router version moves.
Its pattern names stay relative to the tree, so ``page_reverse("log", namespace="audit")`` reverses ``audit/pages/log/page.py``.

The router finds each ``pages()`` include by walking every served URLconf, nested includes included, see :doc:`/content/internals/url-router`.
The patterns of ``next.urls`` are cached per router version, so they follow a new ``ROOT_URLCONF`` only after ``route_manager.reload()``, which the ``setting_changed`` receiver ``reload_app_routers`` runs, see :ref:`topics-testing-urlconf`.
A tree found there leaves the auto-assembly of ``next.urls``.
A subdirectory other than ``PAGES_DIR`` routes only through a ``pages()`` include.
:ref:`topics-file-router-trees` covers both places together.

.. autofunction:: next.urls.pages

.. _ref-urls-served:

pages() and request.urlconf
~~~~~~~~~~~~~~~~~~~~~~~~~~~

Django resolves a request in the URLconf a middleware sets on ``request.urlconf``, and in ``ROOT_URLCONF`` otherwise, see :doc:`django:topics/http/urls`.
The served URLconfs of a project are ``ROOT_URLCONF`` and each dotted path :ref:`NEXT_FRAMEWORK["URLCONFS"] <ref-settings-urlconfs>` lists.
A URLconf that holds a ``pages()`` include belongs in that list.

.. code-block:: python
   :caption: config/settings.py

   ROOT_URLCONF = "config.urls"
   NEXT_FRAMEWORK = {"URLCONFS": ["config.blog_urls"]}

.. code-block:: python
   :caption: config/blog_urls.py

   from django.urls import include, path

   from next.urls import pages

   urlpatterns = [
       path("", pages("blog")),
       path("", include("next.urls")),
   ]

Whether a tree exists and where it answers are separate questions.

- Whether a file belongs to a page tree is answered by all served URLconfs together.
  The access declarations, the actions, the co-located assets, the autoreload watcher, the system checks, and the management commands therefore cover the trees of each of them.
- The address a page answers at belongs to one URLconf.
  The action URLs of the forms, the CSRF endpoint, the ``$router`` entry, the sitemap, and ``page_reverse`` therefore follow the URLconf and the language of the request.
  A page-scoped action of a ``pages()`` tree answers 403 under a URLconf that does not mount the tree, and a shared action runs under every one.

A ``pages()`` include in any served URLconf takes its tree out of ``next.urls`` in all of them.
A tree that answers in two URLconfs is therefore mounted through ``pages()`` in both.
A tree no ``pages()`` names routes in every served URLconf that includes ``next.urls``.
Each URLconf with a ``pages()`` include needs an ``include("next.urls")`` of its own, because the framework endpoints live there, and :checkcode:`next.urls.W001` reports one without it.

``UndeclaredUrlconfError`` is raised when a ``pages()`` tree that no served URLconf mounts builds its routes, on the first resolve or reverse that reads them.
The error names the ``pages()`` call and the active URLconf.
The comparison is by tree rather than by URLconf, so a URLconf module built per request works while a served URLconf mounts the same tree, under any prefix.

The walk that finds the includes reads plain lists and tuples alone, so both includes belong in one.
A ``pages()`` include inside a lazy pattern sequence raises ``UndeclaredUrlconfError``.
The pages of an ``include("next.urls")`` inside one answer and their forms submit, but the sitemap, ``manage.py routes``, and the checks that judge an address leave them out, and :checkcode:`next.urls.W002` reports the URLconf.

A served URLconf that fails to import raises its own error out of each request that reads the page trees, and out of ``manage.py check`` and ``collectstatic``.
A module of a served URLconf passes :func:`~django.urls.reverse_lazy` or ``page_reverse_lazy`` rather than an address it reverses while it imports, because a read of ``next.urls`` before the module has its ``urlpatterns`` raises :exc:`~django.core.exceptions.ImproperlyConfigured`.

:doc:`/content/howto/serve-a-subdomain-from-its-own-urlconf` walks through a project with two hosts.

Manager
~~~~~~~

``urlpatterns`` is a one-element sequence holding the resolver named by ``URL_RESOLVER``, which ships as ``TrieURLResolver`` and wraps a lazy sequence of the CSRF, route table, form-action, page, and SEO patterns, in that order.
:func:`~django.urls.include` therefore receives one resolver, and the pattern collection is deferred to the first URL resolution instead of running while the root URLconf imports.
It is a ``Sequence`` rather than a ``list``, so a root URLconf hands it to ``include()`` and never concatenates or appends to it.
Code that reads ``next.urls.urlpatterns`` directly observes that one element, not the individual page patterns.

The wrapped sequence caches the concatenated pattern list against a version token made of the counter owned by ``RouteManager``, the counter owned by the form-action manager, and the version of the ``SEO_ROUTES`` source of ``next.urls.manager`` for the SEO routes spliced in through a port.
``route_manager.reload()`` bumps the router counter, registering or clearing form actions through ``form_action_manager`` bumps the forms counter, and binding the SEO routes port in ``NextFrameworkConfig.ready()`` or resetting the SEO sources moves the SEO source version, so the next access rebuilds the list exactly when something changed.
The spliced source is the SEO routes of :doc:`seo`, read through the ``SeoRoutes`` port of :doc:`ports`, each present only while its source exists, the sitemap routes while a backend serves a sitemap and the robots route while ``NEXT_FRAMEWORK["SEO"]["ROBOTS"]`` names a module.
The pattern set also carries ``/_next/csrf/``, named ``next:csrf``, the token endpoint of :doc:`csrf`, and ``/_next/routes/<digest>/``, named ``next:routes``, the endpoint of :ref:`ref-router-route-table`, both mounted whatever the sources.
The route table answers 404 unless the router is on under the ``"pages"`` scope.
``SEO_ROUTES`` is a source of ``next.caches`` whose ``version`` is a plain attribute, so the token is read without a call across the port, and its ``move()`` drops the SEO memos attached to it.
A sequence read before ``NextFrameworkConfig.ready()`` binds the port leaves the SEO routes out and caches nothing, so an application that resolves or reverses a URL from an earlier ``ready()`` still gets the page routes.

The counters are read after the pattern build, because expanding page modules can register form actions mid-build, so the cache stays valid for the post-registration state.
A registration that bypasses the manager and writes into a backend directly is not tracked by the counters and does not appear in the cached list.
The backends themselves are cached by ``route_manager`` and are only rebuilt when ``route_manager.reload()`` runs or when ``PAGE_BACKENDS`` changes.
A page added on disk after that first collection needs ``route_manager.reload()``, which rebuilds the backends and clears the Django resolver cache.
Within a backend both the pattern list of each application tree and the patterns from the roots configured in ``DIRS`` are memoised after the first scan, and a settings reload recreates the backend with fresh caches.

Reverse-name population iterates the wrapped sequence with ``reversed()``, which it answers through an explicit ``__reversed__`` that builds the pattern list once per pass.

``RouteManager`` owns the active backend list, and the ``route_manager`` singleton exposes ``reload()`` to rebuild it.
``reload()`` loads the list through the shared backend loader, which logs and skips an entry whose ``BACKEND`` path does not resolve into the family and an entry whose backend answers ``ImproperlyConfigured``, a malformed file-router entry among them.
Any other exception from a custom backend propagates and stops startup, because a constructor that refuses the entry is a bug in that backend rather than a misconfigured site.
``reload(notify=False)`` rebuilds the backends without sending ``page_backend_loaded`` or ``routes_reloaded`` and without clearing the intercept table or the Django URL caches, for a caller that reloads from inside a receiver of one of those signals.

``backends`` returns the loaded list as a tuple and builds it from ``PAGE_BACKENDS`` on the first read, so a caller that asks before the first resolve reads the configured routers instead of an empty tuple.
The build runs under a reentrant lock, so under a threaded server a read racing the first load waits for it rather than resolving against a list that is not there yet, while a backend consulting the manager while it is constructed still reads the pre-rebuild list.
Iterating the manager yields URL patterns rather than backends, so the manager itself carries neither ``len`` nor indexing and ``backends`` answers both.
``version`` is the cache token the lazy urlpatterns concat keys on, bumped by every ``reload()``, and a caller that derives its own cache from the router set reads it for the same purpose.
It is a read-only property with no setter, and the numbers come from one process-wide counter that starts at one, so two managers never hand out the same token and no manager ever reports zero.
Compare two readings for inequality rather than reading a number as a reload count, because the counter advances for every manager in the process.

.. automodule:: next.urls.manager
   :members:

Resolver
~~~~~~~~

``TrieURLResolver`` subclasses the Django ``URLResolver`` described in :doc:`django:ref/urls` and narrows each ``resolve()`` call to a handful of candidate patterns.
A route without parameters hits a dictionary keyed by the full route string, and a parameterised route is collected by a walk over a trie of path segments.
The candidates then go, in their original list order, to a plain Django ``URLResolver`` over them alone, held per set of candidates, so the match and the ``Resolver404`` are the ones Django builds, overlapping routes keep Django's first-match-wins semantics and converters behave as in plain Django.
A pattern the trie cannot index, such as one built with :func:`~django.urls.re_path`, joins the candidate list of every lookup in its original list position.
A converter keeps its route in the trie when its ``regex`` matches no slash, which the resolver reads off the regex itself, so a converter of the project is indexed like a built-in one.
``ResolverMatch.tried`` and the ``tried`` list of a ``Resolver404`` name only the candidates, not every pattern of the list.
Under ``DEBUG`` a miss runs the inherited linear scan as well, so the technical 404 page lists every route, and with ``DEBUG`` off a miss costs no second pass.

The internal route index is versioned by the same counters as the pattern concat, so a router reload or a late form-action registration rebuilds it before the next resolution.
It is held per active language, since a route written with :func:`~django.utils.translation.gettext_lazy` reads differently in each, and languages that read every route alike share one index.
A pattern sequence without a ``version_token()`` method, such as a plain list, is indexed once, so a pattern appended to it later is not resolved.
The ``URL_RESOLVER`` setting names the resolver class, so pointing it at ``django.urls.resolvers.URLResolver`` or a custom subclass replaces the trie dispatch.
See :doc:`/content/internals/url-router` for the algorithm walk-through.

.. automodule:: next.urls.resolver
   :members:

Parser
~~~~~~

``URLPatternParser`` raises a subclass of ``URLParameterError`` for a bracket segment it cannot turn into a Django route.
The parser knows the route but not the file it came from, so the page manager catches whatever the ``parameter_error`` class attribute names and re-raises it through ``with_file``, which is what puts the offending ``page.py`` at the end of the message.
``FilePageBackend`` catches the same class around each page, logs the refusal as a warning through the ``next.urls.backends`` logger, and leaves that page unrouted, so one refused directory never aborts the URLconf and ``manage.py check`` still runs.
A parser subclass that adds a refusal of its own points ``parameter_error`` at a base covering every refusal it raises, so the page manager keeps naming the file and the router keeps skipping only the refused page.

.. automodule:: next.urls.parser
   :members:

Errors
~~~~~~

``URLParameterError`` is the base of every bracket-segment refusal, and it carries the refused ``param_name``, the ``url_path`` it sat in, and the ``file_path`` that ``with_file`` fills in.
``ParameterValueError`` stands apart from that family, since it is raised per request and not while a route is built, and it carries the ``name`` of the parameter and the ``expected`` type.
``DuplicateURLParameterError`` covers a normalised parameter name repeated within one route and a second ``[[wildcard]]`` segment.
``InvalidURLParameterError`` covers a name that is no Python identifier once a hyphen is read as an underscore, which :func:`~django.urls.path` refuses while it compiles the route.
``ReservedURLParameterError`` subclasses it for a name dependency injection reserves, the ``RESERVED_KEYS`` of :doc:`deps` and the receiver names ``self`` and ``cls``.
``UndeclaredUrlconfError`` stands apart as well, an :exc:`~django.core.exceptions.ImproperlyConfigured` whose message names the ``pages()`` call and the URLconf that was active.
The render pipeline carries the URL kwargs as one mapping, so a name such as ``file_path`` or ``namespace`` stays free for a route.

Every error above is exported from ``next.urls``.
The bracket-segment refusals share the ``URLParameterError`` base, so a caller catches one on its own or every one through the base, and ``with_file`` clones the refusal past its constructor so a parser subclass is free to declare one of its own shape.

.. automodule:: next.urls.errors
   :members:

Dispatcher
~~~~~~~~~~

.. note::

   The names in ``next.urls.dispatcher`` are not re-exported from ``next.urls``, so import them through the submodule path when a custom backend or a test calls them directly.

.. automodule:: next.urls.dispatcher
   :members:

Reverse helpers
~~~~~~~~~~~~~~~

.. autofunction:: next.urls.reverse.page_reverse

.. autofunction:: next.urls.reverse.page_reverse_in

``page_reverse`` and ``page_reverse_lazy`` read the active URLconf alone, and the ``urlconf`` argument of ``page_reverse_in`` names another one, see :ref:`topics-url-reversing-urlconf`.

.. py:function:: next.urls.reverse.page_reverse_lazy(path_template="", /, *, namespace=app_name, **kwargs)

   Lazy variant of ``page_reverse``, the way :func:`~django.urls.reverse_lazy` pairs with :func:`~django.urls.reverse`.
   The URL resolves when the value is first coerced to ``str``, which makes it safe in positions evaluated at class-definition time, before the URLconf is ready, such as ``Meta.success_url`` on a form class.

.. autofunction:: next.urls.reverse.with_query

``with_query`` takes a string or a lazy one, such as the result of ``page_reverse_lazy``, resolves it at the call, and returns a plain string.

Markers
~~~~~~~

.. automodule:: next.urls.markers
   :members:

Parameter providers
~~~~~~~~~~~~~~~~~~~

The following provider classes are registered with the ``next.deps`` resolver at startup.
They are exported from ``next.urls`` for introspection and for authors writing custom providers that delegate to them.

.. list-table::
   :header-rows: 1
   :widths: 35 65

   * - Provider
     - What it supplies
   * - ``HttpRequestProvider``
     - Supplies the ``HttpRequest`` object for any parameter annotated ``HttpRequest`` or ``HttpRequest | None``, and for a parameter named ``request`` with no annotation or annotated ``object``, ``Any``, or a string.
       An annotation naming one concrete subclass is claimed only when the request in flight is an instance of it, so it falls back to the parameter default under a server that produces another.
       The bare ``HttpRequest`` annotation names no subclass and takes whatever the context carries, which is what lets a unit test hand the handler a stand-in.
   * - ``UrlByAnnotationProvider``
     - Supplies a URL kwarg value for parameters annotated with ``DUrl[...]``.
   * - ``UrlKwargsProvider``
     - Supplies a URL kwarg value by parameter name, coercing a string to the parameter annotation when one is present.
       The annotation takes the types ``DUrl`` takes, ``object`` and ``Any`` or no annotation take the value as the converter built it, and any other type raises ``TypeError`` on the call, which :checkcode:`next.deps.E009` reports for a page callable whose route captures the kwarg through one of Django's own converters.
       ``DUrl``-annotated parameters are claimed by ``UrlByAnnotationProvider`` first.
       A parameter whose annotation names ``DObject`` is never claimed, since its raw kwarg is the unscoped primary key, and a ``DObject`` no ``ObjectProvider`` loads raises :exc:`~django.core.exceptions.ImproperlyConfigured`, see :ref:`topics-di-dobject`.
   * - ``QueryParamProvider``
     - Supplies ``request.GET`` values for parameters annotated with ``DQuery[...]``.

See :doc:`/content/internals/di-resolver` for the full provider registration sequence and the resolution order.

``DUrl`` and ``DQuery`` both accept ``str``, ``int``, ``bool``, ``float``, ``UUID``, ``Decimal``, ``date``, ``datetime``, an ``Enum`` read by member value, and a ``Literal`` of ``str``, ``int`` or ``bool`` values.
``DQuery`` additionally accepts ``list[T]`` for any of those types.
A URL kwarg that already is of the annotated type passes untouched, a value of another type from one of Django's own converters is read from its text like a string segment, and one from a converter of the project raises ``TypeError`` naming the parameter, the route and the converter.

The following table is the canonical coercion reference.
A value the type cannot read raises ``next.urls.ParameterValueError``, a :exc:`~django.core.exceptions.BadRequest` whose message names the parameter and never the value, so the request answers ``400`` and the callable does not run.
One unreadable element refuses a whole ``DQuery[list[T]]`` parameter the same way.
A parameter default stands in for an absent value only, never for a malformed one.
An empty query value, such as ``?page=`` from a form field left blank, reads as absent for every scalar type but ``str``, so the default or ``None`` applies, while ``DQuery[str]`` receives the empty string.

.. list-table::
   :header-rows: 1
   :widths: 25 35 40

   * - Annotation type
     - Accepted wire values
     - Result
   * - ``str``
     - Any captured string.
     - Returned unchanged.
   * - ``int``
     - Decimal digit string.
     - ``int(value)``.
   * - ``float``
     - Decimal float string.
     - ``float(value)``.
   * - ``bool``
     - ``"1"``, ``"true"``, ``"yes"``, ``"on"`` map to ``True`` and ``"0"``, ``"false"``, ``"no"``, ``"off"`` to ``False``, in any case, and any other value raises.
     - Boolean.
   * - ``UUID``
     - Canonical UUID string, or the :class:`~uuid.UUID` a ``[uuid:name]`` segment already parsed.
     - :class:`~uuid.UUID` instance.
   * - ``Decimal``
     - Numeric string parseable by :class:`~decimal.Decimal`.
     - :class:`~decimal.Decimal` instance.
   * - ``date``
     - ISO 8601 date accepted by :meth:`date.fromisoformat <datetime.date.fromisoformat>`.
     - :class:`~datetime.date` instance.
   * - ``datetime``
     - ISO 8601 datetime accepted by :meth:`datetime.fromisoformat <datetime.datetime.fromisoformat>`.
     - :class:`~datetime.datetime` instance.
   * - ``Enum`` subclass
     - The text of a member value, compared as ``str(member.value)``, and any other value raises, so the request answers ``400``.
     - The member whose value the text spells, the first one when two values share a text.
   * - ``Literal`` of ``str``, ``int`` or ``bool`` values
     - The text of one choice, a ``bool`` choice spelled by the ``bool`` words above, and a value outside the choices raises, so the request answers ``400``.
     - The choice the text spells.

See :doc:`/content/topics/dependency-injection` and :doc:`/content/topics/file-router` for the narrative coverage of each marker.

Signals
-------

The URL subsystem fires the signals below.

``route_registered``.
   Sent by ``FilePageBackend`` once per registered route, including virtual ``template.djx`` routes, with the ``url_path`` and ``file_path`` keyword arguments.

``page_backend_loaded``.
   Sent once per ``PAGE_BACKENDS`` entry the manager instantiates, with the ``config`` copy and the built ``instance``.
   The sender is the resolved router class, so a receiver connected with ``sender=`` hears about one backend family alone.
   ``reload(notify=False)`` builds the backends without sending it.

``routes_reloaded``.
   Sent by the route manager class after a reload rebuilds the routes, with no keyword arguments.
   The first load of the backends sends it only when a backend or a receiver read the routes inside that load, as otherwise no route was read before it.
   The sender is the ``RouteManager`` class.

``intercept_registered``.
   Sent by ``FilePageBackend`` once per published intercept rule, with the ``target_file``, ``file_path``, and ``marker`` keyword arguments.

See :doc:`signals` and :doc:`/content/topics/signals` for the wider signal catalog.

Checks
------

``next.urls.checks`` registers Django system checks that validate the URL configuration at startup.

``check_next_pages_configuration``.
   Validates the ``NEXT_FRAMEWORK['PAGE_BACKENDS']`` structure, the ``BACKEND`` path, and per-backend ``DIRS``/``APP_DIRS``/``PAGES_DIR``/``OPTIONS`` keys.
   ``OPTIONS`` accepts only ``context_processors``, and an entry whose backend is not a file router accepts only ``BACKEND``.

   .. list-table::
      :header-rows: 1
      :widths: 20 80

      * - Error
        - Condition
      * - :checkcode:`next.urls.E009`
        - ``PAGE_BACKENDS`` is an empty list.
      * - :checkcode:`next.urls.E001`
        - An entry in ``PAGE_BACKENDS`` is not a dictionary.
      * - :checkcode:`next.urls.E002`
        - An entry carries no ``BACKEND`` key.
      * - :checkcode:`next.urls.E003`
        - ``BACKEND`` names a path that does not import a ``PageBackend`` subclass.
      * - :checkcode:`next.urls.E010`
        - A ``FilePageBackend`` entry carries no ``PAGES_DIR``.
      * - :checkcode:`next.urls.E012`
        - ``PAGES_DIR`` is not a string.
      * - :checkcode:`next.urls.E011`
        - A ``FilePageBackend`` entry carries no ``APP_DIRS``.
      * - :checkcode:`next.urls.E004`
        - ``APP_DIRS`` is not a boolean.
      * - :checkcode:`next.urls.E024`
        - ``DIRS`` is not a list or a tuple, holds an entry that is neither a path nor a segment name, or holds an absolute or separator-bearing entry that names no directory.
      * - :checkcode:`next.urls.E016`
        - ``OPTIONS`` is not a dictionary.
      * - :checkcode:`next.urls.E025`
        - ``OPTIONS['context_processors']`` is not a list or a tuple.
      * - :checkcode:`next.urls.E018`
        - ``OPTIONS['context_processors']`` holds an entry that is not a string.
      * - :checkcode:`next.urls.E019`
        - ``OPTIONS`` names a key other than ``context_processors``.
      * - :checkcode:`next.conf.E001`
        - An entry carries a key outside its allowed set, ``BACKEND``, ``APP_DIRS``, ``DIRS``, ``OPTIONS``, and ``PAGES_DIR`` for a file router, ``BACKEND`` alone otherwise.

``check_route_visibility``.
   Fails with :checkcode:`next.urls.E023` when ``ROUTE_VISIBILITY`` names no concrete ``RouteVisibility`` subclass.

``check_route_manager``.
   Reports :checkcode:`next.urls.E006` once per run for a router that cannot be built, since every check that walks the routers skips that failure silently.

``check_url_patterns``.
   Collects patterns from every configured tree, application pages and root ``DIRS`` alike.
   Fails with :checkcode:`next.urls.E007` when two file routes of one served URLconf convert to exactly the same Django path string.
   Routes are compared from the top of their URLconf, the prefixes of ``pages()`` includes too, so two trees placed onto one URL conflict as well.
   Fails with :checkcode:`next.urls.E013` when a route repeats a captured parameter name, listing every conflicting name.
   Fails with :checkcode:`next.urls.E021` when a page captures a name that an include around its tree, the one of ``next.urls`` among them, already passes as a captured or an extra kwarg.
   Fails with :checkcode:`next.urls.E015` for any other refusal the parser raises for a bracket segment, so a page the router left unrouted for a name the route compiler would reject is named at check time.
   Reports :checkcode:`next.urls.E008` when pattern collection from a router raises.

``check_reserved_url_parameters``.
   Fails with :checkcode:`next.urls.E022` when a bracket segment takes a name dependency injection reserves, such as ``form``, ``request`` or ``self``.
   ``check_url_patterns`` leaves that refusal to this check, so it surfaces once.

``check_reverse_name_collisions``.
   Fails with :checkcode:`next.urls.E014` when distinct routes with the same captured parameters collapse to one reverse URL name within one namespace of one served URLconf.
   Routes of one name that capture different parameters are not reported, since ``reverse()`` tells them apart by the arguments.
   It reuses the same pattern collection but leaves collection errors to ``check_url_patterns``, so :checkcode:`next.urls.E008` surfaces only once.

``check_framework_routes_reachable``.
   Fails with :checkcode:`next.urls.E020` when a served URLconf resolves a framework endpoint such as ``_next/csrf/`` to another view.

``check_mounts_beside_next_urls``.
   Warns with :checkcode:`next.urls.W001` when a served URLconf holds a ``pages()`` include and no include of ``next.urls``.

``check_next_urls_in_a_plain_list``.
   Warns with :checkcode:`next.urls.W002` when a served URLconf includes ``next.urls`` through a lazy pattern sequence.

The message of a check that judges each served URLconf names the URLconf once the project serves several.

.. automodule:: next.urls.checks
   :members:
   :no-index:

The route group and intercept checks live in ``next.pages.checks``, see :doc:`system-checks` for their codes.

Intercepts
----------

``intercepts`` is the process-wide table the file routers fill and zone GETs read, see :ref:`internals-url-router`.
Its first read after each clear publishes every page tree of the live file routers it lacks, so the rules do not depend on whether a URLconf was built first.
The ``version`` of ``InterceptTable`` moves on every clear and every publish that changes the rules of a root, and reading it fills the table first, ``of(target_file)`` returns the rules over a target, and ``rule_for(file)`` the rule of one intercepting page.
``Intercept.host`` is the parent of its marked directory, the directory whose pages open its layer under ``ROUTER["INTERCEPT"] = "links"``.

.. automodule:: next.intercept
   :members:

Ports
-----

``next.urls.ports`` holds ``RouteAccessImpl``, which binds router construction, manager construction, the URL pattern parser, the routes of a page, and the publishing of the intercepts to the ``RouteAccess`` port of :doc:`ports`.
The page watcher and the system checks need routers while ``next.urls`` itself imports ``next.pages``, so they read the port rather than importing back across that edge.

See also
--------

.. seealso::

   :doc:`/content/topics/file-router` for the topic guide.
   :doc:`/content/topics/url-reversing` for the reverse helpers.
   :doc:`/content/internals/url-router` for the dispatcher internals.
