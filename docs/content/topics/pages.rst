.. _topics-pages:

Pages
=====

A page is a directory under a configured page root that produces a body when its URL is requested.

.. contents::
   :local:
   :depth: 2

Overview
--------

The smallest page is a folder that contains a ``page.py`` and a sibling ``template.djx``.
A page module declares context functions, action handlers, page metadata, and optional ``render`` or ``template`` attributes, and any number of ancestor ``layout.djx`` files wrap the resulting body.
The metadata, a ``metadata`` dict or a ``@page.metadata`` callable, is what ``{% metadata %}`` in the root layout renders as the head, see :doc:`seo/metadata`.

Body sources
------------

A page module can supply its body through these sources.

``render`` function on the page module.
   A module-level ``def render(...)`` that takes :doc:`DI-resolved <dependency-injection>` arguments and returns the body.

``template`` module attribute.
   A plain string assigned at module level.

Registered template loaders.
   The ordered list under ``NEXT_FRAMEWORK["TEMPLATE_LOADERS"]``, whose default first entry ``DjxTemplateLoader`` resolves the sibling ``template.djx``.

A ``layout.djx`` is no body source, since it only wraps the body of the page beneath it.
A ``page.py`` with none of the three sources routes no URL, even beside or under a ``layout.djx``, and :checkcode:`next.pages.E005` reports it unless it declares access, passes context to the pages below, or serves an ``@action`` of its directory, see *A layout is no body* under :doc:`layouts`.

See *Render order* below for the per-request sequence and the ``render`` short-circuit.
Processor ordering and ``STRICT_CONTEXT`` behaviour are documented in :doc:`context` and :ref:`ref-settings`.
Multiple body sources trigger :checkcode:`next.pages.W003`, and the full priority table lives under *Priority resolution* below.

Render order
------------

The body source runs before the template context is built.
This is the authoritative ordering for the page render path.

1. The body source produces the body markup.
   A ``render`` function is called first with its :doc:`DI-resolved <dependency-injection>` arguments.
   When ``render`` returns an :class:`~django.http.HttpResponseBase` the response is sent verbatim and the remaining steps are skipped, so layouts and the asset pipeline do not run.
   A ``template`` attribute or a template file supplies the body string directly.
2. The body is composed through the ancestor layouts.
3. The ``@context`` callables are collected and run, and the composed template renders with that namespace.
4. The page metadata folds when ``{% metadata %}`` renders inside that pass, which is where a ``@page.metadata`` callable runs, with the dependency cache the previous steps filled.

A ``render`` function therefore cannot read a value that a ``@context`` callable would publish, because the callables have not run yet.
A response returned from ``render`` in step 1 skips the metadata as it skips the layouts, so a metadata callable never runs for a redirect or a download.

A partial-zone request takes a different path.
When the request targets named zones, the view returns a zone response before step 2, so the full page render does not run and no metadata callable runs either.
See :doc:`/content/topics/partial-rendering/zones` for the zone-morph request.

The ``render`` function
-----------------------

The ``render`` function takes any DI-resolved parameters the resolver can fill.
The most common shape is ``request`` plus captured URL parameters and marker-driven values.

A parameter named ``request`` receives the request being served, with or without an :class:`~django.http.HttpRequest` annotation, so a bare ``def render(request)`` works as it does in a Django view.
Any other parameter with no default that nothing fills raises ``UnansweredParameterError`` on the call, and ``manage.py check`` reports it as :checkcode:`next.deps.E008`, see :doc:`/content/topics/dependency-injection`.

.. code-block:: python
   :caption: notes/pages/reports/[int:report_id]/page.py

   from django.http import HttpRequest
   from notes.models import Report

   from next import context
   from next.djx import Template
   from next.urls import DUrl

   BODY = Template("<section>Report {{ report.title }}</section>")

   @context("report")
   def report(report_id: DUrl[int]) -> Report:
       return Report.objects.get(pk=report_id)

   def render(request: HttpRequest) -> Template:
       return BODY

The return value follows a strict contract.

String body.
   A plain ``str`` is data, escaped into the body slot of the layouts like any template variable, so request, user, and model data never runs as template code.
   A string marked safe, such as the result of :func:`~django.utils.html.format_html` or :func:`~django.utils.safestring.mark_safe`, goes in as markup.

