.. _ref-template-tags:

Template tags
=============

Module summary
--------------

The framework template backend, ``next.templates.NextTemplates``, adds every tag library of ``next.templatetags`` to the ``builtins`` of its engine.
Templates compiled on that engine therefore use the tags without an explicit ``{% load %}`` statement, see :ref:`ref-template-tags-backend`.
Each library of ``next.templatetags`` registers its tags and parses their syntax, and the node a tag compiles to lives with the area that owns it, the component tags in ``next.components.tags`` and the page boundary tags in ``next.pages.nodes``.

Forms
-----

.. describe:: {% form "<name>" attr="value" ... %}...{% endform %}

   Renders a form bound to a registered action.
   The first argument is the action name, a quoted string or a context variable that resolves to a string.
   Injects the ``csrfmiddlewaretoken`` CSRF field unless the page defers its token, see :doc:`/content/security/csrf-and-forms`.
   It always injects the ``_next_form_origin`` field, which carries the URL of the rendering page, query string included.
   The query string rides along so a redirect back to the origin lands on the same filtered, searched, or paginated view the visitor submitted from.
   It injects the ``_next_form_key`` field with the value of ``key=`` when the tag has the argument.
   It injects the ``_next_form_record`` field for a ``ModelForm`` or a model formset, with the UID of the action, a colon, and the value of ``data-next-record``, or nothing after the colon when the opening tag has no such attribute.
   It injects the ``_next_form_number`` field with a random number, so the server runs the action once for this rendering, see :ref:`topics-forms-actions-repeats`.
   The number is empty on a page whose CSRF token is deferred and on a page the browser may show again for an age of its ``cache``, where the client runtime fills it, see :ref:`topics-caching-forms`.
   It is left out for an action declared ``repeatable`` and for a ``target`` other than ``_self``, see :ref:`topics-forms-templates-target`.
   A step of a ``FormWizard`` carries the ``_next_form_pass`` field in its place, see :ref:`topics-forms-wizard-passes`.
   The block body has access to the bound or unbound form through ``{{ form }}``.

   Optional ``attr="value"`` arguments after the action name render as HTML attributes on the ``<form>`` element, for example ``{% form "upload_form" class="stack" %}``.
   Attribute values are escaped, and an unquoted value resolves as a context variable.
   A quoted value with ``{{ ... }}`` inside resolves each expression against the context, as in ``class="card {{ variant }}"``.

   The opening tag emits its attributes in a fixed order.

   .. list-table::
      :widths: 100

      * - ``action`` with the dispatch URL.
      * - ``method="post"``.
      * - ``data-next-action`` with the action UID when the registry meta is available.
      * - ``data-next-record`` with a digest of the record for a ``ModelForm`` bound to a saved instance, or for an inline formset of a saved parent.
      * - ``data-next-transport`` for an action that opts in to the WebSocket.
      * - The ``data-next-*`` attributes compiled from the partial params.
      * - ``enctype="multipart/form-data"`` when the form is multipart.
      * - The attributes passed to the tag.

   The ``enctype`` attribute is automatic for any form whose widgets need multipart encoding, so a file-upload form needs no extra argument.
   An explicit ``enctype="..."`` argument on the tag suppresses the automatic value and renders in the user-attribute position, for example ``{% form "upload_form" enctype="text/plain" %}``.

   The HTTP method is always ``post``.
   The tag owns the ``action`` and ``method`` attributes plus every attribute starting with ``data-next-``, and passing any of them raises ``TemplateSyntaxError`` at parse time.
   ``data-next-*`` is the single framework namespace in rendered markup.

   The ``validate``, ``debounce``, ``zone``, and ``key`` params compile to ``data-next-*`` attributes, the authored seam for partial behaviour.
   Each param maps to the attribute of the same name except ``zone``, which compiles to ``data-next-target``.
   ``trigger=`` raises ``TemplateSyntaxError`` at parse time, since the tag posts an action and a trigger sends a ``GET`` filter, see :ref:`topics-partial-rendering-filter`.
   ``key`` distinguishes one instance of a repeated form, rendered in a loop, so a partial morph lands on the submitted instance rather than the first, and a render after a refusal shows its values and errors in that instance alone.
   See :doc:`/content/topics/partial-rendering/scenarios`.

   Captured URL parameters travel inside the origin path.
   The dispatcher recovers them by resolving ``_next_form_origin`` against the URLconf.

   The tag requires ``request`` in the template context for the CSRF token.
   It also uses ``current_page_module_path`` when present to scope the action lookup to the origin page, which is how the file router renders it.
   Inside a component's own template body ``current_component_module_path`` takes precedence, so a component-anchored action resolves before the page anchor.
   Neither context value is strictly required.
   When both are absent the action lookup falls back to the name index.

