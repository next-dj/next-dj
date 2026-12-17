.. _topics-dependency-injection:

Dependency injection
====================

A callable the framework invokes declares the values it needs as parameters, and the dependency resolver fills each one from a registered provider.
A Django view receives ``request`` and reads everything else off it, while a page, a component, or a form handler here names the URL segment, the query value, or the model row it uses.
The lookups stay out of the function bodies, so a test calls the function with plain values or swaps one dependency through ``override_dependency``.
FastAPI passes a callable to ``Depends``, while here a dependency is usually registered under a name and a bare parameter name also reads a published context key, see :ref:`misc-design-philosophy-di`.
The resolver works inside a request only, as :ref:`intro-limitations` records under *Web-coupled dependency injection*, and :doc:`/content/howto/call-an-injected-function-outside-a-request` builds that request for a management command or a worker.

.. contents::
   :local:
   :depth: 2

Examples first
--------------

A parameter annotated :class:`~django.http.HttpRequest` receives the request being served.

.. code-block:: python
   :caption: notes/pages/page.py

   from django.http import HttpRequest

   from next import context

   @context("greeting")
   def greeting(request: HttpRequest) -> str:
       return f"Hello from {request.path}."

The name ``request`` claims the parameter too, so a bare ``def greeting(request)`` receives the same request.

A parameter annotated ``DUrl[int]`` receives the URL segment of the same name, coerced to :class:`int`.

.. code-block:: python
   :caption: notes/pages/notes/archive/[year]/page.py

   from next import context
   from next.urls import DUrl

   @context("heading")
   def heading(year: DUrl[int]) -> str:
       return f"Notes from {year}"

A model row the URL addresses is read through ``DObject`` instead, which scopes the lookup, see `Model rows with DObject`_.

A value the request does not carry under a segment or a query key comes from a named dependency, which the next section registers.
Every example runs through the same pipeline, and the list under `Built-in providers`_ is how it decides which provider fills which parameter.

.. _topics-di-named-dependencies:

Registering named dependencies
------------------------------

A named dependency is a function registered under a name in the ``deps.py`` of an application.
Register one for a value several callables share, such as the scope every row lookup filters by.

.. code-block:: python
   :caption: notes/deps.py

   from django.http import HttpRequest

   from next.deps import current_resolver

   @current_resolver().dependency("scope")
   def scope(request: HttpRequest):
       return request.user

This is the form :ref:`the tutorial <intro-tutorial04>` writes, and it is all a project needs for the ``scope`` every row lookup reads.
At startup the ``next`` application imports the ``deps.py`` of every installed application outside Django and next.dj, ahead of any ``forms.py`` or ``component.py``, so the decorator runs before the first request with no ``AppConfig.ready`` code.
The registered function is resolved like any other callable, so its own parameters take the markers this page describes.
Custom providers live in the same module, see :doc:`project-layout`.

A callable asks for the value with a ``Depends("scope")`` default.

.. code-block:: python
   :caption: notes/pages/page.py

   from notes.models import Note

   from next import Depends, context

   @context("note_count")
   def note_count(scope=Depends("scope")) -> int:
       return Note.objects.visible_to(scope).count()

The marker goes where its source lives.
An annotation marker such as ``DUrl[int]`` or ``DQuery[str]`` reads a value the request carries, and a default marker such as ``Depends("scope")`` or ``Context("key")`` names a registered dependency or a context value.
A named dependency runs once per render however many callables ask for it, see `Resolution cache`_.
``DObject`` reads the same ``scope`` to filter model rows, see `Model rows with DObject`_.

.. _topics-di-call-sites:

Where the resolver runs
-----------------------

Every call site below shares one provider list and one set of markers.
The last column names what a site offers beyond the request and the providers every site shares.

.. list-table::
   :header-rows: 1
   :widths: 40 20 40

   * - Call site
     - ``async def``
     - What the site adds
   * - Page ``render``, ``@context``, and ``@page.metadata`` callables
     - Awaited
     - The URL kwargs and the page context.
   * - ``@component.context`` callables and a component ``render``
     - Awaited
     - The page context, and no URL kwargs.
   * - A named dependency and a ``Depends`` factory
     - Awaited
     - The parameters of the callable that asks for it.
   * - The form-class factory, ``get_initial``, ``get_form_kwargs``, ``check_permissions``, ``has_object_permission``, ``on_valid``, and ``on_invalid``
     - Refused with ``AsyncCallableError``
     - The URL kwargs of the page the submission came from.
   * - An ``@action`` handler
     - Refused with ``AsyncCallableError``
     - The bound form, as ``form`` or ``DForm[FormClass]``.
   * - A wizard ``done()``
     - Refused with ``AsyncCallableError``
     - The merged ``cleaned_data`` of every step, and the bound last step form as ``form``.

:ref:`topics-pages-sync-callables` and :doc:`/content/topics/boundaries/async` cover how an awaited callable runs.
Custom providers and tests call ``current_resolver().resolve_dependencies`` from ``next.deps`` to resolve a callable the same way.

.. _topics-di-built-in-providers:

Built-in providers
------------------