Compiled template.
   A compiled ``Template``, such as a ``next.djx.Template`` built once at module level, renders in the context of the page, so it reads every ``@context`` value with ``{{ ... }}``.
   The layout skeleton around it is compiled once with a ``{% next:body %}`` slot, and each request fills that slot with its body.

Either body composes through the ancestor layouts, and context processors, the asset collector, and the ``page_rendered`` signal run exactly as for a ``template.djx`` page.

:class:`~django.http.HttpResponseBase` subclass.
   Returned verbatim to the client.
   Layout composition and asset placeholder injection are skipped, which makes this the right shape for redirects, JSON APIs, streaming responses, and downloads.

Anything else.
   The framework raises ``TypeError`` naming the page module so the mistake surfaces during development.

Exceptions raised inside ``render`` propagate to the Django request stack unchanged.

The ``template`` attribute
--------------------------

Assign a string to the module-level ``template`` attribute when the body is small enough to live next to the Python code.

.. code-block:: python
   :caption: notes/pages/health/page.py

   template = "<p>ok</p>"

A ``render`` function outranks this attribute.
When no ``render`` function exists the ``template`` attribute is consulted before any registered template loader, so a module-level ``template`` string wins over a sibling ``template.djx``.
Use it for trivial pages where a separate template file would be noise.

The ``template`` attribute has a matching ``PythonTemplateLoader``, documented in :doc:`/content/ref/pages`.

Template files
--------------

A ``template.djx`` sibling is the default source.
The file contains the body without any HTML envelope.

.. code-block:: jinja
   :caption: notes/pages/template.djx

   <ul>
     {% for note in notes %}
       <li>{{ note.title }}</li>
     {% endfor %}
   </ul>

The layout chain wraps this body with the ancestor ``layout.djx`` files.
See :doc:`layouts` for the full composition rules.

Context functions
-----------------

A ``@context`` decorator publishes one or more values into the template scope.

.. code-block:: python
   :caption: keyed single value

   from next import context

   @context("notes")
   def all_notes() -> list:
       return list(Note.objects.all())

The framework calls the function at request time.
The return value lands in the template under the configured key.

The decorator has two shapes.

Keyed single value.
   ``@context("name")`` registers the return value under that name.
   Templates reference it as ``{{ name }}``.

Unkeyed dict.
   ``@context`` on a function that returns a dict merges the dict into the template scope.
   Useful when several values share a dependency you only want to resolve once.
   The unkeyed form must return a mapping, and a return annotation that is not a mapping type reports :checkcode:`next.pages.E010`.
   A callable that answers a non-mapping at render time raises ``next.pages.PageContextShapeError``, a :class:`TypeError` subclass carrying the name of the callable and the path of the page it was building.

   .. code-block:: python
      :caption: unkeyed dict

      from notes.models import Post

      from next import context

      @context
      def post_context(post: Post) -> dict[str, object]:
          return {
              "post": post,
              "comments": post.comment_set.all(),
          }

The ``inherit_context=True`` flag works on both the keyed and the unkeyed-dict shapes.
It publishes the value to every descendant page rather than to the declaring page alone.
See :doc:`context` for that flag and the other ways to vary the decorator.

Including values in the JS context
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Pass ``serialize=True`` to include the return value in ``window.Next.context`` on the client side.
The value must be JSON-encodable by the active serializer.
See :ref:`Serialization for the browser <topics-context-serialization>` for the accepted shapes and common pitfalls.
Pass ``serializer=`` with a ``JsContextSerializer`` instance to use a per-key serializer for that value instead of the global ``JS_CONTEXT_SERIALIZER`` setting.

.. code-block:: python
   :caption: page.py

   from next import context

   @context("featured", serialize=True)
   def featured_payload() -> dict:
       return {"id": 1, "title": "Hello"}

.. _topics-pages-sync-callables:

Sync and async callables
------------------------

A ``render``, an ``@context`` callable, and an ``@page.metadata`` callable may be ``async def`` coroutine functions, and one of them makes the render of its page async.
The view stays a sync Django view under WSGI and ASGI alike, and it drives the async part of the render on an event loop while the request thread serves every synchronous call that part makes.
An async ``@context`` callable therefore awaits native async I/O directly, and the Django async ORM, such as ``aget``, runs on the request thread inside the transaction of the request.
Two async callables that do not read each other run concurrently.

.. code-block:: python
   :caption: page.py

   from weather.client import fetch_forecast

   from next import context

   @context("forecast")
   async def forecast() -> dict:
       return await fetch_forecast()

