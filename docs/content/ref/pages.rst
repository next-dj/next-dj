.. _ref-pages:

Pages reference
===============

Module summary
--------------

``next.pages`` exposes the ``Page`` coordinator and its ``page`` singleton, which also carries the access declarations of a ``page.py``, the ``@context`` decorator, the ``Context`` and ``ContextResult`` value objects, the ``PageModuleImportError`` raised by a broken ``page.py`` and the ``PageContextShapeError`` raised by a keyless ``@context`` answering no mapping, and the ``checks`` and ``signals`` submodules.
The ``TemplateLoader`` contract a custom body source subclasses is exported as well, see `Loaders`_ below.
It also exposes the page metadata names a page module uses most, the ``ResolvedMetadata`` value, the ``MetadataDict`` input shape, the ``Replace`` and ``RESET`` markers, the ``ld`` nodes, the ``MetadataRenderer`` contract with its ``HtmlMetadataRenderer``, and the ``PageMetadata*`` errors, see :doc:`metadata`.
The ``CacheDict`` and ``HeadersDict`` shapes of the ``cache`` and ``headers`` a ``page.py`` declares, and the ``CacheControl`` value a ``cache`` normalises to, complete the surface, see `Response policy`_ below.

Public API
----------

.. autoclass:: next.pages.Page
   :members:

.. autoclass:: next.pages.Context
   :members:

.. autoclass:: next.pages.ContextResult
   :members:

.. autofunction:: next.pages.context

.. note::

   The ``serialize`` and ``serializer`` keyword arguments opt a value into the JS context.
   See the topic guide for details.

.. autodata:: next.pages.page
   :no-value:

   The process-wide ``Page`` coordinator that every router-built view renders through.
   ``Page`` takes ``login_required``, ``permission_required``, and ``public`` from ``PageDeclarations`` and ``admits``, ``hidden``, ``announce``, ``refusal_response``, ``personal``, and ``guarded`` from ``PageAdmission``, both documented with ``next.pages.access`` below.
   It takes ``transaction``, ``defer``, ``compress``, ``protocol``, and ``router`` from ``DeclaringCalls``, typed methods that hand each call to its registered declaration, see `Declaration registry`_.

Access declarations
~~~~~~~~~~~~~~~~~~~

``page.login_required(*, inherit=False)``, ``page.permission_required(perm, *, obj=None, inherit=False)``, and ``page.public(*, inherit=False)`` declare the access of the page of the ``page.py`` that calls them, and with ``inherit=True`` of every page below its directory as well, see :doc:`/content/topics/access`.
``perm`` is a permission name or a tuple of names, and ``obj`` is ``DObject[Model]``, whose row loads through ``visible_to(scope)`` by the URL kwarg named after the ``model_name`` of the model.
Any other ``perm``, and an ``obj`` that is a string, a bare model, or a ``DObject`` with a parent, raises ``TypeError`` at the call.
``public()`` lifts what every ``page.py`` above requires and the default login, for its own page or under ``inherit=True`` for the pages below, and a requirement declared below binds again.
A public rule sets the ``login_required`` attribute of the page view to ``False``, which ``LoginRequiredMiddleware`` reads.
A view answers a refusal with a redirect to the login page for an anonymous user, :exc:`~django.core.exceptions.PermissionDenied` for a missing permission, a 404 for a row the scope does not see, and the import failure, a 500, for a chain that holds a broken file, see :ref:`topics-permissions-tree`.

``next.pages.access`` reads the rule of each page once per reload of a file in its chain.
``page_access(file_path)`` returns a ``PageAccess`` with the joined ``rule`` and the first ``broken`` file, and ``owner_access(file_path)`` the rule of the page in the directory of any file of a tree, which an action answers to.
For an intercepting page ``PageAccess.target`` names the target ``page.py``, ``None`` for any other page, and the ``rule`` adds the requirements of the chain of the intercepting page to the rule of the target, the target alone deciding the default login, see :ref:`topics-access-intercepts`.
The stamps of such a rule cover the chains of both pages, and ``PageAccess.table`` holds the version of the intercept table it was last checked against, so a new table keeps the rule while the page serves over the same target.
The joined ``rule`` holds the requirements in the order the chain declared them and ``sources`` naming the files of the requirements, or the file that opened a public rule.

``enforce(rule, broken, request, url_kwargs, dep_cache, *, undeclared, gate)`` checks one rule.
``Page.admits(file_path, request, url_kwargs, dep_cache, *, visit, guards, lifted)`` is the one answer every entry of a page asks, the page view and a zone GET, an action POST, a zone morph, a wizard step, and a boundary reload.
It refuses a broken chain, enforces the rule, and runs the guard steps of the page, against a GET visit of ``visit`` when the caller names one and against the request itself otherwise, ``guards=False`` asks the rule alone, and ``lifted=True`` asks no default login, which a public action passes for its owner.
``visit`` is a ``Visit`` of ``next.pages.visits``, the ``url`` to visit and the ``match`` the visit carries, and ``Visit(None)`` visits the path of the request.
It runs the guard steps with the steps they read and nothing else, so a context callable no guard step reads runs in the render alone.
It then loads the row of each ``DObject`` parameter of the callables it did not run, without calling their bodies, and a row the scope cannot see refuses with 404.

