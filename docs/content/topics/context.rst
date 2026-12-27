.. _topics-context:

Context
=======

Context is the data that pages and components publish into their template scope.
:doc:`/content/topics/assets/js-context` covers the full ``window.Next.context`` mechanics behind the ``serialize`` flag, and :doc:`/content/howto/override-the-json-serializer` walks through replacing the serializer.

.. contents::
   :local:
   :depth: 2

Overview
--------

A context function is a Python callable that returns a value.
The framework calls it at request time, resolves its parameters through the :doc:`dependency injector <dependency-injection>`, and publishes the result under a key that the template can render.

The call sites below share the same decorator surface.

Page context.
   ``@context("key")`` in a ``page.py``.
   Resolves once for that page request.
   Add ``inherit_context=True`` to publish the value to every descendant route.

Component context.
   ``@component.context("key")`` in a ``component.py``.
   Resolves once per component instance during render.

Framework-provided keys
~~~~~~~~~~~~~~~~~~~~~~~

A page render starts with every key below populated but ``current_component_module_path``.
A component body rendered by ``{% component %}`` carries that key as well.
A component rendered through ``ComponentWidget`` or through ``render_component_by_name`` is seeded with the same path keys and with the asset collector, so a body outside a page render composes from the same anchors.
The page path keys are seeded before any user-defined ``@context`` callable runs, while the ``request`` key joins the scope after context collection finishes.

``request``.
   The active :class:`~django.http.HttpRequest`, when the route was reached through the HTTP stack.

``current_template_path``.
   The absolute path of the body source on disk.
   It points at the sibling ``template.djx`` when one exists, or at the ``page.py`` itself when the body comes from ``render`` or ``template``.

``current_page_module_path``.
   The absolute path of the ``page.py`` module being rendered.

``current_component_module_path``.
   The absolute path of the ``component.py`` beside the component template being rendered, or ``None`` for a component without one.
   The ``{% component %}`` tag writes it for the component's own template body, so it never leaks into slot bodies rendered by the page.

These keys fill the template scope that templates and tags read, which is a separate channel from the arguments the dependency resolver passes to a ``@context`` callable.
A callable receives the request from the resolver, through a parameter named ``request``, annotated or not, or through any parameter annotated ``HttpRequest``, so it never waits for the ``request`` key.
The path keys exist for the ``{% form %}`` and ``{% component %}`` tags, and the resolver never passes them to a callable by parameter name.

All of these keys are reserved inside a component, so an unkeyed ``@component.context`` that returns ``request``, ``current_template_path``, ``current_page_module_path``, or ``current_component_module_path`` raises ``ValueError`` at render time.
The path anchors are guarded because ``{% form %}`` scopes its action lookup through them, so shadowing one would silently retarget a dispatch.
See :doc:`components` for the rest of the reserved set.

The decorator
-------------

The page-side ``@context`` decorator comes in a keyed single-value shape and an unkeyed dict shape.
The ``inherit_context`` flag, the ``guard`` flag, and direct registration, covered after the shapes, vary how a function is registered.

Keyed single value
~~~~~~~~~~~~~~~~~~

The most common shape.
The decorator takes a single key and the function returns the value.

.. code-block:: python
   :caption: notes/pages/page.py

   from notes.models import Note

   from next import context

   @context("notes")
   def recent_notes() -> list[Note]:
       return list(Note.objects.all())

Templates reference the value as ``{{ notes }}``.

Unkeyed dict
~~~~~~~~~~~~

Decorating a function with bare ``@context`` and returning a dict merges every key into the template scope.

.. code-block:: python
   :caption: blog/pages/posts/[int:post]/page.py

   from blog.models import Post

   from next import context
   from next.deps import DObject

   @context
   def post_context(post: DObject[Post]) -> dict[str, object]:
       return {"post": post, "comments": list(post.comment_set.all())}

This shape runs one body for both keys, so a query the two values share runs once.

The inherit_context flag
~~~~~~~~~~~~~~~~~~~~~~~~

``inherit_context=True`` makes a keyed value visible to every descendant route, not only to the page that declares it.
A section that shares a value declares it in the ``page.py`` of its directory, and the access of the section follows the same model with ``inherit=True``, see :doc:`access`.