An ``@action`` handler and a form hook stay plain ``def`` functions, because the form dispatch calls them synchronously.
An ``async def`` one, and an async generator anywhere, raises ``AsyncCallableError`` when it registers or when its module loads, and ``manage.py check`` reports it as :checkcode:`next.pages.E049`, or as :checkcode:`next.components.E015` in a ``component.py``.
:doc:`/content/topics/boundaries/async` covers the request scope async values share, the ``Loader`` that batches lookups, and the lanes a deferred job runs on.

Page access
-----------

A ``page.py`` declares the access of its own page through ``page.login_required()``, ``page.permission_required(perm, *, obj=None)``, and ``page.public()``.
The declaration binds that page, its actions, and its zone requests, and no page below it.
A requirement a section shares carries ``inherit=True``, which binds every page below the directory as well, see :doc:`access`.

.. code-block:: python
   :caption: notes/pages/notes/[int:note]/edit/page.py

   from notes.models import Note

   from next import page
   from next.deps import DObject

   page.permission_required("notes.edit_note", obj=DObject[Note])

``page.public()`` lifts what every ``page.py`` above requires for that page alone, and ``manage.py permissions`` names the file of the lift.
See :ref:`topics-permissions-tree` for the order of the checks and the answer to a refusal.

.. _topics-pages-framing:

Framing
-------

``XFrameOptionsMiddleware`` answers every page with ``X-Frame-Options: DENY`` unless a page says otherwise.
A page that another site may show in an ``<iframe>``, an embed widget for one, lists those sites in ``frame_ancestors``.

.. code-block:: python
   :caption: polls/pages/polls/[int:id]/embed/page.py

   from django.conf import settings

   frame_ancestors = ["'self'", *settings.POLLS_EMBED_SITES]

Each entry is a source expression of the CSP ``frame-ancestors`` directive, such as ``"'self'"``, ``"https://blog.example"``, or ``"https://*.example.com"``, and an empty list lets no site frame the page, the same as ``'none'``.
Every response of the page carries it, the full page, its zone responses, and the HTML re-render a form action of the page sends without the runtime.
Such a response is exempt from ``XFrameOptionsMiddleware`` the way Django's :func:`~django.views.decorators.clickjacking.xframe_options_exempt` exempts a view, and the directive goes where the project keeps its policy.
Under Django's ``ContentSecurityPolicyMiddleware`` the page's response carries ``SECURE_CSP`` with ``frame-ancestors`` replaced, as ``csp_override`` would set it, under django-csp the directive replaces that one directive of the site policy, as ``csp_replace`` would, and without a CSP middleware the response carries ``Content-Security-Policy: frame-ancestors ...`` on its own.
The site policy and its nonce therefore stay whole, which is why ``headers`` refuses ``Content-Security-Policy`` and ``X-Frame-Options`` as :checkcode:`next.pages.E053`.

``frame_ancestors`` binds its own page and no page below it, like ``cache``.
``manage.py check`` reports a value that is not a list of source expressions as :checkcode:`next.pages.E053`, and the page keeps the site framing until it is fixed.
See :doc:`/content/security/csp-and-nonce` for the CSP the rest of the site carries.

Transactions
------------

Database transactions of next.dj views follow the HTTP method.
A ``GET``, ``HEAD``, ``OPTIONS``, or ``TRACE`` request runs in autocommit and touches no connection before its first query, and any other method runs inside one transaction on each alias of ``TRANSACTIONS["ALIASES"]``, ``default`` alone unless the project names more.
Page views, zone requests, and form action dispatch follow this rule in place of the ``ATOMIC_REQUESTS`` wrapping, which plain Django views keep, and the default ``"auto"`` wraps every request on an ``ATOMIC_REQUESTS`` alias as Django would, while ``manage.py check`` reports such an alias under an explicit choice as :checkcode:`next.transactions.W001`.
The view settles the access check before it opens the transaction, so a refused request opens none, and closes the transaction once the response object exists, so an exception rolls the work back, a returned response commits it whatever its status, and a :func:`~django.db.transaction.on_commit` hook waits for that commit.
A row the access rule loads from the URL kwargs is read before the transaction and reused by the render, so a render that locks it reloads it with ``select_for_update()``.

A ``page.py`` that writes on a ``GET``, or a page that must not hold a transaction on a ``POST``, declares its own choice at the top of the module.