``plan_admission(graph)`` of ``next.pages.gating`` plans that work as a ``Guards`` of the step indexes it runs and the rows it loads, a step whose key a row reads as its parent running whole.
A response a guard step returns, a redirect or any other, comes back as the answer of the admission, the way the login redirect of the rule does, and it leaves no grant.
``Page.admits`` announces nothing and returns ``ADMITTED`` of ``next.pages.access``, or a ``PageRefusal`` with the ``file_path``, the ``status``, the ``reason``, and the ``answer``, the response or the error the refusal stands for.
``Page.hidden(file_path, request, url_kwargs, dep_cache, *, visit)`` returns the ``Http404`` the admission of a page answers ``request`` with, ``None`` for any other outcome, and announces nothing.

``Page.announce(request, refusal)`` sends ``page_access_denied`` for a refusal whose response the caller shapes itself, as the action dispatch does.
``Page.refusal_response(request, refusal)`` turns a ``PageRefusal`` into the response a transport sends, announcing it the same way.
Every refusal is announced once a request, see :doc:`signals`.

An admission keeps a ``Grant`` of ``next.pages.grants`` on ``request.next`` for the page, its URL kwargs, and the user, so the same request asks a page once.
The grant holds the verdict for the whole request, and what the guard steps returned and the rows a visit loaded only until an action handler runs, so a context render before a handler takes those values and one after it calls every step again.
``Page.guarded(file_path)`` tells whether the admission of a page runs a guard step or loads a ``DObject`` row.
``Page.personal(file_path)`` tells whether a page answers each visitor by who they are, through a requirement, the default login, a guard step, or a row, so the framework sends it ``private`` and never offers it to a shared cache, see :checkcode:`next.pages.E059`.

An ``AccessGate`` carries the ``lookup`` builder and the ``next_url`` a login returns to.
``url_lookup(request, url_kwargs, dep_cache)`` builds the ``lookup`` of a page, which loads the row an ``obj=DObject[Model]`` names from the same cache a ``DObject`` parameter reads.
``default_login(rule)`` tells whether the default login asks a login of a rule, true only for a rule without requirements that is not public while ``LOGIN_REQUIRED`` or ``LoginRequiredMiddleware`` turns it on, and ``anonymous_admitted(access)`` tells whether an anonymous request passes the rule of a page, which the sitemap reads to leave closed pages out.

``routed(file_path)`` tells whether a ``page.py`` serves a URL, the same answer the router gives, and ``routed_pages(pages)`` keeps only such files of a walk of ``(trail, page_file)`` pairs, so the URL checks and the SEO discovery treat no file without a body as a route.
Both read ``has_body(file_path, module)`` of ``next.pages.loaders``, the one criterion of a body, a ``render`` function, a ``template`` string, or a registered loader match, where a ``layout.djx`` counts for none.

.. automodule:: next.pages.access

Transaction declaration
~~~~~~~~~~~~~~~~~~~~~~~

``page.transaction(*, atomic, aliases=None)`` at the top of a ``page.py`` decides whether its page runs inside a request transaction, whatever the method, and wins over ``TRANSACTIONS["SAFE"]``, ``TRANSACTIONS["UNSAFE"]``, and ``TRANSACTIONS["RULE"]``, see ``TRANSACTIONS`` in :doc:`settings`.
``page.transaction(atomic=True)`` wraps every request of the page, a ``GET`` included, ``page.transaction(atomic="writes")`` wraps it from right before its first write, and ``page.transaction(atomic=False)`` leaves every request of it, a ``POST`` included, in autocommit.
``aliases`` of ``None`` takes ``TRANSACTIONS["ALIASES"]``, ``"all"`` takes every alias ``DATABASES`` declares, and a list or a tuple names the aliases to wrap.
The declaration binds its own page alone, the pages below its directory follow their own ``page.py``, and a full page, a zone, a boundary, and a navigation request of the page all read it.
The form actions the page declares do not read it and take their own choice through ``@action(atomic=...)`` or ``Meta.atomic``, see :doc:`forms`.
The last call of a module wins, and an edited ``page.py`` that drops the call stops applying it once the module loads again.
A mode other than ``True``, ``False``, or ``"writes"``, or an ``aliases`` value of another shape, raises :exc:`~django.core.exceptions.ImproperlyConfigured` when the module runs, naming the file and the values it takes, a call inside a function raises ``DeclarationOutsideModuleError``, and a call outside a ``page.py`` is reported by :checkcode:`next.transactions.E001`.

Every page view is marked with :func:`~django.db.transaction.non_atomic_requests` on every alias, so ``ATOMIC_REQUESTS`` never wraps it, settles the access check of the page before it opens its transaction, and closes the transaction once the response object exists.
An exception leaving the view rolls the transaction back, and a returned response commits it whatever its status.

.. automodule:: next.pages.transactions
   :members:

Boundary declaration
~~~~~~~~~~~~~~~~~~~~

``page.defer(*, timeout=None, parallel=True)`` at the top of a ``page.py`` bounds the job of the page boundary a ``loading.djx`` above the page declares, and ``parallel=False`` keeps that job on the request thread.
The last call of a module wins, a value outside its shape or a call inside a function raises when the module runs, and a call outside a ``page.py`` declares nothing and is reported by :checkcode:`next.defer.E002`.
See :doc:`defer` and :doc:`/content/topics/boundaries/loading`.

