.. _internals-di-resolver:

Dependency resolver
===================

The dependency resolver inspects a callable, picks providers, fills parameters, and caches results across a request.

.. contents::
   :local:
   :depth: 2

Overview
--------

The resolver is the ``DependencyResolver`` that ``current_resolver()`` of ``next.deps`` returns.
It compiles each callable once into an injection plan and replays that plan on every call.
Every page context function, every page render, and every component context function is invoked through the resolver.
The form dispatch adds its own call sites.
These are the form-class factory, ``get_initial``, ``get_form_kwargs``, ``check_permissions``, ``has_object_permission``, the ``@action`` handler, ``on_valid``, ``on_invalid``, and ``wizard.done``.

Pipeline
--------

.. mermaid::

   flowchart TB
       Callable[Decorated callable] --> Sig[Inspect signature]
       Sig --> Plan[Compile injection plan]
       Plan --> Providers[Replay plan candidates]
       Providers --> Resolution[ResolutionContext]
       Resolution --> Cache{Named dependency cached}
       Cache -- yes --> Value[Cached value]
       Cache -- no --> Provider[Provider.resolve]
       Provider --> Value
       Value --> Inject[Inject parameter]
       Providers -- Depends --> NamedDep[Named dependency]
       Providers -- Context --> CtxByKey[Context by key]
       Providers -- DUrl --> UrlProv[URL provider]
       Providers -- DQuery --> QueryProv[Query provider]
       Providers -- form or DForm or class --> FormProv[Form provider]
       Providers -- name match --> NameProv[Context or URL kwargs by name]

Modules
-------

``next.deps.resolver``.
   ``DependencyResolver`` and the ``current_resolver`` accessor.
   Exposes ``resolve``, ``resolve_dependencies``, and ``resolve_with_template_context`` to run a callable with resolved parameters, and ``resolve_callable_dependency(name, context, *, param=None)`` to fill one named dependency with the cycle guard and the pass cache.
   The ``dependency`` decorator stands on ``register_dependency``, beside the ``get_dependency``, ``unregister_dependency``, and ``dependencies`` accessors of the named-dependency table, and ``forget_caches`` drops the compiled plans when ``forget_dep_caches``, attached to the ``ROUTES`` source of ``next.caches``, calls it.
   The resolver lives in a ``Lazy`` of ``next.caches`` that holds nothing at import time, and a read before startup builds a plain ``DependencyResolver``.
   ``apply_resolver_setting`` puts a fresh instance of the class ``DEPENDENCY_RESOLVER`` names in that ``Lazy`` at startup and on every ``settings_reloaded``, and it returns early when the object already held has the configured class, so an unrelated reload keeps the resolver in force.
   ``current_resolver`` returns the object held now, building it on first read, so a framework module, a provider, and a test helper that call it at each use never read a resolver a swap replaced.
   ``resolve_with_template_context`` is the component entry point.
   It hands the template context over as it is, without copying it, and the reserved names stay invisible to the providers that read the context by name.
   A context key called ``request`` or ``form`` therefore cannot shadow the dedicated provider, on the component path and on the page path alike.

``next.deps.linear``.
   ``LinearDependencyResolver``, the plan-free reference resolver the compiled path is checked against, selectable through ``DEPENDENCY_RESOLVER``.

``next.deps.introspect``.
   The per-callable memos ``cached_signature``, ``cached_type_hints``, and ``cached_accepts_var_keyword``, the ``introspect_key`` that keys them, and ``forget_introspection_caches`` that empties them.
   ``prepared_parameter`` sits here too, so the plan compiler and the plan-free resolver fill a parameter from one shared preparation and differ only in the provider they pick.
   Both resolvers and the compiler import this module rather than each keeping a memo of its own.

``next.deps.providers``.
   The ``ParameterProvider`` protocol and the ``RegisteredParameterProvider`` base class.
   A subclass of the base class enters ``provider_registry`` from ``__init_subclass__``, and the resolver instantiates the built-in providers from there on first use.