.. code-block:: python
   :caption: shop/pages/checkout/page.py

   from next import page

   page.transaction(atomic=True, aliases=["default", "ledger"])

``atomic="writes"`` opens the transaction on each alias right before its first write or ``next.transactions.on_commit`` hook, so a page that writes nothing opens none.
``atomic=False`` keeps the page in autocommit.

``page.transaction()`` covers the full page, zone, boundary, and navigation requests of its page and none of the actions the page declares.
A form action takes its own choice as ``@action(..., atomic=False)`` or ``Meta.atomic = False``, and ``TRANSACTIONS["RULE"]`` replaces the method table for the whole project, see ``TRANSACTIONS`` in :doc:`/content/ref/settings`.
Inside an action an ``on_commit`` hook fires when the action's transaction commits, so a handler that sleeps, calls another service, or sends mail opts out to hold no connection in an open transaction, see :ref:`topics-forms-actions-transactions`.
A streamed page writes its deferred boundaries after the view returned, so their jobs run outside this transaction, see :doc:`/content/topics/boundaries/async`.

Plain Django views
~~~~~~~~~~~~~~~~~~

A plain Django view keeps the ``ATOMIC_REQUESTS`` wrapping of Django.
A view of a project that mounts its own route and opens the transaction itself applies ``next.transactions.skip_atomic_requests`` to the final callable, so ``ATOMIC_REQUESTS`` leaves it alone on every alias.
``next.transactions.atomic_scope`` names the transaction the ``TRANSACTIONS`` rule gives the request, and ``next.transactions.request_atomic`` opens it as a context manager.
See :doc:`/content/ref/transactions` for these functions and :doc:`/content/howto/write-a-form-action-backend` for a view that uses them.

Loading and error UI
--------------------

A ``loading.djx`` in the page directory, in a directory above it inside the page tree, or beside a layout that wraps the page from another root turns everything below that directory into a deferred boundary, and the response shows the loading UI in its place until the job settles.
An ``error.djx`` there turns it into an error boundary, which renders in place of a body or a context callable that failed, and ``page.defer(timeout=..., parallel=...)`` tunes the job of the page boundary.
See :doc:`/content/topics/boundaries/loading` and :doc:`/content/topics/boundaries/errors`.

Custom template loaders
-----------------------

The sibling ``template.djx`` loader is one implementation of the ``next.pages.TemplateLoader`` contract.
Register additional loaders in ``NEXT_FRAMEWORK["TEMPLATE_LOADERS"]`` to support other file formats.

.. code-block:: python
   :caption: notes/loaders.py

   from pathlib import Path

   import markdown

   from next.pages import TemplateLoader

   class MarkdownTemplateLoader(TemplateLoader):
       source_name = "template.md"

       def can_load(self, file_path: Path) -> bool:
           return (file_path.parent / "template.md").exists()

       def load_template(self, file_path: Path) -> str | None:
           source = (file_path.parent / "template.md").read_text(encoding="utf-8")
           return markdown.markdown(source, extensions=["fenced_code"])

       def source_path(self, file_path: Path) -> Path | None:
           candidate = file_path.parent / "template.md"
           return candidate if candidate.exists() else None

.. code-block:: python
   :caption: config/settings.py

   NEXT_FRAMEWORK = {
       "TEMPLATE_LOADERS": [
           "next.pages.loaders.DjxTemplateLoader",
           "notes.loaders.MarkdownTemplateLoader",
       ],
   }

A user-provided ``NEXT_FRAMEWORK["TEMPLATE_LOADERS"]`` replaces the default list entirely.
Include ``DjxTemplateLoader`` explicitly when you still want sibling ``template.djx`` files to load.
A class repeated in the list is instantiated once, and the later entry is dropped.
See :doc:`/content/howto/add-a-custom-template-loader` for the recipe-shaped walkthrough of a loader class.

Loader contract
~~~~~~~~~~~~~~~

A loader sets one class attribute, implements two required methods, and may override one optional method.

``source_name``.
   Class attribute string used by the system check to name the loader in conflict warnings.

``can_load(file_path)``.
   Boolean check that decides whether the loader recognises this page.
   ``file_path`` is the absolute path to the ``page.py`` file.
   The loader inspects the sibling directory through ``file_path.parent`` to look for its source.