Router declaration
~~~~~~~~~~~~~~~~~~

``page.router(*, navigate=True, prefetch=True, snapshot=True)`` at the top of a ``page.py`` declares how the client router treats its page.
``navigate=False`` answers every navigation with a hard load, ``prefetch=False`` refuses a prefetch with ``204`` before any render, and ``snapshot=False`` keeps the page out of the history snapshots.
The last call of a module wins, a flag that is no bool or a call inside a function raises when the module runs, and a call outside a ``page.py`` declares nothing and is reported by :checkcode:`next.router.E001`.
See :doc:`router` and :doc:`/content/topics/router/index`.

Compression declaration
~~~~~~~~~~~~~~~~~~~~~~~

``page.compress(*, enabled)`` at the top of a ``page.py`` keeps every response of its page plain for ``False`` and states the default for ``True``, a page that renders a secret beside reflected input opting out against BREACH.
The last call of a module wins, a value that is no bool, a flag passed by position, or a call inside a function raises when the module runs, and a call outside a ``page.py`` declares nothing and is reported by :checkcode:`next.compression.E003`.
The choice reaches the response through the ``compress`` field of ``ResponsePolicy``, see :doc:`compression`.

.. code-block:: python
   :caption: pages/statement/page.py

   from next import page

   page.compress(enabled=False)

.. _ref-pages-protocol:

Protocol declaration
~~~~~~~~~~~~~~~~~~~~

``page.protocol(*, enabled)`` at the top of a ``page.py`` decides whether its page speaks the next.dj protocol, and ``page.protocol(enabled=False)`` takes it out.
The closest ``page.py`` at or above a page that makes the call decides for it, so the declaration covers the whole subtree, and ``page.protocol(enabled=True)`` below brings a page back.
A page of a ``template.djx`` alone reads the declaration of the closest ``page.py`` above it, and a page with no declaration above is in the protocol.
The last call of a module wins, and a value that is no bool, a flag passed by position, or a call inside a function raises when the module runs.
A call outside a ``page.py`` declares nothing and is reported by :checkcode:`next.pages.E061`.

The checks below name a declaration or a page that the choice leaves without effect.

- :checkcode:`next.pages.E062` for an intercept page or its target outside the protocol.
- :checkcode:`next.forms.E032` for a page outside the protocol that owns a form action or renders a ``{% form %}``.
- :checkcode:`next.partial.E024` for a ``{% zone %}`` in its composed template.
- :checkcode:`next.defer.W018` for a ``page.defer()`` on such a page.
- :checkcode:`next.router.W008` for a ``page.router()`` on such a page.

A page outside the protocol behaves as below.

- Every request to it is of the kind ``RequestKind.BARE``, whatever its method, its ``X-Next-*`` headers, and its ``_nb`` field, and the partial intent of the request reads as that of a plain request with its ``bare`` field set, so ``in_layer`` answers ``False``.
- The access rule, the guard steps, and the transaction rule apply as on any page.
- The document is the one the page renders with the client router off, with no ``$router`` entry, slot marker, or ``X-Next-Router`` header.
  Active links are marked, and every deferred call, a client-trip one included, renders in place with no token, ``<noscript>`` part, or stream.
  The ``next.min.js`` script stays when the template calls ``{% collect_scripts %}``.
- The response carries no ``Vary`` over the ``X-Next-*`` headers.
- ``CommonMiddleware`` does not redirect its URL without the trailing slash under ``APPEND_SLASH``, since the view sets ``should_append_slash`` to ``False``.
- The route table, the speculation rules, and the automatic sitemap entries leave it out, and a ``@sitemap.items`` callable may still name it.
- A form action POST that names it in ``_next_form_origin`` answers 400, as for an address no route matches.
- The view carries ``next_protocol = False``.

A page whose module, or a ``page.py`` above it, fails to import when its view is built reads the declaration on every request.
The view attributes then follow the declaration once the URLs are built again.

.. code-block:: python
   :caption: pages/internal/page.py

   from next import page

   page.protocol(enabled=False)

``next.pages.protocol`` holds the declaration, and ``page_protocol(file_path)`` answers whether the page at a ``page.py`` path is in the protocol.
See :doc:`/content/howto/hide-a-page` for a page that answers as a missing address.

Declaration registry
~~~~~~~~~~~~~~~~~~~~

A ``PageDeclaration`` of ``next.pages.declarations`` describes one ``page.<name>()`` call, its ``name``, the ``parse`` function that turns its arguments into a value or raises ``ValueError`` naming the problem, the ``default`` a page without the call reads, and an ``Inherit`` rule.
``Inherit.OWN`` binds the declaring page alone, ``Inherit.NEAREST`` gives every page the value of the closest ``page.py`` at or above it that makes the call, and ``Inherit.MERGE`` folds the values of every such ``page.py``, the root first, through the ``merge`` function the declaration takes.
``page_declarations``, a ``PageDeclarationRegistry``, holds every registered declaration by name, and ``register_declaration(declaration)`` adds one, which the app that owns it calls in ``AppConfig.ready()``.
A declaration holds the last call of each ``page.py``, a later call winning, and a reload runs the module in a new namespace, so a call the edit removed stops applying.
A call off the top level of its module raises ``DeclarationOutsideModuleError``, one with a value outside its shape raises ``ImproperlyConfigured`` naming the file, and one made outside a ``page.py`` is kept apart for the check of the owning area.
``declaration.of(file_path)`` reads the value of a page once per module load, and ``reset_page_registrations()`` drops every call through ``page_declarations.reset()``.
The registry carries a ``version`` that bumps on every change, which the plans of the page views key on.

