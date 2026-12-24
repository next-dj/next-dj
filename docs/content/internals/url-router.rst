.. _internals-url-router:

URL router
==========

The file router scans the filesystem, builds URL patterns, and reloads at runtime.

.. contents::
   :local:
   :depth: 2

Overview
--------

The URL subsystem owns the file router, the filesystem walker that discovers page modules, and the reverse helpers.
It listens on the Django URL resolver through ``include("next.urls")`` and produces patterns from the filesystem layout.

Pipeline
--------

.. mermaid::

   flowchart TB
       Walk[Filesystem walk] --> Parser[Parser]
       Parser --> Patterns[URL patterns]
       Patterns --> Manager[RouteManager]
       Manager --> Trie[TrieURLResolver]
       Resolver[Django URL resolver] --> Trie
       Trie --> PageView[Page view]
       Manager -- reload --> Reload[Rebuild patterns]
       Reload --> Patterns

Modules
-------

``next.urls.backends``.
   ``PageBackend`` is the abstract contract.
   Its concrete ``page_roots``, ``components_folder_name``, and ``skip_dir_names`` methods form the route introspection contract described below.
   ``FilePageBackend`` implements file based routing.
   A caller that builds one router at a time calls ``create_backend`` of the ``RouteAccess`` port, which resolves the entry through ``next.backends``.

``next.urls.parser``.
   Turns directory names into URL patterns.
   Recognises ``[name]``, ``[type:name]``, and ``[[name]]`` shapes.
   The ``default_url_parser.parse_url_pattern`` method is the single source of bracket conversion, used by both the router and the system checks, so a route and its check always agree on the resulting Django path string.

``next.urls.manager``.
   ``RouteManager`` builds the active pattern list, exposes ``reload``, and emits the ``routes_reloaded`` signal.
   The module-level ``urlpatterns`` is a one-element sequence holding the resolver named by ``URL_RESOLVER``, which ships as ``TrieURLResolver`` and wraps the lazy sequence of CSRF, route table, form-action, page, and SEO patterns.
   It is a ``Sequence`` rather than a ``list``, so a root URLconf hands it to ``include()`` and never concatenates or appends to it.

``next.urls.resolver``.
   ``TrieURLResolver`` narrows each ``resolve()`` call to a few candidates through a static route map and a segment trie, and a plain Django ``URLResolver`` over those candidates resolves the path.

``next.urls.dispatcher``.
   ``FilesystemTreeDispatcher`` walks the pages directory tree and yields ``(url_path, page_file)`` pairs that the router turns into URL patterns.
   The ``url_path`` is the group-free URL trail, see `Route groups and intercepting routes`_ below.
   The module-level helper ``scan_pages_tree`` instantiates the dispatcher with the configured skip set and returns the same pairs as an iterator.
   The walk itself is ``next.utils.walk_page_tree``, which sits below both this package and the checks layer because the system checks run the same walk over the trees a backend reports.
   The dispatcher adds the one thing the checks do not want, a callback on each skipped directory that registers the component folders the router passes, under the raw file-system trail of the directory that holds them.
   It forwards an ``on_intercept`` callback to the walk, which the file router uses to collect the intercepting pages.

``next.urls.markers``.
   Hosts the ``DUrl`` and ``DQuery`` annotation markers, the request/URL/query parameter providers, and the ``get_multi_values`` helper.
   See :doc:`/content/topics/dependency-injection` for the marker semantics and the provider order.

``next.urls.reverse``.
   ``page_reverse``, ``page_reverse_lazy``, ``page_reverse_in``, and ``with_query`` helpers.

``next.urls.urlconf``.
   Walks every served URLconf for each include of ``next.urls`` and of a ``pages()`` tree, as `Trees placed by pages()`_ below describes.