The framework discovers a fixed list of providers and instantiates them on first use.
Each one carries an explicit ``priority`` value, the resolver consults them from lowest to highest, and the first match wins.

1. Object provider (priority 0).
   A parameter annotated ``DObject[Model]`` receives the row the URL addresses, read through the ``visible_to`` method of the model manager, see `Model rows with DObject`_.
2. Named dependency provider (priority 10).
   A parameter with default ``Depends(...)`` receives the resolved dependency.
3. Context by default provider (priority 20).
   A parameter with a ``Context(...)`` default receives the named context value.
4. Paging provider (priority 25).
   A parameter annotated ``Annotated[Paging, <pager>]`` receives that pager bound to the request, and its ``paginate()`` returns the window of an infinite list the query string asks for, see :ref:`topics-partial-rendering-reference-more`.
   It sits ahead of the context by name provider, so a context value named like the parameter does not shadow the annotation.
5. Context by name provider (priority 30).
   A parameter whose name matches a context key receives that context value.
6. Form provider (priority 40).
   A parameter named ``form`` or annotated ``DForm[FormClass]`` receives the bound form during action dispatch, the bound last step form on a wizard ``done()``.
7. Cleaned data provider (priority 40).
   A parameter named ``cleaned_data`` receives the merged wizard cleaned data on a wizard ``done()`` handler.
8. HttpRequest provider (priority 50).
   A parameter named ``request`` with no annotation or one any request fits, such as ``object``, and one annotated ``HttpRequest`` or ``HttpRequest | None``, receives the current request, and one annotated with a concrete subclass receives it only when the request is an instance of that subclass.
   A call made without a request gives such a parameter its default, or ``None`` without one.
9. Consent provider (priority 50).
   A parameter annotated ``Consent`` receives the visitor's consent, and an undecided visitor on a page a shared cache holds, see :doc:`/content/topics/scripts/consent`.
10. URL annotation provider (priority 60).
    A parameter annotated ``DUrl[T]`` reads the captured URL segment and coerces it to ``T``.
11. URL kwargs provider (priority 70).
    A parameter whose name matches a captured URL segment receives that value, read as its annotation under the rules of `DUrl`_.
12. Query string provider (priority 80).
    A parameter annotated ``DQuery[T]`` reads ``request.GET`` by parameter name and coerces to ``T``.
    ``DUrl`` and ``DQuery`` read ``str``, ``int``, ``bool``, ``float``, ``UUID``, ``Decimal``, ``date``, ``datetime``, an ``Enum`` by member value, and a ``Literal`` of ``str``, ``int`` or ``bool`` values, and a value outside a ``Literal`` or an ``Enum`` answers 400.
    Any other type raises ``TypeError`` on the first call, and ``manage.py check`` reports it as :checkcode:`next.deps.E009`.
13. Unserved object provider (priority 1000).
    A ``DObject`` parameter that no earlier provider loaded raises :exc:`~django.core.exceptions.ImproperlyConfigured`.

The object provider comes first so that nothing reaches a ``DObject`` parameter around ``visible_to``, neither a ``Depends`` default nor a context value or URL kwarg of the same name.
The context by name and URL kwargs providers refuse a ``DObject`` annotation as well, and a ``DObject`` parameter that no provider loads raises :exc:`~django.core.exceptions.ImproperlyConfigured` instead of receiving the raw kwarg.
A marker or a default claims its parameter before any name-based provider can.
``Depends`` and ``Context`` look only at the parameter default.
``DUrl`` and ``DQuery`` look only at the annotation.
The context-by-name provider sits ahead of the form, URL, and query providers because a context key under the same name is considered a deliberate publication.

The form provider matches the parameter name ``form``, the marker ``DForm[FormClass]``, and a plain annotation naming a ``django.forms.BaseForm`` or ``django.forms.BaseFormSet`` subclass the bound form is an instance of.
An annotation that names anything else is ruled out before the form is even consulted, so a parameter typed ``int`` or ``MyService`` never reaches this provider.
The request provider tests a concrete subclass annotation against the request in flight, so ``request: ASGIRequest`` under a WSGI server receives the parameter default instead of a request whose interface it would go on to call.
The bare ``HttpRequest`` annotation names no subclass and takes whatever the context carries.

The URL-kwargs provider is the by-name fallback after the ``Depends``, ``Context``, form, request, and ``DUrl`` providers.
The URL-kwargs provider runs before the ``DQuery`` provider, so a ``DQuery`` parameter that shares a captured segment name receives the URL value, not the query value, read as the type of the marker.
A parameter with no default that no provider fills raises ``UnansweredParameterError`` on the call, which names the parameter, the callable, and the closest context key or URL kwarg the call received.
A default marks a value that may be absent, so such a parameter takes its default instead.
``manage.py check`` reports a parameter nothing can fill as :checkcode:`next.deps.E008`, judging a page callable against the context keys of the page and the kwargs of its route.

This ordering is a publish-once, read-by-name escape hatch.
An ancestor that publishes a key under ``inherit_context=True`` lets a descendant page read it by bare parameter name in preference to a same-named URL kwarg.

.. code-block:: python
   :caption: shop/pages/shop/[category]/page.py

   from next import context

   @context("category", inherit_context=True)
   def category() -> str:
       return "books"