next.dj registers the declarations in the table below.

.. list-table::
   :header-rows: 1

   * - Call
     - Described in
     - Checked in
     - Inheritance
   * - ``page.transaction()``
     - ``next.pages.transactions.transaction_declaration``
     - ``next.transactions.checks`` (:checkcode:`next.transactions.E001`)
     - Own page
   * - ``page.compress()``
     - ``next.pages.compression.compress_declaration``
     - ``next.compression.checks`` (:checkcode:`next.compression.E003`)
     - Own page
   * - ``page.defer()``
     - ``next.pages.defer.defer_declaration``
     - ``next.defer.checks.declarations`` (:checkcode:`next.defer.E002`)
     - Own page
   * - ``page.router()``
     - ``next.router.declarations.router_declaration``
     - ``next.router.checks.pages`` (:checkcode:`next.router.E001`)
     - Own page
   * - ``page.protocol()``
     - ``next.pages.protocol.protocol_declaration``
     - ``next.pages.checks.protocol`` (:checkcode:`next.pages.E061`)
     - Closest ``page.py``

A project adds its own call the same way, see :doc:`/content/howto/add-a-page-declaration`.

.. automodule:: next.pages.declarations
   :members: PageDeclaration, PageDeclarationRegistry, Inherit, register_declaration

Cross-area contract
~~~~~~~~~~~~~~~~~~~

The ``Page`` methods and the ``contexts`` property that carry no leading underscore and declare nothing for a ``page.py`` serve other framework areas, not application code.
The routed views of ``next.views`` drive the render entry points ``render_plain``, ``render``, ``render_composed``, ``render_caught``, ``resolve_page_body``, ``aresolve_page_body``, ``resolve_guarded``, ``arender_context``, ``aguarded_context``, ``acontain``, ``agated_context``, ``awaits``, ``filled``, ``layout_skeleton``, ``composed_template_for``, and ``composed_chain``, and ask ``admits``, ``announce``, ``hidden``, and ``refusal_response`` of each request.
``next.forms`` renders a form through ``composed_template_for``, ``composed_chain``, ``guarded_context``, ``render_caught``, and ``render_with_assets``, and asks ``admits``, ``announce``, ``guarded``, and ``hidden`` before an action runs.
``next.partial`` renders a zone through ``composed_template_for``, ``composed_chain``, ``guarded_context``, ``caught_context``, and ``build_render_context``, asks ``admits``, ``refusal_response``, and ``renders`` of a zone request, and folds the ``meta`` patch verb through ``fold_metadata``.
It passes the context keys its zones read as ``reads=`` to ``guarded_context`` and ``build_render_context``, adds the keys the metadata callables of an intercept page read through ``metadata_reads``, and asks ``contexts.unread(file_path, reads)`` for the keys a render leaves out.
``next.router`` asks ``hidden`` of the origin a navigation names under ``ROUTER["INTERCEPT"] = "links"``, so an origin hidden from the visitor counts as none.

``next.defer`` and the page checks read the shell plan of a page through ``gating_plan``, and ``contexts`` hands the registry of every ``@context`` to the checks, the run order of a page included.
The response policy of ``next.pages.responses`` reads ``personal`` and ``static_metadata``, and the sitemap of ``next.seo`` reads ``static_metadata`` too.
``next.urls`` builds every page pattern through ``create_url_pattern``, ``next.testing`` calls ``render`` and ``clear_template_caches`` from its rendering and isolation helpers, and ``next.router`` clears the template caches when a settings reload switches the client router on or off.
The checks read ``context_bindings``, ``has_template``, ``guarded``, and ``personal``, and the checks and the ``showmetadata`` command read the metadata chain through ``metadata_chain``, ``metadata_declaration``, and ``metadata_registrations``.

These methods serve framework areas rather than application code, and they are public under the underscore rule of :doc:`/content/faq/general`.
A breaking change to one of them is listed under the breaking changes of the release notes, see :ref:`misc-project-status-stability`.
``register_template`` is called by ``composed_template_for`` on every cache miss and by no other area, and it is public on the same terms for application code that seeds a composed body.
``reset_metadata`` carries no underscore because ``reset_metadata_registry`` and the test isolation helpers reset the registry through it, under the same rule.

Manager
~~~~~~~

``next.pages.manager`` is a package.
Its ``__init__`` holds ``Page`` and the ``page`` singleton, assembled from one mixin per concern.
``containment`` holds how a page contains a failure of its callables, ``render`` how it builds its render context, ``gating`` how a page with a ``loading.djx`` builds its shell context, ``bodies`` how it resolves its body, and ``registrations`` what a ``page.py`` registers on it, its context and its metadata.
``declaring`` holds ``DeclaringCalls``, the typed ``page.<name>()`` calls handed to their registered declaration.
``templates`` holds the per-page template cache, and ``patterns`` holds the ``URLPattern`` factory the file router mounts the routed views of ``next.views`` through.
``Page`` and ``page`` are documented once, under `Public API`_, with the names ``next.pages`` exports.

