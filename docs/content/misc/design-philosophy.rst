.. _misc-design-philosophy:

Design philosophy
=================

Read this page when a framework decision surprises you and you want to understand the reasoning behind it.
Each section names the alternative the framework rejected and the cost it accepts in exchange.
For a practical description of what next.dj adds to Django, see :doc:`/content/intro/overview`.

.. contents::
   :local:
   :depth: 2

Stay inside Django
------------------

The rejected alternative is a framework that owns the whole stack and treats Django as one replaceable detail underneath it.
next.dj keeps ordinary Django concerns in place instead, and :ref:`intro-overview-django-unchanged` states the split.
The cost is that the framework inherits Django's constraints, including its template language, its request cycle, and its release cadence.
The gain is that an existing project keeps its models, its migrations, its admin, and the working knowledge of the team that runs it.

.. _misc-design-philosophy-filesystem:

Filesystem as a single source of truth
--------------------------------------

The rejected alternative is a central registry, whether a URL configuration module, a component registry call, or an asset manifest.
A directory layout describes the URL tree, the layout tree, the component registry, and the asset tree, so a reader does not open several settings files to learn the shape of a project.
The URL name of a page derives from its directory path as well, where the rejected alternative is a hand-written route name that stays put while the path moves.
The cost is that a rename is a behaviour change.
Moving a directory changes the URL, the URL name, and the layout chain at the same time, and no static check finds a ``{% url %}`` call left behind.
:doc:`/content/howto/move-and-remove-pages` keeps the old address answering with a permanent redirect after a move.

Convention with explicit names
------------------------------

The rejected alternative is naming by inference, where a class name or a module name decides what a file becomes.
The framework defines a small set of file conventions instead (``page.py``, ``layout.djx``, ``template.djx``, ``component.djx``), and settings such as ``PAGES_DIR`` and ``COMPONENTS_DIR`` override where those conventions apply.
The cost is verbosity, because a page directory carries two files where a single decorated function would do.
The gain is that the meaning of a file is readable from its name without running the project.

.. _misc-design-philosophy-layouts:

Layouts compose by string substitution
--------------------------------------

The rejected alternative is Django template inheritance.
A page rendered through ``{% extends %}`` names its parent in its own first line, which puts the layout chain back into the templates and defeats the filesystem rule the rest of the framework keeps.
next.dj composes instead.
The loader walks ancestor directories, reads each ``layout.djx``, and substitutes the page body into the single ``{% template %}`` placeholder the layout declares.

The cost is one placeholder per layout and no override across the chain.
A layout offers exactly one placeholder, the substitution fills it once, and a layout that declares no placeholder contributes nothing to the composed template.
Composition produces one flat template rather than a parent and a child, so a page cannot override a named region of an ancestor the way ``{% block sidebar %}`` would, and there is no ``{{ block.super }}`` to call.

The one override the chain allows is cutting it.
A layout that opens with ``{% layout root %}`` stops composition there, so a section brings its own document shell.
A shared region that varies per page is expressed through ``@context`` and a component rather than through a block override.
The head is the one region a page fills through data rather than markup.
A ``metadata`` declaration in ``page.py`` fills it, and one ``{% metadata %}`` tag in the root layout renders it, see :doc:`/content/topics/seo/metadata`.
See :doc:`/content/topics/layouts` for the discovery rules.

.. _misc-design-philosophy-di:

Dependency injection resolves by name
-------------------------------------

The rejected alternative is resolution by type alone, where the annotation is the only thing that identifies what a parameter receives.
Type-based resolution needs a distinct type per value, which forces a wrapper class around every published context key and every captured URL segment.
next.dj resolves by name first and by marker second.
A parameter whose name matches a published context key receives that value, and a parameter annotated ``DUrl[...]`` or ``DQuery[...]``, or defaulted to ``Depends(...)``, names its source explicitly.

The cost is that a name is a contract only a check reads.
Renaming a context key, or renaming the parameter that reads it, breaks the link.
:checkcode:`next.deps.E008` reports the break where the check walk sees the keys, and elsewhere the call raises ``UnansweredParameterError``.
A parameter with a default takes that default instead, and nothing reports the break.
The by-name provider also runs ahead of the URL and query providers, so publishing a context key shadows a captured URL segment carrying the same name.
Prefer ``Depends("name")`` and ``DUrl["segment"]`` wherever the binding has to survive a rename, and read :doc:`/content/topics/dependency-injection` for the full provider order.

The patch protocol is closed
----------------------------

The rejected alternative is an open protocol, where markup carries a selector and a swap strategy and the client executes whatever the response describes.
next.dj closes the protocol.
The server authors every verb, and the client applies only verbs it already knows.
No selector travels from the browser, and markup names no swap strategy.
The one raw selector a patch may carry is a ``css`` target the server writes, the escape hatch described in :ref:`ref-partial-protocol`, which also lists the built-in verbs.

The cost is that a new behaviour is a two-sided change.
A custom verb is registered on the server with ``register_patch_op`` and supplied on the client with ``Next.partial.defineOp``, so a template author cannot express a new DOM operation from markup alone.
The gain is that a response cannot ask a page to do anything the application never named.
``Patches.op()`` refuses an unregistered verb on the call that builds it, so the op never reaches the browser.
``register_patch_op`` raises ``BuiltinPatchOpError`` for a name that shadows a built-in verb, and the system check :checkcode:`next.partial.E010` reports a name that is not a valid verb token.
See :doc:`/content/topics/partial-rendering/extending` for the seams and :doc:`/content/topics/partial-rendering/limitations` for what the closed set does not cover.

.. _misc-design-philosophy-forms:

Forms and form dispatch
-----------------------

