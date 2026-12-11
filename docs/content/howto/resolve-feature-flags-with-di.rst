.. _howto-resolve-feature-flags-with-di:

Resolve feature flags with DI
=============================

Problem
-------

A model row gates content across many pages and components.
You want each page context, render function, and component to receive the resolved row as a plain parameter instead of querying the database at every call site.

Solution
--------

Write a custom DI marker and provider.
The marker ``DFlag[Flag]`` annotates a parameter.
The provider subclasses ``RegisteredParameterProvider``, looks the flag up through a cache-backed helper, and returns the resolved row.
A :doc:`post_save signal receiver <django:topics/signals>` drops the cached entry on write so the cache and the database never drift apart.

Walkthrough
-----------

Define the marker and the provider
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The marker is a Python 3.12 generic that subclasses ``DDependencyBase``.
The provider claims any parameter whose annotation origin is ``DFlag`` and reads the flag name from the URL kwargs or the template context.

.. code-block:: python
   :caption: flags/deps.py

   import inspect
   from typing import get_args, get_origin

   from next.deps import DDependencyBase, RegisteredParameterProvider, ResolutionContext

   from .cache import get_cached_flag

   class DFlag[T](DDependencyBase[T]):
       """Annotate a parameter with `DFlag[Flag]` to inject the matching `Flag`."""

       __slots__ = ()

   class FlagProvider(RegisteredParameterProvider):
       """Resolve `DFlag[...]` parameters by looking up `flag_name`."""

       def can_handle(self, param: inspect.Parameter, _context: ResolutionContext) -> bool:
           return get_origin(param.annotation) is DFlag

       def static_can_handle(self, param: inspect.Parameter) -> bool | None:
           return get_origin(param.annotation) is DFlag

       def resolve(self, param: inspect.Parameter, context: ResolutionContext) -> object:
           (model_cls,) = get_args(param.annotation)
           name = context.url_kwargs.get("name") or context.context_data.get("flag_name")
           if not name:
               msg = "DFlag requires `name` URL kwarg or `flag_name` template context key"
               raise LookupError(msg)
           return get_cached_flag(str(name)) or model_cls(name=str(name), enabled=False)

``can_handle`` returns ``True`` only for ``DFlag[...]`` subscripts.
``static_can_handle`` decides the parameter from the annotation alone, so the plan claims it at compile time and no other provider is consulted for it per request.
``resolve`` checks two sources.
A page captures the name in the URL through ``context.url_kwargs``.
A component receives it as a template prop through ``context.context_data``.
When the flag does not exist the provider returns a disabled placeholder instead of ``None``.
Guard code then checks ``flag.enabled`` without a three-way branch.

Back the lookup with a cache
~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The provider never touches the model directly.
A read-through helper stores both hits and a missing sentinel, so a repeated lookup for an unknown name never re-queries the database.

.. code-block:: python
   :caption: flags/cache.py

   from django.core.cache import cache

   from .models import Flag

   FLAG_PREFIX = "flags:flag:"
   MISSING_SENTINEL = "__missing__"
   FLAG_CACHE_TTL = 300

   def _key(name: str) -> str:
       return f"{FLAG_PREFIX}{name}"

   def get_cached_flag(name: str) -> Flag | None:
       """Fetch a `Flag` through LocMemCache. Return `None` when absent."""
       key = _key(name)
       cached = cache.get(key)
       if cached == MISSING_SENTINEL:
           return None
       if cached is not None:
           return cached
       try:
           flag = Flag.objects.get(name=name)
       except Flag.DoesNotExist:
           cache.set(key, MISSING_SENTINEL, FLAG_CACHE_TTL)
           return None
       cache.set(key, flag, FLAG_CACHE_TTL)
       return flag

   def invalidate_flag(name: str) -> None:
       """Drop the cached entry for `name` so the next read refetches from DB."""
       cache.delete(_key(name))

Invalidate the cache on write
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A :doc:`Django signal receiver <django:topics/signals>` drops the cached entry whenever a flag row is saved or deleted.
The next ``get_cached_flag`` call refetches from the database.