``next.deps.registry``.
   The ``ProviderRegistry`` class and the ``provider_registry`` singleton, an ordered list of provider classes with a ``version`` drawn from the process-wide ``SERIALS`` source.
   A class registering under an address another class already holds takes its place in the list, so a dev reload of the declaring module leaves one entry rather than a pile of dead ones.
   The address pairs the class name with the file the body was compiled from, so two ``page.py`` files declaring the same provider name keep one entry each.
   A resolver keeps the version it last saw, and a change rebuilds every auto-registered instance from scratch in priority order under a lock.
   An abstract intermediate base is skipped by that rebuild, because it is a legitimate class to register and no instance of it exists to place.

``next.deps.cache``.
   ``DependencyCache`` accumulator, ``bind_dep_cache``, which hangs a dispatch cache on the request and returns the one it replaces, and ``render_dep_cache``, which hands a render the dispatch cache when the request carries one and a fresh dict the request never sees otherwise, so it never answers ``None``.

``next.deps.errors``.
   ``DependencyCycleError``, ``UnknownDependencyError``, ``UnansweredParameterError``, ``UnboundObjectError``, ``MissingKeyError``, and ``AsyncDependencyError``, the exceptions a graph, a parameter, a ``DObject``, a ``Loader``, or an async callable the resolver cannot serve raises.

``next.deps.context``.
   ``ResolutionContext`` value object passed to every provider, plus the ``RESERVED_KEYS`` frozenset of names excluded from name-based resolution.

``next.deps.markers``.
   ``Depends``, ``DDependencyBase``, and the ``DependsProvider`` that resolves ``Depends`` markers.

``next.deps.objects``.
   ``DObject``, the ``ObjectProvider`` that loads a row through ``visible_to(scope)`` at priority ``0``, and the ``UnservedObjectProvider`` that refuses an unloaded ``DObject`` at priority ``1000``.

``next.deps.plan``.
   ``compile_plan``, the ``ParameterPlan`` entry, and the ``InjectionPlan`` tuple the resolver replays.
   An entry carries the parameter name, the runtime candidates, the fallback value, the parameter with its annotation already resolved, and the filler the terminal provider compiled.
   The filler stands for that provider, and a parameter no signature settled holds ``None`` when it has a default and an ``Unanswered`` filler when it has none.
   The replay calls a filler only once every runtime candidate declined, so the ``Unanswered`` one raises ``UnansweredParameterError`` at no cost to a call its candidates answer.
   The resolved annotation keeps the metadata of an ``Annotated[...]`` hint, so a provider matching on a marker looks past that wrapper and one matching on the metadata reads it.

The signature, type-hint, and plan caches are bounded and evict the least recently used entry once they are full, and a hit moves its entry back to the fresh end.
The dev reloader re-executes a ``page.py`` on every save and mints fresh function objects, so an unbounded memo keyed by callable would pin every dead function for the life of the process.
A router reload clears every one of them through the ``ROUTES`` source of ``next.caches``, which ``route_manager.reload`` moves before it sends ``routes_reloaded``, so a rebuilt route tree never replays a plan compiled against the previous generation of callables.

Provider order
--------------

Providers are ordered by ascending ``priority``, and the first one that claims a parameter produces its value.
Each provider claims a parameter through ``can_handle`` at resolve time, or claims it ahead of time through ``static_can_handle``.
The compiled plan keeps that order, but a static verdict removes the check from every parameter the provider provably never owns.

Every ``RegisteredParameterProvider`` subclass carries a ``priority`` class attribute, and the resolver sorts the registry by it.
:ref:`topics-di-built-in-providers` lists the built-in providers, their priorities, and what each matches.
``ObjectProvider`` at ``0`` claims every annotation that names ``DObject``, unions included, and ``UnservedObjectProvider`` at ``1000`` claims the same annotations last and raises :exc:`~django.core.exceptions.ImproperlyConfigured`, so a ``DObject`` parameter that no provider loads fails rather than receiving the raw URL kwarg.
``ContextByNameProvider`` and ``UrlKwargsProvider`` rule a ``DObject`` annotation out in ``static_can_handle`` and ``can_handle`` both, so a context value or a URL kwarg of the same name never fills it around ``visible_to``.
A resolver built over an explicit provider list sees no auto-registered provider, so a ``DObject`` there without ``ObjectProvider`` raises ``UnansweredParameterError`` rather than receiving the raw kwarg.

Custom providers register through ``RegisteredParameterProvider``.
A subclass that does not set ``priority`` inherits the default ``100``, so it is consulted after every built-in provider that fills a parameter and before ``UnservedObjectProvider``, which claims only a ``DObject``.
The resolver sorts the registry by ``priority`` as the primary key and by subclass definition order as the stable tie-break.

