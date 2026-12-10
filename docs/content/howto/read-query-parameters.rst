.. _howto-read-query-parameters:

Read query parameters
=====================

Problem
-------

A listing page needs the search term, page number, and selected filters from the query string.
You want typed values without writing ``request.GET.get(...)`` plumbing in every callable.

Solution
--------

Annotate a ``@context`` parameter with the ``DQuery[T]`` marker.
The framework reads :attr:`request.GET <django:django.http.HttpRequest.GET>`, coerces the value to the annotated type, and injects it.
``DQuery`` supports ``str``, ``int``, ``bool``, ``float``, ``UUID``, ``Decimal``, ``date``, ``datetime``, and ``list[T]`` for multi-value parameters.

Walkthrough
-----------

Read a single parameter
~~~~~~~~~~~~~~~~~~~~~~~

Declare the parameter with a type and a default.
The default is used when the key is absent from the query string.

.. code-block:: python
   :caption: catalog/pages/page.py

   from catalog.models import Product

   from next import context
   from next.urls import DQuery

   DEFAULT_FEATURED = 3
   MAX_FEATURED = 12

   @context("featured")
   def featured(show: DQuery[int] = DEFAULT_FEATURED) -> list[Product]:
       count = max(1, min(MAX_FEATURED, show))
       return list(
           Product.objects.filter(in_stock=True)
           .select_related("category")
           .order_by("-created_at")[:count],
       )

A request to ``/?show=8`` injects ``show=8`` as an ``int``.
A request to ``/`` injects the default ``3``.

.. _howto-read-query-parameters-coercion:

Type coercion
~~~~~~~~~~~~~

The annotation drives coercion of the raw query string.

.. note::

   The marker only coerces the type.
   Clamp or otherwise bound the value yourself, as the ``featured`` example does with ``max`` and ``min``.

``DQuery[int]``.
   Parsed with ``int()``.
   A value that does not parse, such as ``?show=abc``, answers ``400`` and the callable does not run.

``DQuery[float]``.
   Parsed with ``float()``, with the same ``400`` on a parse failure.

``DQuery[bool]``.
   ``True`` when the value is ``1``, ``true``, ``yes``, or ``on``, and ``False`` when it is ``0``, ``false``, ``no``, or ``off``, case-insensitive, so a checked HTML checkbox in a GET form reads as ``True``.
   Any other non-empty value, such as ``maybe``, answers ``400``.

``DQuery[UUID]``.
   Parsed with :class:`UUID(...) <uuid.UUID>`.
   A value that does not parse answers ``400``.

``DQuery[Decimal]``.
   Parsed with :class:`Decimal(...) <decimal.Decimal>`.
   A value that does not parse answers ``400``.

``DQuery[date]`` and ``DQuery[datetime]``.
   Parsed via :meth:`date.fromisoformat <datetime.date.fromisoformat>` and :meth:`datetime.fromisoformat <datetime.datetime.fromisoformat>`.
   A value that does not parse answers ``400``.

``DQuery[str]``.
   The raw value, unchanged.

``DQuery[Literal["new", "top"]]``.
   The choice the value spells, an ``int`` choice by its digits and a ``bool`` one by the words ``DQuery[bool]`` reads.
   A value outside the choices answers ``400``.

``DQuery[Sort]`` for an :class:`~enum.Enum` subclass ``Sort``.
   The member whose value the text spells, so ``?sort=top`` reads ``Sort.TOP`` when ``Sort.TOP.value`` is ``"top"``.
   A value no member carries answers ``400``.

``DQuery[list[T]]``.
   The wire formats below are accepted, but only one is consulted per request.
   ``request.GET.getlist(name)`` runs first.
   When it returns more than one value, the plain repeated form ``?brand=Acme&brand=Globex`` is used as-is.
   When the plain value is empty, the resolver falls back to the bracket form ``?brand[]=Acme&brand[]=Globex``.
   When the plain value is a single non-empty string that contains a comma, the resolver falls back to the comma-delimited form ``?brand=Acme,Globex``.
   Each element is then coerced using the same rules as the scalar form for ``T``, so one element that does not parse answers ``400``.

Any other type, such as ``time``, ``tuple[int, ...]``, ``set[int]``, or ``int | str``, reads no single text value, so the first call raises ``TypeError`` and ``manage.py check`` reports it as :checkcode:`next.deps.E009` with the parameter and the supported types.
``X | None`` reads as ``X``.

A scalar parameter that is absent from the query string receives the declared default, or ``None`` when no default is given.
An empty value, such as ``?show=`` from a form field left blank, reads as absent for every scalar type but ``str``, which receives the empty string.
The default never stands in for a value that does not parse.
A ``DQuery[list[T]]`` parameter that is absent in every wire format returns the declared default, or an empty list when no default is given.

Read several typed parameters
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A single callable can mix scalar and list parameters.
Each annotation drives its own coercion.