.. code-block:: python
   :caption: shop/pages/shop/[category]/products/page.py

   from next import context

   @context("listing")
   def products(category: str) -> str:
       return f"Listing for {category}."

The ``products`` callable receives the published ``category`` value, not the raw ``[category]`` segment.
See :doc:`/content/howto/share-context-across-pages` for the full pattern.

DUrl
~~~~

The URL path provider coerces the captured segment to the requested type.

.. code-block:: python
   :caption: notes/pages/notes/archive/[year]/page.py

   from next import context
   from next.urls import DUrl

   @context("heading")
   def heading(year: DUrl[int]) -> str:
       return f"Notes from {year}"

In the simplest form ``DUrl[T]`` matches the captured segment whose name equals the parameter name, then coerces the captured value to ``T``.
``T`` may be ``str``, ``int``, ``bool``, ``float``, ``UUID``, ``Decimal``, ``date``, ``datetime``, an ``Enum`` read by member value, or a ``Literal`` of ``str``, ``int`` or ``bool`` values, and a value outside the ``Enum`` or the ``Literal`` answers ``400``.
Any other ``T`` raises ``TypeError`` on the first segment it reads, and ``manage.py check`` reports it as :checkcode:`next.deps.E009` unless some route builds that segment with a converter other than Django's ``str``, ``int``, ``slug``, ``uuid`` and ``path``.
A value a path converter already built passes untouched when it is of type ``T``, ``T | None`` included, such as the :class:`~uuid.UUID` of ``[uuid:id]`` or the model instance a converter of the project returns for ``item: DUrl[Product]``.
A value of another type from one of Django's own converters is read from its text like any segment, so ``[int:x]`` gives ``"7"`` to ``x: str`` and ``Decimal("7")`` to ``x: Decimal``, while one from a converter of the project raises ``TypeError`` naming the parameter, the route and the converter.
A value ``T`` cannot read answers ``400`` before the callable runs, through ``next.urls.ParameterValueError``, a :exc:`~django.core.exceptions.BadRequest` that names the parameter.
A typed directory such as ``[int:id]`` refuses a malformed segment earlier, with a 404 before any callable runs, see :ref:`Converter segments <topics-di-converter-segments>`.

A parameter named after a segment reads it without the marker, through the URL kwargs provider and under the same rules.
A plain ``note_id: int`` on a ``[note_id]`` route therefore arrives parsed, so ``DUrl`` is needed only to read a segment under a different name.
A parameter with no annotation, or one annotated ``object`` or ``Any``, takes the value as the converter built it, an ``int`` under ``[int:id]`` as in a Django view.

A segment the route never captured resolves to ``None``, not to the parameter default, because the marker claims the parameter on its annotation alone.
This differs from ``DQuery``, which falls back to the default when the key is absent.
``bool`` reads ``"1"``, ``"true"``, ``"yes"`` and ``"on"`` as ``True`` and ``"0"``, ``"false"``, ``"no"`` and ``"off"`` as ``False``, in any case, so a checked HTML checkbox reads as ``True``, and any other value answers ``400``.
``date`` and ``datetime`` parse the ISO 8601 forms accepted by :meth:`date.fromisoformat <datetime.date.fromisoformat>` and :meth:`datetime.fromisoformat <datetime.datetime.fromisoformat>`.

For wildcard ``[[name]]`` segments the captured value is the matched path string.
Annotate as ``DUrl[str]`` or leave it unannotated.

The marker takes the forms below.

``DUrl[T]``.
   Reads the captured segment that shares the parameter name and coerces it to ``T``.
   Use it when the parameter name already matches the directory segment.

``DUrl["segment"]``.
   Reads the named captured segment and returns it as the converter built it, the text of a plain segment.
   Use it when the parameter name differs from the segment name and no type coercion is needed.

``DUrl["segment", T]``.
   Reads the named captured segment and coerces it to ``T``.
   Use it when the parameter name differs from the segment name, for example ``note_id: DUrl["id", int]`` for an ``[id]`` directory.

The string in ``DUrl["segment"]`` and ``DUrl["segment", T]`` is the URL kwarg key the resolver looks up, not the Django converter label.
Hyphens in directory names are normalised to underscores in the kwarg, so a ``[my-id]`` directory is read as ``DUrl["my_id"]``.

.. note::

   A ``DUrl[T]`` annotation is not the same thing as a Django URL converter label.
   See :ref:`Converter segments <topics-di-converter-segments>` below.

.. _topics-di-converter-segments:

Converter segments
^^^^^^^^^^^^^^^^^^

``[slug:name]`` and ``[uuid:name]`` in directory names are Django URL converter labels that control routing and validation.
See :doc:`file-router` for the routing detail.
They are not Python type annotations.
Django converts the captured value before the URL kwargs provider sees it.
A converter the project registers works the same way, and the value its ``to_python`` returns reaches a parameter annotated with its type untouched, never read from its text.

.. list-table::
   :header-rows: 1
   :widths: 25 35 40

   * - Segment type
     - Captured Python type
     - Recommended annotation
   * - ``[slug:name]``
     - ``str``
     - ``DUrl[str]``
   * - ``[uuid:name]``
     - ``uuid.UUID``
     - ``DUrl[UUID]`` for the parsed form, ``DUrl[str]`` for the canonical string