``next.urlconfs``.
   The flat module that names the served URLconfs, ``ROOT_URLCONF`` first and then each of ``URLCONFS``, and the active one.
   ``url_place()`` answers the URLconf, the script prefix, and the language an address depends on, the key of the caches of reversed action, CSRF, and layer addresses.
   ``walk()`` is the one recursion over the includes of a resolver, which the mount walk, the route table, the ``permissions`` command, and the checks share.

``pages()`` and ``MountedTree``.
   The lazy include target that holds one application tree, in the module ``next.urls`` re-exports ``pages`` from.

``next.urls.routes``.
   ``collect_routes`` and ``Route``, the route table that ``manage.py routes`` prints, one ``Route`` per page and address with the ``urlconf`` it belongs to.
   ``page_routes(root, trail)`` answers a ``PageRoute`` per address of one page, which the checks read the kwargs of a page from.
   ``with_intercepts(routes)`` returns the table with one extra row after each routed page that has intercepting pages, and ``Route.intercept`` holds the rule of such a row and is ``None`` on a routed one.

``next.intercept``.
   Holds ``Intercept``, ``InterceptTable``, and the process-wide ``intercepts`` table, see `Route groups and intercepting routes`_ below.

URL name computation
--------------------

Names follow ``next:page_<segments>`` where the segments come from the directory path.

- Static segments contribute their directory name unchanged.
- Captured segments contribute the raw bracket text with separators collapsed to underscores, so a converter prefix such as ``int:`` stays in the name.
- Wildcard segments contribute the parameter name without brackets.

The template ``URL_NAME_TEMPLATE`` controls the format.
The default ``page_{name}`` produces the names listed in :doc:`/content/topics/file-router`.

The name computation collapses ``/``, brackets, ``:``, ``-``, and ``_`` into a single underscore, so distinct routes such as ``foo-bar`` and ``foo_bar`` can produce the same name.
The ``check_reverse_name_collisions`` system check walks every page tree of every router, computes the reverse name of each route through the same parser, and fails with :checkcode:`next.urls.E014` when two distinct routes collapse to one name within one namespace of one served URLconf, listing the conflicting paths.

A ``pages()`` tree is named from its tree-relative trail in a namespace of its own.

Resolution algorithm
--------------------

``include("next.urls")`` hands Django a single ``TrieURLResolver`` that wraps the lazy sequence of CSRF, route table, form-action, page, and SEO patterns, in that order.
The SEO source is read through the ``SeoRoutes`` port, because ``next.seo`` imports ``next.urls`` and the manager cannot import it back, and it holds the sitemap routes only while the project serves a sitemap and the robots route only while ``SEO["ROBOTS"]`` names a module, see :doc:`seo-pipeline`.
The sequence caches the concatenated pattern list against a version token made of the counter bumped by ``route_manager.reload()``, the counter bumped when form actions register or clear through the form-action manager, and the version of the ``SEO_ROUTES`` source for the SEO routes.
``SEO_ROUTES`` lives in ``next.urls.manager``, ``NextFrameworkConfig.ready()`` moves it right after it binds the SEO port and the seo manager moves it on every reset of its sources, so the token is read as a plain attribute and never through the port.
A sequence read before the port is bound leaves the seo routes out and caches nothing.
The counters are read after the pattern build, because expanding page modules can register form actions mid-build, so the cache stays valid for the post-registration state.
A registration that writes into a backend directly, bypassing the manager, is not tracked.

The resolver builds a route index from the same sequence and versions it with the same token.

- A route without parameters lands in a static map keyed by the full route string, so a static hit is one dictionary lookup.
- A parameterised route becomes a path through a segment trie.
  A literal segment becomes a literal edge, and a segment whose converters all match within one segment becomes a param edge.
  A converter matches within one segment when no atom of its ``regex`` matches a slash, which ``next.urls.regex.slashless`` reads off the regex, so ``int``, ``str``, ``slug``, ``uuid`` and a converter of the project such as ``[0-9]{4}`` are told apart from ``path`` without a list of names.