.. code-block:: python
   :caption: catalog/pages/catalog/page.py

   from next import context
   from next.urls import DQuery

   @context("results")
   def results(
       q: DQuery[str] = "",
       page: DQuery[int] = 1,
       in_stock: DQuery[bool] = False,
       brand: DQuery[list[str]] = (),
   ) -> dict:
       return {"q": q, "page": page, "in_stock": in_stock, "brands": list(brand)}

List elements follow the same wire formats described under :ref:`howto-read-query-parameters-coercion`.

Build a typed snapshot once
~~~~~~~~~~~~~~~~~~~~~~~~~~~

When several callables need the same filter set, parse it once into a frozen dataclass and register the parser as a named dependency.
``get_multi_values`` reads a multi-value parameter through the same wire formats as ``DQuery[list[T]]``.

A parameter named ``request`` receives the request with or without an :class:`~django.http.HttpRequest` annotation, and the annotation documents the type.

.. code-block:: python
   :caption: catalog/deps.py

   from dataclasses import dataclass

   from django.http import HttpRequest

   from next.deps import current_resolver
   from next.urls import get_multi_values

   @dataclass(frozen=True, slots=True)
   class Filters:
       q: str = ""
       brands: tuple[str, ...] = ()
       in_stock: bool = False
       sort: str = "newest"

   @current_resolver().dependency("filters")
   def parse_filters(request: HttpRequest) -> Filters:
       g = request.GET
       return Filters(
           q=g.get("q", "").strip(),
           brands=tuple(get_multi_values(request, "brand")),
           in_stock=g.get("in_stock", "").lower() in {"1", "true", "yes", "on"},
           sort=g.get("sort") or "newest",
       )

The ``next`` application imports ``catalog/deps.py`` at startup, so the registration runs before the first request.

Each callable that needs the snapshot takes it through ``Depends("filters")``.
The resolution cache memoises the value by its registered name for the rest of the pass, so the query string is parsed once however many callables ask for it.

.. code-block:: python
   :caption: catalog/pages/catalog/page.py

   from catalog.deps import Filters
   from catalog.models import Product

   from next import Depends, context

   @context("current_filters")
   def current_filters(filters: Filters = Depends("filters")) -> Filters:
       return filters

   @context("filtered_products")
   def filtered_products(filters: Filters = Depends("filters")) -> list[Product]:
       products = Product.objects.all()
       if filters.q:
           products = products.filter(title__icontains=filters.q)
       if filters.brands:
           products = products.filter(brand__in=filters.brands)
       return list(products)

The template then reads ``{{ current_filters.q }}`` and iterates ``filtered_products``.

Render the form
~~~~~~~~~~~~~~~

Search is idempotent, so the filter form uses ``method="get"`` and posts back to the same page.
A bookmarked URL reproduces the same listing.
Reserve ``@action`` for POST side effects such as creating or deleting rows.

.. code-block:: jinja
   :caption: catalog/pages/catalog/_components/filter_panel/component.djx

   <form method="get" action="{{ submit_url }}" data-filter-form>
     <input name="q" type="search" value="{{ current_filters.q }}"/>
     {% for brand in all_brands %}
       <label>
         <input type="checkbox" name="brand" value="{{ brand }}"
                {% if brand in current_filters.brands %}checked{% endif %}/>
         {{ brand }}
       </label>
     {% endfor %}
     {% component "button" type="submit" text="Apply filters" variant="default" %}
   </form>

Share the snapshot across a layout chain
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Register a resolved value with ``inherit_context=True`` so nested pages receive the same instance through DI.
The ``[category]`` bracket segment becomes a URL kwarg.
The callable reads it through a parameter named ``category`` to match the segment, then resolves it once.
It runs once per request and receives the raw segment.
Descendant callables that ask for ``category`` by name receive the object it returned and never re-query.

.. code-block:: python
   :caption: catalog/pages/catalog/[category]/page.py

   from catalog.models import Category
   from django.http import Http404

   from next import context

   @context("category", inherit_context=True)
   def category(category: str) -> Category:
       try:
           return Category.objects.get(slug=category)
       except Category.DoesNotExist as exc:
           raise Http404 from exc

A descendant page reads the resolved instance back through its parameter name.

.. code-block:: python
   :caption: catalog/pages/catalog/[category]/products/page.py

   from catalog.models import Category, Product

   from next import context

   @context("products")
   def products(category: Category) -> list[Product]:
       return list(Product.objects.filter(category=category))

Verification
------------

Open the listing page with a faceted query string and confirm the response reflects every parameter.

.. code-block:: bash
   :caption: shell

   uv run python manage.py runserver

Visiting ``/catalog/?q=iphone&brand=Acme&brand=Globex&in_stock=1&page=2`` filters by search term, two brands, and stock, on the second page.
The bracket form ``?brand[]=Acme&brand[]=Globex`` and the comma form ``?brand=Acme,Globex`` produce the same listing.

See also
--------

.. seealso::

   :doc:`/content/topics/dependency-injection` for the built-in providers.
   :doc:`/content/howto/reverse-urls` for building query strings from code.
   :doc:`/content/topics/url-reversing` for ``DUrl`` on the path versus ``DQuery`` in the query string.
   :doc:`/content/topics/file-router` for bracket segments that become URL kwargs.