.. automodule:: next.pages.manager
   :members:
   :exclude-members: Page, page, context, layout, resolver, Built

.. automodule:: next.pages.manager.render
   :members: Built

.. automodule:: next.pages.manager.templates
   :members:

Page boundaries
~~~~~~~~~~~~~~~

``next.pages.jobs`` renders the boundary of a page.
``page_boundary(source, context, ident=None)`` returns the error boundary of an ``error.djx``, ``contain_page(source, tag, context, render)`` runs a render under it, and ``PageJob`` renders a deferred page boundary as a job, its loading UI, its content, and its errors, see :doc:`defer`.

.. automodule:: next.pages.jobs
   :members: PageErrorUI, PageJob, page_boundary, contain_page

Context graph
~~~~~~~~~~~~~

``next.pages.graph`` is the package that runs the context callables of a page along a dependency graph.
``compile_graph`` layers each step one below the last it reads.
``collect`` runs the steps of a ``RunOrder`` one after another and ``acollect`` overlaps the independent ones on the event loop, while ``run_phase`` and ``arun_phase`` run one phase of a render that a boundary splits.
``merged`` folds the results in run order, a keyless callable spreading only the names still free.
``select`` returns the ``Selection`` of a render that reads some keys, a pair of the graph and its ``steps``, ``None`` for every step.
The steps are the guard steps with the steps a ``DObject`` row reads as its parent, every ``serialize=True`` step, and the steps that may write the final value of each read key outside the ``given`` names, with the ``closure`` of what they read, see :ref:`topics-context-zone-render`.
The registry asks ``selected(file_path, reads)`` for the steps of a render, and ``unread(file_path, reads)`` for each key the selection leaves out with the callable that provides it.
``collect`` and ``acollect`` run only the ``selected`` steps when the caller passes them, and every step otherwise.
A context variable or an asgiref ``Local`` a callable writes reaches the later callables and the caller in run order.
The sync callables of an overlapped layer hand their writes back through the segment runner, so the caller sees them even when the runner runs the callables in a copy of the context.
The language, the URLconf and the script prefix keep what the last callable that changed them set, even when a later one switched one and restored it, and ``register_local_accessor`` registers a ``LocalAccessor``, an object with ``read()`` and ``write(value)``, that gives a value of the project the same treatment.
A layer whose callables wrote nothing reads none of these values.
``Blame`` names the inherited group a failed run is blamed on.

.. automodule:: next.pages.graph
   :members: ContextGraph, RunOrder, Step, Phase, Blame, compile_graph, collect, acollect, run_phase, arun_phase, merged, blame, blaming, closure, select, Selection, keyless_result, keyless_shape_error, register_local_accessor, LocalAccessor

Registry
~~~~~~~~

.. automodule:: next.pages.registry
   :members:
   :exclude-members: resolver

Loaders
~~~~~~~

``TemplateLoader`` is the abstract contract for sourcing template text from a ``page.py`` path.

.. autoclass:: next.pages.TemplateLoader
   :members:

``DjxTemplateLoader`` reads a sibling ``template.djx`` next to ``page.py``.
It is the only loader in the default ``TEMPLATE_LOADERS`` chain.

.. autoclass:: next.pages.loaders.DjxTemplateLoader
   :members:

``PythonTemplateLoader`` reads a ``template`` attribute defined inside ``page.py``.
It is not registered by default, and the manager already consults ``module.template`` directly, so registering it changes nothing at render time.
Registered, it counts the ``template`` attribute a second time, so :checkcode:`next.pages.W003` warns on every ``page.py`` that sets a ``template`` string, and a project leaves it out of ``TEMPLATE_LOADERS``.

.. autoclass:: next.pages.loaders.PythonTemplateLoader
   :members:

``in_page_tree(directory)`` tells whether a directory lies inside a tree some router serves.
``AncestorStamps.begin(file_path)`` walks the ``page.py`` files over a page inside its page tree, root first, and the walk stops at the tree root, so a tree that a ``pages()`` include places under a prefix inherits nothing from its host.

.. autofunction:: next.pages.loaders.in_page_tree

``LayoutTemplateLoader`` composes nested ``layout.djx`` wrappers around the page template, walking every ancestor directory upward from the page, bounded at 64 levels, and then the ``layout.djx`` files of the ``DIRS`` roots.
The walk ends after the first layout that opens with the ``{% layout root %}`` marker, the ``DIRS`` roots included.
It is no ``TemplateLoader``, because the chain supplies a body and this wraps one, so it is never registered through ``TEMPLATE_LOADERS``.

.. autoclass:: next.pages.loaders.LayoutTemplateLoader
   :members:

``layout_chain(file_path, *, cut=True, resolved=False)`` returns the layouts that wrap a page file, nearest first, as resolved paths.
The chain ends after the first root layout and carries the ``DIRS`` roots after the ancestors.
``cut=False`` keeps the whole ancestry.
The walk climbs the path as written, so a page in a symlinked folder keeps the layouts of the tree that routes it, and each layout comes back resolved.
``resolved=True`` says no symlink sits on the path, which skips the check for one.
A ``layout.djx`` that is a directory and not a file is no layout.
Composition, the asset discovery, and the checks all read this one function, so they agree on which layouts a page has.
The function is not exported from the top-level ``next`` package.

.. autofunction:: next.pages.loaders.layout_chain