DQuery
~~~~~~

The query provider reads from ``request.GET``.

.. code-block:: python
   :caption: notes/pages/search/page.py

   from notes.models import Note

   from next import Depends, context
   from next.urls import DQuery

   @context("results")
   def results(query: DQuery[str] = "", scope=Depends("scope")) -> list[Note]:
       if not query:
           return []
       return list(Note.objects.visible_to(scope).filter(title__icontains=query))

The provider supports scalar types and lists.

.. list-table::
   :header-rows: 1
   :widths: 35 30 35

   * - Annotation
     - Wire format
     - Example URL
   * - ``DQuery[str]``
     - single key
     - ``?query=django``
   * - ``DQuery[int]``
     - single key with coercion
     - ``?page=2``
   * - ``DQuery[bool]``
     - single key, truthy values
     - ``?active=1``
   * - ``DQuery[list[str]]``
     - repeated keys
     - ``?tag=a&tag=b``
   * - ``DQuery[list[str]]``
     - bracket suffix
     - ``?tag[]=a&tag[]=b``
   * - ``DQuery[list[str]]``
     - comma format
     - ``?tag=a,b,c``

``DQuery`` has no named form, so the parameter name is the query key, and ``query: DQuery[str]`` reads ``?query=``.
The provider returns the parameter default when the key is absent.

``DQuery`` accepts the same types as ``DUrl``, ``str``, ``int``, ``bool``, ``float``, ``UUID``, ``Decimal``, ``date``, ``datetime``, an ``Enum``, and a ``Literal``, plus ``list[T]`` of any of them.
A value that fails to parse answers ``400`` the same way, and the default stands in for an absent key or an empty value of a type other than ``str``, never for a malformed value.
The type says nothing of the range of a value, so a bound belongs in the callable, see :doc:`/content/security/di-and-untrusted-input`.

Context markers
---------------

The context markers fill parameters from distinct data sources.
``Context`` reads from the per-render context dictionary.
``Depends`` invokes a callable registered in the resolver's process-wide dependency map.

``Context("key")``.
   Returns the value of the named context key produced by an ancestor layout or by a context function earlier in the chain.
   See :doc:`context` for the full set of ``Context`` shapes and how it relates to plain name matching.
   ``Context`` reads the parameter name when it takes no argument, and otherwise takes a string key, a callable, or a constant, with a ``default=`` fallback when the key is absent.

``Depends`` takes one of the forms below, selected by its argument.

``Depends("name")``.
   The argument is a string.
   The resolver looks up the callable registered under that name through ``current_resolver().dependency`` and invokes it with its own parameters resolved.
   A name nothing has registered raises ``UnknownDependencyError`` at resolve time rather than injecting ``None``, and the message carries the dependency name, the parameter name, and the name and source path of the callable that asked for it.
   When a registered name is close to the missing one, the message ends with a ``Did you mean`` hint naming it.

``Depends(callable)``.
   The argument is a callable.
   The resolver resolves the callable's own parameters and calls it as a factory.
   Like the named form it runs once per resolution cache, and every later parameter that names it reads the same value.

``Depends(value)``.
   The argument is any other object.
   That object is injected directly as a constant.

``Depends()``.
   No argument.
   The marker falls back to the parameter name and resolves it as the named form.
   An unregistered parameter name raises the same ``UnknownDependencyError``.

Import the exception from ``next.deps`` as ``from next.deps import UnknownDependencyError``.
See :doc:`/content/internals/di-resolver` for the cycle and cache mechanics.

The example below reads the ``scope`` dependency that `Registering named dependencies`_ registers and a ``user_name`` key a layout publishes.

.. code-block:: python
   :caption: notes/pages/page.py

   from next import Depends, context
   from next.pages import Context

   @context("ready_message")
   def ready_message(
       scope=Depends("scope"),
       user_name: str = Context("user_name"),
   ) -> str:
       return f"Hello {user_name}, signed in as {scope}."

Diagnosing a dependency cycle
-----------------------------

A named dependency may itself ask for other named dependencies through ``Depends``.
When two of them ask for each other, directly or through a longer chain, resolution cannot terminate.

.. code-block:: python
   :caption: notes/deps.py

   from next import Depends
   from next.deps import current_resolver

   @current_resolver().dependency("profile")
   def profile(settings: dict = Depends("settings")) -> dict:
       return {"theme": settings["theme"]}

   @current_resolver().dependency("settings")
   def settings(profile: dict = Depends("profile")) -> dict:
       return {"theme": profile.get("theme", "light")}

The resolver records each name on a stack as it enters the dependency and marks the cache entry in progress.
Re-entering a name that is already on the stack raises ``DependencyCycleError``.
The callable form ``Depends(some_factory)`` runs under the same guard, with the dotted ``module.qualname`` of the factory and its address standing in for the registered name on the stack, so two factories that ask for each other raise the same error rather than exhausting the stack.

.. code-block:: text
   :caption: the error

   next.deps.errors.DependencyCycleError: Circular dependency: profile -> settings -> profile