- A segment that can span slashes, such as ``<path:...>``, or one whose regex the reader cannot follow, stops indexing at its node, and the candidate matches any remaining tail from there.
- A pattern that is not a plain ``URLPattern`` over a ``RoutePattern``, such as one built with :func:`~django.urls.re_path` or an ``include()``, is never indexed and joins the candidate list of every lookup.
  A ``URLPattern`` is read as the endpoint :func:`~django.urls.path` builds, which matches its whole route and nothing longer.
  A ``URLPattern`` built by hand over a ``RoutePattern`` that is no endpoint matches every path under its route in plain Django, and the index does not follow that, so a page backend that needs such a pattern builds it with :func:`~django.urls.re_path`, which is never indexed, or the project names the stock resolver in ``URL_RESOLVER``.

``resolve()`` matches the pattern of the resolver itself, then collects candidates for the rest of the path from the static map and a walk over the trie, level by level, taking the literal edge and the param edge of every node it stands on and picking up tail candidates along the way.
The candidates are sorted by their original position in the pattern list and handed to a plain Django ``URLResolver`` built over them with the pattern, the default kwargs, the app name and the namespace of the trie resolver.
That resolver is held per set of candidates, at most 1024 of them per index, and its ``resolve()`` is the one Django ships, so the ``ResolverMatch``, the merge of outer captures and the ``Resolver404`` are built by Django and overlapping routes keep its first-match-wins rule.
No second pass runs over the full list on a match, nor on a miss while ``DEBUG`` is off.

``ResolverMatch.tried`` and the ``tried`` list of a ``Resolver404`` therefore contain only the candidates, not every pattern of the list.
Under ``DEBUG`` a miss also runs the inherited linear scan, whose ``Resolver404`` names every pattern for the technical 404 page.
A path the candidates miss stays a miss there too, so ``DEBUG`` changes the list and never the answer.

The index is held per active language, since a route written with :func:`~django.utils.translation.gettext_lazy` reads differently in each, and languages that read every route alike share one index.
A sequence without ``version_token()``, such as a plain list, is indexed once.

Setting ``URL_RESOLVER`` in ``NEXT_FRAMEWORK`` to ``"django.urls.resolvers.URLResolver"`` replaces the trie resolver with the stock Django class and routes every call through the plain linear scan.
The resolver is rebuilt on settings reload, so the swap takes effect without a restart.

Route order
-----------

The lazy sequence lists the framework routes first, the CSRF token endpoint at ``_next/csrf/``, the route table at ``_next/routes/<digest>/``, and the form action endpoint at ``_next/form/<uid>/``, then the page routes, then the SEO routes.
A page tree with a root catch-all such as ``[[rest]]`` matches every path, so a framework route listed after it would never answer, and every deferred token fetch and form post would reach that page instead.
The :checkcode:`next.urls.E020` system check resolves both addresses in each served URLconf and compares the resolved view with the framework view, so a project pattern listed above the include is caught even when it reuses the framework URL name.

Inside one page tree the walker yields the page of a directory first, real or virtual, then the pages of the route groups inside it, and then descends into the routed subdirectories.
Those subdirectories are the directory's own and those of every group inside it, ranked together by kind, static names first, then names holding a ``[param]`` segment, then names holding a ``[[catch-all]]`` segment.
Within a kind, a name with more literal text comes first, so ``post-[id]`` precedes ``[slug]``, then the narrower converters, ``int`` and ``uuid`` ahead of ``slug``, ``slug`` and a project converter ahead of ``str``, and ``str`` ahead of ``path``, and the name decides the rest.
The rank reads a name through ``ROUTE_BRACKET_PATTERN``, the expression the URL parser converts, so ``blog/about`` always precedes ``blog/[slug]``.
The ranking is stable, so a child of the directory itself stays ahead of a child of a group when both rank equally.
The pattern list is therefore the same on every file system, whatever order ``os.scandir`` returns the entries in.