.. code-block:: python
   :caption: notes/pages/page.py

   from next import context

   @context("site_name", inherit_context=True)
   def site_name() -> str:
       return "Notes"

Use this for header copy, brand colors, feature flags, and other shared values.
Without the flag the value is only available when that exact ``page.py`` handles the request, and descendant routes cannot read it.

A directory that shares a value with the pages below it but serves no page of its own gets a ``page.py`` with the ``@context`` and no body, no ``render``, no ``template``, and no ``template.djx``.

.. code-block:: python
   :caption: shop/pages/admin/page.py

   from next import context

   @context("sidebar", inherit_context=True)
   def sidebar() -> list[str]:
       return ["Accounts", "Orders"]

Such a file routes no URL, so ``/admin/`` answers 404, while ``admin/accounts/template.djx`` renders with ``sidebar`` in its context.
:checkcode:`next.pages.E005` leaves it alone, and :checkcode:`next.forms.W012` warns when no page sits below it, see :doc:`/content/ref/system-checks`.

.. _topics-context-guard:

The guard flag
~~~~~~~~~~~~~~

``guard=True`` makes the callable a guard step of the page, a check that every entry of the page runs before it serves anything.
A visit, an action posted from the page, a zone request, a wizard step, and the reload of a client-trip boundary all run the guard steps first, so the check holds where a check inside ``render()`` holds for a visit alone.

A guard step answers for its own page alone, as ``page.login_required()`` without ``inherit=True`` does.
With ``inherit_context=True`` it answers for every page below its file too, and an outer file that publishes the same key does not switch it off.
Below its file it reads the values it reads on its own page, see :ref:`topics-context-inheritance`.

A ``DObject`` parameter makes no callable a guard step.
The admission loads the row of every ``DObject`` parameter of the callables it does not run, without calling their bodies, so a row the scope cannot see is refused on every entry, with a 404, or with a 400 for an action POST that names the page as its origin, see :ref:`topics-di-dobject`.
The body runs only when the render reads its key.
A callable that publishes the parent of a ``DObject[Model, "parent"]`` row runs whole at the admission, since the row cannot load without it.
A check in the body of a callable that must hold on every entry, a status it raises or a response it returns, therefore needs ``guard=True``, as the redirect under :ref:`topics-pages-guard-redirect` shows.

A guard step refuses by raising ``Http404``, ``PermissionDenied``, or ``BadRequest``, or by returning an ``HttpResponse``.
Any response it returns, a redirect, an ``HttpResponseForbidden``, or an ``HttpResponse(status=401)`` alike, answers the request on every entry, and the guard steps after it do not run.
Any other value is published under the key like the value of a plain context callable.
:doc:`pages` covers the guard steps beside ``render()``, and :doc:`access` covers the declared access rules that run before them.

.. _topics-context-shared-helper:

Reusing a shared helper
~~~~~~~~~~~~~~~~~~~~~~~

``@context`` keys the registration on the file where the decorated function is declared, not on the file that runs the decorator.
A helper that lives in a shared module therefore needs a thin wrapper in the page module that uses it.

.. code-block:: python
   :caption: notes/pages/dashboard/page.py

   from notes.cache import pending_clicks

   from next import context

   @context("pending_clicks")
   def dashboard_pending_clicks() -> dict[str, int]:
       return pending_clicks()

The same rule holds for ``@component.context``.
Decorating the imported helper directly registers it under the module that declares it, where no render reaches it.
A function imported from a sibling ``page.py`` lands the same way, on that other page rather than on the one running the decorator.
``manage.py check`` reports both as :checkcode:`next.pages.E015` for a page context and :checkcode:`next.components.E010` for a component one.
:doc:`/content/topics/forms/actions` covers ``@action`` and what a decorator stacked under it has to preserve.

The decorated object has to carry a declaring file of its own, which a function, a class, or a ``functools.partial`` over either does.
A built-in such as ``datetime.now`` carries none, and decorating one raises ``TypeError`` at import time naming the object.
Wrap it in a function declared in the page module instead.