.. describe:: {% action_url "<name>" %}

   Returns the dispatch endpoint URL for a registered action.
   The first argument is the action name, a quoted string or a context variable that resolves to a string.
   The lookup uses the same anchor scoping as ``{% form %}``.
   A match for the component anchor wins over the page anchor, and either wins over a shared one.

   As a ``simple_tag`` it supports assignment, ``{% action_url "delete_note" as delete_url %}``.

   Use it for hand-written forms and client-side requests that post outside the ``{% form %}`` tag.
   Such a request supplies the CSRF token and the hidden ``_next_form_origin`` field itself, see the manual-form notes in :doc:`/content/topics/forms/templates`.

   An unknown name raises ``FormActionNotFoundError`` at render time, with the closest registered names in the message.
   ``manage.py check`` reports a ``{% form %}`` whose literal name no registered action answers as :checkcode:`next.forms.E027`, so the typo surfaces before a request does.
   An argument that resolves to an empty string raises ``FormActionNotFoundError`` with a hint to quote the literal name, since an unquoted name is read as a template variable.

Components
----------

.. describe:: {% component "<name>" key="value" ... %}

   Void form.
   Renders a component by name with the given props.
   Each prop compiles into a template expression, so quoted strings, numbers, dotted lookups, and filter chains all resolve against the surrounding context.

   ``defer=`` and ``timeout=`` are boundary options of the call, never props, and take literals only, so a template variable there raises ``TemplateSyntaxError`` at parse time.
   ``defer=`` names the delivery mode of this call, ``stream``, ``load``, ``visible``, ``manual``, or ``inline``, over the mode the ``component.py`` declares, and ``timeout=`` bounds its job, as a number of seconds or a ``"2s"`` or ``"500ms"`` literal of at most one day.
   ``reload=`` and ``delay=`` are reserved names, options of ``{% zone %}`` only, and a call that writes either raises ``TemplateSyntaxError`` at parse time.
   A value outside its shape raises ``TemplateSyntaxError`` at parse time, see :doc:`/content/topics/boundaries/loading`.