A provider handed over by hand sits outside that sort.
``prepend_provider`` puts it at the head of the list and ``add_provider`` appends it to the tail, and the auto-registered instances always sit between the two in priority order.
A prepended provider therefore outranks every built-in one, whatever priority it declares.
``remove_provider`` drops the instance wherever it sits, and an auto-registered one has its class held out of every later rebuild, so a resync started by an unrelated registration does not hand back what the caller took out.

Injection plan
~~~~~~~~~~~~~~

The resolver asks each provider once per callable instead of once per call.
On the first resolve of a callable it walks the signature and calls ``static_can_handle`` on every provider with the parameter, whose annotation the compiler has already resolved to the real type hint with its ``Annotated`` metadata kept.
A ``False`` verdict drops the provider for that parameter, ``None`` keeps it as a runtime candidate, and the first ``True`` becomes the terminal provider and ends the walk.
Any other verdict raises ``TypeError`` from the compile rather than changing injection semantics silently, and since no plan is cached the next resolve raises again.
A provider that defines no callable ``static_can_handle`` at all is refused with a ``TypeError`` naming the class as it joins the resolver, rather than failing later from inside the compiler.

A marker parameter such as ``Depends`` or ``Context`` ends in its terminal with no candidates, so its resolve calls no ``can_handle`` at all.
A parameter the signature cannot settle, such as ``request: HttpRequest``, keeps every provider that returned ``None`` in list order and replays their ``can_handle`` at resolve time, so the priority verdict is the same one a full scan would reach.

The compiled plan is cached per callable together with the providers version it saw.
Every mutation of the provider list, including ``add_provider``, ``prepend_provider``, ``remove_provider``, and a rebuild of the auto-registered instances, bumps that version, so the next resolve recompiles the plan.
The version is read before the compile starts, so a plan built while another thread was replacing the list is stamped stale and compiled again rather than cached for good.

A plan whose type hints did not resolve is never cached, so a name a later import defines is picked up on the next resolve.
A resolve compares the registry version before it trusts a cached plan, which is what lets a provider class imported after the first resolve take effect.
Registering a named dependency does not touch the plan, because the ``DependsProvider`` reads the dependency map at resolve time.
``provides`` answers from the same plan, so the system checks and the resolver never disagree on which parameters a provider fills.

Compiled fillers
~~~~~~~~~~~~~~~~

A terminal provider is asked once more, through the optional ``compile_resolve`` hook, for the call that fills the parameter from a context alone.
Whatever that call needs from the signature is read at compile time, so the replay of a ``DUrl["id", int]`` parameter is left with one lookup in the URL kwargs and the coercion itself, rather than taking the annotation apart again on every request.
The providers behind ``Depends``, ``Context``, ``DUrl``, ``DQuery``, the URL kwargs, the request, ``Paging``, and ``DObject`` implement it, and a provider that returns ``None`` from it, or defines no hook at all, keeps its plain ``resolve`` on the replay path.
The fillers belong to the plan, so every recompile builds them again from the provider list the plan saw.

Depends forms
-------------

``DependsProvider`` handles a parameter whose default is a ``Depends`` marker, see :doc:`/content/topics/dependency-injection` for the marker forms.
A dependency whose own signature offers nothing to inject is noted the first time it is called and afterwards called directly, because no provider can add a parameter to a signature that has none.
The note is held per name and checked by identity, so rebinding the name goes back through the full path.

ResolutionContext
-----------------

Each call builds a fresh ``ResolutionContext``.
It carries the current request, the captured URL kwargs, the template scope as ``context_data``, the bound form when one exists, the merged wizard cleaned data when a wizard supplies it, the dependency cache, and the resolution stack.
Query-string values are read off the request by the query provider.
The object is not frozen, because it already owns a mutable stack and cache and a frozen ``__init__`` costs more on every resolve, so leaving the other fields alone is a provider convention.

The context names no owner, so a provider cannot ask which callable is being filled.
Nothing needs to, because the plan hands the provider the parameter it was compiled for, and a failed resolve attaches the callable to the error on its way out.