Reading values into a context function
--------------------------------------

A context function receives its parameters through the :doc:`dependency injector <dependency-injection>`.
The forms below pull a value out of the surrounding context, and they differ only in how explicit the source is.

Plain parameter name.
   Declare a parameter whose name matches a context key and the value is injected with no marker.
   ``def greeting(user_name): ...`` receives the ``user_name`` context value.
   This terse form implies the source from the parameter name.

``Context(...)`` default.
   ``Context()`` reads the parameter name from the context, exactly like the plain form.
   ``Context("user_name")`` reads a named key when the parameter name differs from the key.
   ``Context("user_name", default=...)`` supplies a fallback when the key is absent.
   ``Context(callable)`` calls a factory with its own DI-resolved arguments, and ``Context(value)`` injects a constant.
   Use ``Context`` when the source differs from the parameter name, when you need a default, or when you want the source visible at the call site.

The ``Context(callable)`` form is useful when a parameter needs a value computed from a factory rather than a context key.
The factory takes its own dependency-injected arguments, so it can ask for the request, captured URL parameters, any registered provider, and the active form when one is bound.

.. code-block:: python
   :caption: notes/pages/notes/[int:note_id]/page.py

   from django.shortcuts import get_object_or_404
   from notes.models import Note

   from next import Depends, context
   from next.pages import Context
   from next.urls import DUrl

   def load_note(note_id: DUrl[int], scope=Depends("scope")) -> Note:
       return get_object_or_404(Note.objects.visible_to(scope), pk=note_id)

   @context("word_count")
   def word_count(note: Note = Context(load_note)) -> int:
       return len(note.body.split())

The framework resolves ``load_note`` with its own ``note_id`` argument from the URL and the ``scope`` dependency, then passes the resulting ``Note`` into ``word_count`` as the ``note`` parameter.
The load goes through ``visible_to(scope)``, so a note the visitor may not see answers 404 like a missing one.

``Depends(...)`` default.
   Reads a callable registered through ``current_resolver().dependency`` after ``from next.deps import current_resolver`` rather than the request context.
   Use it for values produced by shared dependency callables.
   See :doc:`dependency-injection`.

.. _topics-context-resolution-order:

Resolution order
----------------

The framework computes the template scope in this order.

1. URL kwargs from the matched route are seeded into the context dict.
2. Inherited context functions from every ancestor ``page.py``, bounded at 64 levels, the outermost directory first, and each file's callables in the order :ref:`topics-context-file-order` describes.
   Each one resolves its parameters against the values its own file gives and the ones the outer files published, and either beats a captured URL segment of the same name.
   A key an outer file already published keeps the outer value, and the nearer callable of that key is skipped unless it is a guard step or a check or a callable of its file reads it, see :ref:`topics-context-inheritance`.
3. Page level context functions declared in the current ``page.py``.
   The page's own ``inherit_context=True`` callables run first, once, as one block, so the page sees what its descendants see.
   The other callables of the page follow, and each block is ordered by :ref:`what its callables read <topics-context-file-order>`.
4. Context processors run after every ``@context`` callable.
   A processor is called with the request as its one positional argument, so the parameter name is free.
   The first source is ``OPTIONS.context_processors`` on each page backend entry inside ``PAGE_BACKENDS``.
   The second source is the ``OPTIONS.context_processors`` list on the first ``TEMPLATES`` entry that names ``next.templates.NextTemplates``, the engine every page compiles on, in Django settings.
   See :ref:`ref-settings` and :doc:`project-layout` for the backend layout.
   The lists merge in that order with duplicate dotted paths dropped, so a processor listed twice runs once.
   Each processor return dict is applied with ``update``, so a processor key overwrites a page or inherited value.
   A callable a deferred page boundary runs later keeps this order, so the processor value wins there too.
5. Component context functions when a ``{% component %}`` tag is encountered during render.

A later step that uses the same key overrides earlier values.
The full merged dict is shared across the entire ``layout.djx`` chain for that request, so all layout wrappers see the same final scope.
The :ref:`topics-layouts-context-processors` section restates this from the layout side.
A zone render keeps this order for the callables it runs and leaves out the ones its zones do not need, see `What a zone render runs`_.

