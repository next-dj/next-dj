.. _topics-file-router:

File router
===========

The file router scans your project for ``page.py`` and ``template.djx`` files and generates Django URL patterns from the directory tree.
It replaces the ``path()`` entry, the view, and the route name each Django page otherwise costs, the work :ref:`intro-overview` starts from.
The model follows the file-system routing of the Next.js App Router and builds its patterns for the Django URL resolver, so the routes coexist with every ``urls.py`` entry, see :doc:`/content/intro/from-django`.
Route groups and intercepting routes keep the App Router directory syntax.
A typed segment such as ``[int:id]`` picks a Django path converter, the wildcard ``[[name]]`` never matches an empty path, and every page gets a Django reverse name.

.. contents::
   :local:
   :depth: 2

Overview
--------

A directory under a configured page root becomes a URL segment.
A directory with a ``page.py`` becomes a navigable URL.
A directory with only a ``template.djx`` becomes a virtual route that renders static markup.
A bracketed segment such as ``[slug]`` is captured as a URL parameter and exposed to the page through the :doc:`dependency resolver <dependency-injection>`.

The router does not need an entry in ``urls.py`` per page.
Adding a directory adds a URL.
Renaming a directory renames the URL and its computed URL name, and :doc:`/content/howto/move-and-remove-pages` keeps the old URL answering with a redirect.
Removing a directory removes the URL.

The name of the page root itself is the ``PAGES_DIR`` value of the backend entry, so it is whatever a project sets it to.
The examples on this page use ``pages``, the shipped default, and nothing below depends on which name a project picks.

When to use the file router
---------------------------

Use it when the URL tree and the directory tree should be the same tree.
A reader learns the shape of the site from the page root alone, a new URL costs one directory, and the layout chain of a page is its ancestor directories.

The cost is that a rename is a behaviour change.
Moving a directory changes the URL, the URL name, and the layout chain at the same time, and no static check finds a ``{% url %}`` call left behind.
:doc:`/content/howto/move-and-remove-pages` keeps the old URL answering with a permanent redirect after such a move.
Reach for a hand-written Django view when a URL must stay stable across a refactor of the tree that serves it, and see :ref:`topics-pages-plain-django-views` for how the two coexist in one project.

.. _topics-file-router-shapes:

Route shapes
------------

The router recognises the routed directory shapes below, and the directory names covered in `Route groups`_ and `Intercepting routes`_ route nothing.

Plain segment.
   A directory name without brackets becomes a static URL segment.
   ``pages/blog/page.py`` answers ``/blog/``.

Captured segment.
   A directory wrapped in single brackets becomes a captured URL parameter.
   ``pages/posts/[slug]/page.py`` answers ``/posts/<str:slug>/``.

Typed captured segment.
   A captured directory with a converter prefix sets the Django path converter.
   ``pages/posts/[int:post_id]/page.py`` answers ``/posts/<int:post_id>/``.

Wildcard segment.
   A directory wrapped in double brackets becomes a ``path`` converter that swallows multiple URL segments.
   ``pages/api/[[suffix]]/page.py`` answers ``/api/<path:suffix>/``.
   A route holds at most one wildcard segment.
   A second ``[[name]]`` anywhere in the same trail leaves that page unrouted and reports :checkcode:`next.urls.E013` at check time, whatever the two names are.

The following layout shows the shapes together.

.. code-block:: text
   :caption: pages tree

   pages/
     page.py                       /
     blog/
       page.py                     /blog/
     posts/
       [slug]/
         page.py                   /posts/<str:slug>/
       [int:post_id]/
         page.py                   /posts/<int:post_id>/
     api/
       [[suffix]]/
         page.py                   /api/<path:suffix>/

Captured parameters
-------------------

The bracket syntax accepts every Django path converter.

.. list-table::
   :header-rows: 1
   :widths: 30 35 35

   * - Bracket
     - Generated converter
     - When to use
   * - ``[name]``
     - ``<str:name>``
     - Any non empty value with no slash.
   * - ``[int:name]``
     - ``<int:name>``
     - Non-negative integers, including zero.
   * - ``[slug:name]``
     - ``<slug:name>``
     - URL slugs of ASCII letters, digits, hyphens, and underscores.
   * - ``[uuid:name]``
     - ``<uuid:name>``
     - Canonical UUID strings.
   * - ``[[name]]``
     - ``<path:name>``
     - Wildcard that matches one or more segments including slashes.
       A route holds at most one, see :ref:`topics-file-router-shapes`.

A bracket label is passed to Django verbatim, so any converter registered with :func:`django.urls.register_converter` works in ``[label:name]``, as :doc:`/content/internals/url-router` describes.

A shell reads square brackets as a glob pattern, and zsh refuses one that matches no file, so a command that creates a captured directory quotes its name.