The chain in the message is the resolution path that closed the loop, read left to right.
The traceback lists the fully qualified path ``next.deps.errors.DependencyCycleError`` because that is where the exception class is defined.
Examples import it from ``next.deps`` with ``from next.deps import DependencyCycleError``, the shorter of the two documented paths.
Break the cycle by removing one ``Depends`` edge.
Here ``settings`` does not need ``profile`` at all, so the fix is to drop that parameter.

.. code-block:: python
   :caption: notes/deps.py

   from next import Depends
   from next.deps import current_resolver

   @current_resolver().dependency("settings")
   def settings() -> dict:
       return {"theme": "light"}

   @current_resolver().dependency("profile")
   def profile(settings: dict = Depends("settings")) -> dict:
       return {"theme": settings["theme"]}

When both dependencies genuinely need shared data, move that data into a third dependency and have both depend on it.

.. _topics-di-dobject:

Model rows with DObject
-----------------------

A parameter annotated ``DObject[Model]`` receives the row whose primary key the URL kwarg of the same name carries.
The lookup always goes through ``Model._default_manager.visible_to(scope)``, so the parameter only ever holds a row the current scope may see.
The model defines that method on its default manager, usually as a custom ``QuerySet`` method, see :doc:`application-layout`.

.. code-block:: python
   :caption: notes/models.py

   from django.conf import settings
   from django.db import models

   class NoteQuerySet(models.QuerySet):
       def visible_to(self, scope):
           if not scope.is_authenticated:
               return self.none()
           return self.filter(owner=scope)

   class Note(models.Model):
       owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
       title = models.CharField(max_length=200)

       objects = NoteQuerySet.as_manager()

.. code-block:: python
   :caption: notes/pages/notes/[int:note]/page.py

   from notes.models import Note

   from next import context
   from next.deps import DObject

   @context("note")
   def note(note: DObject[Note]) -> Note:
       return note

A row the scope does not see, a primary key that matches no row, and a value the primary key field cannot parse all answer 404, never 403, so a response never tells a hidden row from a missing one.
A missing URL kwarg is a wiring mistake rather than a missing row, and on a page it raises ``UnboundObjectError``, a subclass of :exc:`~django.core.exceptions.ImproperlyConfigured` that names the kwargs the route did capture.
The lookup takes the first matching row, so a ``visible_to`` that joins a many-valued relation and repeats a row needs no ``distinct()``.
A row loads once per render, so two callables that ask for the same row share one query.

The admission of a page loads the row of every ``DObject`` parameter its ``@context`` callables take before any of their bodies runs, so a hidden row answers 404 on a visit, a zone request, and an action posted from the page alike.
The body of such a callable runs only when the render reads its key, and a parameter makes no callable a guard step, see :ref:`topics-context-guard`.

The segment takes the name of the model, ``[int:note]`` for ``DObject[Note]`` and ``[int:wallet]`` for ``DObject[Wallet]``.
A ``DObject`` parameter reads the URL kwarg of its own name, and ``obj=DObject[Note]`` in an access declaration reads the kwarg named after the ``model_name`` of the model, so a segment named after the model serves both with one row and one query.

``visible_to`` answers one question, which rows the scope may see, and leaves the shape of the row to the default manager.
The manager decides the shape through its ``get_queryset``, which ``visible_to`` filters, the way :meth:`~django.views.generic.detail.SingleObjectMixin.get_queryset` shapes the row of a ``DetailView``.
A heavy column is deferred there with :meth:`~django.db.models.query.QuerySet.defer`, and a related row the page always shows is joined there with :meth:`~django.db.models.query.QuerySet.select_related`, never inside ``visible_to``.

.. code-block:: python
   :caption: notes/models.py, a manager that shapes the row

   class NoteManager(models.Manager.from_queryset(NoteQuerySet)):
       def get_queryset(self):
           return super().get_queryset().defer("body").select_related("owner")

   class Note(models.Model):
       owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
       title = models.CharField(max_length=200)
       body = models.TextField()

       objects = NoteManager()

The marker refuses a shape no lookup could serve.
A model class that is abstract or not a model at all raises ``TypeError`` where the annotation is written.
A bare ``DObject`` and a ``DObject`` inside a union such as ``DObject[Note] | None`` raise ``TypeError`` when the resolver first resolves the callable, since a missing row is a 404 rather than ``None``.
A PEP 695 ``type`` alias of ``DObject[...]`` is claimed like the marker itself, whether the alias is nested in another alias or written inside ``Annotated`` or a union.

The scope dependency
~~~~~~~~~~~~~~~~~~~~

The framework does not decide what a scope is and ships no default for it.
The project registers the named dependency ``scope`` once, in the ``deps.py`` of one of its applications, and ``visible_to`` receives exactly the value it returns.
A site whose rows belong to users returns the user, as the ``deps.py`` example under `Examples first`_ shows.
A site whose rows belong to tenants returns the tenant the request acts under, and ``visible_to`` filters on it.

.. code-block:: python
   :caption: notes/deps.py, the tenant variant

   from django.http import HttpRequest
   from notes.models import Tenant

   from next.deps import current_resolver

   @current_resolver().dependency("scope")
   def scope(request: HttpRequest) -> Tenant | None:
       return getattr(request, "tenant", None)