.. _topics-context-file-order:

Order within one file
---------------------

A context callable runs after the callables of its file that it reads.
It reads a key of the file by a parameter name, through ``Context("key")``, or through a dependency or a factory that takes the key.
The same rules hold in a ``page.py`` and in a ``component.py``.

- Callables with no reads between them run in declaration order.
- The keyless callable leads, unless it reads a keyed one.

A custom provider without ``static_reads`` may read any key unseen, see :doc:`/content/ref/deps`.
Declare such a callable below the ones whose keys its provider reads.
A callable that reads its own key does not depend on itself.
It receives the inherited value, a URL kwarg, a prop, or what the keyless callable returned under that name.

In a ``page.py`` the ``inherit_context=True`` callables form a block that runs ahead of the others, and a descendant runs that block in the same order.
An inheritable callable that reads a key its file declares without ``inherit_context=True`` never sees that key.
``manage.py check`` reports it as :checkcode:`next.pages.W034`, also when the parameter has a default.

A parameter named like both a key of the file and a captured URL segment receives the key.
A parameter with an annotation marker such as ``DUrl`` or ``DQuery`` reads the source of the marker instead, see :ref:`topics-di-built-in-providers`.

A keyed callable wins over a keyless one of the same file for the same name, whichever of them ran first.
The rule covers the template and ``window.Next.context``, so a keyed callable without ``serialize=True`` leaves that name out of the client context.

Callables that read each other
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Callables of one file that read each other in a circle have no order.
``manage.py check`` names the chain of keys, as :checkcode:`next.pages.E063` for a page and :checkcode:`next.components.E018` for a component.
A render of a page and a submission of one of its forms raise ``next.pages.PageContextCycleError`` before any callable, guard step, or handler runs.
A render of a component raises ``next.components.ComponentContextCycleError`` before any of its context callables runs.

Both are :class:`~next.deps.errors.DependencyCycleError` subclasses that carry ``cycle`` and ``file_path``.
In a page, ``DUrl["name", type]`` on a parameter meant for a URL segment breaks a circle that a shared name closes.

.. _topics-context-zone-render:

What a zone render runs
-----------------------

A full page render runs every context callable of the page and of its ancestors.
A render of zones alone runs only the callables those zones read, whether a zone GET, a poll tick, a ``refresh``, ``Patches.morph_zone``, a wizard step morph, or a foreign morph asked for it.
The reads of a zone are the names its body reads, the bodies of the zones nested in it included, and the names its ``poll=`` and ``close=`` expressions read.
A failure in a zone shows the ``error.djx`` of each page boundary around it, so the names that file reads count as reads of the zone too.

The render starts from the callables below and adds every callable they read in turn, so a callable always finds the values it takes as parameters.

- For each name the zones read, every callable that may write the value a full render leaves under that name.
  These are the keyed callables of the name, a keyless callable of the page that runs after them unless a keyed callable of the page holds the name, and every keyless callable when no keyed callable provides the name.
- Each guard step of the page, a ``guard=True`` callable, with the callables a ``DObject`` row reads as its parent.
- Each ``serialize=True`` callable, since the answer carries the js-context values the client reads.
  A zone an intercepting route serves leaves out the ``serialize=True`` callables of the target and of the pages above it, since the js-context patch lands in the document of the host, and keeps those of the pages from the marked directory down.
- Each callable a metadata callable of the page reads, when an intercepting route serves the zone and the answer carries its ``meta`` patch.

A callable with a ``DObject`` parameter outside that set runs only for a name the zones read, while the admission before the render has already loaded its row.

A keyless callable may override a URL kwarg or a template path, so a name of either kind still pulls in the callables that may write it.
Only the names the render sets after every callable pull in none, the request, the metadata, the dependency cache, the js-context, and the names the configured Django context processors always write, such as ``user`` and ``perms`` of the auth processor.
``csrf_token`` pulls in no keyless callable, since every template has the token already.

A key ``Patches.morph_zone(zone, overrides=...)`` passes in does not pull in the callable that provides it.

