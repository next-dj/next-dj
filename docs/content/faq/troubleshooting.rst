.. _faq-troubleshooting:

Troubleshooting
===============

This page lists the most common errors and warnings plus the actions that resolve them.

Run ``uv run python manage.py check --tag next`` to filter out the built-in Django and third-party checks and see only the next.dj diagnostics while investigating.

.. contents::
   :local:
   :depth: 2

.. _faq-troubleshooting-installation:

Installation
------------

ModuleNotFoundError: No module named 'next'
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The package went into another environment than the one that runs ``manage.py``.
Under ``uv`` every command runs through ``uv run`` from the folder that holds ``pyproject.toml``.
Under ``pip`` the virtualenv is active both for ``pip install next.dj`` and for ``python manage.py``.
``python -c "import next"`` in the same shell confirms the fix, see :doc:`/content/intro/install`.

next.apps.E005 no template backend
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

No ``TEMPLATES`` entry names ``next.templates.NextTemplates`` or a subclass of it, so no page, layout, or component template compiles.
Name the backend in a ``TEMPLATES`` entry as :ref:`intro-install-templates` shows.

next.assets.E011 no co-located asset finder
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

No ``STATICFILES_FINDERS`` entry is ``next.assets.NextStaticFilesFinder``, so the CSS and JavaScript beside pages and components answer 404.
Add the finder after Django's own finders as :ref:`intro-install-finders` shows.

zsh: no matches found
~~~~~~~~~~~~~~~~~~~~~

zsh reads the brackets of a path such as ``notes/pages/notes/[int:id]`` as a glob pattern and refuses the command.
Quote the path, as in ``mkdir -p "notes/pages/notes/[int:id]"``.

Pages
-----

Page does not appear at the expected URL
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Confirm that the directory contains a ``page.py`` plus at least one body source, a ``render`` function, a ``template`` attribute, or a ``template.djx``.
A ``layout.djx`` beside or above the page is no body source.
Confirm that the application is listed in ``INSTALLED_APPS`` and ``APP_DIRS=True`` in the page backend.

Run ``uv run python manage.py check`` and resolve every warning.
The command runs Django's :doc:`system check framework <django:ref/checks>` together with the next.dj checks.
``uv run python manage.py routes`` lists the address of every routed page, and the URLconf it belongs to once ``NEXT_FRAMEWORK["URLCONFS"]`` adds one.

A tree that ``pages()`` places in any served URLconf leaves ``next.urls`` on every host.
A page that answers on one host and is 404 on another therefore needs a ``pages()`` include of its tree in the URLconf of the other host as well, see :ref:`topics-file-router-urlconfs`.

Page renders without layout
~~~~~~~~~~~~~~~~~~~~~~~~~~~