.. code-block:: bash
   :caption: shell

   mkdir -p "notes/pages/notes/[int:id]"

Windows refuses a colon in a file or directory name, so a page tree there uses the untyped ``[id]`` form and a ``DUrl["id", int]`` parameter reads the value as an ``int``, see :ref:`intro-limitations-windows-segments`.

The ``[[name]]`` wildcard requires at least one character.
A request to the parent path with no trailing segment, such as ``/api/`` for an ``api/[[suffix]]/`` route, does not match, because the Django ``path`` converter never captures an empty string.

Captured values reach Python through markers.
``DUrl[T]`` parses the captured value into the requested type and provides it to context functions and action handlers.
A ``DUrl`` parameter whose segment the route never captured receives ``None``, not its default.
``DQuery`` falls back to the default for an absent key instead, see the ``DUrl`` section of :doc:`dependency-injection`.

Hyphens in directory names are normalised to underscores in the generated URL parameter and URL name.
A ``pages/[my-id]/page.py`` route becomes the Django parameter ``<str:my_id>``, the resolver provides it as ``my_id``, and the URL name registers as ``next:page_my_id``.
Name your directories without hyphens when you want the parameter name and the directory name to match exactly.
A directory name that is no Python identifier after that normalisation, such as ``[2fa]`` or ``[user.id]``, is refused with ``InvalidURLParameterError``.
``manage.py check`` reports it twice, as :checkcode:`next.pages.E001` from the structural walk that reads the directory name and as :checkcode:`next.urls.E015` from the pattern walk that tries to turn the route into a Django path.
A directory named after a name dependency injection reserves, such as ``[form]``, ``[request]`` or ``[self]``, is refused with ``ReservedURLParameterError`` and reported as :checkcode:`next.urls.E022`.

The router does not abort on a refused route.
It logs a warning through the ``next.urls.backends`` logger that names the route and the offending ``page.py``, leaves that one page unrouted so it answers 404, and routes every other page.
The same holds for a repeated parameter name, refused with ``DuplicateURLParameterError``, so ``manage.py check`` runs and reports each refused page instead of failing on the URLconf.

.. code-block:: python
   :caption: notes/pages/posts/[int:post_id]/page.py

   from django.shortcuts import get_object_or_404
   from notes.models import Note

   from next import Depends, context
   from next.urls import DUrl

   @context("note")
   def fetch_note(post_id: DUrl[int], scope=Depends("scope")) -> Note:
       return get_object_or_404(Note.objects.visible_to(scope), pk=post_id)

``DUrl[int]`` reads the captured segment whose name matches the parameter, so ``post_id`` resolves the ``[int:post_id]`` segment and the marker coerces it to ``int``.
A plain ``post_id: int`` arrives already parsed as well, because the URL kwargs provider coerces the captured segment to the parameter annotation, so ``DUrl`` is only needed to read a segment under a different name.
The lookup goes through ``visible_to(scope)``, the ``scope`` dependency of :doc:`/content/intro/tutorial04`, so a note the visitor may not see answers 404 like a missing one.
See :doc:`dependency-injection` for the full set of ``DUrl`` forms and the coercion table.

Virtual routes
--------------

A directory that contains a ``template.djx`` without a ``page.py`` still becomes a URL.
The router renders the template directly without invoking a Python page module.

.. code-block:: text
   :caption: pages tree

   pages/
     about/
       template.djx                /about/
     legal/
       privacy/
         template.djx              /legal/privacy/

Virtual routes are useful for marketing pages, static content, and quick mockups.
A virtual route can still receive layout wrapping from any ancestor ``layout.djx``.

A directory routes nothing until a page sits in it or below it, a ``page.py`` with a body or a ``template.djx``.
``manage.py check`` warns with :checkcode:`next.forms.W012` about the outermost directory with no page and no action at any depth, one message for ``pages/a/`` however many pageless directories sit below it.
The message names what the branch holds in vain, a ``layout.djx`` that wraps no page or a ``page.py`` without a body whose ``inherit=True`` access guards no page, or opens none for ``public(inherit=True)``, or whose ``inherit_context=True`` context reaches no page.
A private ``_name/`` directory and the ``COMPONENTS_DIR`` folder hold no pages, so they leave the branch empty.
A directory with no visible file outside ``__pycache__`` at any depth counts as absent for the page checks, so the bytecode a removed page leaves behind reports nothing.

Every view the router generates, virtual routes included, carries a ``next_page_path`` attribute naming the page source.
The form dispatcher reads it when it resolves a posted origin back to the page that should re-render after a validation failure, see :doc:`/content/topics/forms/validation-rerender`.

URL names
---------

Every page receives a URL name in the ``next`` namespace.
The name is computed from the URL path with the leading slash removed and each segment separated by an underscore.
Captured segments contribute their parameter name without the brackets.