.. code-block:: python
   :caption: notes/pages/page.py

   from notes.models import Note

   from next import context

   @context("note_count", inherit_context=True)
   def note_count() -> int:
       return Note.objects.count()

.. code-block:: python
   :caption: notes/pages/audit/page.py

   from audit.models import AuditEntry

   from next import context

   @context("entries")
   def entries() -> list[AuditEntry]:
       return list(AuditEntry.objects.all()[:100])

.. code-block:: jinja
   :caption: notes/pages/audit/template.djx

   <p>{{ note_count }} notes</p>
   {% zone "audit-table" poll="10s" %}
     {% for entry in entries %}<p>{{ entry.action }}</p>{% endfor %}
   {% endzone %}

A full render of ``/audit/`` runs both callables.
A poll tick of ``audit-table`` reads ``entries`` alone, so it runs ``entries`` and leaves the inherited ``note_count`` out.

A full render still runs every callable, so a callable that only one zone needs and that must stay idle on a full render checks ``zone_requested`` inside its body, see :doc:`/content/ref/partial`.

.. code-block:: python
   :caption: notes/pages/audit/page.py

   from audit.models import AuditEntry
   from django.http import HttpRequest

   from next import context
   from next.partial import zone_requested

   @context("entries")
   def entries(request: HttpRequest) -> list[AuditEntry]:
       if not zone_requested(request, "audit-table"):
           return []
       return list(AuditEntry.objects.all()[:100])

The reads come from the compiled template, and the analysis never counts fewer names than a node reads.
A built-in Django tag reads the variables of its own arguments, an ``{% include %}`` of a literal name reads the included template as well, and a ``{% component %}`` reads its props, its template, the keys its context callables read, the parameters of a ``render`` function in its ``component.py``, and its loading and error templates.
A node the analysis cannot follow may read any name, such as ``{{ block.super }}``, an ``{% include %}`` of a computed name, a simple tag that takes the context, or a tag whose class declares no reads.
A zone that holds one runs every callable of the page, and ``manage.py check`` names the class of such a node once as :checkcode:`next.partial.W008` where its zone would otherwise leave a callable out.
``register_node_reads`` of ``next.reads`` declares the reads of a third-party tag, see :ref:`topics-partial-rendering-extending-reads`.

Under ``DEBUG`` or ``NEXT_FRAMEWORK["STRICT_LOADING"]`` the render context of a zone refuses a key of a callable the render left out.
A node that reads such a key without declaring it raises ``UndeclaredReadError`` from ``next.partial``, naming the key, the zones, and the callable, so an incomplete declaration fails in development and in the test suite.
Otherwise the key reads as missing, as any absent variable of a Django template does.

The analysis reads what a callable takes through its parameters, so a value one callable hands to another through ``request`` stays invisible to it.
A callable that sets an attribute of ``request`` for another one to read runs on a zone render only when the render picks it for its own key.
Declare such a callable a guard step with ``guard=True``, which every render runs, or publish the value under a key the reader takes as a parameter.
A callable kept for a side effect alone follows the same rule, so a zone render runs it only as a guard step or as a keyless callable that may write a name the zones read.

.. _topics-context-inheritance:

Inheritance rules
-----------------

Inherited context follows the filesystem route tree.
The framework walks up from the current ``page.py`` directory and runs every ``@context`` callable marked ``inherit_context=True`` that it finds in ancestor ``page.py`` files.
The walk follows the directories on disk, not the URL, so a tree that ``pages()`` places under a prefix of another tree inherits nothing from the ``page.py`` files of the host.

- A ``page.py`` at ``notes/pages/`` publishes inherited values for every page under that root.
- A ``page.py`` at ``notes/pages/admin/`` publishes inherited values only for pages under ``/admin/``.
- A page at ``/admin/links/`` sees both layers because it sits below both directories.

When two ancestor directories publish the same inherited key, the value from the outermost ancestor wins.
The outer file owns the section, so a value it publishes, such as the tenant or the signed-in account, holds for every page below it and no nested ``page.py`` replaces it by accident.
A page that does need another value shadows the key on its own render, as described below.

