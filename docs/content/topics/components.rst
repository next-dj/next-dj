.. _topics-components:

Components
==========

A component is a reusable template fragment with optional Python context.
Components live in folders under a configured components root and the framework discovers them by name.

.. contents::
   :local:
   :depth: 2

Overview
--------

Django already has both halves of this feature, and a component is the two of them under one name.
``{% include "_card.html" %}`` maps to ``{% component "card" %}``, which resolves the name against the tree the calling template sits in rather than against a template path.
:meth:`@register.inclusion_tag <django.template.Library.inclusion_tag>` maps to a composite component, where a ``component.py`` next to the template computes the values the markup renders.
What a component adds on top is slots, co-located CSS and JS, and dependency-injected context.

``{% include %}`` and ``inclusion_tag`` keep working in every next.dj template.
A fragment that needs no slots, no co-located CSS or JS, and no injected context stays an ``{% include %}``.
A component pays off once the fragment ships its own assets, takes slots, or needs a name scoped to its page tree.

Components compose freely.
A page template can call a component, a component template can call another component, and a layout can call any component that is in scope.
The :ref:`components-folder-discovery` section below covers how the default ``FileComponentsBackend`` finds them.

Component shapes
----------------

A components root is a page-tree folder named after ``COMPONENTS_DIR``, ``_components`` by default, or a ``DIRS`` root, and the backend recognises the shapes below inside it.

Simple component.
   A single ``.djx`` file placed directly in a components root.
   The file stem is the component name, and no Python module is required.

Composite component.
   A folder in a components root that holds ``component.py``, ``component.djx``, or both.
   The folder name is the component name, and the Python module declares context functions and optional render logic.

.. code-block:: text
   :caption: notes/pages/_components/

   _components/
     button.djx
     card/
       component.djx
     note_card/
       component.djx
       component.py
       component.css
       component.js

In this tree ``button`` is a simple component, ``card`` is a composite component with a template only, and ``note_card`` is a composite component with Python context and co-located assets.
The shapes share the same template syntax and the same call form.
A composite component adds Python when the template needs values that go beyond the surrounding template context.

.. note::

   A ``component.py`` with a module-level string named ``component`` and no ``component.djx`` beside it uses that string as the template body.
   A ``component.py`` with neither a ``render`` function nor a ``component`` string and no ``component.djx`` produces a component that renders nothing.

.. _components-folder-discovery:

Component folder discovery
--------------------------

Components come from the sources below.

Page-tree folders.
   A ``_components`` folder anywhere in a page tree is a components root, and the URL router never turns it into a URL segment.
   Its components are visible from the templates of the folder that holds it and below, see `Component scope`_.

``DIRS`` roots.
   Each ``DIRS`` entry adds an absolute or project-relative root of global components, visible from every template.
   Only the immediate children of the root count, so every component folder or ``.djx`` file sits directly under the ``DIRS`` entry.

Custom backends.
   Further ``COMPONENT_BACKENDS`` entries serve components from any other source, see `Component backends`_.

Every ``COMPONENT_BACKENDS`` entry declares ``COMPONENTS_DIR``, :checkcode:`next.components.E003` reports one that omits it, and only the value of the first entry names the folder.
A page-tree folder belongs to the first backend that claims it, and ``FileComponentsBackend`` claims every folder, so a second ``FileComponentsBackend`` entry contributes its ``DIRS`` roots only.
:ref:`internals-component-folder-discovery` traces how the router walk hands each folder to a backend.

.. code-block:: python
   :caption: config/settings.py, the COMPONENT_BACKENDS key

   from pathlib import Path

   BASE_DIR = Path(__file__).resolve().parent.parent

   NEXT_FRAMEWORK = {
       "COMPONENT_BACKENDS": [
           {
               "BACKEND": "next.components.FileComponentsBackend",
               "DIRS": [str(BASE_DIR / "shared_components")],
               "COMPONENTS_DIR": "_components",
           }
       ]
   }

Component scope
---------------

Components are resolved through a scope tree.
A template only sees components from its own branch of the tree plus any project-level roots in ``DIRS``.
This prevents accidental collisions across apps that happen to use the same name.

The scope rules below apply.

Local scope.
   Components are visible to templates in their own directory and below, scoped by the folder that holds them.

Global scope.
   Components in directories listed under ``DIRS`` are visible from every template, regardless of tree.