The names in ``RESERVED_KEYS`` (``request``, ``form``, ``cleaned_data``, ``_cache``, ``_stack``, ``_context_data``) are refused by name-based resolution.
``ContextByNameProvider`` rules them out from its static verdict and the ``Context`` marker reads none of them, so a context key called ``request`` cannot shadow the ``HttpRequest`` provider and the other names stay reserved for the resolver's own inputs.

Cache
-----

Caches with different lifetimes sit behind a resolve.
The introspection memos live for the process, and the ``DependencyCache`` lives for one resolution pass.

``cached_signature`` and ``cached_type_hints`` in ``next.deps.introspect`` hold the inspected signature and the resolved type hints of a callable, and ``cached_accepts_var_keyword`` of the same shape holds whether it declares ``**kwargs``.
``next.deps.resolver`` imports these memos rather than defining them, which is why the plan-free resolver reads the same memos the compiled path fills.
A callable is inspected once per process rather than once per call, so neither the plan compile nor anything the replay asks later reads its annotations again.
The memo key is the callable itself, or its underlying ``__func__`` paired with a bound flag when it is a method, because a bound method object is recreated on every attribute access and would otherwise miss the memo each time.

The same key carries the compiled plan, see `Injection plan`_ for the compile and the providers version that invalidates it.
A callable no mapping can key is inspected afresh instead of being refused.
The bounds these memos are held under, and the reload that clears them, are described under `Modules`_.

Each resolution pass owns a ``DependencyCache``.
It lives on the ``ResolutionContext`` for that pass and holds the values of named dependencies, keyed by the registered name, of ``Depends(factory)`` callables, keyed by the dotted ``module.qualname`` and address of the factory, and the rows ``DObject`` parameters load, keyed by the model and primary key.
No key carries a type component.

``FormActionDispatch.dispatch`` creates a fresh dispatch cache dict on every POST and binds it to the request through ``bind_dep_cache``.
The cache is shared across each stage of the dispatch, from ``get_initial`` and the factory resolution to the handler call and any re-render after validation failure.
On a re-render the page context and component context renderers read it back through ``render_dep_cache`` and rejoin the same cache.
An ordinary page request that does not pass through the form dispatcher never carries this cache.
Its page view still shares one cache between ``render()``, the ``@context`` callables, and the metadata callables of that render, passed along the render rather than attached to the request, so the components on the page keep a cache of their own.

The cache has the consequences below.

Provider results are never cached.
   The framework cache memoises ``Depends("name")`` and ``Depends(factory)`` values and the rows ``DObject`` parameters load.
   A provider that must return one value per request keeps its own request-scoped store.

Shared across the dispatch.
   The dispatch cache attaches on every form-dispatch POST and is consumed on the validation-failure re-render to keep the second pass cheap.

Cycle detection
---------------

``DependencyCycleError`` is raised when a dependency re-enters a key already being resolved, directly or through a longer ``Depends`` chain.
The named form ``Depends("name")`` is tracked under its registered name, and the callable form ``Depends(factory)`` under the dotted ``module.qualname`` of the factory, which is how a pair of mutually referencing factories raises the same error as a pair of mutually referencing names.
Both forms push their key onto the resolution stack and mark the cache entry in progress, so the guard catches a re-entry through either door.
The error message lists the chain of keys that closed the loop, read left to right.

Unknown names
-------------

``UnknownDependencyError`` is raised when the string branch of ``Depends`` names a dependency nothing has registered.
Both ``Depends("name")`` and the bare ``Depends()`` that reads the parameter name take that branch.
It subclasses ``LookupError`` and its message names the dependency, the parameter, and the callable being resolved with its source path.
Every other parameter that no provider claims keeps the declared default, because an optional parameter is a legitimate pattern.
One without a default raises ``UnansweredParameterError``, a ``LookupError`` whose message names the parameter, the callable, and the closest name the call received.

Signals
-------

``provider_registered`` fires once per provider when the subclass enters ``provider_registry``.
The registration bumps the registry version, so the next resolve rebuilds every auto-registered instance in priority order and recompiles the plans that were compiled without the newcomer.
Subscribe to track custom providers across reloads.

Extension points
----------------

- Subclass ``DDependencyBase`` to introduce a typed marker.
- Subclass ``RegisteredParameterProvider`` to handle a custom marker or a custom annotation.
- Override ``static_can_handle`` on a provider to give the plan compiler a context-free verdict.
  The ``RegisteredParameterProvider`` default returns ``None``, which keeps the provider as a runtime candidate for every parameter, so a subclass that does not override it is consulted on every resolve.