An inherited callable reads the keys of its own ``page.py`` first, whichever file publishes them.
It therefore reads on every page below its file the keys it reads on the page of that file, so a check asks about the same values on both.

.. code-block:: python
   :caption: shop/pages/page.py

   from next import context

   @context("currency", inherit_context=True)
   def currency() -> str:
       return "EUR"

.. code-block:: python
   :caption: shop/pages/export/page.py

   from next import context

   @context("currency", inherit_context=True)
   def currency() -> str:
       return "USD"

   @context("price_list", inherit_context=True)
   def price_list(currency: str) -> str:
       return f"prices in {currency}"

A page at ``/export/orders/`` renders ``currency`` as ``EUR`` and ``price_list`` as ``prices in USD``.
A callable that needs the outer value gives its own key another name.
A ``Depends`` value is computed once per render and shared, so a dependency that reads a key keeps the value its first reader saw, see :ref:`topics-di-resolution-cache`.

The nearer callable of a taken key runs when it is a guard step, or when one of the readers below needs it, and is skipped otherwise.

- A guard step of its file that takes the key as a parameter.
- A ``DObject`` row of its file, which reads the key as its parent.
- A callable of its file that runs itself and takes the key as a parameter.

The row of a ``DObject`` parameter is loaded at the admission even when its callable is skipped, so a taken key never opens a page over a hidden row.

Within one file a keyed callable always keeps its key, because an unkeyed dict that returns the same key never overwrites it, whichever of the two the file declares first.
Page metadata folds the other way round, the segment nearest to the page wins, so the two rules are not interchangeable, see :doc:`seo/metadata`.

The chain is read from the registry of ``@context`` registrations rather than probed on disk, so a ``page.py`` deleted inside a running process keeps publishing its inherited values until the registry is rebuilt.

The current page can shadow a value an ancestor ``page.py`` inherits by declaring a context function with the same key.
The page level value takes precedence on that page's own render, and every layout wrapper in the chain sees it, while the descendants of the page still receive the outer value.

A zone render runs an inherited callable only when its zones read the key or a callable they need takes it, see `What a zone render runs`_.

.. _topics-context-intercepts:

An intercepting page
~~~~~~~~~~~~~~~~~~~~

An intercepting page renders a zone of its target in place of the target, see :ref:`topics-file-router-intercepts`, and its context follows the line of that target rather than its own directories.
The line runs in this order.

1. The ``inherit_context=True`` callables of the ancestors of the target, the outermost first, as they run for the target itself.
2. Every callable of the target ``page.py``, merged as the render of the target merges them.
3. The ``inherit_context=True`` callables of each ``page.py`` from the marked directory, such as ``(..)photo/``, down to the intercepting page.
4. Every callable of the intercepting ``page.py``.

The ``page.py`` files above the marked directory, the chain of the host, give the intercepting page no context, since their callables expect the URL of the host and a zone request carries the kwargs of the target.
They do give it their checks, the guard steps and the ``DObject`` rows they declare with ``inherit_context=True``, see :ref:`topics-access-intercepts`.
A key of the target beats the same key of a ``page.py`` below the marker, and a key of the intercepting page beats both, so the modal shows the values the target page shows unless the intercepting page declares its own.
The intercepting page therefore declares only what the modal adds to the target, and a ``DObject`` row or a key the target already publishes is read in its template by name.

Inherited function that names a URL parameter
---------------------------------------------

An inherited context function keyed under the same name as a captured URL segment runs once per request, on the declaring page and on every descendant alike, and receives the raw segment.
Every callable that runs after it and asks for that name receives the object it returned, since a collected context value beats the URL segment, unless its own file gives the name another value.

.. code-block:: python
   :caption: shop/pages/[category]/page.py

   from shop.models import Category

   from next import context

   @context("category", inherit_context=True)
   def category(category: str) -> Category:
       return Category.objects.get(slug=category)

   @context("offers", inherit_context=True)
   def offers(category: Category) -> list[str]:
       return [offer.title for offer in category.offers.all()]

``offers`` is declared after ``category``, so it receives the ``Category`` row, and the annotation of each parameter stays honest.

Inherited context in a route group
----------------------------------