Across trees the page routes list the application trees in ``INSTALLED_APPS`` order, then the ``DIRS`` roots.
A ``pages()`` tree sits outside this list, where its URLconf includes it.

A trail the parser refuses, such as a repeated parameter name, does not abort the build.
``FilePageBackend`` logs a warning naming the ``page.py``, leaves that page unrouted, and routes the rest, so ``manage.py check`` runs and reports it.

Route groups and intercepting routes
------------------------------------

One walk of a page tree classifies each subdirectory of a directory by its name, through a single function, into one of the kinds below.
A routed directory contributes a URL segment and is walked.
A group, a name such as ``(auth)``, contributes nothing to the URL or to the URL name.
An intercept, a name that starts with ``(.``, is walked on its own and never routed, and a malformed one is dropped.
A skipped directory, one that starts with an underscore or is named in ``skip_dir_names``, is reported to ``on_skipped_dir`` and not entered.
Any other parenthesised name is routed literally, and :checkcode:`next.pages.E043` reports it.

The walk flattens a group into the level that holds it.
It collects the page of the directory, then the pages of its groups, which come in name order with a nested group depth-first, and then the routed children of the directory and of every group.
The children are sorted again by the route rank only when a group contributed, so a tree without groups pays no sort.
The walk yields the group-free URL trail, so ``pages/(app)/[id]/page.py`` and ``pages/new/page.py`` rank as siblings, and ``new/`` is tried before ``[id]/``.
Two pages on one URL, whether from a group and its parent or from two groups, are the :checkcode:`next.urls.E007` duplicate, and its hint explains that a group leaves the URL when a source passes through one.
Alongside the URL trail the walk carries the raw file-system trail, which keeps the groups, and reports it to ``on_skipped_dir`` so a ``_components`` folder scopes to the subtree below the group that holds it.

An intercepting directory is named by a marker and a segment.
The scope of an intercept is the group-free URL trail of the directory that holds it.
``(.)x`` targets the scope plus ``x``, ``(..)x`` the scope minus its last segment plus ``x`` with one more segment dropped for each repeated ``(..)``, and ``(...)x`` targets ``x`` from the tree root.
A ``(..)`` that climbs past the root drops the intercept and :checkcode:`next.pages.E045` reports it.
The subtree under the directory walks with its trail seeded to the target, so ``feed/(.)photo/[id]/page.py`` targets ``feed/photo/[id]``.
Groups inside the directory flatten, and an intercept inside an intercept is never read.
Each page found is handed to the ``on_intercept`` callback as an ``InterceptPage`` and never yielded as a route, so it gets no URL pattern, no URL name, no :checkcode:`next.urls.E007` and no sitemap entry.

The file router publishes the intercepts after the walk of a page root, in ``next.intercept.intercepts``, an ``InterceptTable``.
A rule is published only when its target trail matches exactly a trail the same walk routed, so ``[id]`` does not match ``[int:id]``, and :checkcode:`next.pages.E044` reports a rule without a target.
A rule whose directory lies under a nested page root belongs to the inner root and is left out here.
A body-less ``page.py`` that only carries rules to the intercepts below it publishes no rule.
The router imports the page module of each published intercept, as it does for a routed page, so its context, metadata, actions, and access rules register.
``publish(root, rules, generation=)`` replaces every rule of that root in one assignment, and a root with no intercepts publishes an empty set, so a rule deleted on disk vanishes at the next reload.
Every publish that changes the rules of its root and every ``clear()`` draw a new ``version`` of ``InterceptTable`` from ``SERIALS`` of ``next.caches``, so a memo stamped with that version knows when a rule changed.
A publish of the rules the root already holds changes nothing, moves no version, and returns ``False``.
``generation`` is the version the last ``clear()`` drew, which guards against a race with a reload.
The walk reads the table's ``generation`` before it starts, a reload clears the table and draws a new one, and a walk that began before the reload is refused at publish, so its stale rules never overwrite the cleared table.
``intercepts.of(target_file)`` returns the rules over one routed page in file order with a single dictionary lookup, ``rule_for(file)`` returns the rule of one intercepting page by its own file, a ``Path`` or a string, and ``None`` for any other page, with a single lookup too, and ``all()`` returns every rule.
``RouteManager.reload()`` clears the table right after it installs the new backends and before it sends ``routes_reloaded``, so a build inside ``routes_reloaded`` publishes into the fresh table and the rebuild publishes it again.
The first read through ``of``, ``rule_for``, ``all``, or ``version`` after a ``clear()`` publishes every page tree of the live file routers that the table does not hold yet, so a system check, a management command, and a request read the same rules whether or not a URLconf was built before.
A memo stamped with ``version`` therefore always describes the filled table, and the memos that stamp other counters beside it read ``version`` first.
A tree the router walked before publishes the rules it kept from that walk, and a tree it never walked is walked for its rules alone.
That walk builds no URL pattern, registers no component, sends no ``route_registered``, imports only the intercept pages and the pages their targets name, and routes a page as the build does.
The router keeps the rules of each tree from whichever walk comes first, so a later URLconf build publishes the same rules and changes nothing.
A read from inside the fill, such as a page module the walk imports, takes the table as it stands, and another thread waits until the fill ends.
``holds(root)`` tells whether a page root published since the last ``clear()``.

An ``Intercept`` holds the ``target_file``, the ``file`` of the intercepting page, and the ``marker`` of its marked directory.
``Intercept.host`` is the parent of the marked directory, the directory whose pages link to the layer, which ``ROUTER["INTERCEPT"] = "links"`` reads to pick a rule by the page a navigation starts from, see :ref:`topics-router-intercept`.

Each published rule sends ``intercept_registered``, only when the publish changed the rules of its root.
The table is read at request time to pick the intercepting page that serves a zone request over its target.

``next.pages.lineage`` reads the table to give each page its line, the ``page.py`` files whose context a render of the page runs, outermost first.
``lineage(file_path)`` returns a ``Lineage`` of ``LinePage`` entries, each with its ``file``, its ``level``, and its ``LineRole``, and the ``target`` an intercepting page serves over, ``None`` for a routed page.
The line of a routed page is its ancestors on disk followed by the page, ``INHERITED`` and then ``OWN``.
The line of an intercepting page is the ancestors of the target as ``INHERITED``, the target as ``BASE``, the ``page.py`` files from the marked directory down as ``INHERITED``, and the page as ``OWN``, and it leaves out every ``page.py`` above the marked directory.
The memo of a line is stamped with the version of the table, and the context registry, the metadata chain, and the access rule of a page compare the same version, so a republished root rebuilds them.

``manage.py routes`` lists an intercepting page as an extra row right after the row of its target.
``manage.py permissions`` lists it with the kind ``intercept`` and the rule of its target joined with the chain of its own file.
:doc:`/content/ref/management` describes both tables.

Trees placed by pages()
-----------------------

``project_mounts()`` walks the include tree of every served URLconf once per set of resolvers, so :func:`~django.urls.clear_url_caches` or a swapped URLconf walks them again.
Its ``ProjectMounts`` holds a ``MountPoint`` for each include of ``next.urls`` and of a ``pages()`` tree, with a ``TreeMount`` whose route, namespace, and kwargs are joined through the enclosing includes.
Both include targets are ``MountedPatterns`` sequences, and the walk notes them without iterating, because iterating one builds page routes and the build itself reads the walk.
A warm request never reads the answer of the walk.

The trees the walk finds through ``pages()`` drop out of the auto-assembly of ``next.urls``, whose pattern list is one for every URLconf.
``page_roots`` reports each of them once beside the auto-assembled ones, with every address in ``mounts``, so component registration, asset discovery, and the checks see every tree the router serves.
``tree_mounts(root)`` answers the addresses of any tree, the includes of ``next.urls`` for one without mounts, and ``mount_in(root, urlconf)`` its first address in one URLconf, which the sitemap reads.

An import error of a served URLconf propagates out of the walk, because a tree that URLconf claims would otherwise route with ``next.urls`` on every host.
A walk that meets a URLconf still importing is marked incomplete and never kept, and ``next.urls`` raises :exc:`~django.core.exceptions.ImproperlyConfigured` when it is read during one.
A ``pages()`` tree compares itself with the trees of the walk when it builds its patterns, once per router version, and raises ``UndeclaredUrlconfError`` when none of them is the same tree.

A ``pages()`` tree builds tree-relative patterns through the first ``FilePageBackend``, wraps them in the ``URL_RESOLVER`` class, and rebuilds them when the router version moves, while Django joins in the outer route.
Every page view the file router builds, of ``next.urls`` and of a ``pages()`` tree alike, carries ``next_route_trail``, its route relative to its tree.
The breadcrumb resolution reads it to pass on the kwargs the includes around the tree capture to every crumb, see :doc:`/content/topics/seo/breadcrumbs`.
Layouts, contexts, access declarations, and breadcrumbs never cross that boundary.
The views also carry ``next_page_path`` and the ``login_required`` attribute ``LoginRequiredMiddleware`` reads, ``False`` for a page whose rule is public through its own ``page.public()`` or a ``page.public(inherit=True)`` above it, and the ``page.py`` chain of a page ends at the root of its own tree.

Reload mechanics
----------------

``route_manager.reload()`` does the following in order.

1. Rebuilds the backend list from ``PAGE_BACKENDS``, sending ``page_backend_loaded`` once per entry the shared loader instantiates.
2. Publishes the new list in one assignment, so a read racing the build never sees a partial one.
3. Clears the intercept table, so the next read of it or the rebuild publishes it afresh.
4. Bumps the version counter that invalidates the cached pattern concat and the resolver's route index.
5. Clears the Django URL resolver cache.
6. Emits the ``routes_reloaded`` signal.

``notify=False`` suppresses the per-entry ``page_backend_loaded``, the intercept clear, the URL-cache clear, and ``routes_reloaded``.
The first read of a manager that never loaded builds the backends and sends ``page_backend_loaded``, and it skips the intercept clear, the URL-cache clear, and ``routes_reloaded``, since nobody has read a route yet.
A backend constructor or a ``page_backend_loaded`` receiver that reads the routes inside that build turns it into a full reload, so no cache keeps the unfinished list it saw.
The version bump and the rebuild itself always happen, which is what lets a receiver of ``routes_reloaded`` reload the backends without re-entering its own signal.
The next request observes the new patterns without a process restart.
Long lived processes such as websocket subscribers listen for the signal to refresh cached URL references.

The manager also reloads of its own accord when one of the signals below fires.
A ``settings_reloaded`` receiver rebuilds the routers and drops the built URL resolver, so a new ``URL_RESOLVER`` or a new ``PAGE_BACKENDS`` list takes effect without a restart.
A :data:`~django.test.signals.setting_changed` receiver rebuilds them whenever ``INSTALLED_APPS``, ``ROOT_URLCONF``, or ``BASE_DIR`` moves, because a file router memoises the pattern list of each application tree, reads the ``pages()`` includes of the served URLconfs, and places its relative ``DIRS`` roots under ``BASE_DIR``, so it would otherwise serve the routes of the previous value.
That second receiver is what makes :func:`~django.test.override_settings` over ``INSTALLED_APPS``, ``ROOT_URLCONF``, or ``BASE_DIR`` produce the routes of the swapped value.
Every receiver calls the notifying form, so each fires ``page_backend_loaded`` and ``routes_reloaded`` as an explicit ``reload()`` does.

Multiple backends
-----------------

The settings list accepts more than one backend.
Each backend reports its own list of patterns.
Resolution preserves the concatenated list order, so the first match wins.

If two routes of one served URLconf convert to exactly the same Django path string the ``check_url_patterns`` system check reports the conflict at startup as :checkcode:`next.urls.E007`, whether they come from one tree or several.
The comparison is string equality after bracket conversion, so semantic overlap between typed converters, such as ``posts/[int:id]`` next to ``posts/[id]``, is not reported.
The comparison keys each route from the top of its URLconf, the prefixes of ``pages()`` includes too, so two trees placed onto one URL conflict as well.
The same collection pass owns the duplicate parameter report, failing with :checkcode:`next.urls.E013` and listing every conflicting name in one message, or with :checkcode:`next.urls.E021` when the repeated name comes from the ``pages()`` prefix, and reports a router whose collection raises as :checkcode:`next.urls.E008`.
``check_reverse_name_collisions`` reuses the collection but drops its errors, so :checkcode:`next.urls.E008` and :checkcode:`next.urls.E013` never appear twice.

Route introspection
-------------------

Beside the abstract ``generate_urls``, ``PageBackend`` carries the concrete introspection methods ``page_roots``, ``components_folder_name``, and ``skip_dir_names``.
They are a public contract, the only thing the system checks and the development watcher read from a backend.
Another, ``serves_page(pattern)``, tells the route table of the client router whether a pattern the backend generated serves a page, see :ref:`topics-router-scope`.
It answers ``True`` for a view the file router built and ``None`` for any other, which the router owns and probes with a request, and a backend that knows a route is no page returns ``False``.
``next.urls.scope`` builds that table from the resolver tree, and ``next.urls.regex.translate`` carries a converter or ``re_path()`` regex into JavaScript only when both engines read it alike, refusing the rest so the route loads as a document.
:doc:`/content/howto/write-a-page-backend` shows a subclass of the file router.

``page_roots`` reports the page trees the system checks walk as ``PageRoot`` entries, each pairing a directory with the label the reports name it by.
Implement ``page_roots`` when the backend has page trees.
Give each ``PageRoot`` a ``key``, because the co-located ``layout`` and ``template`` assets of a tree without one are not served and :checkcode:`next.assets.W014` warns about it, see :ref:`topics-assets-name-resolution-colocated`.
The base returns an empty list, so a backend that does not implement it is not checked and not watched, which is the right answer for a backend routing from a database or another source that is no tree on disk.

A subclass of ``FilePageBackend`` inherits the file router's own implementation and is checked as it stands.
Report only trees the backend actually serves from, because the same list is what the development watcher observes, and a tree missing from it is neither checked nor reloaded.
``components_folder_name`` completes that pair by naming the folder the backend registers components from while it walks, ``None`` for a backend that registers none.
``skip_dir_names`` names the directories the backend's own walk refuses to enter, an empty set for a backend that refuses none.

The checks walk the reported trees themselves rather than asking the backend to walk them, so ``page_roots`` is the whole contract for being checked.
A backend that reports a tree is reached by every page check, from the structural ones to the partial zone checks and :checkcode:`next.pages.E007`.
The names that walk refuses to enter are the folder ``components_folder_name`` returns plus the names ``skip_dir_names`` returns.
Both come from the backend under check rather than from the settings, so one entry's ``DIRS`` never blinds the checks to another entry's trees.
``FilePageBackend`` answers with the skip set it built from its own ``DIRS``, the entries that name no existing directory.

``page_roots`` and ``components_folder_name`` are read on the ``runserver``, ``collectstatic``, and staticfiles paths.
An override that reaches a database or a network is therefore called where an outage must not stop the process.
The framework guards such a read, and it guards the value as well as the call.
``collectstatic`` alone lets the error of a raising ``page_roots`` out, so it stops instead of publishing an incomplete set.
On the guarded paths a backend that raises, or that answers something other than ``PageRoot`` entries, contributes no tree for that call instead of reaching a caller that dereferences it, and one that names its components folder as anything but a string contributes no component glob.
The ``scripts.py`` and SEO source discovery a request runs reads ``page_roots`` inside ``FailureLog.guard`` instead, so a failure there costs that backend its trees under :ref:`topics-failure-containment`.

``skip_dir_names`` is guarded the same way, and a backend that raises there or answers anything but a collection of names refuses no directory to the check walk.
These paths run per route observer pass and per static lookup, so the failure is logged at the FailureLog rate, a backend that raised with its traceback and one that answered the wrong type by that type, see :ref:`topics-failure-containment`.
``manage.py check`` reports the same failure once as :checkcode:`next.pages.E011`, with the traceback, which is where a human is reading output on purpose.
:checkcode:`next.pages.E011` covers the report itself, a ``page_roots`` that raises or answers something other than ``PageRoot`` entries.
A tree the backend reports successfully but the check walk then cannot read, an unreadable directory among them, is a separate report, :checkcode:`next.pages.E017`.
An override that can fail slowly is still worth a cache of its own, because nothing upstream caches the answer for it.

The checks walk the reported trees themselves, refusing every directory whose name starts with an underscore, the names ``skip_dir_names`` returns, and the folder ``components_folder_name`` names, while the watcher derives its watch specs from ``page_roots`` and ``components_folder_name`` alone, as :doc:`autoreload` describes.

``RouteManager.backends`` is the public read of the loaded backend list, a tuple in routing order.
The first read loads the backends from ``PAGE_BACKENDS``, the same build the first iteration of the manager runs, so a caller that asks before the first resolve reads the configured set rather than an empty tuple.
Later reads hand back a snapshot of the loaded list, and ``reload()`` rebuilds it.
The ``repr`` of the manager reports the raw state instead of loading, so inspecting it under a debugger neither rebuilds the routes nor fires ``routes_reloaded``.

Extension points
----------------

- Subclass ``PageBackend`` to feed the resolver from a different source, or subclass ``FilePageBackend`` to add patterns or augment naming on the file-based backend.
- Reference a custom backend through its dotted path under ``PAGE_BACKENDS``, and take the entry as the single constructor argument.
- Name a resolver class in ``NEXT_FRAMEWORK["URL_RESOLVER"]`` to replace the trie dispatch.
  The value is a dotted path to a Django ``URLResolver`` subclass, which the manager instantiates with an empty route pattern and the lazy pattern sequence.
  ``"django.urls.resolvers.URLResolver"`` restores the plain linear scan.
- Subscribe to ``route_registered`` to observe each new pattern.
  It fires once per discovered pattern with ``sender=FilePageBackend`` and the ``url_path`` and ``file_path`` keyword arguments, where ``url_path`` is the trail of the page relative to its tree.
- Subscribe to ``page_backend_loaded`` to observe each backend the manager builds.
  It fires once per instantiated ``PAGE_BACKENDS`` entry with the resolved router class as sender and the ``config`` copy and the built ``instance`` as keyword arguments, so a receiver connected with ``sender=`` hears one backend family alone.
  ``reload(notify=False)`` builds the backends without sending it.
- Subscribe to ``routes_reloaded`` to observe the rebuild itself, sent by the ``RouteManager`` class with no keyword arguments.

- Subscribe to ``intercept_registered`` to observe each intercept rule the file router publishes.
  It fires once per rule with ``sender=FilePageBackend`` and the ``target_file``, ``file_path``, and ``marker`` keyword arguments, and only after the publish changed the rules of its tree.

The signals above are the whole signal surface of the URL area.
See :doc:`/content/ref/signals` for their payloads and :doc:`/content/topics/signals` for the wider catalog.

See also
--------

.. seealso::

   :doc:`/content/topics/file-router` for the topic guide.
   :doc:`/content/topics/url-reversing` for the reverse helpers.
   :doc:`autoreload` for the reload mechanics tied to the watcher.