``load_template(file_path)``.
   Returns the body string or ``None`` for the same ``page.py`` path.
   Once ``can_load`` has claimed the page, a ``None`` result yields an empty body.
   The next loader is consulted only when ``can_load`` itself returns ``False``.

``source_path(file_path)``.
   Optional.
   Returns the backing file path for the cache invalidation hook.
   Under ``DEBUG`` edits to that file invalidate the composed template on the next request.
   The default returns ``None`` for non-file-based loaders.

Priority resolution
-------------------

When more than one body source applies the framework picks the highest priority one and emits a warning for the redundancy.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Source
     - Resolution
   * - ``render`` function
     - Wins outright when the page module defines ``def render(...)``.
   * - ``template`` attribute
     - Used when no ``render`` function exists and the page module sets ``template = "..."``.
       Consulted before any template loader.
   * - Template loaders
     - Consulted only when neither of the above applies.
       Loaders run in ``TEMPLATE_LOADERS`` order and the first one whose ``can_load`` returns ``True`` supplies the body.

The template loaders have no fixed numbering between them.
``DjxTemplateLoader`` matches the sibling ``template.djx``, but a custom loader placed before it in ``TEMPLATE_LOADERS`` is consulted first and wins when both could load the same directory.

When a page directory declares more than one body source, :checkcode:`next.pages.W003` reports it.
The highest-priority source is used and the others are never consulted.

Seeding a composed body from code
---------------------------------

``next.pages.page.register_template(file_path, template_str)`` seeds the composed-template cache that ``composed_template_for`` reads.
That cache serves direct ``Page.render`` calls, including ``next.testing.render_page``, the form re-render after a validation failure, standalone zone renders, and the full-page render of a page without a module-level ``render()``.
A page whose body comes from ``render()`` resolves that body per request, so a registered string never serves it at its URL.

The method stores the supplied body verbatim, with no layout composition, so no ancestor ``layout.djx`` wraps it.
Pre-compose the body through the layout chain before registering it when wrapping is required.
See :doc:`/content/ref/pages` for the full ``Page`` surface.

.. _topics-pages-plain-django-views:

Coexisting with plain Django views
----------------------------------

File-routed pages and hand-written Django views live in the same project.
Adopting next.dj in an existing codebase does not require porting the views already there.

Resolution order
~~~~~~~~~~~~~~~~

The file router sits behind a single ``include("next.urls")`` in the root URLconf, and the root URLconf stays an ordinary Django list resolved from top to bottom.
Every pattern written above the include is matched first, and a page whose directory produces the same URL never sees the request.
The router registers no catch-all pattern, so a path that matches no page directory falls through to whatever follows the include.

.. code-block:: python
   :caption: config/urls.py

   from django.contrib import admin
   from django.urls import include, path
   from notes import views

   urlpatterns = [
       path("admin/", admin.site.urls),
       path("reports/export/", views.export_report, name="export-report"),
       path("", include("next.urls")),
       path("archive/<int:pk>/", views.archive_detail, name="archive-detail"),
   ]

Here ``/reports/export/`` reaches the hand-written view even when a ``pages/reports/export/`` directory exists, and ``/archive/7/`` reaches its view because no page directory claims that path.
The form action endpoints at ``/_next/form/<uid>/`` are part of the same include, so they follow the same ordering rule.

What a plain view does not get
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The layout chain, the ``@context`` callables, and the asset placeholder slots belong to the view the router generates.
A template rendered through :func:`django.shortcuts.render` goes straight to the Django template engine, so none of the three run.

- No ancestor ``layout.djx`` wraps the output, and the template renders alone.
- No ``@context`` callable is collected, so values a ``page.py`` publishes are absent even when the template sits under a page root.
- ``{% collect_styles %}`` and ``{% collect_scripts %}`` emit their placeholder comments and nothing replaces them, so co-located CSS and JS are not injected.

Supply whatever the template needs through the view's own context dict, the same as in any Django project.

What a plain view does get
~~~~~~~~~~~~~~~~~~~~~~~~~~

The ``next.templates.NextTemplates`` backend adds the framework tag libraries to the ``builtins`` option of its engine.
``{% form %}``, ``{% component %}``, and the asset tags therefore compile in any template that engine renders, with no ``{% load %}`` line.
Two of them read a context value the router publishes, and a hand-written view supplies that value itself.