A ``page.py`` in a route group publishes inherited context to every page below the group, since the walk climbs the directories on disk and a group is one of them, see :ref:`topics-file-router-route-groups`.
The group page needs no body for it.
A ``page.py`` with only an ``@context(..., inherit_context=True)`` callable serves no URL and still feeds the pages of the group.

.. code-block:: python
   :caption: notes/pages/(app)/page.py

   from notes.models import Note

   from next import context

   @context("note_count", inherit_context=True)
   def note_count() -> int:
       return Note.objects.count()

Every page under ``(app)/`` reads ``note_count``, and a page under ``(auth)/`` does not.

.. _topics-context-serialization:

Serialization for the browser
-----------------------------

next.dj ships a ``window.Next`` object to the browser through the :doc:`asset pipeline <assets/index>`.
Pass ``serialize=True`` on ``@context`` or ``@component.context`` to publish the return value under ``window.Next.context``.
Pass ``serializer=`` on that decorator for a per-key encoder, or set ``NEXT_FRAMEWORK["JSON_SERIALIZER"]`` for a project-wide default.

A value marked ``serialize=True`` must be encodable by the active serializer.
The default ``DjangoJsonSerializer`` accepts plain data, dates, ``Decimal``, ``UUID``, and lazy translation strings, and :ref:`ref-serializers-values` lists every type with its JSON form.
Switching ``JSON_SERIALIZER`` to ``PydanticJsonSerializer`` also unwraps ``pydantic.BaseModel`` subclasses via ``model_dump``.
A ``QuerySet``, a ``Manager``, a bare model instance, a Django ``Form``, a ``NaN``, and any unsupported type raise ``TypeError`` at render time with the offending key in the message.
Materialise such values before returning.
Use ``list(queryset)`` for collections and a plain ``dict`` projection for model instances.

Values not marked ``serialize=True`` stay server-side only.
Template rendering iterates a queryset or resolves a lazy string directly.
The materialisation rule applies only to keys that travel to the client.

See :doc:`assets/js-context` for serializers, duplicate-key policies, ``NEXT_JS_OPTIONS``, and reading values from co-located JS.
See :doc:`/content/howto/override-the-json-serializer` for a guided recipe when the default JSON encoder is not enough.

Component context vs page context
---------------------------------

Component context and page context share the same decorator pattern but differ in scope.

Page context.
   Resolves once per request for the ``page.py`` module that defines it.
   Use ``inherit_context=True`` to make it available to every descendant route in the filesystem tree.

Component context.
   Resolves once per component render.
   The framework forwards the surrounding template scope into the component automatically.
   The ``@component.context`` decorator accepts only ``serialize`` and ``serializer``.
   There is no ``inherit_context`` flag, and component context never flows beyond the component that declares it.

A component context function can ask for any value that the template forwards, plus any value that the dependency injector knows how to produce.
This includes the request, captured URL parameters, query strings, and custom providers.

Signal when context registers
-----------------------------

The framework fires ``context_registered`` after a ``@context`` callable in a ``page.py`` joins the registry.
Subscribe to it when an external system needs to track page context functions across reloads.

``@component.context`` does not emit its own signal.
Folder discovery registers components through ``register_many``, which fires ``components_registered`` once per discovery batch with an ``infos`` tuple of ``ComponentInfo``.
The singular ``component_registered`` fires only on a one-at-a-time ``register`` call.

Common patterns
---------------

Per page title
~~~~~~~~~~~~~~

A page title is metadata rather than context.
Declare it as a ``metadata`` dict or a ``@page.metadata`` callable in ``page.py`` and let ``{% metadata %}`` in the root layout render it, see :doc:`seo/metadata`.
The two mechanisms merge in opposite directions.
An inherited context key keeps the value of the outermost ancestor, while a metadata key takes the value of the segment nearest to the page, which is what a title needs.

Site wide configuration
~~~~~~~~~~~~~~~~~~~~~~~

Publish branding and navigation from the root ``page.py`` with ``inherit_context=True``.
Every page under that directory reads the values without redeclaring them.

Filter values from query string
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Combine a context function with the ``DQuery[T]`` marker to read filters from the URL.