.. list-table::
   :header-rows: 1
   :widths: 50 50

   * - File
     - URL name
   * - ``pages/page.py``
     - ``next:page_``
   * - ``pages/blog/page.py``
     - ``next:page_blog``
   * - ``pages/posts/[slug]/page.py``
     - ``next:page_posts_slug``
   * - ``pages/posts/[int:post_id]/page.py``
     - ``next:page_posts_int_post_id``
   * - ``pages/api/[[suffix]]/page.py``
     - ``next:page_api_suffix``

The trailing underscore on the root page name is intentional.
``reverse('next:page_')`` resolves the root page.

A tree a URLconf places through ``pages()`` names its pages in a namespace of its own and without the prefix, see `Placing application trees`_.

A typed captured segment keeps its converter label in the URL name.
``[int:post_id]`` becomes ``posts_int_post_id``, not ``posts_post_id``, because the name is computed from the raw segment text.

The ``page_`` prefix comes from the ``URL_NAME_TEMPLATE`` setting.
Its default is ``page_{name}``, where ``{name}`` is the underscore-joined path computed above.
Set it to change the prefix for every file-routed page at once.

.. code-block:: python
   :caption: config/settings.py, the NEXT_FRAMEWORK setting

   NEXT_FRAMEWORK = {
       "URL_NAME_TEMPLATE": "route_{name}",
   }

With this value ``pages/blog/page.py`` registers as ``next:route_blog``.
The placeholder ``{name}`` must appear in the template so each page still gets a distinct name.

Reverse them through the standard ``{% url %}`` tag or with ``page_reverse``.
See :doc:`url-reversing` for the Python side.

Page roots
----------

The router resolves routes from application directories and from project directories listed in ``DIRS``.
A third shape covers the project that has neither, and it is described last.

App directories.
   When ``APP_DIRS`` is ``True`` the router scans each installed application for a directory named ``PAGES_DIR``.
   ``PAGES_DIR`` and ``APP_DIRS`` are required on every ``FilePageBackend`` entry, and :checkcode:`next.urls.E010` and :checkcode:`next.urls.E011` report a missing one.
   A backend that is not a file router carries only ``BACKEND``, and any other key on that entry reports :checkcode:`next.conf.E001`.
   In the tutorial it is set to ``pages``, so the router scans ``notes/pages/``.
   Applications are resolved through Django's application registry, so an ``INSTALLED_APPS`` entry written as an ``AppConfig`` path such as ``notes.apps.NotesConfig`` scans the same ``notes/pages/`` directory as the plain ``notes`` entry, and both are reported as ``App 'notes'``.
   The scanned directory is the one the registry reports for the application, so an ``AppConfig`` that declares its own ``path`` moves the scan with it, and an application shipped as a namespace package is scanned like any other.
   Django's own applications and ``next`` itself are never scanned, so the packages they ship cannot contribute routes.

   A directory reachable both as an application tree and through ``DIRS`` is routed twice, once under each root, which the :checkcode:`next.urls.E007` system check reports as a URL pattern conflict.
   The page checks report each file once, however many roots reach it.

Project directories.
   The ``DIRS`` list adds absolute or project-relative paths to the scan.
   The router walks each directory in order and registers every ``page.py`` and ``template.djx`` it finds.

Fallback root.
   With ``APP_DIRS`` set to ``False`` and no usable path entry in ``DIRS``, the router falls back to scanning ``BASE_DIR / PAGES_DIR``.
   This shape serves a project that keeps every page in a single tree without a page-bearing application.

.. code-block:: python
   :caption: config/settings.py, the NEXT_FRAMEWORK setting for pages without applications

   NEXT_FRAMEWORK = {
       "PAGE_BACKENDS": [
           {
               "BACKEND": "next.urls.FilePageBackend",
               "APP_DIRS": False,
               "DIRS": [],
               "PAGES_DIR": "pages",
           }
       ]
   }

With this configuration the router serves every page under ``<BASE_DIR>/pages/``.

You can use both sources at once.
URL patterns are built in this order, first from application directories then from each entry in ``DIRS``, and a tree that ``pages()`` places under a prefix leads both, as :ref:`topics-file-router-tree-order` describes.
If two routes of one URLconf convert to exactly the same Django path string the system check :checkcode:`next.urls.E007` reports the conflict, whether they come from one tree or several.
The comparison is string equality after bracket conversion, so semantic overlap between typed converters stays silent, and ``posts/[int:id]`` next to ``posts/[id]`` is not reported.

.. code-block:: python
   :caption: config/settings.py, the BASE_DIR and NEXT_FRAMEWORK settings

   from pathlib import Path

   BASE_DIR = Path(__file__).resolve().parent.parent

   NEXT_FRAMEWORK = {
       "PAGE_BACKENDS": [
           {
               "BACKEND": "next.urls.FilePageBackend",
               "APP_DIRS": True,
               "DIRS": [str(BASE_DIR / "chrome")],
               "PAGES_DIR": "pages",
               "OPTIONS": {
                   "context_processors": [
                       "myapp.context_processors.global_context",
                   ],
               },
           }
       ]
   }

