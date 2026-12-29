.. _ref-decorators:

Decorators and markers
======================

Module summary
--------------

This page lists the decorators of pages, components, and form actions, the dependency markers, and the provider base classes.
Other decorators are documented with their area, such as ``@no_compress`` in :doc:`compression` and ``@sitemap.items`` in :doc:`seo`.
Each entry includes a short usage hint plus a pointer to the topic guide that covers the broader pattern.

Decorators
----------

@context
~~~~~~~~

.. py:decorator:: context(func_or_key=None, *, inherit_context=False, serialize=False, serializer=None, guard=False)

   Registers a context function on a page module (``page.py``).
   The first positional argument is ``func_or_key``.
   Called bare as ``@context`` it receives the decorated function and merges its returned dict into the template context.
   Called as ``@context("greeting")`` it receives a key string and binds the function's return value to that key.
   A ``page.py`` gives each key to one callable and declares at most one without a key, and a second registration raises :exc:`~django.core.exceptions.ImproperlyConfigured` at import.
   Pass ``inherit_context=True`` to publish the value to every descendant page, where the value of the outermost file wins a key two files publish, see :ref:`topics-context-inheritance`.
   Pass ``serialize=True`` to expose the return value to the browser under ``window.Next.context``.
   The value must be JSON-encodable by the active serializer.
   See :ref:`Serialization for the browser <topics-context-serialization>` for the contract.
   Pass ``serializer=`` to route that key through a ``JsonSerializer`` of its own, see :doc:`serializers`.
   A full page render runs every callable, and a zone render runs only the callables its zones read, see :ref:`topics-context-zone-render`.
   Pass ``guard=True`` for a callable that answers 404, 403, or 400, which makes it a guard step of the page, and add ``inherit_context=True`` for one that answers for every page below as well.
   A guard step may also return a response, a redirect, an ``HttpResponseForbidden``, or an ``HttpResponse(status=401)`` alike, which answers the request in place of the page, and the guard steps after it do not run.
   A deferred page boundary runs it before the first byte, and an action POST, a zone morph, a wizard step, and a boundary reload run it before they serve anything, see :ref:`topics-boundaries-loading` and :doc:`/content/topics/pages`.

@page.metadata
~~~~~~~~~~~~~~

.. py:decorator:: page.metadata(func=None, /, *, inherit=False)

   Registers the dependency-injected callable that builds the metadata of a page module (``page.py``) per request, and ``inherit=True`` runs it for every descendant page as well.
   :checkcode:`next.pages.E029` expects the return annotation to name a mapping, :checkcode:`next.pages.E023` reports a ``page.py`` that declares a module-level ``metadata`` dict beside the callable, and :checkcode:`next.pages.E030` a parameter annotated ``Metadata``, since the chain merges the ancestors rather than injecting them.
   A key the callable returns as ``None`` counts as unset and keeps the inherited value.
   See :doc:`/content/topics/seo/metadata` for the parameters, when the callable runs, and the merge order.

@component.context
~~~~~~~~~~~~~~~~~~

.. py:decorator:: component.context(func_or_key=None, *, serialize=False, serializer=None)

   Registers a component context function inside ``component.py``.
   The first positional argument is ``func_or_key``.
   Called bare as ``@component.context`` it merges the function's returned dict into the component template scope.
   The merge is guarded, so a returned key naming one of the reserved render keys, or any key starting with ``slot_``, raises ``ValueError`` at render time.
   Rendering through ``{% component %}`` extends the guard to the props of that one call site, and ``ComponentWidget`` and the ``props`` mapping of ``render_component_by_name`` extend it the same way to the names they pass, while a bare ``render_component`` guards the reserved keys alone.
   See :doc:`/content/topics/components` for the reserved render set.
   Registration guards a different set, the dependency-injection names ``request``, ``form``, ``cleaned_data``, ``_cache``, ``_stack``, and ``_context_data``, documented as ``RESERVED_KEYS`` in :doc:`deps`.
   Called as ``@component.context("greeting")`` it binds the function's return value to that key.
   Pass ``serialize=True`` to include the return value in ``window.Next.context``.
   The value must be JSON-encodable by the active serializer, the same contract documented under :ref:`Serialization for the browser <topics-context-serialization>`.
   Pass ``serializer=`` to route that key through a ``JsonSerializer`` of its own, see :doc:`serializers`.

@action
~~~~~~~