- Override ``compile_resolve`` on a provider that claims parameters with ``True`` to fold the work its ``resolve`` repeats into a call the plan holds.
  The default returns ``None``, which leaves the parameter on the plain ``resolve`` path.
- Use ``current_resolver().dependency("name")`` to register a callable for ``Depends("name")``.
- Raise ``UnknownDependencyError`` from a provider that resolves by name.
  The resolve that was replaying the plan attaches the callable it was filling, so the message names the innermost one of a nested chain.

.. _internals-di-request-scope:

Request scope and segment runner
--------------------------------

Request scope
~~~~~~~~~~~~~

``RequestScope`` computes each shared dependency once per async render as a task the scope owns, and every later reader receives the same value or the same error.
Only the loop thread that owns a scope computes into it, while ``get`` and ``layer()`` work from any thread.
``layer()`` opens a child that keeps its own writes and reads its parent on a miss, and ``close()`` runs the close callbacks, fails the waiters, and cancels what is still running.
Each async deferred job of a response resolves in a layer of the response scope, so it reads what the shell left and keeps its own values, while loader batches still span every job through the root.
A component instance rendered under a request scope resolves in a layer of its render unit that ``RequestMemo.instance()`` opens, so it reads what the page computed through the request scope and never a value another instance computed from its own props.
A value is therefore shared page-wide only when the page computed it through the scope, since the page's providers read the request, the URL kwargs and the page context but no props or template context of a component.
``request_memo`` is the context variable that holds the ``RequestMemo`` of the current render, its scope and the keys it shares, and a render with no async callable sets none.

``render_scope(seed)`` opens the scope of one async render over the seed of the request, and ``bridged_scope(seed, work)`` awaits ``work`` in a scope of its own from sync code through the bridge.
Both live in ``next.deps.scope`` beside ``RequestScope``.

.. automodule:: next.deps.scope
   :members: RequestScope, render_scope, bridged_scope

.. _internals-di-async-cache:

Sharing on an async render
~~~~~~~~~~~~~~~~~~~~~~~~~~

The once-per-render rule of :ref:`topics-di-resolution-cache` does not depend on the colour of a dependency or of its consumers.
On an async render a key that two context callables, or two parameters of one call, name is shared through the request scope, so consumers that overlap wait on one run of it.
A sync dependency runs in a blocking step of its own, ahead of the steps that read it.
A shared dependency that raises runs once as well, and the scope keeps the error in place of a value and raises it to every reader.

A ``Depends(factory)`` key pairs the dotted ``module.qualname`` with the address of the factory, or of the object a bound method is bound to, so two lambdas or two closures that share one path keep their own values.
Two context callables of a page that name one factory share its run even while they overlap.
A factory that raises under a key the scope does not share leaves nothing in the cache, so the next consumer calls it again.

The context phase of a page is one render unit, with one cache and one request scope.
Two async deferred jobs compute a value they both ask for once each, because the scope keys a value by its name or factory alone while the props and template context of two jobs differ.
A sync deferred job, on the request thread or a pool thread, resolves against a cache of its own and never waits on a value another job computes, so a value bound to the database connection of one thread never reaches another.

Segment runner
~~~~~~~~~~~~~~

The async replay of a plan hands each blocking step to ``segment_runner``, a context variable whose default ``run_on_request_thread`` runs the step through ``sync_to_async(thread_sensitive=True)``, on the thread Django gives the request.
A scope swaps the runner by setting the variable, and a ``SegmentRunner`` is any callable that takes the step and returns an awaitable of its result.

``bridge(site, work)`` runs the async ``work`` a sync caller meets through ``next.bridge.drive``, with ``site`` naming the dependency or the component the call is for.
Under ``DEBUG`` it logs each site once with the cost of the bridge beyond the work, so a sync template that renders an async component or a sync resolve that meets an async dependency shows up in the log.

.. automodule:: next.deps.runner
   :members: SegmentRunner, run_on_request_thread, segment_runner, bridge

See also
--------

.. seealso::

   :doc:`/content/topics/dependency-injection` for the topic guide.
   :doc:`request-lifecycle` for the surrounding request pipeline.