A layout must contain the ``{% template %}`` placeholder, or the paired ``{% #template %}...{% /template %}`` form whose body is a fallback.
Without one the framework skips that layout during composition, so its markup disappears from the rendered page while the body still renders through the remaining ancestor layouts.
``manage.py check`` reports :checkcode:`next.pages.W001` for a layout that carries no placeholder.
A layout carrying more than one draws :checkcode:`next.pages.W005`, because composition fills the first placeholder and every other renders its own fallback in place of the page.

Confirm that ``layout.djx`` sits in the same directory as ``page.py`` or in an ancestor directory.

next.pages.W003 warning
~~~~~~~~~~~~~~~~~~~~~~~

A page module declares more than one body source.
Keep exactly one body source.
The choices are a ``render`` function, a ``template`` module attribute, or a sibling ``template.djx`` file.

``render`` raised ``TypeError``
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

``render`` must return ``str`` or a Django :class:`~django.http.HttpResponseBase` subclass.
Other values raise ``TypeError`` naming the ``page.py`` path.
See :doc:`/content/topics/pages`.

next.pages.E007 or PageModuleImportError on a page.py that fails to import
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A ``page.py`` raised while importing, so its ``render``, ``template``, and ``@context`` declarations never take effect, and a sibling ``template.djx`` can otherwise hide the failure.
``manage.py check`` imports every routed ``page.py`` and reports the exception type and message.
At request time the view raises ``PageModuleImportError`` with the original exception as ``__cause__`` and answers 500, whatever ``DEBUG`` and ``STRICT_LOADING`` hold.
Under ``DEBUG`` the technical 500 page points at the failing line, and without it the server log holds the ``Could not import page module`` record and the ``django.request`` traceback, see :doc:`/content/ref/pages`.

ImproperlyConfigured on two context functions under one key
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A ``page.py`` gives one key to two ``@context`` callables, or declares two callables without a key.
A key holds one callable, so the import stops, ``manage.py check`` reports :checkcode:`next.pages.E007`, and the page with every page below it answers 500.
The message names the key and both callables.
Give each callable a key of its own such as ``@context("name")``, or merge them into a single callable.

next.pages.E010 on a keyless context function
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A keyless context function must be annotated as returning a dict.
Keyless means the decorator carries no key, whether written as ``@context``, ``@page.context``, or an aliased import.
An ``async def`` context function is read the same way, by the return annotation it declares.

One of the fixes below clears the report.
Annotate the callable with a dict return type, either ``-> dict`` or a :class:`~typing.TypedDict`.
Alternatively give the decorator a key, for example ``@context("name")``, which makes the context keyed and exempt from the check.

Forms
-----

HTTP 400 from form submission
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The dispatcher rejected the request because ``_next_form_origin`` is missing or does not resolve against the URLconf.
Every action POST needs the field.
The same 400 answers an origin page that is outside the protocol or raises ``Http404`` for the visitor, see :doc:`/content/security/actions`.
Always render the form through ``{% form "name" %}`` or include both ``csrf_token`` and the ``_next_form_origin`` field by hand, set to the URL path of the page with its query string, which ``{{ request.get_full_path }}`` produces, see :doc:`/content/security/csrf-and-forms`.
A form rendered by a hand-written view re-renders only when that view carries a ``next_page_path`` attribute, see :ref:`topics-forms-templates-handwritten-views`.
With the page tree inside :func:`django.conf.urls.i18n.i18n_patterns` and ``include("next.urls")`` outside it, the same 400 appears when the language of the visitor differs from the one of the page, because the action URL carries no prefix to read the language from.
Move ``include("next.urls")`` inside ``i18n_patterns``, so a form posts under the language of its page.

HTTP 403 on POST
~~~~~~~~~~~~~~~~

CSRF token is missing or stale.
The ``{% form %}`` tag injects the token automatically.
Manual forms need ``{% csrf_token %}`` plus a fresh cookie.

When the token is fine, the 403 can come from an access guard.
An authenticated user missing a ``Meta.permission_required`` permission gets ``PermissionDenied``, and so does one whose registered predicate refuses the bound row, see :ref:`topics-permissions`.
A dynamic permission hook, ``check_permissions`` or ``has_object_permission``, returning ``False`` or raising ``PermissionDenied`` produces the same bare 403, see :ref:`topics-forms-actions-dynamic-guards`.
See :ref:`topics-forms-actions-guards`.

An action declared outside every page tree that states no access is refused with a 403 on every POST, which ``manage.py check`` reports as :checkcode:`next.forms.W019`.
A ``Meta`` guard, ``Meta.public``, or the matching keywords of ``@action`` state that access.

An action a page of a ``pages()`` tree declares is refused with a 403 on a host whose URLconf does not mount the tree, see :ref:`ref-urls-served`.

Form POST redirects to the login page
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The action declares a guard through ``Meta.login_required`` or ``Meta.permission_required``, or the matching ``login_required`` and ``permission_required`` keywords on ``@action``, and the submission came from an anonymous session.
Either key builds the guard, so an action that declares only ``permission_required`` redirects an anonymous caller exactly like one that declares ``login_required``.
The dispatcher sends the visitor to ``LOGIN_URL`` with ``next`` set to the origin page, before any POST data reaches the handler.
The network panel shows a 302 for a form posted without the client runtime, and a 200 with a ``visit`` operation marked ``refused`` for one the runtime sent.
This is the declared behaviour, not an error.
Sign in, or hide the form from anonymous visitors in the template, since the guard protects the mutation and not the markup.

``MessageFailure`` on a valid submission
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The form declares ``Meta.success_message`` but the messages framework is not fully installed.
Add ``django.contrib.messages`` to ``INSTALLED_APPS`` and ``django.contrib.messages.middleware.MessageMiddleware`` to ``MIDDLEWARE``.
The framework raises rather than dropping the requested message silently, and ``manage.py check`` reports the gap upfront as :checkcode:`next.forms.W009`.

next.forms.E001 collision
~~~~~~~~~~~~~~~~~~~~~~~~~

Two actions are registered under the same name by different handlers.
Rename one of them or move one to a different scope to avoid the collision.

Unknown form action
~~~~~~~~~~~~~~~~~~~

``{% form "name" %}``, ``{% action_url "name" %}``, ``NextClient.post_action``, ``resolve_action_url``, and ``build_form_for`` raise ``next.forms.FormActionNotFoundError`` when no registered action matches the name.
The message ends with ``Closest matches: ...`` listing the nearest registered names, so a typo is usually visible in the error itself.
Check the name against the suggestions, confirm the declaring module was imported before the lookup, and remember that a page-scoped action resolves only from its own page.

Wizard draft disappears between steps
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The default ``SessionFormWizardBackend`` stores drafts in the session, so a lost draft means the session itself did not survive.
Confirm that ``django.contrib.sessions`` is in ``INSTALLED_APPS`` and ``SessionMiddleware`` is enabled.
``manage.py check`` reports :checkcode:`next.forms.W004` when sessions are missing while wizards are registered.
With ``CacheFormWizardBackend`` the usual cause is a local-memory cache under a multi-worker server, where each worker holds its own copy of the draft.
Point that backend at a shared cache such as Redis, and check that its ``TIMEOUT`` does not expire mid-flow.
A visitor who submits a page of a lost draft reads that the earlier answers are not stored and continues from the first step.

A form comes back and says that it was already submitted
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The number of the form was spent by an earlier press, and one of the causes below keeps its answer from this one, see :ref:`topics-forms-actions-repeats`.

- This press carries other text or another file.
- The first answer was not kept, or was made for the runtime while this press came without it, or the other way round.
- The session of the visitor changed in between, as after a login in another tab, so the server takes the press for one of another visitor.
- ``replays`` of the backend under ``FORM_RUN_BACKEND`` declines the repeat, see :doc:`/content/howto/change-what-a-repeated-submission-does`.

The form came back with a new number, so the next press runs the action.

A form that says it is being submitted already belongs to a first press that is still under way.
A process killed inside the action leaves the same text until ``LEASE`` ends.

When every press reads the same error, or a form nobody has sent reads it, the page shows a number that is taken.
One of the causes below applies.

- A form repeated in a loop has no ``key=``, so while one row is under way the answer shows its number in every row, see :doc:`/content/topics/forms/templates`.
- A script or htmx replaces the fields and leaves the hidden inputs of the ``<form>``, so replace the whole form, see :doc:`/content/howto/drive-form-actions-with-htmx`.
- A script posts the fields of a form that stays on the screen, and every press counts, so the action declares ``repeatable``, see :ref:`topics-forms-actions-repeatable`.
- A ``{% cache %}`` tag or a ``cache_page`` entry holds the form and the visitor has no JavaScript, see :ref:`topics-caching-forms`.

An action answers as if it worked and its rows are missing
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The action caught a database error around a save, or called ``transaction.set_rollback(True)``, and its transaction is rolled back as it ends.
The log of ``next.forms.dispatch`` holds a warning with the name of the action, and no success message goes out.
Save in a :func:`~django.db.transaction.atomic` block of its own, or raise ``ValidationError`` to tell the visitor, see :ref:`topics-forms-actions-undone`.

A form comes back with no error at all
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The template prints the errors of its fields and leaves out ``{{ form.non_field_errors }}``, where a repeat and a refusal of the action report.
Print them above the fields.
A ``{% form %}`` inside Django's ``{% cache %}`` tag hides every error the same way, see :ref:`topics-caching-forms`.

A form sent twice runs its action twice
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

One of the causes below applies.

- The processes do not share the store, because the ``CACHE_ALIAS`` of ``FORM_RUN_BACKEND`` names a ``LocMemCache``, the ``default`` cache of a project without ``CACHES``, which ``manage.py check --deploy`` reports as :checkcode:`next.forms.W024`.
- The cache drops live entries, which :checkcode:`next.forms.W025` reports, or was down, which the log of ``next.forms.runs`` says.
- The action runs longer than ``LEASE``.
- The form is written by hand, opens its answer in another window, or belongs to a ``repeatable`` action, so it carries no number.
- The page is one a cache may show again, by ``max_age`` for example, so its form carries an empty number, and the visitor has no JavaScript to fill it, see :ref:`topics-caching-forms`.
- The first press got an answer with a status of 400 or higher, which leaves the number free although the action wrote its rows.
- The first press was rolled back without an exception, which the log of ``next.forms.dispatch`` says, see :ref:`topics-forms-actions-undone`.
- The first press signed the visitor in or out, which leaves the number free.
- The visitor loaded the page again, so the second form is a new one, and a unique constraint in the database is what refuses it.

A wizard says that the answers have changed or that the form was submitted
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The page the visitor submitted is out of date.
Another tab changed an earlier answer, or the pass of that page is already completed, see :ref:`topics-forms-wizard-passes`.
Visitors who fill in several wizards at once need a draft per pass, which a URL segment such as ``orders/[uuid:pass_id]/[step]`` gives them.

A wizard step comes back with no reason
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The template prints neither ``{{ form.non_field_errors }}`` nor the messages of ``django.contrib.messages``.
Add both, see :ref:`topics-forms-wizard-passes`, and check that ``MessageMiddleware`` and the ``messages`` context processor are configured.
A receiver on ``action_refused`` logs the reason meanwhile, see :ref:`topics-forms-signals-action-refused`.

A wizard finishes twice
~~~~~~~~~~~~~~~~~~~~~~~

The usual cause is a claim that not every process sees, because the ``CACHE_ALIAS`` of ``FORM_RUN_BACKEND`` names a ``LocMemCache``, the ``default`` cache of a project without ``CACHES``.
``manage.py check --deploy`` reports it as :checkcode:`next.forms.W024`, and :ref:`deployment-checklist-form-claims` lists the caches that fit.
:ref:`topics-forms-wizard-once` lists the other causes, a ``done`` slower than ``LEASE`` among them.

``ImproperlyConfigured`` from a wizard step save
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Both bundled wizard backends raise ``ImproperlyConfigured`` when a step is saved on a request without session support, see the previous entry.
A draft stores the posted strings of each step another step follows, so no cleaned value has to fit a codec, see :doc:`/content/topics/forms/wizard-backend`.

Components
----------

next.components.E001 or next.components.E006 collision
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Two components share a name where the resolver has no rule to pick a winner, either under one route scope or at the root scope of two roots one template resolves against.
Rename one, or move one under a route scope so the deeper one wins where it applies.

Component does not render
~~~~~~~~~~~~~~~~~~~~~~~~~

Confirm that the component folder name matches the string argument to ``{% component %}``.
Confirm that the ``_components/`` folder sits inside a ``pages/`` tree or in a ``COMPONENT_BACKENDS`` ``DIRS`` root, because a folder beside ``pages/`` is never discovered.
``manage.py check`` reports a name no component answers as :checkcode:`next.components.E016`.

Component renders as an empty string
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The name passed to ``{% component %}`` did not resolve from the rendering template, and with ``DEBUG`` and ``STRICT_LOADING`` both off the tag renders an empty string and logs a warning.
Turn on ``NEXT_FRAMEWORK["STRICT_LOADING"]`` to raise ``TemplateSyntaxError`` with a did-you-mean hint, or ``DEBUG`` to render a visible HTML comment in place of the component.
See :doc:`/content/ref/template-tags` for every outcome.

next.components.E013 on a component.py that fails to import
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A ``component.py`` raised while importing, so the access it would have declared is unknown and the component renders as an empty string.
Under ``next.conf.fail_loudly``, which holds with ``DEBUG`` or ``STRICT_LOADING`` on, the render raises ``ComponentModuleImportError`` with the import failure as ``__cause__``.
The report names the exception type and message, so fix the named error and the module loads.
The check imports every discovered ``component.py`` and runs on a plain ``manage.py check``.
See :doc:`/content/topics/components` for the closed render.

Component prop does not resolve
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

``{% component "card" title=some_var %}`` resolves ``some_var`` from the parent template context.
``{% component "card" title="some_var" %}`` is a literal string.
Pick the form that matches the value to pass.

Component context returns a reserved key
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The render raises ``ValueError`` reading ``Component 'card' context returns 'title', reserved by the render path or by a prop of the calling tag``.
An unkeyed ``@component.context`` returned a dict whose key names a prop of the ``{% component %}`` call site being rendered, a reserved render key such as ``children``, ``request``, or ``csrf_token``, or any key starting with ``slot_``.
Rename the key, or register the value under an explicit ``@component.context("key")`` when overwriting is the intent.
The error leaves the render instead of degrading to an empty string, so neither ``STRICT_LOADING`` nor ``DEBUG`` suppresses it.
See :doc:`/content/topics/components` for the reserved set.

Assets
------

CSS or JS not loaded
~~~~~~~~~~~~~~~~~~~~

Confirm that ``{% collect_styles %}`` sits in the layout ``<head>`` and ``{% collect_scripts %}`` sits at the bottom of ``<body>``.
Confirm that the asset filename matches a registered stem and a registered kind.

Hashed URL does not change
~~~~~~~~~~~~~~~~~~~~~~~~~~

Hashed URLs come from the staticfiles manifest, so re-run ``collectstatic`` after the file content changes.
The backend memoises each resolved asset URL for the life of the process, so restart the development server to pick up the new hash.
A URL written by hand as ``/static/...`` never carries a hash at all, because it is a finished URL and the pipeline leaves it alone, see :doc:`/content/topics/assets/name-resolution`.

A logical name does not resolve
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

``AssetNotFoundError`` names a reference the staticfiles manifest does not hold, and the render aborts rather than dropping the tag.
Run ``uv run python manage.py findstatic <name>`` to see which file the name maps to, and re-run ``collectstatic`` when the manifest predates the file.

A name spelled with a leading ``/`` or with a scheme is not a name and renders as written, which is the usual reason a tag shows the literal string instead of a resolved URL.
A name that starts with the ``STATIC_URL`` prefix resolves under that prefix twice, so ``static/app.css`` with ``STATIC_URL = "static/"`` becomes ``/static/static/app.css``.
A name resolving under the development server and failing in production points at a file that ``collectstatic`` never copied, because the plain storage resolves any name without checking that a file exists.

A name that climbs above the staticfiles root, such as ``a/../../media/x.css``, raises ``AssetTraversalError`` and the request answers HTTP 400.
Spell the reference as a name inside the root, or pass the finished URL when the file is served from somewhere else.

next.assets.W001 empty asset backends
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

``manage.py check`` warns when ``ASSET_BACKENDS`` is empty.
The framework falls back to the bundled ``StaticFilesBackend``, so restore an explicit backend entry or accept that no custom chain is configured.

next.assets.E003 duplicate BACKEND entries
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Two identical ``BACKEND`` dotted paths appear in ``ASSET_BACKENDS``.
Remove or rename one entry so each backend class appears once.

next.conf.E005 JSON_SERIALIZER is not a string
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

``JSON_SERIALIZER`` holds a class object, ``None``, or any other non-string value.
The key takes a dotted path string, so write the path rather than the imported object, or drop the key for the default.

next.conf.E004 JSON_SERIALIZER names no usable class
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The report carries the reason, and :ref:`ref-settings-json-serializer` lists what raises until the path is fixed.

- The path does not import, so fix it.
- The path names a function or an instance, so point it at the serializer class.
- The class has no ``dumps(value) -> str`` method, so add it or subclass a bundled serializer.
- The class does not build without arguments, so give every constructor parameter a default.
  ``PydanticJsonSerializer`` reports this way until the ``pydantic`` package is installed.

A value JSON cannot carry
~~~~~~~~~~~~~~~~~~~~~~~~~

A ``serialize=True`` value raises ``TypeError`` naming its key, and a ``Patches`` method raises ``PatchValueError`` naming the argument.
The value holds a type the serializer does not write, such as a model instance or a ``set``, or a ``NaN``, which is no JSON.
Return plain data, such as ``list(queryset.values("id", "title"))`` for a queryset, or name a serializer that writes the type.
:ref:`ref-serializers-values` lists what the default serializer accepts.

next.partial.W003 manifest version without manifest storage
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A partial backend sets ``VERSION`` to ``"manifest"`` explicitly while the staticfiles storage does not hash files into a manifest.
The sentinel asks for a version stamp derived from a hashed manifest, so without one the asset-version guard stays silent and a deploy of new assets cannot ask an open client to reload.
Switch the storage to a ``ManifestStaticFilesStorage``, or pin ``VERSION`` to an explicit string that each deploy bumps.
An entry that never names ``VERSION`` draws no warning here, because the default derives the stamp from ``ASSET_VERSION`` and from whatever the configured storage offers, and reports the case where neither answers as :checkcode:`next.partial.W006`.

next.partial.W006 the asset version cannot move between deploys
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

No ``PARTIAL_BACKENDS`` entry names a ``VERSION``, ``ASSET_VERSION`` is unset, and the staticfiles storage hashes nothing into a manifest, so the asset version every partial response stamps is the same constant on every deploy.
The guard then cannot ask an open client to reload, and a tab left open across a release patches new HTML into a page running the previous bundle.
Set ``ASSET_VERSION`` to the build id the deploy carries, or switch the storage to a ``ManifestStaticFilesStorage``.
The check carries ``deploy=True``, so a development checkout never sees it and ``manage.py check --deploy`` does.

Partial rendering
-----------------

Zone GET returns HTTP 400
~~~~~~~~~~~~~~~~~~~~~~~~~

A response body of ``unknown zone`` has one of these causes.

- The requested name matches no ``{% zone %}`` in the composed page.
- The zone sits under a ``{% for %}`` of the page, which :checkcode:`next.partial.E003` reports.
- The zone sits under an ``{% if %}`` of the page or under a block tag from a module outside ``django.`` and ``next.``, which :checkcode:`next.partial.E004` reports.
- The zone sits under a ``{% has_perm %}`` or in the body of a component that decides what that part shows, which :checkcode:`next.partial.E011` reports.

A zone under such a decision is refused to every user, so move the decision inside the zone, see :ref:`topics-permissions-zones`.
Check that ``data-next-target`` names the same string as the zone tag on the page that serves the request.

A zone GET that answers 403 hit the access rule of the page itself, see :ref:`topics-permissions-tree`.
A response body of ``zone in dynamic body`` means the page body comes from a ``render`` function, whose string or compiled template exists only per request, so there is no template source to render the slice standalone.
Move the zone to a page whose body comes from a template source.

Zone GET returns HTTP 409
~~~~~~~~~~~~~~~~~~~~~~~~~

The client asserted an asset version that no longer matches the server's, which usually happens right after a deploy.
The empty-bodied 409 tells the runtime to load the page in full, so it comes back with fresh assets.
While an old process still answers that load, a timer loads the page again after a growing pause, see :ref:`ref-partial-protocol-loop-guard`.
The runtime loads the page once no form or navigation of the visitor is in flight, see :ref:`topics-router-browser-leads`.
No action is needed beyond the reload the runtime already performs.

A zone keeps its old content after a refresh
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The wrapper carries ``data-next-error`` when its last request failed or was refused, and ``partial:error`` holds the status.
A ``400``, a ``403``, or a ``404`` ends the refresh and leaves the page in place, so open the page itself to see the refusal.
A lost connection, a ``429``, and a ``5xx`` bring another GET after a growing pause, see :ref:`topics-partial-rendering-zones-refresh`.
A ``409`` loads the page, see `Zone GET returns HTTP 409`_.
A tab in the background asks once it is shown.

An opened component turns back into its button
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The zone around a ``manual`` component was rendered again and the component asks another question, since its props, the path, or the query of the page changed.
A filter changes the query, so the visitor opens the component again after one.
Keep a value that differs on every render, such as the time, out of the props, see :ref:`topics-boundaries-loading-zone-reload`.

Inline script in a patch does not run
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The applier strips every ``<script>`` element from patch HTML before the markup reaches the document.
With the runtime's dev mode on, that is with Django ``DEBUG``, the runtime prints a ``console.warn`` for each neutralised script, so the removal is visible rather than silent.
Move the behaviour into a co-located module, see :doc:`/content/topics/partial-rendering/co-located-js`.

next.partial.W005 extra PARTIAL_BACKENDS entries
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

``PARTIAL_BACKENDS`` lists more than one entry.
Partial rendering activates only the first entry and ignores the rest, so remove the extra entries or merge their options into one.

next.partial.E020 PARTIAL_BACKENDS is not a list or a tuple
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

``PARTIAL_BACKENDS`` holds a bare dict or a dotted path rather than a list or a tuple of config dicts.
The configured backend never loads, the default protocol backend stays in place, and every page view and form action view raises ``SettingShapeError`` until the value is fixed.
Wrap the entry in a list.

Dependency injection
--------------------

DependencyCycleError
~~~~~~~~~~~~~~~~~~~~

The resolver raises ``DependencyCycleError`` when two dependencies depend on each other, whether they are registered names or the factories a callable ``Depends(factory)`` names.
Read the chain printed on the exception, remove one ``Depends`` edge, or merge the two callables.
Its subclasses ``PageContextCycleError`` and ``ComponentContextCycleError`` name context callables of one file that read each other, see :ref:`topics-context-file-order`.
See :doc:`/content/topics/dependency-injection` for request-cache interactions during form re-renders.

UnknownDependencyError
~~~~~~~~~~~~~~~~~~~~~~

The resolver raises ``UnknownDependencyError`` when ``Depends("name")`` or a bare ``Depends()`` names a dependency nothing has registered.
The message carries the dependency name, the parameter, and the callable with its source path.
When a registered name is close to the missing one, the message ends with a ``Did you mean`` hint naming it.
Register the callable with ``current_resolver().dependency("name")`` in the ``deps.py`` of an app, which the framework imports at startup, or fix the name at the ``Depends`` site.

UnansweredParameterError
~~~~~~~~~~~~~~~~~~~~~~~~

The resolver raises ``UnansweredParameterError`` when a parameter with no default is one no provider fills.
The message names the parameter, the callable, and the closest context key or URL kwarg the call received, and ``manage.py check`` reports the parameter as :checkcode:`next.deps.E008` before a request arrives.
A default in the signature marks a value that may be absent, so such a parameter takes its default instead.
The common causes are listed below.

- The parameter name is a typo of a context key or a URL kwarg.
  Fix the name, or read the value through a marker such as ``DUrl["id", int]`` that names it explicitly.

- The parameter annotation is a string the resolver cannot evaluate, a ``TYPE_CHECKING``-only import being the usual case.
  It happens under ``from __future__ import annotations`` on any supported Python, and on Python 3.14 and later without that import too, where the resolver reads the annotations of such a callable as their source text.
  Import every type a DI parameter names at module top level, and drop the future import in ``page.py``, the ``page.py`` modules that declare inherited context, ``component.py``, and provider modules if markers stop resolving.

- No registered provider covers the marker type, see `Custom marker not handled`_.

A ``DUrl`` parameter is the one marker that receives ``None`` rather than raising, when the route never captured its segment, see :doc:`/content/topics/dependency-injection`.
A parameter annotated with a request class the running server does not produce, such as ``request: ASGIRequest`` under a WSGI server, takes its default, and raises without one.
Annotate ``HttpRequest``, or name the parameter ``request`` with no annotation, unless the handler genuinely needs one concrete class.

To inspect what the resolver would actually inject, use ``resolve_call`` from ``next.testing.deps`` in a shell or test.
The snippet below resolves a callable shaped like ``fetch_note``, the ``@context("note")`` callable from the :doc:`tutorial </content/intro/tutorial02>` detail page.

.. code-block:: python
   :caption: probe.py

   from next.testing.deps import resolve_call
   from next.urls import DUrl

   def probe(note_id: DUrl["id", int]):
       return None

   resolved = resolve_call(probe, url_kwargs={"id": "1"})
   print(resolved)

Import the real ``fetch_note`` directly when the page module sits at an importable path.
``resolve_call`` returns the kwargs dict the resolver would pass to the callable.
Use ``make_resolution_context`` from the same module for finer control over the request, form, URL kwargs, or context data supplied to the resolver.

Custom marker not handled
~~~~~~~~~~~~~~~~~~~~~~~~~

Confirm that the provider class lives in the ``deps.py`` of an installed app, or in a module imported from it or from ``AppConfig.ready``.
``RegisteredParameterProvider`` registers at class creation, so a marker stays unhandled for exactly as long as the module defining its provider goes unimported.
A class that registers after the first resolve joins the provider list by priority and the affected plans recompile, so a late import costs order predictability rather than correctness.

Provider refused with a TypeError
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Handing the resolver a provider that defines no callable ``static_can_handle`` raises ``TypeError`` naming the class.
The plan compiler calls that hook on every provider, so the resolver refuses the newcomer as it joins the list rather than failing later on an unrelated callable.
Implement the method, return ``None`` for a verdict that only the resolution context settles, and return ``True`` or ``False`` when the signature alone settles it.
A ``RegisteredParameterProvider`` subclass inherits a ``None`` default and never hits this error.

Testing with custom providers
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

``reset_framework()`` drops the backends and memos the settings build.
It does not touch the provider list, so a custom provider registered in ``AppConfig.ready`` survives the call.
To swap a provider for the duration of a test, use ``override_provider`` from ``next.testing.patching``.
The context manager prepends the provider to the resolver list on entry and removes it on exit.

.. code-block:: python
   :caption: myapp/tests.py

   from django.test import TestCase
   from myapp.deps import TenantProvider

   from next.testing.patching import override_provider

   class TenantProviderTests(TestCase):
       def test_resolves_tenant(self):
           with override_provider(TenantProvider()):
               response = self.client.get("/dashboard/")
           self.assertEqual(response.status_code, 200)

See :doc:`/content/howto/test-a-component-in-isolation` for the full isolation-test setup.

URL resolution
--------------

Virtual routes and bracket directories
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A plain directory that contains only a ``template.djx`` and no ``page.py`` is a virtual route.
The router still maps it to a URL.

Captured-parameter directories (names in brackets) must serve a page, a ``page.py`` with a body or a lone ``template.djx``, at any depth the router walks, which leaves out ``_name`` folders.
A ``layout.djx`` or a ``page.py`` without a body does not count, since neither routes a URL.
Otherwise ``manage.py check`` reports :checkcode:`next.pages.E003`.

URL name not found
~~~~~~~~~~~~~~~~~~

Run ``uv run python manage.py shell`` and print ``reverse("next:page_<name>")``.
If it raises ``NoReverseMatch``, verify that the directory contains at least one of ``page.py``, ``template.djx``, or a child page, and that it sits under an active ``PAGES_DIR`` root configured in ``PAGE_BACKENDS``.

A name of a tree another URLconf mounts does not reverse on this host, and ``page_reverse_in`` takes that URLconf as ``urlconf``, see :ref:`topics-url-reversing-urlconf`.
An admin name such as ``admin:auth_user_changelist`` does not reverse while ``django.contrib.admin`` stands below ``next`` in ``INSTALLED_APPS``, which :checkcode:`next.apps.E008` reports.

UndeclaredUrlconfError on a host
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A middleware set ``request.urlconf`` to a URLconf with a ``pages()`` include, and neither ``ROOT_URLCONF`` nor ``NEXT_FRAMEWORK["URLCONFS"]`` names a URLconf that mounts the tree.
Add the dotted path of that URLconf to ``URLCONFS``, see :ref:`ref-settings-urlconfs`.

manage.py check stops with the error of a URLconf
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A URLconf that ``ROOT_URLCONF`` or ``URLCONFS`` names raised while importing, and the error leaves the command as it is, the way Django reports a broken ``ROOT_URLCONF``.
Fix the error the last frame of the traceback names.
An ``ImproperlyConfigured`` saying that ``next.urls`` is read while a served URLconf is still importing comes from a URLconf module that calls ``reverse()``, and :func:`~django.urls.reverse_lazy` takes its place there.

Captured parameter name differs from directory name
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The router normalises hyphens in directory names to underscores.
A directory named ``[my-id]`` produces the parameter ``my_id``, not ``my-id``.
Read it with a parameter named ``my_id`` annotated ``DUrl[str]``, or rename the directory to ``[my_id]`` so the two names agree.

Two pages collide under the same URL pattern
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The system check :checkcode:`next.urls.E007` reports when the same Django URL pattern is produced from multiple sources in one URLconf.
This happens when two backends each walk a directory that maps to the same logical path.
Verify that ``DIRS`` and ``APP_DIRS`` in the page backends do not overlap.

Routes do not refresh
~~~~~~~~~~~~~~~~~~~~~

The bundled ``FilePageBackend`` refreshes automatically when the dev server detects a filesystem change.
The manual ``route_manager.reload()`` call is only for a custom backend that reads routes from a non-filesystem source such as a database.
See :doc:`/content/howto/reload-routes-from-code`.

Template tags look undefined
~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The ``next.templates.NextTemplates`` backend adds ``{% form %}``, ``{% component %}``, ``{% collect_styles %}``, and related tags to the builtins of its engine.
A template of that engine never ``{% load %}`` the ``next.templatetags.*`` libraries.
If the template engine reports ``Invalid block tag`` on one of these names, confirm that a ``TEMPLATES`` entry names ``next.templates.NextTemplates`` as its ``BACKEND`` and run ``manage.py check``, which reports a missing entry as :checkcode:`next.apps.E005`.
A template rendered by another engine has none of these tags, see :ref:`ref-template-tags-backend`.

``template.djx`` edits and hot reload
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The dev watcher restarts the process when Python entrypoints such as ``page.py`` change.
Editing only ``template.djx`` or other DJX files refreshes rendered output without a full restart.
The composed template cache is invalidated by file mtime under ``DEBUG``.
With ``DEBUG`` off the cache stats nothing and holds the composition for the life of the process, so a DJX edit on a running server needs a restart or a ``page.clear_template_caches()`` call on the page manager.

Settings behaviour
------------------

STRICT_CONTEXT causes unexpected exceptions
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

When ``STRICT_CONTEXT = True`` in ``NEXT_FRAMEWORK``, any context processor that raises ``TypeError``, ``ValueError``, ``AttributeError``, or ``KeyError`` re-raises the exception instead of logging a warning and continuing.
This is recommended in production to surface misconfigured processors immediately, but can expose exceptions in third-party processors.
To debug, disable ``STRICT_CONTEXT`` temporarily and read the logged warning to identify the offending processor.
See :ref:`ref-settings` for the full description of this key.

Component modules load at startup
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

By default ``LAZY_COMPONENT_MODULES = False``, so ``AppConfig.ready`` imports every ``component.py`` under the configured component roots.
A module that raises while importing never stops the server, because the loader logs ``Could not import component module`` and records the failure, which ``manage.py check`` reports as :checkcode:`next.components.E013`.
Set ``LAZY_COMPONENT_MODULES = True`` in ``NEXT_FRAMEWORK`` to defer the imports of those roots until a component first resolves.
The flag defers the import of every routed ``page.py`` too, and the actions of pages and components are declared before the first request.
A ``_components/`` folder inside a page tree still loads its modules while the URL patterns are built.

Merged NEXT_FRAMEWORK settings are immutable
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Appending to ``next_framework_settings.PAGE_BACKENDS``, assigning into it, or mutating a nested list or mapping raises ``TypeError`` reading ``Merged NEXT_FRAMEWORK settings are immutable``.
The merge hands out frozen containers so that one caller cannot reshape the configuration every other reader sees.
Change ``settings.NEXT_FRAMEWORK`` and call ``next_framework_settings.reload()``, or wrap the change in ``override_settings``, which reloads on its own.
To edit a copy instead, ``list()`` and ``dict()`` thaw the top level and ``copy.deepcopy`` thaws a nested value all the way down.
Reading is untouched, so ``isinstance``, equality against a plain container, and ``json.dumps`` still work on a merged value.
See :ref:`ref-conf` for the rest of the contract.

System checks
-------------

``uv run python manage.py check`` runs every framework check and prints each one that fired with its code and a hint.
The check codes referenced above are defined in full in :doc:`/content/ref/system-checks`.

See also
--------

.. seealso::

   :doc:`/content/ref/system-checks` for the full check catalog.
   :doc:`/content/topics/index` for in depth guides.
   :doc:`/content/security/overview` for the checks that report a security-relevant misconfiguration.