``{% component %}``.
   The tag resolves a name against the components visible from ``current_template_path``, and an absent key leaves it nothing to resolve against.
   With ``DEBUG`` and ``STRICT_LOADING`` both off the tag renders nothing and records a log warning.
   Under ``DEBUG`` it renders an HTML comment naming the skipped component, and under ``STRICT_LOADING`` it raises ``TemplateSyntaxError``.
   A component root listed in ``COMPONENT_BACKENDS["DIRS"]`` is visible from any path, so pointing the key at the rendering template is enough for shared components.
   A ``_components`` folder inside a page tree is visible only to templates under its own directory, so name a path inside that tree to reach one.
   See :doc:`/content/ref/template-tags` for the full tag reference.

``{% form %}``.
   The tag reads the page anchor from ``current_page_module_path`` and falls back to the shared registry when the key is absent.
   A form declared in ``app/forms.py`` is shared and resolves, while a form declared in a ``page.py`` is page-scoped and does not.

.. code-block:: python
   :caption: notes/views.py

   from pathlib import Path

   from django.shortcuts import render

   PAGES = Path(__file__).parent / "pages"

   def feedback(request):
       return render(
           request,
           "feedback.html",
           {"current_template_path": PAGES / "feedback" / "template.djx"},
       )

   feedback.next_page_path = PAGES / "feedback" / "page.py"

The ``next_page_path`` attribute on the last line is the re-render opt-in.
Without it an invalid submission of a ``{% form %}`` rendered by a hand-written view returns HTTP 400 instead of re-rendering the page.
See :ref:`topics-forms-templates-handwritten-views` for the full contract.

Common patterns
---------------

.. _topics-pages-pagination:

Paginated list page
~~~~~~~~~~~~~~~~~~~

Django's :class:`~django.core.paginator.Paginator` works unchanged inside a context function.
Publish its page under the name the template expects, and read the requested page number from the query string with ``DQuery[int]``.

.. code-block:: python
   :caption: notes/pages/page.py

   from django.core.paginator import Page as PaginatorPage, Paginator
   from notes.models import Note

   from next import context
   from next.urls import DQuery

   PER_PAGE = 20

   @context("page_obj")
   def note_page(page: DQuery[int] = 1) -> PaginatorPage:
       paginator = Paginator(Note.objects.order_by("-created_at"), PER_PAGE)
       return paginator.get_page(page)

``Paginator.get_page`` is the safe entry point here.
``DQuery[int]`` reads the value as an integer, and so do ``DQuery[int | None]`` and an ``Annotated`` wrapper around ``int``.
An absent ``page`` and an empty ``?page=`` both fall back to the default, and a value that does not parse answers 400 before the callable runs.
``get_page`` answers an out-of-range number with the first or last page instead of raising.

The template reads the standard :class:`~django.core.paginator.Page` API.

.. code-block:: jinja
   :caption: notes/pages/template.djx

   <ul>
     {% for note in page_obj %}
       <li>{{ note.title }}</li>
     {% endfor %}
   </ul>

   {% if page_obj.has_next %}
     <a href="?page={{ page_obj.next_page_number }}">Older notes</a>
   {% endif %}

Wrap the list and its links in a ``{% zone %}`` to page without a full reload, and the same ``page_obj`` value serves the zone re-render.
See :doc:`/content/topics/partial-rendering/zones` for the zone body and :doc:`/content/topics/partial-rendering/scenarios` for the paginated table walkthrough.

Pure redirect page
~~~~~~~~~~~~~~~~~~

A page that always redirects elsewhere uses a ``render`` function that returns ``HttpResponseRedirect``.

.. code-block:: python
   :caption: notes/pages/login/page.py

   from django.http import HttpRequest, HttpResponseRedirect

   from next.urls import page_reverse

   def render(request: HttpRequest) -> HttpResponseRedirect:
       return HttpResponseRedirect(page_reverse("auth/login"))

A redirect that has to hold for a form submission, a zone, or a boundary reload of the page as well returns from a guard step instead.
Every entry of the page runs its guard steps first and answers the redirect the way it answers a login redirect, and the guard steps after it do not run.
The same holds for any other response a guard step returns, so a returned ``HttpResponseForbidden`` or ``HttpResponse(status=401)`` refuses every entry with its own status.

.. code-block:: python
   :caption: notes/pages/archive/page.py

   from django.http import HttpRequest, HttpResponseRedirect

   from next.pages import context
   from next.urls import page_reverse

   @context("archive", guard=True)
   def archive(request: HttpRequest) -> HttpResponseRedirect | bool:
       if not request.user.is_staff:
           return HttpResponseRedirect(page_reverse("notes"))
       return True