.. describe:: {% #component "<name>" %}...{% /component %}

   Block form.
   Renders a component and substitutes child content through slots.

.. describe:: {% slot "<name>" %}

   Void form.
   Fills a named slot from the caller inside a ``{% #component %}`` block.

.. describe:: {% #slot "<name>" %}...{% /slot %}

   Block form.
   Fills a named slot with body content from the caller inside a ``{% #component %}`` block.

.. describe:: {% set_slot "<name>" %}

   Void form.
   Marks a slot location inside a component template, with no default body.

.. describe:: {% #set_slot "<name>" %}...{% /set_slot %}

   Block form.
   Marks a slot location inside a component template, with a fallback body used when the caller omits the slot.

Where a caller slot may sit
~~~~~~~~~~~~~~~~~~~~~~~~~~~

A caller slot fills the component whose ``{% #component %}`` body it is written in.
It may sit anywhere in that body, directly or inside ``{% if %}``, ``{% for %}``, or any other block tag, and the framework records which slots a body holds when it compiles the body.
Wherever the slot sits, its content fills the named slot and never reaches ``children``.

A slot the render never reaches, such as one under an ``{% if %}`` branch that is not taken, leaves its name unfilled, so the component's ``{% #set_slot %}`` fallback body renders.
One name written more than once, such as a slot repeated per ``{% for %}`` iteration, keeps every body and joins them in render order.

A ``{% #slot %}`` compiled into some other template, reached through ``{% include %}`` or an overridden ``{% block %}``, belongs to no component body.
It renders its content where it stands, which inside a ``{% #component %}`` body means as part of ``children``.
Put the slot in the component body itself to fill a slot.

Resolution misses
~~~~~~~~~~~~~~~~~

The outcome of a ``{% component %}`` name that does not resolve is selected by ``NEXT_FRAMEWORK["STRICT_LOADING"]`` and ``settings.DEBUG``.

With ``STRICT_LOADING`` the tag raises ``TemplateSyntaxError`` at render time, so a typo fails the page rather than being silently dropped.
The message reads ``component 'card' not found from <path>, did you mean 'cards'?``, with the hint present when a close match exists among the component names visible to the rendering template.
A template rendered without a ``current_template_path`` context value has no discovery scope to search.
The strict message says so instead, ``component 'card' cannot be resolved because the template context has no current_template_path``.

With ``DEBUG`` and without ``STRICT_LOADING`` the miss renders as a visible HTML comment in place of the component, ``<!-- next: component 'card' not found (not-found), did you mean 'cards'? -->``.
The missing discovery scope renders as ``<!-- next: component 'card' skipped, no current_template_path in context (no-discovery-path) -->``.
The page keeps rendering while the gap stays visible in the markup.

With both off, the production default, the tag renders an empty string and logs a warning.

``manage.py check`` reports a ``{% component %}`` in a page, layout, or component template whose name no component answers as :checkcode:`next.components.E016`, whatever the two settings say.
The name is looked up from the template that holds the tag, as a render looks it up.
The production path never runs the did-you-mean machinery.

This is deliberately softer than the page-load contract described in :doc:`pages`.
A broken ``page.py`` fails the whole request because the page is the unit of response.
One missed component inside an otherwise healthy page degrades to a comment in development instead of taking the page down.

Multiline tag bodies
~~~~~~~~~~~~~~~~~~~~

A framework block tag may carry its arguments over several lines in a template of the ``next.templates.NextTemplates`` engine, which keeps block components and slots readable when the argument list is long.
Which tags span lines and which templates compile in that dialect is described under :ref:`ref-template-tags-backend`.
The closing forms ``{% /component %}``, ``{% endform %}``, and ``{% endzone %}`` stay single-line, which costs nothing because none of them takes an argument.

Asset pipeline
--------------

.. describe:: {% collect_styles %}

   Marks the placeholder slot where collected CSS link tags are injected.
   Takes no arguments.

.. describe:: {% collect_scripts %}

   Marks the placeholder slot where collected JS and module tags are injected.
   Takes no arguments.

.. describe:: {% collect_head %}

   Marks where the head scripts of ``scripts.py`` go, the ones the page may run at once.
   Takes no arguments.
   Without the tag the scripts are placed right before ``</head>``, see :doc:`/content/topics/scripts/declaring`.

.. describe:: {% use_style "<reference>" %}

   Registers a CSS asset on the active collector.
   The reference is a Django staticfiles name or a finished URL, see :doc:`/content/topics/assets/name-resolution`.
   A context variable may hold it as a string or a lazy string, and any other value registers nothing.
   The asset is prepended so shared dependencies load before co-located styles.
   The tag takes no ``kind`` argument and always registers a ``css`` asset, so an asset of another kind goes through ``{% use_script %}`` with an explicit ``kind``.

.. describe:: {% use_script "<reference>" [kind="<kind>"] %}

   Registers an asset on the active collector.
   The reference is read the same way as in ``use_style``, and the asset is prepended the same way.
   The ``kind`` argument defaults to ``js`` and accepts any registered kind, which decides both the slot and the renderer.
   The extension of the reference plays no part in it, so ``{% use_script "site/app.mjs" %}`` registers a ``js`` asset until the call names ``kind="module"``.
   An unregistered kind raises ``KeyError`` out of the render.

.. describe:: {% use_module "<reference>" %}

   Shorthand for ``{% use_script "<reference>" kind="module" %}``.
   The asset renders as a ``<script type="module">`` tag.
   Has no block form.

.. describe:: {% asset "<reference>" [version="<value>"] [as <var>] %}

   Returns the public URL of one reference as a string, for a raw ``href`` or ``src`` attribute.
   The reference is resolved like a registration tag argument and then passes the backend ``asset_url`` hook for the current request.
   The tag registers nothing on the collector, so it works in a render that carries none.
   The returned URL is HTML escaped like any other template output, so an ampersand joining two query parameters renders as ``&amp;``.

   ``version`` sets a ``v`` query parameter on that one URL and overrides ``NEXT_FRAMEWORK["ASSET_VERSION"]``, and ``version=""`` renders the URL with no version while the project value is set.
   The ``as`` form binds the URL to a template variable instead of rendering it.
   It is the recommended spelling in next.dj templates, while Django's ``{% static %}`` stays valid and is preferable where the value must be identical for every request, such as inside a ``{% cache %}`` fragment.

.. describe:: {% #use_style %}...{% /use_style %}

   Inline CSS block.
   The body is rendered with the template context and deduplicated by content.
   The block form takes no ``kind`` argument and is fixed to ``css``.

.. describe:: {% #use_script %}...{% /use_script %}

   Inline JS block.
   The body is rendered with the template context and deduplicated by content.
   The block form takes no ``kind`` argument and is fixed to ``js``.

Partial rendering
-----------------

.. describe:: {% zone "<name>" tag="<element>" poll=<interval> close=<result> reload="<mode>" delay="<duration>" <attribute>="<value>" %}...{% endzone %}

   Marks a named slice of a page template the server can re-render on its own.
   A zone always renders inline, and a part of the page that loads later is a component with a ``loading.djx`` instead.
   The first argument is the quoted zone name, an ASCII slug that must be unique across the composed template, the layout chain plus the page body.
   On a full page render the body is wrapped in ``<div data-next-zone="<name>">`` so the client can address it, and a partial request re-renders only the body.

   ``tag="<element>"`` names the wrapper element, defaulting to ``div``.
   Use it where a ``<div>`` is invalid, for example ``tag="ul"`` inside a list or ``tag="tbody"`` inside a table.
   The wrapper carries ``data-next-zone`` whatever the tag.

   Any other ``key="value"`` pair whose key is an HTML global attribute, such as ``class``, ``id``, ``style``, or ``role``, or an ``aria-*`` or ``data-*`` attribute, is written on the wrapper after the framework's own attributes, escaped, on a full page render and a zone render alike.
   The hand-written ``data-next-*`` attributes of :doc:`/content/ref/client`, ``data-next-nav``, ``data-next-toasts``, ``data-next-current``, ``data-next-match``, ``data-next-router``, ``data-next-prefetch``, ``data-next-press``, ``data-next-persist``, ``data-next-scroll``, ``data-next-scroll-region``, and ``data-next-focus``, are written the same way, so a zone can be a navigation container or the toast tray, and so is ``data-next-reserve``, described with ``reload=`` below.
   Any other ``data-next-*`` key is reserved for the runtime, and any other key is an unknown option, both raising ``TemplateSyntaxError`` at parse time.

   ``poll=<interval>`` re-GETs the body on the interval, a number of seconds or a string with the unit ``s`` or ``ms``, such as ``poll=5``, ``"5s"``, or ``"1500ms"``, from one second up to one day.
   A constant raises ``TemplateSyntaxError`` at parse time when it is a string without a unit, malformed, or out of bounds.
   An unquoted duration with a unit, such as ``poll=5s``, raises ``TemplateSyntaxError`` at parse time as well.
   A variable or a filter chain, such as ``poll=job.poll_interval``, resolves on every render of the zone, and ``None``, ``""``, or a missing variable leaves the zone unpolled.
   A resolved value outside the grammar or the bounds raises ``TemplateSyntaxError`` under ``DEBUG`` or ``STRICT_LOADING`` and otherwise renders the zone unpolled with a logged warning, see :doc:`/content/topics/partial-rendering/zones`.

   ``close=<result>`` accepts the layer that holds the zone once the zone renders with a result.
   It takes a literal, a variable, or a filter chain, such as ``close=job.summary``, and every render of the zone resolves it before the body.
   ``None``, ``""``, ``False``, and a missing variable write nothing, and any other result, ``0`` included, writes ``data-next-close`` on the wrapper with the result written by the ``JSON_SERIALIZER``, see :doc:`serializers`.
   The runtime accepts the layer whose dialog holds the wrapper with the parsed result once an answer adds the attribute to an open layer, while a layer body that arrives with it and a wrapper outside every layer close nothing.
   A result the serializer cannot encode raises ``TemplateSyntaxError`` under ``DEBUG`` or ``STRICT_LOADING`` and otherwise renders the wrapper without the attribute with a logged warning, see :ref:`topics-partial-rendering-layers-close-from-state`.
   The error UI of a boundary around the zone never carries the attribute.

   ``reload="keep"``, the default, keeps the current content on screen while a request reloads the zone.
   ``reload="loading"`` writes ``data-next-reload="loading"`` and shows loading content once the request outlasts ``delay=``, the zone's ``loading.<zone>.djx`` when the template beside it has one and the ``loading.djx`` of every component boundary inside.
   ``delay="<duration>"`` reads a quoted ``"300ms"`` or ``"1s"`` literal, defaults to 150 milliseconds, is written as ``data-next-delay`` in milliseconds when it differs from the default, and applies to ``reload="loading"`` only.
   A batch that ``{% more %}`` adds to the zone shows no loading content, so the rows already on the page stay while it loads.
   The loading content holds the measured height of what it replaces as ``min-height``, and ``data-next-reserve="off"`` lets it shrink instead.
   Any other ``reload`` value, a malformed duration, a ``delay=`` without ``reload="loading"``, or a ``data-next-reserve`` other than ``"off"`` raises ``TemplateSyntaxError`` at parse time.

   An option without ``=`` and an unknown option key also raise ``TemplateSyntaxError`` at parse time, so a typo fails the compile rather than being silently dropped.
   The name and every option value other than ``poll=`` and ``close=`` are quoted literals, so an unquoted bit raises rather than standing in for the variable it names.

.. describe:: {% more zone="<zone>" next=<expr> %}...{% empty %}...{% endmore %}

   Renders the sentinel of an infinite list as the zone ``<zone>-more``, holding a real link to the batch ``next=`` names in the query string of the request.
   ``next=`` takes the ``Window`` a pager returns, as in ``{% more zone="feed" next=rows %}``, and the tag reads the token of the next batch and the query parameter off it.
   It also takes a raw token, a page number from 1 or a base64url slug, written under ``param=``, and ``None`` for the end of the list.
   With ``previous=<expr>`` in place of ``next=`` the tag renders the zone ``<zone>-less`` with a link to the batch before the list, for a tag placed above it.
   On the end of the list the zone holds the ``{% empty %}`` branch instead.
   On the first window a ``previous=`` tag also holds, after its ``{% empty %}`` branch, a link to the first window with the ``hidden`` attribute, which the runtime shows once ``prune=`` drops the first rows.
   ``zone=`` names the list zone, and ``mode=``, ``merge=``, ``margin=``, and ``param=`` tune the link, see :ref:`topics-partial-rendering-reference-more` for the options, their defaults, and the pagers.
   ``prune=<rows>`` drops whole batches from the top of a long list and ``url="replace"`` or ``url="push"`` writes ``?<param>=<token>&_restore=<param>`` into the address of the page after each batch, both on a ``next=`` tag only.
   ``prune=`` needs a ``Window``, so with a raw token the tag raises ``TemplateSyntaxError`` at render under ``DEBUG`` or ``STRICT_LOADING`` and renders without pruning otherwise.
   :checkcode:`next.partial.E018` reports ``prune=`` or ``url=`` on a page whose context callables take no ``Annotated[Paging, <pager>]``.
   An unknown option, a missing ``zone=``, or both or neither of ``next=`` and ``previous=`` raise ``TemplateSyntaxError`` at parse time.

.. describe:: {{ page_obj|next_page }}

   Returns the number of the page after a Django :class:`~django.core.paginator.Page`, and ``None`` on the last page or for any other value.
   It adapts a list paged by a Django :class:`~django.core.paginator.Paginator` to the raw-token form of ``next=``.

.. describe:: {{ page_obj|previous_page }}

   Returns the number of the page before a Django :class:`~django.core.paginator.Page`, and ``None`` on page 1 or for any other value.

A zone belongs to a page or layout, not a component, ``{% more %}`` included, and may not sit inside a ``{% for %}``, an ``{% if %}``, or a ``{% has_perm %}``, since a standalone render cannot repeat the decision, and a zone inside a ``{% has_perm %}`` is :checkcode:`next.partial.E011`, refused to a partial request.
A zone directly inside a ``{% with %}`` draws the :checkcode:`next.partial.W001` warning because the bindings are invisible to a standalone zone render.
The :doc:`zone placement checks </content/ref/system-checks>` enforce each rule at ``manage.py check`` time.

Permissions
-----------

.. describe:: {% has_perm "<app_label.codename>" [<obj>] %}...{% else %}...{% endhas_perm %}

   Renders its body for a user who holds the permission and the optional ``else`` branch for everyone else.
   The user is read off the request of the render, the full page, component, and zone renders alike, and the ``user`` context variable stands in when no request is bound.
   With an object the tag asks ``user.has_perm(perm, obj)``, and an object that resolves to ``None`` or to nothing renders the ``else`` branch without asking.
   Without an object it asks ``user.has_perm(perm)``, the model-level question, which model permissions answer as well as registered predicates.
   The permission is a quoted name or a variable, and one that resolves to nothing or to an empty string renders the ``else`` branch.
   Any argument count other than one or two raises ``TemplateSyntaxError`` at parse time.
   A literal name nothing grants is :checkcode:`next.permissions.W001` whenever ``django.contrib.auth`` is installed, with or without access declarations.
   A ``{% zone %}`` inside the block, or in the body of a component whose template reaches the tag, is :checkcode:`next.partial.E011`, and a partial request for such a zone is refused as an unknown zone for every user, so the tag belongs inside the zone, see :ref:`topics-permissions-zones`.
   A template that runs ``{% load rules %}`` gets django-rules' own ``has_perm`` tag in its place, see :doc:`/content/topics/permissions`.

Layouts
-------

.. describe:: {% template %}

   Void form.
   Marks the hole inside a ``layout.djx`` where the wrapped content is composed, the page body or an inner composed layout.
   Takes no arguments, and an argument raises ``TemplateSyntaxError`` at parse time.

.. describe:: {% #template %}...{% /template %}

   Block form.
   Marks the same hole and carries a fallback body, rendered only where composition never reached, such as a layout rendered outside its chain.
   Takes no arguments either, and an argument raises ``TemplateSyntaxError`` at parse time.

.. describe:: {% layout root %}

   Marks the layout as the root of its chain.
   Renders nothing.
   Composition stops at this layout, so no ancestor ``layout.djx``, no layout above the page tree root, and no layout of a later ``DIRS`` root wraps the page.
   The single argument is the word ``root``, and any other argument or none raises ``TemplateSyntaxError`` at parse time.
   Only ``{% load %}`` tags, ``{% comment %}`` blocks, ``{# #}`` comments, ASCII whitespace, and a leading byte order mark may stand before it, and a marker elsewhere or a second marker is :checkcode:`next.pages.E042` and has no effect.
   The tag works in ``layout.djx`` alone, and in a ``template.djx`` or a component template it does nothing and draws :checkcode:`next.pages.W022`.
   See :ref:`topics-layouts-root`.

Composition fills the first placeholder a layout carries and leaves any later one as a real node that renders its own fallback body.
Django's own lexer finds them, so a placeholder written inside ``{% verbatim %}`` or ``{% comment %}`` is text rather than a hole and neither composition nor the checks count it.
A ``layout.djx`` carrying no placeholder reports :checkcode:`next.pages.W001` during ``manage.py check`` and one carrying several reports :checkcode:`next.pages.W005`.
Nested layouts each carry their own placeholder and compose from innermost to outermost.

Metadata
--------

.. describe:: {% metadata %}

   Renders the head tags of the page being rendered, one per line in the order the key-to-tag table of :doc:`pages` lists.
   The values come from the fold of the settings tier and every ``metadata`` dict or ``@page.metadata`` callable along the ancestor chain of the page, and the first read of the tag is what runs the callables.
   Takes no arguments, and an argument raises ``TemplateSyntaxError`` at parse time.
   A template rendered outside a page render, such as an error page or a plain Django view, renders the empty string.
   A page that declares metadata while nothing its composition renders carries the tag, the layouts, the components they reach, and the templates they include by a literal name, is reported as :checkcode:`next.pages.W007`.
   See :doc:`/content/topics/seo/metadata` for the declaration forms.

.. describe:: {% breadcrumbs %}
              {% breadcrumbs as <name> %}

   Renders the breadcrumb trail of the page as ``<nav aria-label="Breadcrumb"><ol>...</ol></nav>``, one ``<li>`` per crumb, a link where the crumb has a URL, ``aria-current="page" data-next-current="page"`` on the current one, and ``data-next-current="ancestor"`` on each ancestor link but a home path.
   The ``as`` form binds the tuple of ``Breadcrumb`` values, each with ``label``, ``url``, ``current``, and ``ancestor``, and renders nothing.
   The trail reuses the resolve ``{% metadata %}`` ran for the same render, and a render without crumbs renders nothing.
   Any other argument raises ``TemplateSyntaxError`` at parse time.
   See :doc:`/content/topics/seo/breadcrumbs`.

Scripts and consent
-------------------

.. describe:: {% script "<name>" %}

   Runs the script ``name`` of the tree's ``scripts.py`` on this page, for a script declared with ``auto=False``.
   A context variable may hold the name as a string or a lazy string.
   Renders nothing where it stands, and a name the tree does not declare logs one warning per page.

.. describe:: {% #consented "<category>" %}...{% else %}...{% /consented %}

   Renders its body for a visitor who granted ``category`` and the optional ``else`` branch for everyone else.
   When the server renders consent it renders one branch, and when the runtime decides it writes the body inert in ``<template data-next-consented="<category>">`` followed by the ``else`` branch and an end marker, and the runtime swaps them once the category is granted.
   The scripts that body registers then wait in ``$scripts`` for the category, while its stylesheets join the page.
   The category is one argument, a literal or a variable, and any other count raises ``TemplateSyntaxError``.
   A block that reaches a page only through a patch is revealed on a page that loaded with the consent state, which setting ``CONSENT`` guarantees, see :doc:`/content/topics/scripts/consent`.

Page boundaries
---------------

Composition writes internal tags, among them ``{% next:boundary %}`` and ``{% next:failed %}``, at the slot of a directory that holds a ``loading.djx`` or an ``error.djx``.
It writes ``{% next:slot %}`` around what a layout wraps while the client router is on, and ``{% next:body %}`` in place of the body a page ``render()`` returns.
The internal tags install as builtins under a ``next:`` name, so no page template loads or spells them.
They compile to ``PageBoundaryNode``, ``LayoutSlotNode``, ``BodyNode``, ``FailedNode``, and ``EndNode`` of ``next.pages.nodes``.
See :doc:`/content/topics/boundaries/loading`.

.. _ref-template-tags-backend:

Template backend
----------------

.. autoclass:: next.templates.NextTemplates

A project names ``next.templates.NextTemplates`` as the ``BACKEND`` of a ``TEMPLATES`` entry, and ``manage.py check`` reports :checkcode:`next.apps.E005` when no entry does.
The backend wraps the ``OPTIONS`` of the entry, so every option of ``DjangoTemplates`` keeps its meaning, and it lists the framework libraries in ``builtins`` ahead of the ones the entry lists.
A project builtin therefore replaces a framework tag or filter of the same name in every template, which :checkcode:`next.apps.E007` reports with the engine, the name, and both libraries.
``NextTemplates.libraries()`` is a classmethod that finds the framework libraries once, as the first engine is built.
The framework never writes ``settings.TEMPLATES``, so ``diffsettings`` and every reader of the setting see what the project wrote.
Django names an entry after its backend module unless it sets ``NAME``, so the entry is ``engines["templates"]``.

The templates the engine loads and builds compile in the ``.djx`` dialect of ``next.djx``, the page, layout, component, and boundary files the framework reads, every template its loaders read, the target of an ``{% include %}`` or ``{% extends %}`` among them, and every string ``engines["templates"].from_string`` or ``next.djx.Template`` compiles.
A ``django.template.Template`` built directly and ``Engine.from_string`` keep Django's own lexer, so a framework tag spread over lines stays text there, and ``next.djx.Template`` stands in for them.
A block tag of a next.dj library may span lines in that dialect, so a component call can carry one argument per line, while a tag of Django's default libraries, a tag of a library the entry lists in ``builtins``, a tag of a library loaded with ``{% load %}``, a variable, and a comment lex as Django lexes them.
The tag names come from the libraries themselves.
The dialect has its own lexer and template class, so the lexing of every template of another engine is Django's.
On Django 6.0 and later a ``TemplateSyntaxError`` raised while a named template compiles opens with ``Template: <name>,`` as stock Django writes it, and on Django 5.2 it carries the bare message, as Django 5.2 does.
A ``{% component %}`` call reads which tags enclose it from the parser compiling it, whichever template class that parser serves, so a call inside ``{% cache %}`` renders its deferred calls in place.

Unless the entry sets ``loaders``, the backend reads through ``next.djx.CachedLoader`` over ``next.djx.FilesystemLoader`` and, with ``APP_DIRS``, ``next.djx.AppDirectoriesLoader``, the loaders Django would pick, each building a ``next.djx.Template`` through the documented ``Loader.get_template`` of a custom loader.
The backend then hands Django an engine without ``APP_DIRS``, as Django requires once ``loaders`` is set, and the app directories loader stands for it.
An entry that sets ``loaders`` lists only those classes, and ``next.djx.CachedLoader`` may wrap any other loader, such as Django's ``locmem.Loader``.
``manage.py check`` reports :checkcode:`next.apps.E006` for a loader that compiles outside the dialect and names the classes to list.

.. automodule:: next.djx
   :members: Backend, Template, Lexer, DebugLexer, DialectLoader, FilesystemLoader, AppDirectoriesLoader, CachedLoader, backend, engine, pattern_of, tag_pattern

See also
--------

.. seealso::

   :doc:`/content/topics/forms/templates` for the ``{% form %}`` tag.
   :doc:`/content/topics/components` for ``{% component %}`` and slots.
   :doc:`/content/topics/assets/template-tags` for the asset tags.
   :doc:`/content/topics/partial-rendering/zones` for the ``{% zone %}`` tag.
   :doc:`/content/topics/seo/metadata` for the ``{% metadata %}`` tag and :doc:`/content/topics/seo/breadcrumbs` for ``{% breadcrumbs %}``.
   :doc:`/content/topics/scripts/index` for ``{% collect_head %}``, ``{% script %}``, and ``{% #consented %}``.
   :doc:`/content/topics/permissions` for ``{% has_perm %}``.