.. code-block:: python
   :caption: notes/pages/page.py

   from next import context
   from next.urls import DQuery

   @context("active_tag")
   def active_tag(tag: DQuery[str] = "") -> str:
       return tag

Shared dependency
~~~~~~~~~~~~~~~~~

When two context functions need the same expensive value, register the callable that produces it under a name and read it through ``Depends("name")``.

.. code-block:: python
   :caption: notes/deps.py

   from django.http import HttpRequest
   from notes.models import Tenant

   from next.deps import current_resolver

   @current_resolver().dependency("active_tenant")
   def active_tenant(request: HttpRequest) -> Tenant:
       return Tenant.objects.get(pk=request.session["tenant_id"])

.. code-block:: python
   :caption: notes/pages/dashboard/page.py

   from notes.models import Tenant

   from next import Depends, context

   @context("tenant_name")
   def tenant_name(tenant: Tenant = Depends("active_tenant")) -> str:
       return tenant.name

   @context("tenant_seats")
   def tenant_seats(tenant: Tenant = Depends("active_tenant")) -> int:
       return tenant.seats

The ``next`` application imports ``notes/deps.py`` at startup, so the registration runs before the first request, see :doc:`/content/ref/settings`.

The resolution cache memoises a ``Depends("name")`` value by its registered name and shares the store across every ``@context`` callable of one page render, so the first callable to ask pays the query and the rest read the result.
The unkeyed dict shape is the other answer, and it fits when the two values belong in one merge anyway.

A custom DI provider is the wrong tool here.
Provider results are never cached, so a provider claiming the same parameter in two callables runs twice, and sharing the value takes a request-scoped store the provider writes and reads itself.
See :ref:`topics-di-resolution-cache` for the scope of the shared store and :doc:`/content/internals/di-resolver` for what the resolver memoises.

System checks
-------------

The checks below cover the ``@context`` surface this page describes, and they run through ``uv run python manage.py check``.

``check_context_functions`` reports :checkcode:`next.pages.E010` for a keyless ``@context`` callable whose return annotation is not a mapping type.
A keyless callable with no return annotation is accepted by the check, and a non-mapping return then raises ``next.pages.PageContextShapeError`` at render time, a :class:`TypeError` subclass carrying the name of the callable and the path of the page it was building.
Functions decorated with a key may return any value.

``check_page_module_imports`` reports :checkcode:`next.pages.E007` for a ``page.py`` that gives one key to two ``@context`` callables, or declares two callables without a key.
The second registration raises :exc:`~django.core.exceptions.ImproperlyConfigured` with the names of both, so the import stops and the page with every page below it answers 500.
Give each callable its own key, or merge them into one.

``check_context_cycles`` reports :checkcode:`next.pages.E063` for callables of a ``page.py`` that read each other in a circle, and ``check_inheritable_reads`` reports :checkcode:`next.pages.W034`, both covered by `Order within one file`_.

``check_context_registration_files`` reports :checkcode:`next.pages.E015` for a registration no page render ever collects.
``@context`` keys on the file that declares the callable, so an imported helper decorated in place binds to its own module and a callable imported from a sibling ``page.py`` binds to that other page, as :ref:`topics-context-shared-helper` describes.

``check_zone_reads_declared`` in ``next.partial.checks`` reports :checkcode:`next.partial.W008` for a node in a zone whose reads the analysis cannot follow, as `What a zone render runs`_ describes.

``check_context_processor_signature`` reports :checkcode:`next.pages.E012` when a processor listed under ``OPTIONS.context_processors`` cannot be called with the request as its one positional argument, which is how Django calls it, so the parameter may be named ``_request`` when the processor does not read it.
The check covers ``PAGE_BACKENDS`` entries only, not the Django ``TEMPLATES`` list.

See also
--------

.. seealso::

   :doc:`pages` for page level context.
   :doc:`layouts` for layout composition rules.
   :doc:`dependency-injection` for the resolver and providers.
   :doc:`assets/js-context` for the browser side ``Next`` object.
   :doc:`/content/ref/decorators` for the page-side ``@context`` API.
   :doc:`/content/ref/components` for the ``@component.context`` API.