.. note::

   ``render`` runs only inside the view of its own page, after the access rule and the guard steps of the page, and it only builds the body of that page.
   A redirect, a 403, or a paywall it returns answers a visit of the page URL and nothing else.
   A form submission that names this page as its origin, a zone morph against that origin, a wizard step advance into this page, and the reload of a client-trip boundary on it never call ``render``.
   Each of them asks the admission of the page, which is its declared access rule followed by its guard steps, the ``@context(..., guard=True)`` callables and the callables that take a ``DObject`` row.

   Access control therefore belongs in ``page.login_required()``, ``page.permission_required()``, or a guard step, which raises a 404 or a 403 or returns a response.
   ``manage.py check`` reports a ``render`` that refuses, by a redirect, a status of 300 or above, or a 404, a 403 or a 400 it raises, on a page with a form action or a zone and no guard step as :checkcode:`next.pages.E050`, whatever access rule the page declares, the default login included.
   A page that only redirects moves the redirect into a guard step, since ``page.public()`` does not clear the check.
   See *Render paths and what each one runs* in :doc:`/content/internals/request-lifecycle` for the table, and :doc:`/content/security/overview` for the other layers an identity check can sit in.

.. _topics-pages-admission-request:

How an admission sees the request
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The request a rule and a guard step are asked with describes the page, not the endpoint that asked on its behalf.
The framework builds a new request of the same class for a GET of the URL under admission, so ``request.method`` is ``GET``, ``request.path`` is the page URL, ``request.GET`` holds that URL's query string, and the body, the stream, and ``request.FILES`` are empty.
The user, the session, and everything else a middleware attached come through as the same objects, while no middleware runs again, so a value a middleware computed from the live path, such as the language of an ``i18n_patterns`` prefix, stays the one of the live request.
A guard step that reads a query parameter, the method, or the path therefore answers a submission exactly as it answers a visit.
``Patches.morph(zone=..., page=...)`` names its foreign page by file path rather than by URL, so its admission asks as a GET with no query and the live path in place.

The live request keeps its method, path, and POST, so the dispatcher reads its own POST once the page has admitted the request, and a cookie or CSRF token a guard step used reaches the response it sends.
A page admits a request once, and until the action handler runs a re-render takes what the guard steps returned for the visit, while every other callable runs on the live request.
Once the handler has run, a re-render or a zone morph calls every context callable again, a guard step on the same GET visit and every other callable on the live request, so it shows what the handler wrote.
See :doc:`/content/internals/request-lifecycle` for the grant that holds the verdict and what each re-render reuses.

JSON endpoint
~~~~~~~~~~~~~

Return ``JsonResponse`` from ``render`` for a JSON endpoint that still benefits from URL naming.

.. code-block:: python
   :caption: notes/pages/api/health/page.py

   from django.http import HttpRequest, JsonResponse

   def render(request: HttpRequest) -> JsonResponse:
       return JsonResponse({"status": "ok"})

Streaming response
~~~~~~~~~~~~~~~~~~

Reach for ``StreamingHttpResponse`` when the body is produced incrementally, such as Server Sent Events or a large export.

.. code-block:: python
   :caption: notes/pages/notes/[int:note_id]/stream/page.py

   import time
   from collections.abc import Iterator

   from django.http import StreamingHttpResponse
   from django.shortcuts import get_object_or_404
   from notes.models import Note

   from next import Depends
   from next.urls import DUrl

   def event_stream(note: Note) -> Iterator[bytes]:
       while True:
           note.refresh_from_db()
           yield f"data: {note.title}\n\n".encode()
           time.sleep(5)

   def render(note_id: DUrl[int], scope=Depends("scope")) -> StreamingHttpResponse:
       note = get_object_or_404(Note.objects.visible_to(scope), pk=note_id)
       return StreamingHttpResponse(
           event_stream(note),
           content_type="text/event-stream",
           headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
       )

A synchronous generator works under WSGI and the development server.
An ASGI deployment can yield from an async generator instead.
See ``examples/live-polls`` for a worked SSE broker.

Markdown blog post
~~~~~~~~~~~~~~~~~~