:doc:`/content/howto/scope-requests-per-tenant` covers where ``request.tenant`` comes from and why the client must not choose it.
The scope is a named dependency like any other, so it resolves once per render, and a callable that lists rows asks for the same value through ``Depends("scope")``.
A project that declares a ``DObject`` and registers no ``scope`` fails ``manage.py check`` with :checkcode:`next.deps.E005`.

Nested rows
~~~~~~~~~~~

``DObject[Model, "parent"]`` also requires the row to belong to a parent the render loaded earlier.
``parent`` names a context value set before the parameter resolves, by an ancestor ``@context("parent", inherit_context=True)`` or by an earlier ``@context("parent")`` in the same ``page.py``, see :ref:`topics-layouts-inherited-context` for the run order.
The lookup filters the rows by the model field of that same name, so a comment URL under another post answers 404 even when both rows are visible.

.. code-block:: python
   :caption: blog/pages/posts/[int:post]/page.py

   from blog.models import Post

   from next import context
   from next.deps import DObject

   @context("post", inherit_context=True)
   def post(post: DObject[Post]) -> Post:
       return post

.. code-block:: python
   :caption: blog/pages/posts/[int:post]/comments/[int:comment]/page.py

   from blog.models import Comment

   from next import context
   from next.deps import DObject

   @context("comment")
   def comment(comment: DObject[Comment, "post"]) -> Comment:
       return comment

Each level loads its own row through ``visible_to``, so the chain never reaches the child of a parent the scope could not see.
A parent value of ``None`` answers 404 without a query.
A parent value that names no row, such as an unsaved instance, a malformed value, or an instance of a foreign model, answers 404 the same way.
A parent name the context does not hold raises ``UnboundObjectError``.
A linter that reads the string as a forward reference, such as ruff with ``F821``, accepts ``DObject[Comment, Literal["post"]]``, which the marker treats the same way.

Where DObject applies
~~~~~~~~~~~~~~~~~~~~~

Page context callables, ``@page.metadata`` callables, form handlers and form hooks, and named dependencies resolve a ``DObject``.
A form handler or hook reads the URL kwargs of the page the submission came from, but it resolves with no page context, so a ``DObject`` with a parent there is :checkcode:`next.deps.E003`.
A submission whose origin names a page without the kwarg comes from the client rather than from the wiring, so the dispatcher answers it with 400 Bad Request and logs a warning instead of raising.
A ``@component.context`` callable receives no URL kwargs at all, so any ``DObject`` there is :checkcode:`next.deps.E004`, and the component reads the row from the page context by name instead.
An access declaration of a ``page.py`` names its row as ``permission_required(perm, obj=DObject[Model])``, which loads by the URL kwarg named after the ``model_name`` of the model and shares the cached row with a ``DObject`` parameter of the same model and primary key, see :ref:`topics-access`.

``manage.py check`` reads the annotations without running a query.
:checkcode:`next.deps.E001` reports a model whose default manager has no ``visible_to``, :checkcode:`next.deps.W001` a page ``DObject`` whose full route hands it no kwarg of its name, :checkcode:`next.deps.E007` the same for an ``obj=DObject[Model]`` of an access declaration, and :checkcode:`next.deps.E002` a parent no earlier context callable provides.
:checkcode:`next.deps.E006` reports a ``DObject`` written in a module whose type hints do not resolve, such as one under ``from __future__ import annotations`` that imports the model under ``TYPE_CHECKING``, where every resolve of the parameter raises ``TypeError`` rather than passing the raw kwarg.
The full route counts the kwargs the includes around the tree capture, so a ``wallet`` that ``path("wallets/<int:wallet>/", pages("wallets"))`` captures satisfies a ``DObject`` named ``wallet``.
:checkcode:`next.deps.W001` stays a warning because the walk of the URLconf cannot read an include hidden behind a lazy pattern sequence.
See :doc:`/content/ref/system-checks` for the full conditions.

Writing a custom provider
-------------------------

For data sources the built-in providers do not cover, register a parameter provider.
A model row the URL addresses is already covered by ``DObject``, so a custom provider serves other sources.
The base classes are ``RegisteredParameterProvider`` and ``DDependencyBase``.

.. code-block:: python
   :caption: notes/deps.py, the header marker

   from typing import get_args, get_origin

   from next.deps import DDependencyBase, RegisteredParameterProvider

   class DHeader[T](DDependencyBase[T]):
       __slots__ = ()

   class HeaderProvider(RegisteredParameterProvider):
       def can_handle(self, param, _context) -> bool:
           return get_origin(param.annotation) is DHeader

       def static_can_handle(self, param) -> bool | None:
           return get_origin(param.annotation) is DHeader

       def resolve(self, param, context):
           (target,) = get_args(param.annotation)
           request = context.request
           raw = None if request is None else request.headers.get(param.name.replace("_", "-"))
           if raw is None:
               return None
           try:
               return target(raw)
           except ValueError:
               return None