Two components with the same name are valid when their scopes differ, for example one in a page tree and one in a ``DIRS`` root, or one at a tree root and one under a route below it.
One name in each of two page trees is valid too, because neither tree is visible from the other.
The resolver rejects a name it cannot decide between two components under one route scope (:checkcode:`next.components.E001`) or one name at the root scope of two ``DIRS`` roots, both visible everywhere (:checkcode:`next.components.E006`).
Both clashes are reported by system checks, covered in the `System checks`_ section below.

Calling a component
-------------------

Use the ``{% component %}`` tag.
The first argument is the component name.
Remaining arguments are ``key=value`` props.

.. code-block:: jinja
   :caption: calling a simple component

   {% component "card" title="Hello" %}

Void form
~~~~~~~~~

The void form has no closing tag and accepts no child markup.
Use the `Block form`_ when the component renders slot content.

.. code-block:: jinja
   :caption: void form

   {% component "button" text="Save" variant="default" %}

Block form
~~~~~~~~~~

Prepend a hash sign to open a block.
Pair it with the matching close tag.

.. code-block:: jinja
   :caption: block form

   {% #component "card" title="Welcome" %}
     {% #slot "content" %}
       <p>Some content inside the card.</p>
     {% /slot %}
   {% /component %}

The block form lets the component template substitute child content through slots.

Free children
~~~~~~~~~~~~~

Child markup placed inside a ``{% #component %}`` block without a wrapping ``{% #slot %}`` reaches the component template under the ``children`` context variable.
The component template renders ``{{ children }}`` to splice the content in.

.. code-block:: jinja
   :caption: free children

   {% #component "card" %}
     <p>Free markup with no slot wrapper.</p>
   {% /component %}

The ``card`` template renders this content wherever it places ``{{ children }}``.

The markup is spliced in as written, exactly like slot content.
Free children are finished HTML by the time the component runs, so escaping them a second time would only print the tags.
The calling template, not the component, decides what happens to a variable inside that markup, so a caller that turns escaping off with ``{% autoescape off %}`` hands the component whatever the block produced.
Values that arrive as props are a separate channel and stay autoescaped, so untrusted text belongs in a prop rather than in the child markup.

.. _components-multiline-tags:

Multiline tags
~~~~~~~~~~~~~~

Both the void form and the block form accept line breaks inside the tag body, which is useful when a component takes many props.
Every template of the ``next.templates.NextTemplates`` engine compiles in a dialect whose lexer lets a block tag of a next.dj library span lines, in the void form and in the ``{% #name %}`` opening form alike, see :ref:`ref-template-tags-backend`.
:ref:`misc-design-philosophy-dialect` records why templates compile in a dialect of their own.

.. note::

   Every other block tag lexes exactly as stock Django lexes it.
   A newline inside ``{% if x %}`` still ends the tag, and a stray ``{%`` inside inline JavaScript or CSS still swallows no more text than it does without next.dj installed.
   Variables and comments are left alone, and a template of another engine lexes as Django lexes it.

.. code-block:: jinja
   :caption: multiline void tag

   {% component "card"
      title="Welcome"
      variant="featured"
      pinned=True %}

.. code-block:: jinja
   :caption: multiline block tag

   {% #component "card"
      title="News"
      variant="featured" %}
     {% #slot "content" %}
       <p>Latest update.</p>
     {% /slot %}
   {% /component %}

Props
-----

Each ``key=value`` prop is compiled as a Django template expression and resolved against the current template context at render time.
A prop value may be one of the following.

Quoted string literal.
   ``title="Hello"`` passes the string ``Hello``.
   Double or single quotes both work.

Number literal.
   ``count=3`` and ``rating=4.5`` pass the integer and float.

Boolean literal.
   ``pinned=True`` and ``pinned=False`` pass the boolean.

Interpolated string.
   A quoted string with ``{{ ... }}`` inside resolves each expression against the surrounding context.
   ``title="Rows ({{ total }})"`` passes ``Rows (3)`` when ``total`` is ``3``, and filters work inside the braces, as in ``{{ name|upper }}``.
   A string that holds one expression and nothing else passes the value as it is, so ``count="{{ notes|length }}"`` is an integer and ``items="{{ notes }}"`` is the list.
   A string that mixes text and expressions is a plain string, and the component autoescapes it like any literal.
   A filter on the string itself, as in ``title="{{ n }}"|upper``, keeps the Django meaning and leaves the braces as text.
   An empty ``{{ }}`` raises ``TemplateSyntaxError`` when the template compiles.

Template expression.
   An unquoted token is resolved against the surrounding context, exactly like ``{{ ... }}``.
   ``title=note.title`` performs the attribute lookup, ``count=notes|length`` applies a filter.
   When the lookup fails the prop resolves to the empty string.

.. code-block:: jinja
   :caption: literal, context lookup and interpolation

   {% component "card" title="Hello" %}
   {% component "card" title=note.title %}
   {% component "card" title="{{ note.title }} ({{ note.pk }})" %}
   {% component "card" pinned=True %}

A quoted string prop is always passed as an unescaped plain string.
The component template autoescapes it through ``{{ prop }}``, so pass ``prop=value|safe`` or an already-safe variable when the component must receive raw HTML.

The names ``defer``, ``timeout``, ``reload``, and ``delay`` are boundary options of the tag and never reach the component as props.
:checkcode:`next.components.W002` reports a ``@component.context`` parameter that carries one of them.

Variable forwarding
~~~~~~~~~~~~~~~~~~~

A component receives every variable that is in scope at the call site.
Inside a ``{% for note in notes %}`` loop the variable ``note`` is forwarded into the component automatically.
Templates rarely need to pass loop variables explicitly.

.. code-block:: jinja
   :caption: implicit forwarding

   {% for note in notes %}
     {% component "note_card" %}
   {% endfor %}

The ``note_card`` template can reference ``{{ note }}`` directly.

Forwarding differs from the Django tags the `Overview`_ maps a component to.
An ``inclusion_tag`` template without ``takes_context`` sees only the dict its function returns, and ``{% include ... only %}`` passes only the variables it names.
The ``{% component %}`` tag has no ``only`` option.
A prop shadows a forwarded variable of the same name inside the component, so a caller hides a call-site value by passing that name as a prop, as in ``note=None``.
A ``load``, ``visible``, or ``manual`` component is isolated by design, because it renders on a later request from its declared props alone, see :doc:`boundaries/loading`.

Slots
-----

A slot is a named area inside a component template that the caller fills with content.
The component template marks the slot location with ``{% set_slot %}``.
The caller fills it with ``{% #slot %}`` inside a ``{% #component %}`` block.

The component template uses the short void form of ``{% set_slot %}`` for a slot with no default, or the block form to declare a fallback body.

.. code-block:: jinja
   :caption: _components/card/component.djx

   <article class="card">
     {% if title %}<h2>{{ title }}</h2>{% endif %}
     {% #set_slot "content" %}<p>Nothing here yet.</p>{% /set_slot %}
   </article>

.. code-block:: jinja
   :caption: filling a slot

   {% #component "card" title="News" %}
     {% #slot "content" %}
       <p>Latest update.</p>
     {% /slot %}
   {% /component %}

A caller-supplied slot replaces the component's ``{% #set_slot %}`` fallback body.
When the caller omits the slot the fallback renders.

Both the void ``{% slot "name" %}`` and the block ``{% #slot %}`` forms are supported on the caller side, mirroring the void and block split shown for ``{% component %}``.
The void caller slot marks the slot explicitly empty and suppresses the ``{% #set_slot %}`` fallback body.
Caller slot content reaches the component scope under the ``slot_<name>`` key.

Conditional and repeated slots
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A slot may sit anywhere inside the ``{% #component %}`` body, not only as its direct child.
A slot under an ``{% if %}`` fills the slot when the branch is taken and leaves it unfilled otherwise, which is how a component shows a fallback body for one audience and caller content for another.

.. code-block:: jinja
   :caption: filling a slot for some callers only

   {% #component "card" title="News" %}
     {% if user.is_staff %}
       {% #slot "actions" %}<button>Edit</button>{% /slot %}
     {% endif %}
   {% /component %}

When the branch is not taken the ``actions`` name stays unfilled and the component's ``{% #set_slot "actions" %}`` fallback body renders.
A slot never contributes to ``children``, wherever in the body it sits.

One slot name written more than once keeps every body and joins them in render order, so a slot repeated per ``{% for %}`` iteration collects the whole list.

.. code-block:: jinja
   :caption: one row per iteration in a single slot

   {% #component "table" %}
     {% for note in notes %}
       {% #slot "rows" %}<tr><td>{{ note.title }}</td></tr>{% /slot %}
     {% endfor %}
   {% /component %}

The component template renders ``{{ slot_rows }}`` once and receives every row.

A ``{% #slot %}`` written in another template and pulled into the body by ``{% include %}`` belongs to no component body, so it renders where it stands and reaches the component as part of ``children``.
Write the slot in the component body to fill a slot.

Component context
-----------------

A ``component.py`` next to ``component.djx`` runs Python code for the component.
Use ``@component.context("key")`` to publish a value under that key for the template to render.

.. code-block:: python
   :caption: _components/note_card/component.py

   from notes.models import Note

   from next import component

   @component.context("preview")
   def preview(note: Note) -> str:
       words = note.body.split()
       return " ".join(words[:12])

   @component.context("href")
   def href(note: Note) -> str:
       return f"/notes/{note.id}/"

The matching template renders the published keys.

.. code-block:: jinja
   :caption: _components/note_card/component.djx

   <a href="{{ href }}">{{ note.title }}</a>
   <p>{{ preview }}</p>

Component context functions take :doc:`DI parameters <dependency-injection>` the same way page context does.
The framework resolves parameters from the surrounding template scope, from URL kwargs, from the request, or from any registered provider.
A context function may be ``async def``, while an async generator is refused at load, see :checkcode:`next.components.E015`.

.. note::

   Registration raises ``ValueError`` for one of the keys reserved for dependency injection, ``request``, ``form``, ``cleaned_data``, ``_cache``, ``_stack``, and ``_context_data``.
   It also raises ``ValueError`` for a duplicate registration of two different functions under the same key, or of two different unkeyed callables, in one ``component.py``.
   Re-registering the same function under the same key replaces the stored entry rather than raising.

Pass ``serialize=True`` and optionally ``serializer=`` to include the return value in ``window.Next.context``.
The behaviour is identical to ``@context`` on a page module, so the value must be JSON-encodable by the active serializer.
See :doc:`assets/js-context` for the serialization options and :ref:`Serialization for the browser <topics-context-serialization>` for the encodability contract.

An unkeyed ``@component.context`` returning a dict serializes each key of that dict separately.
A ``serializer=`` on such an unkeyed callable applies to every key of the returned dict.
A keyed ``@component.context`` serializes its return value under the given key.

An unkeyed callable merges its dict into the component scope, and the names that merge may not take over are covered under :ref:`components-merge-guard`.

A context function runs after the functions of its ``component.py`` that it reads, by a parameter name, through ``Context("key")``, or through a dependency or a factory.
Functions with no reads between them run in declaration order.
:ref:`topics-context-file-order` gives the full rule, which a ``page.py`` follows too.

A keyed function wins over the keyless one for the same name, in the template and in ``window.Next.context``, whichever of them ran first.
A keyed function without ``serialize=True`` therefore leaves that name out of the client context.

Functions that read each other in a circle are :checkcode:`next.components.E018`, and a render of the component raises ``next.components.ComponentContextCycleError`` before any of them runs.

Component access
----------------

A ``component.py`` declares who may see the component with ``component.login_required()`` and ``component.permission_required(perm, *, obj=None)``, where ``obj`` names a prop or a ``@component.context`` value.

.. code-block:: python
   :caption: notes/pages/_components/admin_toolbar/component.py

   from next import component

   component.permission_required("notes.moderate_note")

A declaration binds that component alone, with no ``inherit`` and no ``public()``, and a refused request renders the component as an empty string, with no redirect and no 403.
A component without declarations follows the page or the zone it renders in, see :ref:`topics-permissions-tree`.

Loading and error UI
--------------------

A ``loading.djx`` beside a component makes each call of it a deferred boundary, whose loading UI the response shows first and whose content arrives once its job settles.
An ``error.djx`` beside it makes an error boundary, which renders in place of the component when its render fails, in every render, deferred or not.
``component.defer()`` in the ``component.py`` picks the delivery mode, ``stream`` in the same response, ``inline`` in place on first paint, or ``load``, ``visible``, or ``manual`` on a later request, see :doc:`boundaries/index`.

Co-located assets
-----------------

A component folder can ship its own CSS, JS, and ECMAScript modules.

.. code-block:: text
   :caption: component layout with assets

   _components/note_card/
     component.djx
     component.py
     component.css
     component.js
     component.mjs

The asset collector picks up each asset by stem.
``component.css`` becomes a ``<link>`` emitted by ``{% collect_styles %}``.
``component.js`` becomes a ``<script>`` emitted by ``{% collect_scripts %}``.
``component.mjs`` is emitted as ``<script type="module">``.

The collector emits each asset exactly once per request, even when multiple components reference the same file.
See :doc:`assets/deduplication` for the dedup rules.

.. _components-merge-guard:

The unkeyed context merge guard
-------------------------------

An unkeyed ``@component.context`` merges its dict into the component scope, so the framework guards the names that merge would quietly take over.
An unkeyed callable that returns anything other than a ``dict`` is silently dropped from the template scope, and a custom mapping type has to be converted to a ``dict`` before it is returned.

The render raises ``ComponentContextConflictError``, a ``ValueError`` naming the component, the function, and the keys, when the returned dict carries a prop passed by the ``{% component %}`` tag being rendered, a reserved render key, or any key that starts with ``slot_``.
The reserved render keys are ``children``, ``request``, ``csrf_token``, ``current_template_path``, ``current_page_module_path``, ``current_component_module_path``, ``current_action_anchor``, ``_asset_collector``, and ``_component_props``.
The whole ``slot_`` prefix is reserved, so a returned ``slot_count`` raises even when the component declares no ``count`` slot.
Register the value under an explicit ``@component.context("key")`` instead, which is the deliberate override and is never guarded.

An ordinary page context key that reaches the component through the surrounding scope stays outside the guard, so an unkeyed dict may still shadow it for the component body.

Every render path that has a call site publishes its prop names, so the guard knows them, while a bare ``render_component`` guards the reserved keys alone.
The same component code therefore raises under ``{% component "note_card" preview=text %}`` and merges quietly under ``{% component "note_card" %}``.
This failure leaves the render rather than degrading to an empty string, so ``STRICT_LOADING`` and ``DEBUG`` do not change it.
A keyless callable whose returned dict literal names a prop the component declares is :checkcode:`next.components.W004`.

Module loading
--------------

By default the framework imports every ``component.py`` from each ``DIRS`` root during component backend setup.
``import_component_modules`` imports every ``component.py`` the backend has registered by the time it runs, both the ``DIRS`` roots and the page-tree folders the router walk claimed, and returns the paths it imported.
The bulk import runs the side effects of ``@component.context`` so they are visible from the first request.
A ``component.py`` may also register a form action by importing ``action`` from ``next.forms`` and applying ``@action``, which the same import makes visible.
See :doc:`/content/topics/forms/actions` for the action decorator.

A page-tree ``component.py`` is imported when the URL router registers its folder, so it is available regardless of ``LAZY_COMPONENT_MODULES``.
Every path reads the module through one loader, so a ``component.py`` runs once whichever of them reaches it first, and a later render reuses that module.

A ``component.py`` whose body raises while it imports closes the component.
The loader logs the traceback and holds the exception under that file path.
The component then renders as an empty string, because the access declarations after the failing line never ran and the component would otherwise render without them.

Under ``next.conf.fail_loudly`` the render raises ``ComponentModuleImportError`` with the import failure as ``__cause__``.
The held error is what :checkcode:`next.components.E013` reports, so a broken module that nobody noticed in a rendered page is still named by ``manage.py check``.

The ``LAZY_COMPONENT_MODULES`` flag gates the ``DIRS`` bulk import only.
When the flag is set the framework skips that step and imports a ``component.py`` on first resolve instead.
A composite component whose template body lives in the module-level ``component`` string is still imported during discovery, because discovery reads that attribute.
See :ref:`ref-settings` for the exact behaviour.

.. code-block:: python
   :caption: config/settings.py, the LAZY_COMPONENT_MODULES key

   NEXT_FRAMEWORK = {
       "LAZY_COMPONENT_MODULES": True,
   }

.. _components-render-function:

The render function
-------------------

A composite component can define a ``render`` function in ``component.py`` that returns the component body as a string in place of the template.
The function receives DI-resolved parameters drawn from the surrounding template scope, including props and page context variables.
Return an empty string to render nothing, which turns the component into a server side gate.

A ``render`` function takes over completely.
The component template and the ``@component.context`` callables do not run for that component.
The function may return a string or an :class:`~django.http.HttpResponse`.
When it returns an :class:`~django.http.HttpResponse`, the body is decoded as UTF-8 regardless of the response's ``Content-Type`` charset and spliced into the page.
The response status code and headers are not propagated.
Any other return value is coerced through ``str()`` before splicing.

When ``component.py`` defines no ``render`` function, the component renders its template and runs every ``@component.context`` callable as usual.

.. code-block:: python
   :caption: _components/feature_guard/component.py

   def render(flag_enabled: bool = False) -> str:
       if not flag_enabled:
           return ""
       return "<div class='feature'>New feature</div>"

Invoke the guard from a page template and forward the flag from the surrounding context.

.. code-block:: jinja
   :caption: notes/pages/template.djx

   {% component "feature_guard" flag_enabled=flags.new_ui %}

See ``examples/feature-flags`` for a feature guard built this way.

Hot reload
----------

The development server reloads when a ``component.py`` changes inside a watched component folder.
The watched folders are the ``DIRS`` roots configured on a backend and the page-tree component folders the URL router walks.
Template-only edits to ``.djx`` files trigger no reload and are instead picked up on the next request, because the template cache revalidates its entries under ``DEBUG``.
With ``DEBUG`` off neither mechanism applies and an edited ``.djx`` waits for a restart, which :doc:`/content/deployment/settings` covers.
:doc:`/content/internals/component-pipeline` covers the caches behind name lookup and template reuse.

.. _components-backends:

Component backends
------------------

``COMPONENT_BACKENDS`` lists the sources the framework asks for components, in consultation order, and the first backend that answers a name keeps it.
A backend answers with ``ComponentInfo`` records and never renders, because ``ComponentsManager`` owns the render pipeline for every backend.
:doc:`/content/howto/write-a-component-backend` covers the entry shape, the required methods, the optional hooks, and a worked backend.

Lifecycle signals
-----------------

The framework emits the signals below during the component lifecycle.

.. list-table::
   :header-rows: 1
   :widths: 28 28 44

   * - Name
     - Sender
     - Keyword arguments
   * - ``component_registered``
     - ``ComponentRegistry``
     - ``info``
   * - ``components_registered``
     - ``ComponentRegistry``
     - ``infos``
   * - ``component_backend_loaded``
     - The component backend class
     - ``config``, ``instance``
   * - ``component_rendered``
     - ``ComponentsManager``
     - ``info``, ``template_path``

See :doc:`/content/ref/signals` for the full signal catalog.

System checks
-------------

The components subsystem contributes system checks, and :doc:`/content/ref/system-checks` lists the condition behind each ``next.components`` code.
Run them with ``uv run python manage.py check``.

Common patterns
---------------

- Wrap arbitrary child markup with a block component that has a single ``content`` slot, as in cards, alerts, and dialogs.
- Add a ``component.py`` when the template needs values computed from the surrounding context, see :doc:`/content/howto/build-a-composite-component`.
- Ship a folder of reusable components under a ``DIRS`` root for a shared UI kit, see :doc:`multi-project` and :doc:`/content/misc/examples`.

.. _components-comparison:

Compared with other Django component libraries
----------------------------------------------

django-components, django-cotton, and slippers add components to any Django project, and none of them asks the project to adopt a file router.

.. list-table::
   :header-rows: 1
   :widths: 20 40 40

   * - Library
     - Where it fits better
     - What next.dj components add
   * - django-components
     - A component is a Python class registered by name, with its template, CSS, and JS declared on the class.
       The page receives only the CSS and JS of the components it renders, in a project that keeps its URLconf and views.
     - A component is a folder with no class to write, and its names are scoped to the page tree it sits in.
   * - django-cotton
     - Components are templates in a ``cotton`` folder called with HTML-like tags such as ``<c-card>``, which reads well in markup-heavy templates and needs no Python.
     - Co-located CSS and JS that reach the page only when the component renders, and Python context when the markup needs it.
   * - slippers
     - Components are templates registered in a ``components.yaml`` file and called with block tags such as ``{% #card %}``, the syntax the next.dj block form follows.
     - Co-located CSS and JS, Python context, and discovery by folder instead of a registry file.

Loading only the assets of rendered components is something next.dj shares with django-components rather than something it alone offers.
What next.dj adds is the coupling to the page, where a component takes :doc:`DI parameters <dependency-injection>`, declares its own access, and becomes a deferred or error boundary through a ``loading.djx`` or ``error.djx`` beside it.
A project that wants components without the next.dj file router fits one of the libraries above better.

See also
--------

.. seealso::

   :doc:`context` for the difference between page and component context.
   :doc:`file-router` for the URL router walk that registers app page-tree component folders.
   :doc:`assets/index` for the asset collector that emits component CSS and JS.
   :doc:`/content/howto/build-a-composite-component` for a recipe.
   :doc:`/content/howto/write-a-component-backend` for serving components from a source of your own.
   :doc:`/content/internals/component-pipeline` for the discovery and render pipeline.
   :doc:`/content/ref/components` for the public API.
   :doc:`/content/ref/template-tags` for the ``{% component %}`` tag reference.