The ``OPTIONS`` block accepts a list of Django context processor paths.
Each processor contributes values to every template that the router renders.

DIRS entry types
~~~~~~~~~~~~~~~~

Each entry in ``DIRS`` is classified by ``next.utils.classify_dirs_entries`` before the router uses it.
``DIRS`` itself is a sequence of such entries, and a bare string in its place raises ``next.errors.InvalidDirsError`` rather than splitting into one entry per character.

Path entry.
   An absolute path, or a relative path that resolves to an existing directory under ``settings.BASE_DIR``.
   The router walks this directory as an additional page root alongside the application directories.

Segment entry.
   A bare name with no path separator, such as ``"api"`` or ``"drafts"``, that does not resolve to an existing directory.
   The router adds it to the set of directory names it skips during the file walk, preventing those directories from becoming URL segments.
   A name that starts with an underscore needs no entry, because such a directory is private already, see :ref:`topics-file-router-private-folders`.

.. code-block:: python
   :caption: config/settings.py, the NEXT_FRAMEWORK setting that skips a directory by name

   NEXT_FRAMEWORK = {
       "PAGE_BACKENDS": [
           {
               "BACKEND": "next.urls.FilePageBackend",
               "DIRS": ["drafts"],
               "APP_DIRS": True,
               "PAGES_DIR": "pages",
           }
       ]
   }

In the example above, any directory named ``drafts`` under any application's page root is silently skipped.
No URL is registered for it and the file walk does not descend into it.

.. warning::

   A bare name is a page root when ``BASE_DIR`` holds a directory of that name and a skip rule when it does not.
   A root that a deploy image leaves out therefore turns into a skip rule with no error.
   Spell a root as an absolute path, such as ``BASE_DIR / "shared"``, or with a separator, so that a missing directory reports :checkcode:`next.urls.E024` instead.

.. _topics-file-router-trees:

Placing application trees
-------------------------

An application page tree routes at one of the places below.

Root.
   By default the ``PAGES_DIR`` tree of every installed application routes from the point where the URLconf includes ``next.urls``, so the first directory of the tree is the first URL segment.

URLconf.
   The project places one tree anywhere in a ``urls.py`` through ``pages()``, and that tree leaves ``next.urls``.

``manage.py routes`` prints the result, one row per address of a page with its URL, name, file, and access, see :doc:`/content/ref/management`.

The pages() include
~~~~~~~~~~~~~~~~~~~

``pages()`` from ``next.urls`` returns what :func:`~django.urls.include` returns, so :func:`~django.urls.path` places one application tree under any route of the project.

.. code-block:: python
   :caption: config/urls.py

   from django.urls import include, path

   from next.urls import pages

   urlpatterns = [
       path("staff/", pages("audit")),
       path("staff/history/", pages("audit", "history", namespace="audit_history")),
       path("", include("next.urls")),
   ]

The first argument is the label or the dotted name of an installed application, and the optional second names one of its subdirectories as one plain directory name.
Without it ``pages()`` places the ``PAGES_DIR`` tree of the application, with ``PAGES_DIR`` read from the first file router of ``PAGE_BACKENDS``.
A subdirectory other than ``PAGES_DIR``, such as ``history/`` above, routes only through a ``pages()`` include.
Both arguments resolve while the URLconf imports, the way ``include()`` fails on a missing module.
An unknown application raises ``LookupError``, and a subdirectory that is missing, holds a separator, or is ``""``, ``"."``, or ``".."`` raises ``ImproperlyConfigured``.

.. code-block:: text
   :caption: audit application

   audit/
     apps.py
     pages/
       page.py                     /staff/
       log/
         page.py                   /staff/log/
     history/
       page.py                     /staff/history/

A converter in the route above ``pages()`` reaches every page of the tree as a URL kwarg, as it does for any :func:`~django.urls.include`, through a plain parameter or ``DUrl``.
A page directory that captures a name the route already captures, such as ``history/[int:wallet]/`` under ``path("w/<int:wallet>/", pages(...))``, makes one value overwrite the other, and the checks report :checkcode:`next.urls.E021`, naming the page and the include.

The pages of a ``pages()`` tree register in a namespace named after the application label, without the outer prefix.
``page_reverse("", namespace="audit")`` answers ``/staff/`` and ``{% url "audit:page_log" %}`` answers ``/staff/log/``.
A second tree of the same application needs a namespace of its own, which the ``namespace`` keyword sets, as ``audit_history`` does above.
A layout, a context, an access declaration, or a breadcrumb of one tree never reaches the pages of another, see :ref:`topics-access-tree-boundary` and :doc:`/content/topics/seo/breadcrumbs`.