``LayoutTemplateLoader`` keeps no cache of its own, and composition results live on ``Page``, where ``composed_template_for`` stores the composed source alongside the compiled ``Template``.
The layout texts and the root answers that ``layout_chain`` reads are held by mtime, and ``forget_layout_texts`` drops them.
``Page.clear_template_caches`` drops every layer together and calls it, and :doc:`/content/internals/page-discovery` describes how ``DEBUG`` decides when the composition is revalidated.

Placeholder
~~~~~~~~~~~

``next.pages.placeholder`` owns the layout placeholder grammar that :doc:`/content/topics/layouts` teaches.
``PLACEHOLDER`` is the canonical ``{% template %}`` spelling, and ``PLACEHOLDER_OPEN`` and ``PLACEHOLDER_CLOSE`` are the paired ``{% #template %}`` and ``{% /template %}`` form that carries a fallback body.
Composition and the ``check_layout_templates`` check read the same scan from here, so :checkcode:`next.pages.W001` and :checkcode:`next.pages.W005` count exactly the placeholders composition would fill.
``ROOT_MARKER`` is the canonical ``{% layout root %}`` spelling.
``scan_root(content)`` returns a ``RootScan`` for a layout source, whose ``is_root`` tells whether the layout is a root and whose ``markers`` holds the bounds of every marker the lexer reaches.
A layout is a root when exactly one marker stands after nothing but ``{% load %}`` tags, ``{% comment %}`` blocks, ``{# #}`` comments, ASCII whitespace, and a leading byte order mark.
The scan serves composition and :checkcode:`next.pages.E042` alike, so a marker that is misplaced or repeated is never half honored.
``opens_html_document(content)`` tells whether a source writes an ``<html`` tag in text outside a ``{% comment %}``, which is what :checkcode:`next.pages.W021` reads.

.. automodule:: next.pages.placeholder
   :members:

Module reads
~~~~~~~~~~~~

``module_string_lists`` takes a module already loaded and returns the named module-level string lists it declares, one entry per name.
The asset discovery layer reads the list named after every registered asset slot, ``styles`` and ``scripts`` among them, of a ``page.py`` or a ``component.py`` through it.
Anything but a list or tuple of non-empty strings reads as an empty list, so the caller never type-checks what a user module bound to the name.

.. autofunction:: next.pages.loaders.module_string_lists

Scan
~~~~

``next.pages.scan`` walks the routed page tree for the system checks.
``iter_existing_scanned_pages`` yields each existing ``page.py`` once across routers.
``iter_existing_scanned_page_pairs`` yields the route of each ``page.py`` beside its path, for a check that reports a page by its URL.
``iter_serialized_page_context_keys`` yields the ``page.py`` path and key of every keyed ``serialize=True`` context function.

.. automodule:: next.pages.scan
   :members:

Import failures
~~~~~~~~~~~~~~~

A ``page.py`` whose body raises while importing is a broken module, as distinct from a file the loader cannot read at all.
The recorded failure re-raises on the request path as ``PageModuleImportError``, which carries the original exception as ``__cause__`` and the offending path as ``file_path``.
The request answers 500 on every setting, and ``settings.DEBUG`` decides between the technical and the generic error page.
See :ref:`topics-pages-broken-modules` for the blast radius.

.. autoclass:: next.pages.PageModuleImportError
   :members:

Context shape
~~~~~~~~~~~~~

A keyless ``@context`` contributes its whole return value to the page context, which the merge reads as a mapping.
A callable that answers something else raises ``PageContextShapeError``, a ``TypeError`` subclass carrying the ``context_name`` of the callable and the ``file_path`` of the page it was building.
Without it the merge would fail inside ``dict.update`` and name neither.
The :checkcode:`next.pages.E010` check reports the same mistake statically, from the return annotation, so a callable annotated ``-> dict`` and answering otherwise is what reaches the runtime error.

.. autoclass:: next.pages.PageContextShapeError
   :members:

Context order
~~~~~~~~~~~~~

The context callables of one ``page.py`` run in the order their reads give, see :ref:`topics-context-file-order`.
Callables that read each other in a circle raise ``PageContextCycleError``, a ``DependencyCycleError`` subclass carrying the chain of keys as ``cycle`` and the declaring file as ``file_path``.
The error comes before any callable or guard step of the page runs, and :checkcode:`next.pages.E063` reports the circle ahead of a request.

.. autoclass:: next.pages.PageContextCycleError
   :members:

Metadata
~~~~~~~~

``next.pages.metadata`` merges ``DEFAULTS`` and every ``metadata`` dict or ``@page.metadata`` callable of a page and its ancestors into one ``Metadata`` value, resolves it per response, and renders it through the class ``NEXT_FRAMEWORK["METADATA"]["RENDERER"]`` names.
:doc:`metadata` is the reference for the dicts, the value objects, ``Replace`` and ``RESET``, the renderer contract, the ``ld`` nodes, and the ``PageMetadata*`` errors, and :doc:`/content/topics/seo/metadata` the guide.

Response policy
~~~~~~~~~~~~~~~

``next.pages.responses`` reads the ``cache`` and ``headers`` a ``page.py`` declares and stamps them, with the ``X-Robots-Tag`` the metadata calls for, on the page response.
``CacheDict`` is the dict form of ``cache``, ``HeadersDict`` the mapping ``headers`` takes, and ``CacheControl`` the normalised directives a ``SitemapBackend.cache_control()`` returns, all exported from ``next.pages``.
A ``cache`` applies to a successful ``GET`` or ``HEAD`` alone and is sent with ``private`` unless it names ``public`` or ``s_maxage``.
A page response without a ``cache`` is sent ``private``.
A 304 carries what the page it confirms carries.
Any other response that is no success or answers another method is sent ``private`` with no age, while a ``GET`` or ``HEAD`` of that kind is sent ``private, no-store`` where the page declares ``cache = False`` or ``no_store``.
A shared ``cache`` is sent with ``private`` too when the response sets a cookie, when its render read the session, a CSRF token, the consent cookie, or a CSP nonce, or when the request carries an ``Authorization`` header.
A gated page, with or without a ``cache``, is sent ``private``.
Wherever the framework writes ``private``, it removes the ``CDN-Cache-Control``, ``Cloudflare-CDN-Cache-Control``, and ``Surrogate-Control`` headers.
A response of ``render()`` that names its own ``Cache-Control`` keeps it.
A contained render failure still makes it ``private, no-store``, and the shared cache guard makes a shared one ``private`` when the response sets a cookie.
``headers`` may not name a caching header, ``Cache-Control``, ``CDN-Cache-Control``, ``Surrogate-Control``, ``Cloudflare-CDN-Cache-Control``, ``Expires``, ``Age``, or ``Vary``, which ``cache`` owns, nor ``X-Frame-Options``, which ``frame_ancestors`` lifts.
It may not name a CSP header, which the CSP middleware sets, or a header the framework sets itself, such as ``Set-Cookie`` or ``X-Robots-Tag``.
``frame_ancestors`` lists the sites that may frame the page, and ``next.pages.frames`` exempts its responses from ``XFrameOptionsMiddleware`` and hands the ``frame-ancestors`` directive to the CSP middleware the project runs, see :ref:`topics-pages-framing`.
The view stamps a shared ``cache`` in its private form and leaves a ``SharedOffer`` on the request, which ``settle_shared_cache(request, response)`` grants on the final response or leaves private, so a cookie a middleware sets after the view, the session and CSRF cookies among them, keeps the response private.
``unshare(request)`` takes the offer back for a response nothing may share, as a streamed page does.
A zone response carries the ``headers`` of its page and ``private, no-store``.
A callable ``cache`` runs once ``render()`` has resolved the body, skipped when the response ``render()`` returns is neither a success nor a 304 or names its own ``Cache-Control``, and one that raises or answers a wrong shape sends the page with ``private, no-store``.
Under ``DEBUG`` or ``STRICT_LOADING`` the error of the callable is raised instead, and a wrong shape raises :exc:`~django.core.exceptions.ImproperlyConfigured`.
See :doc:`/content/topics/caching` for the rules.

.. autoclass:: next.pages.CacheDict
   :members:

.. autodata:: next.pages.HeadersDict
   :no-value:

.. autoclass:: next.pages.CacheControl
   :members:

.. autoclass:: next.pages.responses.SharedOffer
   :members:

.. autofunction:: next.pages.responses.settle_shared_cache

.. autofunction:: next.pages.responses.unshare

``mark_personal_render(request)`` marks a render as following one visitor, which a ``SharedCacheGuardMiddleware`` subclass calls from ``settle`` for a signal of its own.

.. autofunction:: next.pages.responses.mark_personal_render

``next.middleware.SharedCacheGuardMiddleware`` runs ``settle_shared_cache`` on the response that leaves the middleware stack and is required wherever a page declares a shared ``cache``, see :ref:`topics-caching-shared-cache-guard`.

.. automodule:: next.middleware
   :members:

Ports
~~~~~

``next.pages.ports`` holds ``PageScanImpl``, which binds the page-tree scan to the ``PageScan`` port of :doc:`ports`.
The scan reads the route manager from ``next.discovery``, so discovery reaches the scan back through the port rather than through an import that would close the cycle.

Processors
~~~~~~~~~~

Context-processor discovery has no public callable of its own.
The merged list comes from ``OPTIONS.context_processors`` on each ``PAGE_BACKENDS`` entry followed by ``OPTIONS.context_processors`` on the first ``TEMPLATES`` entry that names ``next.templates.NextTemplates``, the engine every page compiles on, deduplicated by dotted path with the first occurrence kept, and it is memoised until either source setting changes.
See :ref:`topics-context-resolution-order` for where the merged list sits among the other context sources.
Every template of a page renders on ``next.seeding.RenderContext``, the page and its zones, components, loading UI, and error UI alike.
It carries the request, as a ``RequestContext`` does with its processors already run, so ``{% url %}`` reverses into ``request.current_app`` and ``{% querystring %}`` reads the query of the page.
It also answers ``csrf_token`` with a lazy token, so ``{% csrf_token %}`` needs no context processor, and a page that shows no token sets no CSRF cookie.
A keyed context callable or a processor that writes a ``csrf_token`` of its own wins over the lazy one in every render.
A zone runs no keyless callable for that name, so a keyless one wins only where the callable runs for another reason.
Code that receives the token may join it, measure it, and call the methods of ``str`` on it.

Visits
~~~~~~

``next.pages.visits`` holds ``visit_request``, which builds from a live request a new one of the same class for a GET of one page URL, with no body, an empty stream, and empty ``FILES``, and with what a middleware attached carried over by reference.
The visit takes a :class:`~django.urls.ResolverMatch` as ``match`` for its ``resolver_match``, ``None`` without one.
``Visit(url, match=None)`` names a visit to ask a page on, a ``url`` of ``None`` keeping the path of the request, and two are equal by their ``url`` alone.
``render_visit`` takes one and yields its request with an empty dependency cache of its own, which a render of a page after a form action runs on.
``Page.admits`` asks a page through a visit inside ``visiting``, so a rule or a guard step reading the method, the path, or the query string answers an out-of-band caller as it answers a visit.
Its refusal holds the login redirect of the rule, the response a guard step returned, or the 403, the 404, or the 400 its rule or a guard step raises, the one answer every caller shares, and it builds no visit for a page with an open rule and no guard step.
The user, the session, and every other attribute a middleware attached come through untouched, and the method, the path, the query, and the body of the live request stay as they were.
The visit gets its own fork of ``request.next``, and when it ends what a guard step marked for the response comes back to the live request, the personal, bound, and cookie flags, the CSP nonce, and the CSRF cookie state.
A guard step that read a cookie, minted a CSP nonce, or read one visitor thus keeps the response of the live request private, and a token it read sets the CSRF cookie of that response.
The fork leaves out the dependency cache of a form dispatch, and the caller hands ``admits`` the cache it resolves through, so a row a rule loads is the row its handler reads.
The guard steps asked on a visit resolve on a copy of that cache, so a dependency they resolve for the GET never reaches the handler, which resolves its own on the live request.
See :ref:`internals-request-lifecycle-render-paths` for the callers.

System checks
~~~~~~~~~~~~~

``next.pages.checks`` registers the Django system checks for the pages subsystem.
They run through ``uv run python manage.py check``.
The package splits by subject into ``access``, ``addresses``, ``branches``, ``composed``, ``contexts``, ``gating``, ``groups``, ``intercepts``, ``layouts``, ``loaders``, ``metadata``, ``modules``, ``processors``, ``protocol``, ``reads``, ``responses``, ``structure``, and ``walk``, and importing the package registers the checks of every one of them.
``gating`` owns :checkcode:`next.pages.W028` and :checkcode:`next.pages.W033`, the checks of what a deferred boundary reads and raises, and ``reads`` registers no check but finds the names a template or the chrome of a layout reads for the checks that need them.
``addresses`` registers no check and answers the served URLconfs each routed page answers in.
``metadata`` is a package of its own, ``scope``, ``titles``, ``crumbs``, ``shape``, ``head``, ``ld``, ``links``, ``pages``, and ``templates``, and ``responses`` owns the ``cache``, ``headers``, ``CSRF_DELIVERY``, and ``CSRF_USE_SESSIONS`` checks, see :doc:`system-checks` for the codes each one owns.
``access`` owns the checks of the access declarations, :checkcode:`next.pages.E040` and :checkcode:`next.pages.E041`, and :checkcode:`next.pages.E060` for a ``render()`` that refuses a visitor on a page without a guard step, while :checkcode:`next.deps.E007` for an ``obj=DObject[Model]`` lives with the ``DObject`` checks in ``next.deps.checks``.
Its ``passes_down(file_path)`` tells whether a ``page.py`` passes access with ``inherit=True`` or context with ``inherit_context=True`` to the pages below, and ``declares_for_itself(file_path)`` whether it declares access only a page of its own would take.
``modules`` builds on them with ``load_page(file_path)``, one load of a ``page.py`` and whether it routes, which every body check reads instead of loading the file again.
Its ``faulty(file_path, loaded)`` tells whether :checkcode:`next.pages.E005`, :checkcode:`next.pages.E006`, or :checkcode:`next.forms.E022` names a ``page.py``, so :checkcode:`next.forms.W012` leaves to that error the branch it names and still reports every other empty branch around it.
:checkcode:`next.pages.E005`, :checkcode:`next.forms.E022`, and :checkcode:`next.forms.W012` read the directories that declare actions through the one ``ActionOwners`` port of :doc:`ports`.
``contexts`` owns, among the checks of the ``@context`` callables, :checkcode:`next.pages.E063` for a circle of reads and :checkcode:`next.pages.W034` for an inheritable callable that reads a key its file does not pass down.
``branches`` finds the directories with no page and no action for :checkcode:`next.forms.W012`, which ``next.forms.checks.actions`` registers, since only the forms area knows the actions.
``walk`` owns ``tree_listing(directory)``, through which the checks of directory names and contents list a page tree, and ``holds_files(directory)``, which tells a directory with a visible file from what a removed page leaves behind.
Both answer from one reading of each directory per run.

See :doc:`system-checks` for each check identifier, its condition, and the full autodoc of ``next.pages.checks``.

Signals
-------

See :doc:`signals` and :doc:`/content/topics/signals` for the pages signals (``template_loaded``, ``context_registered``, ``metadata_registered``, ``page_rendered``, ``page_access_denied``).

See also
--------

.. seealso::

   :doc:`/content/topics/pages` for the topic guide.
   :doc:`/content/topics/seo/metadata` for the metadata guide.
   :doc:`/content/internals/page-discovery` for the internal pipeline.