The parameter name names the header, so ``x_request_id: DHeader[str]`` reads ``X-Request-Id`` and ``DHeader[int]`` coerces the value, answering ``None`` for an absent or malformed header.
A header reaches a page render and a form action handler alike, so the same parameter works at either call site.
A header is client-supplied unless a trusted proxy in front of the project overwrites it, and ``X-Forwarded-For``, ``X-Forwarded-Host`` and ``X-Request-Id`` are no exception.
The callable therefore treats the value as untrusted, see :doc:`/content/security/di-and-untrusted-input`.

Use the new marker.

.. code-block:: python
   :caption: notes/pages/notes/page.py

   from notes.deps import DHeader

   from next import context

   @context("request_id")
   def request_id(x_request_id: DHeader[str]) -> str | None:
       return x_request_id

The rules below apply to the marker class.

Python 3.12 generic syntax.
   ``class DHeader[T](DDependencyBase[T])`` makes ``DHeader[str]`` a parameterised generic whose ``get_origin`` is ``DHeader``.
   A non generic ``class DHeader(DDependencyBase[str])`` does not behave like a parameter marker.

Declare the provider in ``deps.py``.
   A provider class registers itself when its module is imported, and the ``deps.py`` of every installed application outside Django and next.dj is imported at startup.
   A provider declared in another module needs an import from ``deps.py`` or from ``AppConfig.ready``.
   A class that registers later still joins the provider list by priority, and the plans compiled without it are recompiled.

A custom provider that does not declare ``priority`` inherits the ``RegisteredParameterProvider`` default of ``100``.
The built-in providers occupy the range ``0`` (object) through ``80`` (query string) and ``1000`` for the refusal of an unloaded ``DObject``, so the default keeps a custom provider after every one that fills a parameter.
``FormProvider`` and ``CleanedDataProvider`` share priority ``40``.
Set ``priority`` on the subclass when the new provider has to claim a parameter the built-ins would otherwise match, for example a value below ``60`` for an annotation that should outrank ``DUrl``.
A provider that needs a named dependency, the way ``DObject`` reads ``scope``, calls ``current_resolver().resolve_callable_dependency("scope", context, param=param)``, which shares the pass cache and the cycle guard of ``Depends("scope")``.
Such a provider also answers ``static_reach(param)`` with ``(("scope", bound),)``, the key and the bound callable, so an async render that reaches the key from two callables runs it once, as described in :doc:`/content/ref/deps`.

Static verdicts
~~~~~~~~~~~~~~~

The resolver asks each provider ``static_can_handle(param)`` once per callable and compiles the answers into that callable's injection plan.
``True`` claims the parameter in every context and ends the walk, ``False`` rules the provider out for that parameter for good, and ``None`` keeps ``can_handle`` running on every resolve.
``HeaderProvider`` above answers from the annotation alone, so its marker parameters are settled at compile time and no ``can_handle`` runs per request.

The parameter reaches the hook with its type hint already resolved through ``typing.get_type_hints``, extras included, so a hook compares real types even where the annotation was written as a string and can match on the metadata of an ``Annotated[...]`` hint.
A hint the framework cannot evaluate falls back to the raw annotation as written, and the plan built from it is not cached, so an annotation that only a later import can resolve takes effect on the next resolve.
A provider that implements the ``ParameterProvider`` protocol directly declares the method itself, while a ``RegisteredParameterProvider`` subclass inherits the ``None`` default.
The method is not optional.
A provider handed to ``add_provider``, ``prepend_provider``, ``register``, or the resolver constructor without a callable ``static_can_handle`` is refused with a ``TypeError`` naming the class, rather than failing later from inside the plan compiler.

A provider that answers ``True`` may go one step further and implement ``compile_resolve(param)``, which returns the call the plan makes with the resolution context alone.
That hook is spelled by ``CompilingParameterProvider``, a second protocol extending ``ParameterProvider``, so a provider that stops at the mandatory methods still satisfies the first one.
``HeaderProvider`` above would read ``get_args(param.annotation)`` and the header name there, once per plan, and return a closure that is left with the header read.
Returning ``None`` from the hook keeps the parameter on the plain ``resolve`` path, and so does leaving the hook undefined.

.. _topics-di-resolution-cache:

Resolution cache
----------------

Each resolution pass wraps a per-render dependency cache in a fresh ``DependencyCache``.
The wrapper is new per call, but one backing store spans the whole page render, the callable ``cache`` of the ``page.py``, its ``render()`` function, every ``@context`` callable, and every ``@page.metadata`` callable.
A ``Depends("name")`` provider therefore runs once per render, for the first of these callables that asks for it, and every later one reads the value it returned.
The cache memoises ``Depends("name")`` callables, keyed by the registered name, ``Depends(factory)`` callables, keyed by the factory, and the rows ``DObject`` parameters load.

To share one value across several context functions in the same render, register it with ``current_resolver().dependency("active_tenant")`` and ask for it through ``Depends("active_tenant")`` in each callable that needs it.
The first callable to ask pays the resolution, and every later callable in the same pass reads the value the cache already holds.
A ``Depends(factory)`` follows the same rule, and its own parameters resolve once, from the context of its first consumer.
The rule holds on a sync and an async render alike, and :ref:`internals-di-async-cache` describes how overlapping async consumers and deferred jobs share a value.