One tree may be included twice, each include under a namespace of its own, such as ``pages("audit", namespace="one")`` under ``one/`` and ``pages("audit", namespace="two")`` under ``two/``.
Its pages then answer under both prefixes, while the sitemap lists the tree as one section, built from the include the URLconf lists first, so only the URLs under ``one/`` appear in it.
The checks that compare a page with the kwargs of its route, such as :checkcode:`next.deps.W001`, :checkcode:`next.deps.E007`, and :checkcode:`next.deps.E008`, judge such a tree under every include, so a kwarg that one include captures and another does not is reported.

The router finds every ``pages()`` include by walking ``ROOT_URLCONF`` and each URLconf :ref:`NEXT_FRAMEWORK["URLCONFS"] <ref-settings-urlconfs>` lists, nested ``include()`` calls included.
An include in a module none of them reaches takes no tree out of ``next.urls``.
Under :func:`~django.conf.urls.i18n.i18n_patterns` the walk reads the language prefix in ``LANGUAGE_CODE``, so the routes it records, and the URLs ``manage.py routes`` prints, carry the prefix of that language.
The routes of ``include("next.urls")`` follow a new ``ROOT_URLCONF`` only once the routers reload, which :func:`~django.test.override_settings` triggers and pytest-django's ``@pytest.mark.urls`` does not, see :ref:`topics-testing-urlconf`.

.. _topics-file-router-urlconfs:

Several URLconfs
~~~~~~~~~~~~~~~~

A middleware may set ``request.urlconf`` to serve a host, such as a subdomain, from a URLconf of its own, see :doc:`django:topics/http/urls`.
Django reads that attribute per request and keeps no list of its values, so the project names each such URLconf in the ``URLCONFS`` setting.

.. code-block:: python
   :caption: config/settings.py

   ROOT_URLCONF = "config.urls"
   NEXT_FRAMEWORK = {"URLCONFS": ["config.blog_urls"]}

The framework then reads the ``pages()`` includes of ``config.urls`` and ``config.blog_urls`` alike, so the pages of both have their access, their actions, their assets, and their checks.
``manage.py routes`` shows which URLconf serves which address in a ``URLconf`` column.

The rules below decide where a tree answers.

- A tree that ``pages()`` places in any of these URLconfs leaves ``next.urls`` on every host, so a tree wanted on two hosts has a ``pages()`` include in both URLconfs.
- A tree no ``pages()`` names answers under each of these URLconfs that includes ``next.urls``.
- Each URLconf with a ``pages()`` include also includes ``next.urls``, which carries the action, CSRF, and route table endpoints of its pages, and :checkcode:`next.urls.W001` reports one that does not.
- Two trees may answer at one path in different URLconfs, and :checkcode:`next.urls.E007` reports only the conflicts inside one.

The first resolve under a URLconf whose ``pages()`` tree none of these URLconfs mounts raises ``UndeclaredUrlconfError``, and the error names the setting to extend.
A URLconf built per request, as multi-tenant packages do, needs no entry of its own while a listed URLconf mounts the same trees.

A reversed address belongs to the URLconf of the request and to its language, the action URL of a form included, see :ref:`topics-url-reversing-urlconf` for a link to another host.
:ref:`ref-urls-served` states the contract in full, and :doc:`/content/howto/serve-a-subdomain-from-its-own-urlconf` builds a project with two hosts.

.. _topics-file-router-tree-order:

Route order across trees
~~~~~~~~~~~~~~~~~~~~~~~~

Inside ``next.urls`` the application trees route first, in ``INSTALLED_APPS`` order, then the ``DIRS`` roots.
A ``pages()`` tree routes where its URLconf lists it, under Django's first-match rule, so a ``[slug]`` or ``[[rest]]`` page at the root of ``next.urls`` never shadows a tree a ``pages()`` include placed above it.

.. _topics-file-router-private-folders:

Private folders
---------------

A directory whose name starts with an underscore is private.
The router never enters it, so nothing below it becomes a URL, and the page checks skip it too.
``pages/_drafts/page.py`` routes nowhere, and a private folder at any depth keeps its whole subtree out of the URL map.

The default components folder ``_components`` is one such directory, and the router registers it as a component root while it skips it as a route.
The router shares its file walk with the components backend, and the folder name comes from ``COMPONENTS_DIR`` on the first ``COMPONENT_BACKENDS`` entry.
A ``COMPONENTS_DIR`` without a leading underscore is skipped as a route all the same, by its exact name.

A ``COMPONENT_BACKENDS`` list that is empty, or whose first entry carries no ``COMPONENTS_DIR``, leaves the router with no name to skip, and every file-router entry then refuses to build.
The manager logs that refusal and skips the entry, so the symptom is a project that serves no file-routed page at all.