.. py:decorator:: action(name=None, *, form_class=None, scope=None, login_required=False, permission_required=None, public=False, requires_runtime=False, repeatable=False, transport="http", atomic=None)

   Registers a plain callable as a named form action.
   The name is optional.
   A bare ``@action`` or an empty ``@action()`` registers the function under its own name, and ``@action("custom_name")`` overrides it.
   The name must be unique within its scope, see :doc:`/content/topics/forms/actions`.
   Used without ``form_class``, the handler runs with no form validation.
   Reach for it for delete confirmations or logout buttons.
   Form classes register automatically through ``__init_subclass__`` and must not use ``@action``.
   Pass ``form_class=`` to receive the bound, validated form in the handler.
   It accepts a form class that does not register its own endpoint, such as a base marked ``Meta.abstract = True``, or a factory callable that builds the form class per request.
   Passing a ``Form`` subclass that already registered itself raises ``TypeError`` at decoration time.
   Pass ``scope="page"`` or ``scope="shared"`` to override the scope derived from the declaring file.
   Any other value is reported as the :checkcode:`next.forms.E019` system check and the action is not registered, while the same mistake spelled as ``Meta.scope`` on a form class is reported as :checkcode:`next.forms.E005`.
   Pass ``login_required=True`` or ``permission_required=`` to guard the dispatch endpoint, see :ref:`topics-forms-actions-guards` for the semantics.
   Pass ``public=True`` to state that the action is meant for everyone, which lifts the default login on the dispatch endpoint, see :ref:`topics-forms-actions-guards`.
   Pass ``requires_runtime=True`` for an action that posts only through the client runtime, which silences :checkcode:`next.forms.W011` for it, see :ref:`topics-forms-actions-requires-runtime`.
   Pass ``transport="any"`` to let the client send the action through an open WebSocket, see :ref:`topics-forms-actions-transport`.
   Pass ``atomic=`` with ``True``, ``False``, ``"writes"``, or an ``AtomicOverride`` from ``next.transactions`` to choose the transaction the action runs in, see :ref:`topics-forms-actions-transactions`.
   Pass ``repeatable=True`` for an action whose every press counts, so a form sent twice runs it twice, see :ref:`topics-forms-actions-repeatable`.
   Applying ``@action`` to a class registers no action and returns the class unchanged.
   The misuse is recorded and reported as the :checkcode:`next.forms.E011` system check by ``manage.py check``.

Dependency markers
------------------

Depends
~~~~~~~

.. autoclass:: next.deps.Depends
   :no-index:

Default argument that injects a named, callable, or constant dependency.
See :doc:`/content/topics/dependency-injection` for all resolution modes and the registration API.

Context
~~~~~~~

.. autoclass:: next.pages.Context
   :no-index:

Default argument that reads a value from the current page context data by key.
See :doc:`/content/topics/context` for all source forms and the resolution order.

DUrl
~~~~

.. autoclass:: next.urls.markers.DUrl
   :no-index:

Type annotation that injects the captured URL parameter with the matching name.
Pass a generic argument to coerce the value to a type.
The named form ``DUrl["key"]`` targets a segment by name and delivers it in string form, without extra type coercion.
The named-and-typed form ``DUrl["key", Type]`` targets a segment by name and coerces the value to ``Type``.
See :doc:`/content/topics/dependency-injection` for the supported coercion types.

DQuery
~~~~~~

.. autoclass:: next.urls.markers.DQuery
   :no-index:

Type annotation that injects a query string value.
Supports ``DQuery[str]``, ``DQuery[int]``, ``DQuery[bool]``, ``DQuery[float]``, ``DQuery[UUID]``, ``DQuery[Decimal]``, ``DQuery[date]``, ``DQuery[datetime]``, an ``Enum`` subclass read by member value, and a ``Literal`` of ``str``, ``int`` or ``bool`` values.
``DQuery[list[T]]`` accepts any of those scalars as the element type.
Any other type raises ``TypeError`` on the first call, and ``manage.py check`` reports it as :checkcode:`next.deps.E009`.
The list form reads the wire formats below in order.
The plain repeated key ``?brand=a&brand=b`` comes first, then the bracket suffix ``?brand[]=a&brand[]=b`` that axios and other front-end clients emit, then the comma-delimited ``?brand=a,b`` that ``qs.stringify`` produces with the comma array format.
A parameter whose key is absent from every one of them receives its default.
Without a default a ``DQuery[list[T]]`` parameter receives an empty list, and a scalar ``DQuery[T]`` parameter receives ``None``.

DForm
~~~~~

.. autoclass:: next.forms.markers.DForm
   :no-index:

Type annotation that injects a form instance during action dispatch.
``DForm[MyForm]`` names the class directly.
A string argument such as ``DForm["MyForm"]`` resolves only when ``MyForm`` is defined or imported in the same module, so it saves no import.

DObject
~~~~~~~

.. autoclass:: next.deps.DObject
   :no-index:

Type annotation that injects the model row whose primary key the URL kwarg of the parameter name holds, read through ``visible_to(scope)`` of the default manager.
``DObject[Model, "parent"]`` also filters the row by the field ``parent`` against the context value of the same name.
A row the scope does not see answers 404, as a missing one does.
The same marker names the row of an access declaration, as ``page.permission_required(perm, obj=DObject[Model])``.
See :ref:`topics-di-dobject` for the lookup, the cache it shares, and the checks.

The built-in providers are listed with their priorities in :doc:`/content/topics/dependency-injection`.

Provider base classes
---------------------

DDependencyBase
~~~~~~~~~~~~~~~

.. autoclass:: next.deps.DDependencyBase
   :no-index:

Base class for custom DI markers.
Subclass with a parameterised generic to declare a typed parameter.

RegisteredParameterProvider
~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. autoclass:: next.deps.RegisteredParameterProvider
   :no-index:

Base class for custom parameter providers.
``can_handle`` and ``resolve`` are the abstract methods, and together they plug a custom data source into the resolver.
Override ``static_can_handle`` to settle a parameter from its signature alone, and ``compile_resolve`` to fold the work ``resolve`` repeats into one call the plan holds.

See also
--------

.. seealso::

   :doc:`/content/topics/context` for ``@context`` semantics.
   :doc:`/content/topics/seo/metadata` for ``@page.metadata``.
   :doc:`/content/topics/components` for ``@component.context``.
   :doc:`/content/topics/forms/actions` for ``@action`` handlers.
   :doc:`/content/topics/dependency-injection` for the resolver and providers.