A component render is a pass of its own, with a cache that starts empty and never holds a value of the page cache.
On an ordinary GET every ``@component.context`` callable of one component shares that cache, so a dependency the page and two components ask for runs once for the page and once per component.
A ``render`` function in a ``component.py`` always gets a fresh cache, on a GET and inside a form dispatch alike.
Keep a dependency cheap when several components ask for it, or have it read a store of its own scoped to the request.

The cache lives for one form dispatch.
Every stage of that POST, from ``get_initial`` through the validation-failure re-render, shares it.
Each component instance of the re-rendered page reads a copy of it, so a value resolved earlier in the dispatch is reused while a value one instance resolves from its own props stays with that instance.
``FormActionDispatch`` attaches its dependency cache to the request, and ``render_dep_cache`` reads it back.
Outside a form dispatch the function answers a fresh empty dict the request never carries, so a caller never handles a missing cache.

.. code-block:: python
   :caption: reading the cache

   from django.http import HttpRequest

   from next.deps import render_dep_cache

   def render(request: HttpRequest) -> str:
       cache = render_dep_cache(request)
       return f"Cache has {len(cache)} entries."

More recipes for diagnosing missing markers and CSRF or dispatch errors live in :doc:`/content/faq/troubleshooting`.

Resolution performance
----------------------

The signature and the type hints of a callable are read once per process rather than once per request, and every later resolve reads that memo.
The provider that fills each parameter is settled at the same time and compiled into the injection plan of the callable, so a request replays that plan instead of asking every provider about every parameter.
A parameter the signature alone cannot settle keeps its remaining candidates and replays their ``can_handle``, which is the only provider walk left on the request path.
The cost of a resolve therefore follows the number of parameters the callable declares, not the number of pages, components, or forms in the project.
Values behind ``Depends("name")`` are reused for the rest of the pass, as `Resolution cache`_ above describes.

``DEPENDENCY_RESOLVER`` in ``NEXT_FRAMEWORK`` names the class that performs every injection.
The key selects between the shipped resolvers, ``next.deps.DependencyResolver`` and ``next.deps.linear.LinearDependencyResolver``, and it equally accepts a ``DependencyResolver`` subclass of your own.
The framework reads it at startup and on every settings reload, never per request.
See :doc:`/content/internals/di-resolver` for how a plan is compiled, cached, and invalidated, :doc:`/content/ref/settings` for the setting, and :doc:`extending` for where it sits among the extension mechanisms.

.. _topics-di-future-annotations:

Future annotations and DI
-------------------------

The project rule is that a module the resolver inspects carries no ``from __future__ import annotations``.
The rule covers ``page.py``, ``component.py``, action handlers, any ``get_initial`` or ``get_form_kwargs``, and a ``deps.py`` that registers named dependencies.
A module that only defines provider classes, or only imports the framework, sits outside it, because the resolver never reads its annotations.

The resolver reads the type hints of a callable once, through :func:`typing.get_type_hints`, and one name that fails to evaluate fails the read for every parameter of that callable.
Under the future import, or with a quoted annotation, the failing name is typically a type imported under ``if TYPE_CHECKING`` or defined inside a function body.
The resolver then falls back to the raw strings, so a marker such as ``DUrl[int]`` matches no provider, and the call fails on a parameter that looks correct, with ``UnansweredParameterError`` or a ``TypeError`` from a name-based provider.
Without the future import, Python 3.12 and 3.13 raise ``NameError`` for a ``TYPE_CHECKING`` name when the module loads, so the mistake surfaces at its own line.

Python 3.14 evaluates annotations lazily, as PEP 649 and PEP 749 define, so a module without the future import loads even when an annotation names a type imported under ``TYPE_CHECKING``.
The resolver then reads every annotation of that callable as its source text, the same strings the future import leaves on earlier versions, and resolves on those raw strings as described above.
On every supported Python, ``manage.py check`` reports such a parameter before a request arrives, as :checkcode:`next.deps.E008` when no provider fills it and as :checkcode:`next.deps.E006` when its string names ``DObject``.
The fix is the same on every supported Python, an import at module top level for every type a DI parameter names.

See also
--------

.. seealso::

   :doc:`context` for the ``@context`` decorator and inheritance flow.
   :doc:`file-router` for ``DUrl`` and captured URL parameters.
   :doc:`testing` for the ``override_dependency`` and ``override_provider`` test helpers.
   :doc:`/content/faq/troubleshooting` for concrete resolver and dispatch errors.
   :doc:`/content/howto/share-context-across-pages` for the inherited context pattern.
   :doc:`/content/security/di-and-untrusted-input` for treating an injected URL or query value as untrusted.
   :doc:`/content/internals/di-resolver` for the resolver internals.
   :doc:`/content/ref/deps` for the public API and cache contract.
   :doc:`/content/howto/scope-requests-per-tenant` for a tenant scope behind every ``DObject``.
   :doc:`/content/howto/resolve-feature-flags-with-di` for a feature flag resolved per request.
   :doc:`/content/howto/call-an-injected-function-outside-a-request` for a management command or a worker that resolves a callable.