.. code-block:: python
   :caption: flags/signals.py

   from django.db.models.signals import post_delete, post_save
   from django.dispatch import receiver

   from .cache import invalidate_flag
   from .models import Flag

   @receiver(post_save, sender=Flag)
   def _invalidate_on_save(instance: Flag, **kwargs) -> None:
       """Drop the cached entry so the next read reflects the updated row."""
       invalidate_flag(instance.name)

   @receiver(post_delete, sender=Flag)
   def _invalidate_on_delete(instance: Flag, **kwargs) -> None:
       """Drop the cached entry when the flag is removed from the database."""
       invalidate_flag(instance.name)

``flags.deps`` registers ``FlagProvider`` with the resolver as a side effect of import, and the ``next`` application imports the ``deps.py`` and ``signals.py`` of every installed app outside Django and next.dj once the app registry is ready, see :doc:`/content/ref/settings`.
The receivers therefore need no ``AppConfig.ready`` code, and ``flags/apps.py`` stays the ``AppConfig`` ``startapp`` writes.

Consume the marker in a component
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A composite component with a ``render`` function asks for ``flag: DFlag[Flag]``.
When the flag is off ``render`` returns an empty string, so the gated block collapses with no wrapper markup.

.. code-block:: python
   :caption: flags/pages/_components/feature_guard/component.py

   from django.utils.html import format_html
   from flags.deps import DFlag
   from flags.models import Flag

   _BANNER = (
       '<article data-feature-guard="{name}"'
       ' class="rounded-xl border border-emerald-300 bg-emerald-50 p-4 shadow-sm">'
       '<div class="flex items-center justify-between">'
       '<h3 class="font-semibold text-emerald-900">{label}</h3>'
       '<span class="rounded-full bg-emerald-200 px-2 py-0.5 text-xs'
       ' font-medium text-emerald-900">live</span>'
       "</div>"
       '<p class="mt-1 text-sm text-emerald-800">{description}</p>'
       "</article>"
   )

   def render(flag: DFlag[Flag]) -> str:
       """Return the gated banner when the flag is enabled, otherwise empty."""
       if not flag.enabled:
           return ""
       return format_html(
           _BANNER,
           name=flag.name,
           label=flag.label or flag.name,
           description=flag.description or "No description provided.",
       )

The component module does not start with ``from __future__ import annotations``.
The resolver matches the real annotation ``DFlag[Flag]``.
PEP 563 would string-ify it, and the marker would then match only as far as the resolver can evaluate the string back into the class.

Pass the flag name as a template prop
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Each ``{% component %}`` tag carries a literal ``flag_name``.
The string flows into the component context and the provider reads it from ``context.context_data``.

.. code-block:: jinja
   :caption: flags/pages/demo/template.djx

   {% component "feature_guard" flag_name="beta_checkout" %}
   {% component "feature_guard" flag_name="dark_sidebar" %}
   {% component "feature_guard" flag_name="ai_suggestions" %}

Inside a loop, bind the prop to the iteration variable instead of a literal, for example ``flag_name=flag.name``.
Django evaluates the expression during template rendering.

Verification
------------

Toggle a flag and confirm the next request reflects it without restarting the server.

Seed a flag from the Django shell.

.. code-block:: python
   :caption: shell

   from flags.models import Flag

   Flag.objects.create(name="beta_checkout", label="Beta checkout", enabled=True)

Request the page that renders ``feature_guard``.
The banner appears.
Set ``enabled`` to ``False`` and save.
The ``post_save`` receiver drops the cached entry, the next ``get_cached_flag`` call refetches, and the banner collapses to an empty string.

A second context function that also asks for ``DFlag[Flag]`` triggers the provider again on the same request.
``get_cached_flag`` reads the ``default`` cache, so the lookup is served from the cache rather than the database, as an equal copy of the row rather than the same object.
The framework cache holds the values of ``Depends("name")`` and ``Depends(factory)`` and the ``DObject`` rows, and a custom provider's result is not among them.

See also
--------

.. seealso::

   :doc:`/content/topics/dependency-injection` for markers, providers, and the request-scoped cache.
   :doc:`/content/topics/components` for composite components and the ``render`` function.
   :repo:`feature-flags <tree/main/examples/feature-flags>` for the complete runnable project.