Register a ``MarkdownTemplateLoader`` in ``NEXT_FRAMEWORK["TEMPLATE_LOADERS"]`` and drop a ``template.md`` next to ``page.py`` instead of a ``template.djx``.
The loader renders the Markdown to a body string, and that body flows through the ancestor layout chain like any other source.
The page module still supplies context functions and action handlers as usual.

The loader output is substituted into the composed layout and rendered in one Django template pass.
Any ``{{ ... }}`` or ``{% ... %}`` token inside the Markdown source is evaluated.
Wrap untrusted prose in ``{% verbatim %}`` blocks inside the loader, or escape the braces before returning the body, when authors should not be able to invoke template tags.

.. seealso::

   The *Custom template loaders* section above for the ``template.md`` loader, and ``examples/markdown-blog`` for a working setup.

System checks
-------------

The pages subsystem contributes Django system checks.
The ``check_page_functions`` check inspects every ``page.py`` and reports the following.

:checkcode:`next.pages.E005`.
   The page module has neither a ``render`` function nor a ``template`` attribute, no registered loader can produce a body, it declares no access, it passes no context with ``inherit_context=True`` to the pages below, and no ``@action`` of its directory answers to it.
   A ``layout.djx`` beside or above it is no body, since it only wraps one.

:checkcode:`next.pages.E006`.
   The page module defines a ``render`` attribute that is not callable.

:checkcode:`next.pages.W003`.
   More than one body source is declared in the same directory, see *Priority resolution*.

The ``check_context_functions`` check looks for keyless ``@context`` callables in the ``page.py`` files under every page root a router serves.

:checkcode:`next.pages.E010`.
   A keyless ``@context`` callable has a return annotation that is not a mapping type.

The ``metadata`` checks validate the ``METADATA`` settings scope and the metadata each ``page.py`` declares.
See :doc:`seo/auditing` for what they read and :doc:`/content/ref/system-checks` for the codes.

The ``check_template_loaders`` check validates every ``NEXT_FRAMEWORK["TEMPLATE_LOADERS"]`` entry.

:checkcode:`next.pages.E013`.
   A ``TEMPLATE_LOADERS`` entry is not a dotted-path string.

:checkcode:`next.pages.E014`.
   A ``TEMPLATE_LOADERS`` entry names a dotted path that cannot be imported.

:checkcode:`next.pages.E018`.
   A ``TEMPLATE_LOADERS`` entry imports to an object that is not a ``TemplateLoader`` subclass.

A bad entry is skipped at render time with a debug log only, so run the checks after editing the list.

Run them through ``uv run python manage.py check``.

Broken page modules
-------------------

A ``page.py`` whose body raises while importing is a broken module rather than an absent one.
The loader records the failure against the modification time of the file that executed, and the traceback is written once per version of that file because the module memo keys on its mtime.
A later request for the same unchanged file answers from the memo without a second log record.
``ImportError``, ``SyntaxError``, and ``AttributeError`` are the common causes, not a closed list.

Every request to the broken page raises ``PageModuleImportError`` with the original exception as its ``__cause__``, so it answers 500 whatever ``settings.DEBUG`` and ``NEXT_FRAMEWORK["STRICT_LOADING"]`` hold.
Under ``DEBUG`` the technical 500 page points at the failing line.
Without ``DEBUG`` the client sees the generic 500 page, and Django's ``django.request`` logger records the traceback on every request, so monitoring on 5xx sees a broken deploy.

The blast radius is the broken page and the pages below it in every mode, since what it would have declared with ``inherit=True`` is unknown, see :ref:`topics-access`.
The broken page still gets its URL pattern, so the error surfaces at the view rather than while the URL configuration is built, and every sibling page keeps its pattern and keeps serving.
The record is keyed by modification time, so saving a fixed ``page.py`` clears it on the next request without a restart.
``manage.py check`` reports the same failure as :checkcode:`next.pages.E007`, naming the exception type and message, which catches a broken page before traffic reaches it.

See :doc:`/content/ref/pages` for the exception class and :ref:`ref-settings` for the loudness table across ``DEBUG`` and the strict flags.

See also
--------

.. seealso::

   :doc:`layouts` for how the layout chain wraps the page body.
   :doc:`context` for ``@context`` patterns and inheritance.
   :doc:`access` for the access a section declares over its pages.
   :doc:`seo/metadata` for the metadata a page declares and the head it renders.
   :doc:`/content/internals/page-discovery` for the discovery pipeline.
   :doc:`/content/ref/pages` for the public API.