The rejected alternative is the Django default, where a form needs a URL entry, a view, and an explicit registration step before it accepts a POST.
A form action is wired the same way a page is instead.
The class is the unit of registration, file scope decides its reach, and ``__init_subclass__`` registers it the moment Python runs the ``class`` statement.
Every action posts to one endpoint, ``/_next/form/<uid>/``, where the ``uid`` derives from the scope and the name of the action.
Moving a form between pages therefore leaves the URL configuration alone and changes the UID, and with it the POST URL, see :ref:`topics-forms-actions-uid`.

The cost is that registration happens on import and reaches further than a single view would.
An action in a page tree is live as soon as its module is imported and answers to the access of its page.
Without the default login it accepts a POST from any visitor until its page, a ``page.py`` above it, or the form declares a guard.
An action outside every page tree is refused with HTTP 403 until it states its access, the default login included.
:doc:`/content/security/overview` states where the identity check belongs and which guard keys enforce it.

An action in a page tree answers to the rule of its page rather than being closed by default, because the page that renders the form already states who uses it.
A second declaration on every action would repeat that rule and drift from it.
:checkcode:`next.forms.W018` stays silent until the project declares access anywhere, because a project without a declaration is open by design and a warning on each of its actions would carry no signal.

.. _misc-design-philosophy-public-surfaces:

Small public surfaces
---------------------

The rejected alternative is treating every importable module as public, which turns each internal rename into a breaking change.
Each subsystem exposes a narrow public API through its ``__init__.py`` instead, and the reference documents it.
Every name :doc:`/content/ref/index` documents is public, the extension seams included, and :ref:`faq-safe-symbols` states the rule.

Narrow does not mean small.
The reference also publishes tooling names, such as the context graph and blame helpers of ``next.pages.graph``, because an extension that inspects or wraps pages builds on them.
The cost is that each of those names carries the same contract as a decorator, so a change to one goes to the release notes.
Some real capability still sits behind an undocumented name, and application and extension code stays with the symbols the reference documents.

Signals for side channels
-------------------------

The rejected alternative is one global hook bus that every subsystem dispatches through, which fixes in advance what an extension is allowed to observe.
Cross subsystem coordination uses Django signals instead.
A change in the route set, in the registered components, in the form actions, or in the asset registry fires a signal that an audit tool or a websocket subscriber can listen to.
The cost is that a signal carries no ordering guarantee, and a receiver of a signal sent with ``send`` that raises takes the sender down.
The signals that announce a finished fact go out through ``send_robust`` instead, so every receiver runs even after one raises, and :doc:`/content/topics/signals` lists the signals sent that way.

Observing is not the only way in, since every subsystem also declares its extension points.
The backends, providers, registries, and ports of a subsystem are named in settings or in a documented protocol, and :doc:`/content/topics/extending` lists them.

.. _misc-design-philosophy-lock-in:

Lock-in stops at the UI layer
-----------------------------

Data lives in Django models, migrations and the admin are untouched, and ordinary ``.html`` templates keep rendering.
The routed UI layer is the part that depends on next.dj, covering page modules, layout composition, ``@context`` callables, form actions, and the framework template tags.
Removing the framework therefore costs a view for every ``page.py``, a ``path()`` entry for every routed directory, a ``get_context_data`` for every ``@context`` callable, and a view plus a URL entry for every registered form action.
Nothing below that layer moves.

Pay at boot, not per request
----------------------------

The rejected alternative is answering the same structural question on every request, where a response re-walks the page tree, re-imports a module, and re-reads the signature of a callable because nothing kept the previous answer.
next.dj pays discovery, registration, and introspection once instead, at process start or on the first request that needs them, and :doc:`/content/internals/overview` states which of those stages pays for what.
A warm request then reads dictionaries, indexes, and version-stamped caches rather than walking trees or inspecting callables, and :doc:`/content/internals/request-lifecycle` is the canonical account of what a response leaves behind and what every request still computes.

The cost is bookkeeping, because a structure that outlives a response needs a key that invalidates it.
Each cache carries one, a version or an mtime snapshot of the sources it was built from, which is what lets an edit to a source file reach the next request under ``DEBUG`` rather than the next restart.

.. _misc-design-philosophy-dialect:

Framework tags span lines
-------------------------

The rejected alternative is Django's lexer unchanged, where every tag fits on one line.
A ``{% component %}`` call with its props or a ``{% form %}`` with its attributes then grows into one long line that no diff reads well.
A separate template language was rejected as well, because it would leave the Django template knowledge and the third-party tag libraries of a team behind.

The ``next.templates.NextTemplates`` engine compiles its templates with a lexer that lets a block tag of the next.dj libraries span lines, so a call carries one argument per line.
Every other tag, every variable, and every comment lexes as stock Django lexes it, so an existing template parses the same.
:ref:`ref-template-tags-backend` states the exact rule.

The cost is a dialect that only this engine reads.
Another engine and a ``django.template.Template`` built directly keep Django's lexer, so a framework tag spread over lines stays text there, and a template compiled by hand goes through ``next.djx.Template``.
A template linter or formatter and the syntax grammar of an editor that follow Django's single-line rule read such a tag as text as well.
A team that depends on such a tool keeps framework tags on one line, which the dialect still accepts.

Trade-offs
----------

Filesystem walks at startup.
   Discovery reads the page, component, and asset trees during boot.
   Large projects can opt into ``LAZY_COMPONENT_MODULES``.

String composition of layouts.
   The composed template is cached and compiled per page and invalidated by source mtime under ``DEBUG``, while a production process holds it until a restart.
   A body produced by a ``render`` function stays out of that cache, and only the layout chain around it is cached and refilled per render.


See also
--------

.. seealso::

   :doc:`/content/intro/overview` for the mental model.
   :doc:`/content/topics/extending` for the extension philosophy.