.. _topics-file-router-route-groups:

Route groups
------------

A directory named with an identifier in parentheses is a route group.
``(auth)`` and ``(marketing-site)`` are groups.
The name starts with a letter or an underscore and continues with letters, digits, underscores, or hyphens.
Any other parenthesised name reports :checkcode:`next.pages.E043`, and the router routes it literally, parentheses included, or skips it when it opens with ``(.`` like a malformed intercept.

A group adds nothing to the URL and nothing to the URL name.
``pages/(auth)/login/page.py`` answers ``/login/`` and registers as ``next:page_login``, so moving a page into or out of a group changes neither.
Reversing the group spelling, such as ``page_reverse("(auth)/login")``, raises.

.. code-block:: text
   :caption: pages tree

   pages/
     (auth)/
       layout.djx
       login/
         page.py                     /login/
       logout/
         page.py                     /logout/
     (app)/
       page.py                       /
       [int:id]/
         page.py                     /<int:id>/
       new/
         page.py                     /new/

The router flattens a group into the level that holds it.
The pages of the directory come first, then the pages of its groups in name order with nested groups depth first, then the children.
The groups share one level with their siblings, so ``(app)/page.py`` serves the URL of ``pages/`` itself.
A group page with a body that sits beside a page of its parent serves the same URL, and two groups that route one trail do the same.
Both report :checkcode:`next.urls.E007`, whose hint explains that a group leaves the URL.

What a group scopes follows the file system and not the URL.

Layouts.
   A ``layout.djx`` in a group wraps every page below the group.
   A group with a ``{% layout root %}`` layout gives its pages a document of their own, see :ref:`topics-layouts-root`.

Access and context.
   An ``inherit=True`` access rule and an ``inherit_context=True`` context of a group ``page.py`` reach every page below the group, see :doc:`/content/topics/access` and :doc:`/content/topics/context`.
   A group ``page.py`` without a body routes nothing, and its declarations still fold into the pages below.

Components.
   A ``_components`` folder in a group is visible below the group only.
   The root ``_components`` folder stays global, see :doc:`/content/topics/components`.

A private folder keeps its meaning around a group.
``_private/(x)`` is never routed and ``(x)/_private`` is skipped.
A group may sit under a captured segment and a captured segment may sit under a group.
A group at the top of a ``pages()`` tree adds nothing to the prefix of the include.

Breadcrumb and sitemap trails are URL trails, so they hold no group.
A group ``page.py`` gives no crumb of its own, and its title and other metadata still fold into the pages below.
A breadcrumb declared in the ``page.py`` of a group reports :checkcode:`next.pages.W023`, see :doc:`/content/topics/seo/breadcrumbs`.
``@sitemap.items`` names the URL trail without the group.

A static logical name keeps the group.
``pages/(auth)/login/page.css`` is named with ``(auth)`` in its path, so moving a page into a group renames its assets while the URL stays.
Two groups can each hold a ``layout.css`` without a collision, see :doc:`/content/topics/assets/name-resolution`.

``manage.py check`` reports :checkcode:`next.pages.W024` for a group that holds one routed directory and nothing else, since the group changes nothing.
A group that holds files but no page and no action reports :checkcode:`next.forms.W012`, as any such directory does.
:doc:`/content/ref/system-checks` lists every code.

.. _topics-file-router-intercepts:

Intercepting routes
-------------------

An intercepting route is a directory that names the page it opens over.
It lets a link open the page of another URL, such as a photo, as a modal over the current page while the URL stays the honest URL of that page.

The directory name is one marker followed by the segment it targets.
The marker is ``(.)``, ``(..)`` repeated, or ``(...)``, and the kinds never mix.
A bare marker or a mixed one reports :checkcode:`next.pages.E043`.

The scope of an intercept is the URL trail, without groups, of the directory that holds the intercept directory.
The marker counts levels from that scope.

.. list-table::
   :header-rows: 1
   :widths: 20 40 40

   * - Marker
     - Directory
     - Target trail
   * - ``(.)``
     - ``feed/(.)photo/``
     - ``feed/photo``
   * - ``(..)``
     - ``feed/(..)photo/``
     - ``photo``
   * - ``(..)(..)``
     - ``a/b/(..)(..)photo/``
     - ``photo``
   * - ``(...)``
     - ``feed/(...)photo/``
     - ``photo``

A ``(..)`` that climbs above the tree root reports :checkcode:`next.pages.E045` and the router drops the intercept.
``(...)`` always starts at the root of the page tree that holds the intercept.

The subtree below an intercept directory walks with the trail seeded to the target.
``feed/(.)photo/[id]/page.py`` targets ``feed/photo/[id]``.

.. code-block:: text
   :caption: pages tree

   pages/
     feed/
       page.py                       /feed/
       photo/
         [id]/
           page.py                   /feed/photo/<str:id>/
       (.)photo/
         [id]/
           page.py                   opens over /feed/photo/<str:id>/

The target must match a routed trail of the same page tree exactly.
``[id]`` does not match ``[int:id]``, and a trail from another tree or a ``pages()`` mount does not match either.
An intercept with no target reports :checkcode:`next.pages.E044`, and the hint says why.
A group inside an intercept directory flattens as anywhere else, and a group around an intercept leaves the scope.
An intercept directory inside another intercept directory is never read and reports :checkcode:`next.pages.E046`.

An intercept is never routed.
It holds no URL pattern, no URL name, no :checkcode:`next.urls.E007` conflict, and no sitemap entry.
The router imports its ``page.py``, so the context, the metadata, the actions, and the access rules it declares register like those of any page.

An intercept answers a zone request of its target.
A link such as ``<a href="/feed/photo/7/" data-next-layer="photo-modal">`` asks for the target URL with the zone name, and the server renders the zone of the first intercept that declares it, unless the target declares that zone itself.
The page of the intercept renders the zone alone, with no layout around it, so a ``layout.djx`` inside an intercept directory reports :checkcode:`next.pages.W026`.
A full request of the same URL renders the real target page.
:ref:`topics-partial-rendering-layers` covers the layer that hosts the zone and :doc:`/content/howto/open-a-page-as-a-modal-over-another` walks through a recipe.

An intercept whose template fails to compose is skipped when a zone is requested, and :checkcode:`next.partial.E007` reports it.
Intercept pages are part of discovery, so :checkcode:`next.pages.E007`, :checkcode:`next.partial.E007`, and the ``DObject`` checks cover them against the kwargs of the target, and their actions register with the rest.
The development server restarts when an intercept page is added, removed, or renamed.

The page of an intercept is a view of its target.
Its markup follows its own directory, its context follows the target, see :ref:`topics-context-intercepts`, and its access joins the rule of the target with its own chain, see :ref:`topics-access-intercepts`.
Its template reaches the forms and actions of the target page, see :doc:`/content/topics/forms/actions`.
The metadata of the target folds under its own, so a modal without metadata of its own carries the title of the target.
:doc:`/content/ref/system-checks` lists the checks of intercepts, :checkcode:`next.pages.E044` to :checkcode:`next.pages.E048`, :checkcode:`next.partial.E012`, :checkcode:`next.partial.E013`, :checkcode:`next.pages.W026`, and :checkcode:`next.pages.W032`.

Multiple backends
-----------------

The settings list accepts more than one backend.
Each backend can read from a different directory, register a different ``PAGES_DIR``, or use a custom subclass.

.. code-block:: python
   :caption: config/settings.py, the NEXT_FRAMEWORK setting

   NEXT_FRAMEWORK = {
       "PAGE_BACKENDS": [
           {
               "BACKEND": "next.urls.FilePageBackend",
               "APP_DIRS": True,
               "PAGES_DIR": "pages",
           },
           {
               "BACKEND": "next.urls.FilePageBackend",
               "APP_DIRS": True,
               "PAGES_DIR": "admin_pages",
           }
       ]
   }

Two backends produce two independent sets of URLs.
Resolution preserves the concatenated list order.
The first match wins.
Both backends emit the same signals and follow the same naming rules.

Route order
-----------

Within one tree a static directory always routes before a parameter sibling, and a parameter sibling before a catch-all.
``pages/blog/about/`` therefore answers ``/blog/about/`` even though ``pages/blog/[slug]/`` matches that path too.
Among siblings of the same kind the more specific one routes first, ``post-[id]`` before ``[slug]`` and ``[int:id]`` before ``[str:key]``, and the name decides the rest, so the order is the same on every file system.
A route group flattens into the level that holds it before the ranking, so the children of a group rank with their siblings and ``(app)/[id]/`` does not shadow ``new/``.
A child of the directory itself stays ahead of a group child of equal rank, and an intercept directory never ranks because it routes nothing.
Directories of one segment name, in the plain tree and in groups, rank their children together, so ``(admin)/shop/new/`` still wins over ``shop/[slug]/``.
Inside ``next.urls`` the framework endpoints under ``/_next/`` route ahead of every page, so a root ``[[rest]]`` page of ``next.urls`` cannot swallow them, while a ``pages()`` tree listed above the include can, which :checkcode:`next.urls.E020` reports.
See :doc:`/content/internals/url-router` for the complete rule.

Resolution performance
----------------------

URL resolution scales with the depth of the request path, not with the number of registered pages.
A static route resolves through one dictionary lookup, and a parameterised route resolves through a walk over a trie of path segments that yields a handful of candidates.
The final match runs through standard Django pattern resolution, so converters and first-match-wins ordering behave as in plain Django.
Setting ``URL_RESOLVER`` in ``NEXT_FRAMEWORK`` to ``"django.urls.resolvers.URLResolver"`` restores the plain linear scan.
See :doc:`/content/internals/url-router` for the algorithm and :doc:`/content/ref/settings` for the setting.

Common patterns
---------------

Single page application root
~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A single ``pages/page.py`` registers the empty path ``/``.
The router treats it as the default URL for the project.

Static content section
~~~~~~~~~~~~~~~~~~~~~~

Use virtual routes for marketing pages and legal copy.
The directory holds only a ``template.djx``, no Python required.

Per project page tree
~~~~~~~~~~~~~~~~~~~~~

Place a layout and one ``page.py`` under ``chrome/`` and add ``chrome`` to ``DIRS``.
The result is a project-level shell that wraps every application page.
See :doc:`multi-project` for the full pattern.

Hot reload
----------

A backend that reads from a database or other dynamic source needs to rebuild its pattern list when the data changes.
``route_manager.reload()`` rebuilds every backend and clears the Django URL resolver cache, and the call is idempotent.
The rebuild emits ``page_backend_loaded`` once per instantiated ``PAGE_BACKENDS`` entry, with the resolved router class as sender and the entry copy and the built instance as payload.
Each invocation then emits a ``routes_reloaded`` signal with the manager class as sender, so long lived processes can listen for it to refresh cached URL references.
A receiver of that signal that rebuilds again calls ``route_manager.reload(notify=False)``, which skips ``page_backend_loaded``, the URL-cache clear, and ``routes_reloaded``, so the receiver does not re-enter itself.

A reload also happens without an explicit call.
The framework holds a :data:`~django.test.signals.setting_changed` receiver that reloads every router when ``INSTALLED_APPS``, ``ROOT_URLCONF``, or ``BASE_DIR`` moves, because a file router caches its patterns per application name, reads the ``pages()`` includes of the served URLconfs, and places its relative ``DIRS`` roots under ``BASE_DIR``.
A test that swaps the application list or the URLconf with :func:`~django.test.override_settings` therefore gets the routes of the swapped value rather than the ones built before it.
See :doc:`/content/internals/url-router` for the full reload order and :doc:`/content/ref/signals` for the signal payloads.

Rebuilding drops the cached patterns, so the next request walks every page tree configured in ``PAGE_BACKENDS`` again.
A burst of model writes that each triggers a reload can dominate that request.
Receivers should debounce or batch invocations when one logical change triggers many model signals at once.
See :doc:`/content/howto/reload-routes-from-code` for the model-signal receiver that triggers the reload.

System checks
-------------

The router and ``next.pages`` check the tree the router scans on every ``uv run python manage.py check``, so a malformed backend entry, a misnamed directory, a ``page.py`` with nothing to serve, or two routes that share a path or a reverse name fail at startup rather than on a request.
Two routes share a path only when they convert to the same Django path string, so ``posts/[int:id]`` beside ``posts/[id]`` passes.
See the URLs and Pages sections of :ref:`ref-system-checks` for every check and the condition of each code.

Extension points
----------------

The surfaces below replace or augment the router.

- ``next.urls.PageBackend`` is the abstract contract for any source of URL patterns.
- ``next.urls.FilePageBackend`` is the default file-based implementation.

A custom backend is named by its dotted path under ``PAGE_BACKENDS``, exactly as every other backend family is named, and it takes that entry as its single constructor argument.

Subclass ``FilePageBackend`` to add additional patterns or augment URL names without writing a backend from scratch.
See :doc:`extending` for a worked example.

Database driven routes
----------------------

A hybrid backend combines file routes with routes built from database rows.
Subclass ``FilePageBackend`` and override ``generate_urls`` to call ``super().generate_urls()`` for the file routes, then append one named pattern per row.
The base method returns a fresh list on every call, so appending to it never mutates the cached file routes.
Register the backend in ``PAGE_BACKENDS`` and call ``route_manager.reload()`` from a model signal so the row-derived patterns rebuild when the data changes.

See :doc:`/content/howto/write-a-page-backend` for the full worked recipe.

See also
--------

.. seealso::

   :doc:`url-reversing` for building URLs in Python and templates.
   :doc:`/content/howto/add-a-page` for a one page recipe.
   :doc:`/content/howto/serve-an-application-under-a-prefix` for a tree under a prefix.
   :doc:`project-layout` for the files of an application and the trees of a growing project.
   :doc:`access` for the access a ``page.py`` declares over a directory of a tree.
   :doc:`/content/howto/reload-routes-from-code` for hot reload mechanics.
   :doc:`/content/internals/url-router` for the parser, dispatcher, and signal flow.
   :doc:`/content/ref/urls` for the public API.
