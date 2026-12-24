.. _intro-install:

Installation
============

This page installs next.dj, configures the page backend, and verifies that the file router is reachable.
It scaffolds a new Django project on the way, so a project that already exists starts at :ref:`intro-install-installed-apps` and keeps its own layout, and :doc:`/content/howto/adopt-in-an-existing-project` moves such a project over one section at a time.
By the end the project renders a single page from the filesystem and is ready for :doc:`tutorial01`.

A captioned code block on this page and in the tutorial holds the complete content of the named file.
A block that shows only a fragment says so in its caption, for example ``config/settings.py, the INSTALLED_APPS list``.

Requirements
------------

- Python 3.12 or newer (3.12, 3.13, 3.14, 3.15 tested).
- Django 5.2, 6.0, or 6.1.
- Python 3.15 requires Django 6.1.3 or newer.
  Django 5.2 (5.2.8 or newer on Python 3.14) and 6.0 support Python 3.12 to 3.14.
- An ASGI or WSGI server compatible with the Django version in use.

next.dj extends Django.
It does not replace the ORM, migrations, admin, or auth (:ref:`intro-overview-django-unchanged`).

Create the project folder
-------------------------

Both installers need an environment to install into.
``uv`` reads a ``pyproject.toml`` from the current directory, and ``pip`` installs into the active virtualenv.
Create the folder first, then initialise the environment inside it.

.. code-block:: bash
   :caption: shell, uv

   mkdir notes-site
   cd notes-site
   uv init --bare --python 3.12

.. code-block:: bash
   :caption: shell, pip

   mkdir notes-site
   cd notes-site
   python3.12 -m venv .venv
   source .venv/bin/activate

Any interpreter from the supported range works in place of ``python3.12``.
On Windows the activation command is ``.venv\Scripts\activate``, and a typed URL segment needs another directory name, see :ref:`intro-limitations-windows-segments`.
Running ``uv add`` in a folder without a ``pyproject.toml`` fails with ``No pyproject.toml found in current directory or any parent directory``, which is what this step prevents.

Later commands on this page carry a ``uv run`` prefix.
Drop that prefix when an activated virtualenv already puts ``python`` and ``django-admin`` on the path.
A project that already has a manifest or an environment skips this section.

Install the package
-------------------

Install the project package from PyPI.

.. code-block:: bash
   :caption: shell

   uv add next.dj
   # or
   pip install next.dj

Some installers normalise dots to hyphens in wheel and cache paths.
The import path is always ``next``.

The tutorial needs nothing else, and the extras for testing, realtime, and compression are listed in :ref:`intro-install-optional`.

Create a Django project
-----------------------

A reader without a Django project scaffolds one in the folder created above.

.. code-block:: bash
   :caption: shell

   uv run django-admin startproject config .
   uv run python manage.py startapp notes

The tutorial uses ``config`` as the project package and ``notes`` as the first application.
The same instructions work with any other names once the imports follow them.

.. _intro-install-installed-apps:

Add next.dj to INSTALLED_APPS
-----------------------------

Open ``config/settings.py`` and register both ``next`` and the project application in :doc:`INSTALLED_APPS <django:ref/settings>`.
``next`` sits above ``django.contrib.staticfiles`` so that its ``runserver`` command wins.
The tutorial needs nothing more about that order, and :ref:`intro-install-app-order` gives the reason for later reading.

.. code-block:: python
   :caption: config/settings.py, the INSTALLED_APPS list

   INSTALLED_APPS = [
       "django.contrib.auth",
       "django.contrib.contenttypes",
       "django.contrib.sessions",
       "django.contrib.messages",
       "next",
       "django.contrib.staticfiles",
       "notes",
   ]

The list above is what the project scaffolded in the previous section needs.
A project that already exists keeps its own entries and adds a single ``next`` entry.
The list drops ``django.contrib.admin`` because next.dj does not require the admin site, so a project that uses the admin keeps that entry, above ``next``, see :doc:`/content/howto/integrate-django-admin`.

The ``next`` app registers its system checks and the reload hooks of the development server at startup.
The template backend and the finder of co-located assets are settings the project writes itself, as the next sections show.

.. _intro-install-templates:

Configure TEMPLATES
-------------------

Name the next.dj template backend in the :doc:`TEMPLATES <django:ref/settings>` entry of the project.

.. code-block:: python
   :caption: config/settings.py, the TEMPLATES list

   TEMPLATES = [
       {
           "BACKEND": "next.templates.NextTemplates",
           "DIRS": [],
           "APP_DIRS": True,
           "OPTIONS": {
               "context_processors": [
                   "django.template.context_processors.request",
                   "django.contrib.auth.context_processors.auth",
                   "django.contrib.messages.context_processors.messages",
               ],
           },
       },
   ]

``NextTemplates`` is Django's ``DjangoTemplates`` with every next.dj tag library added to the ``builtins`` option, so templates use the tags without ``{% load %}``.
It takes the same ``OPTIONS`` as ``DjangoTemplates`` and passes them on unchanged.
The ``builtins`` the project lists come after the framework libraries, so a project tag of the same name wins.
It reads templates through its own loaders, so leave ``loaders`` out, or list only the ``next.djx`` loaders, see :ref:`ref-template-tags-backend`.
Pages, layouts, and components compile on the first entry that names it, so the admin and every other Django view keep rendering through it as well.
``manage.py check`` reports :checkcode:`next.apps.E005` when no entry names it.

.. _intro-install-finders:

Configure STATICFILES_FINDERS
-----------------------------

List the next.dj finder after Django's own finders in :doc:`STATICFILES_FINDERS <django:ref/settings>`.

.. code-block:: python
   :caption: config/settings.py, the STATICFILES_FINDERS list

   STATICFILES_FINDERS = [
       "django.contrib.staticfiles.finders.FileSystemFinder",
       "django.contrib.staticfiles.finders.AppDirectoriesFinder",
       "next.assets.NextStaticFilesFinder",
   ]

``NextStaticFilesFinder`` serves the CSS and JavaScript files that sit next to pages, layouts, and components under the ``next/`` static namespace, and Django's ``AppDirectoriesFinder`` serves the client runtime the ``next`` app ships.
``manage.py check`` reports :checkcode:`next.assets.E011` when no entry names the next.dj finder.

Configure NEXT_FRAMEWORK
------------------------

The defaults already scan a ``pages/`` tree in every installed app, and a ``_components/`` folder placed inside that tree holds the components of the app, so the tutorial needs no ``NEXT_FRAMEWORK`` setting.
The file router walk registers each ``_components/`` folder it encounters while walking the page tree, so the component backend needs no separate ``APP_DIRS`` flag.
The block below spells the defaults out and changes nothing.

.. code-block:: python
   :caption: config/settings.py, the optional NEXT_FRAMEWORK dict

   NEXT_FRAMEWORK = {
       "PAGE_BACKENDS": [
           {
               "BACKEND": "next.urls.FilePageBackend",
               "APP_DIRS": True,
               "PAGES_DIR": "pages",
           }
       ],
       "COMPONENT_BACKENDS": [
           {
               "BACKEND": "next.components.FileComponentsBackend",
               "DIRS": [],
               "COMPONENTS_DIR": "_components",
           }
       ],
   }

Components are covered in :doc:`tutorial03` and both keys in :ref:`ref-settings`.

Keep ``django.template.context_processors.request`` in the ``OPTIONS`` of that ``TEMPLATES`` entry.
A fresh ``django-admin startproject`` already includes it, and ``manage.py check`` reports :checkcode:`next.pages.E009` if it is missing.

.. _intro-install-router:

Include the router
------------------

Forward all unmatched URLs to next.dj by replacing ``config/urls.py`` with the file below.
This replacement also removes the ``admin`` import that ``startproject`` generated, which pairs with dropping ``django.contrib.admin`` from ``INSTALLED_APPS`` above.
A project that already has routes keeps its ``urlpatterns`` and appends the ``include`` line as the last entry.

.. code-block:: python
   :caption: config/urls.py

   from django.urls import include, path

   urlpatterns = [
       path("", include("next.urls")),
   ]

.. note::

   Without this ``include("next.urls")`` edit Django never reaches the file router.
   Every page returns a 404 until the line is in place.

URLs declared above the ``include`` keep working.
Links to them load as documents, as they did before, because the client router takes over only the links to pages of the file router.
Anything not matched by Django falls through to the file router, which resolves it against the ``pages/`` tree.

Create the first page
---------------------

Create one page in the ``notes`` application to confirm the wiring.
The ``pages/`` directory is created by hand and needs no ``__init__.py``, because the framework loads each ``page.py`` by its path.

.. code-block:: bash
   :caption: shell

   mkdir -p notes/pages

.. code-block:: python
   :caption: notes/pages/page.py

   from next import context

   @context("title")
   def page_title() -> str:
       return "Notes"

.. code-block:: jinja
   :caption: notes/pages/template.djx

   <!doctype html>
   <html>
     <body>
       <h1>{{ title }}</h1>
     </body>
   </html>

The directory ``notes/pages/`` is the page root for the application.
The ``page.py`` plus ``template.djx`` pair turns the empty path into a rendered URL.

Run the server
--------------

Apply Django migrations and start the development server.
A fresh ``startproject`` configures SQLite by default, so ``migrate`` creates the ``db.sqlite3`` file in the project root.

.. code-block:: bash
   :caption: shell

   uv run python manage.py migrate
   uv run python manage.py runserver

Open ``http://127.0.0.1:8000/`` and the page shows the ``Notes`` heading.

Verify the install
------------------

Run the Django system checks once to confirm the configuration matches the framework expectations.

.. code-block:: bash
   :caption: shell

   uv run python manage.py check

A project built exactly as this page prescribes reports a clean run.

.. code-block:: text
   :caption: shell output

   System check identified no issues (0 silenced).

The command exits with status zero, and every message it does print names both the configuration key it read and the recommended fix.
The full catalog of codes is :doc:`/content/ref/system-checks`.

.. _intro-install-project:

The project canon
-----------------

next.dj ships no project template, because a project needs nothing beyond what Django's own ``startproject`` and ``startapp`` write and the edits below.
The steps above already hold them, and every one of them is required.

#. ``"next"`` in ``INSTALLED_APPS``, above ``django.contrib.staticfiles``, see :ref:`intro-install-installed-apps`.
#. The next.dj template backend in ``TEMPLATES``, with the ``request`` context processor kept, see :ref:`intro-install-templates`.
#. The next.dj finder in ``STATICFILES_FINDERS``, after Django's own finders, see :ref:`intro-install-finders`.
#. The file router as the last entry of the root URLconf, see :ref:`intro-install-router`.

``NEXT_FRAMEWORK`` is optional, and its defaults scan a ``pages/`` tree in every installed app.

Login, object permissions, and a shared layout are optional, see :doc:`/content/howto/require-login-on-pages`, :doc:`/content/topics/permissions`, and :doc:`/content/topics/layouts`.

An application starts from a plain ``uv run python manage.py startapp shop`` and its entry in ``INSTALLED_APPS``, and gains the files of :ref:`topics-project-layout-files` as it needs them.

.. _intro-install-optional:

Optional extras
---------------

The tutorial needs nothing in this section.
Come back to it when a feature asks for a server, a codec, or a library the base install leaves out.

.. _intro-install-app-order:

Why next sits above staticfiles
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Both apps ship a ``runserver`` command, and Django runs the one of the app listed first, as :ref:`django:overriding-commands` describes.
The ``runserver`` of ``next`` serves the project over ASGI with the realtime WebSocket once uvicorn with a WebSocket library is installed, and over Django's threaded WSGI server otherwise.
With ``django.contrib.staticfiles`` listed first the development server stays on WSGI even with uvicorn installed, and realtime pages fall back to SSE, which :checkcode:`next.server.W001` reports.

Package extras
~~~~~~~~~~~~~~

Each extra adds one optional dependency.

- ``uv add --dev "next.dj[testing]"`` adds the test helpers of ``next.testing``, which :doc:`tutorial05` installs.
- ``uv add "uvicorn[standard]"`` lets ``runserver`` serve the WebSocket transport, see :doc:`/content/howto/stream-over-websockets`.
- ``uv add "next.dj[broker]"`` shares realtime topics across processes, see :doc:`/content/howto/fan-out-across-processes-with-redis`.
- ``uv add "next.dj[zstd]"`` adds the ``zstd`` codec below Python 3.14, and ``uv add "next.dj[brotli]"`` adds ``brotli``, while gzip needs no extra, see :doc:`/content/topics/compression`.
- ``uv add "next.dj[crypto]"`` lets a boundary token be sealed with ``EncryptedSeal``, see :doc:`/content/ref/defer`.

Compress every response
~~~~~~~~~~~~~~~~~~~~~~~

A streamed page compresses itself, and ``next.middleware.CompressionMiddleware`` compresses every other response, the buffered pages, the partial answers, and any other Django view.
The middleware goes directly below ``SecurityMiddleware``, and :doc:`/content/howto/enable-response-compression` covers the codecs and the checks.

.. code-block:: python
   :caption: config/settings.py, the top of the MIDDLEWARE list

   MIDDLEWARE = [
       "django.middleware.security.SecurityMiddleware",
       "next.middleware.CompressionMiddleware",
       # the rest of the list startproject wrote
   ]

Checks for deployment
~~~~~~~~~~~~~~~~~~~~~

The framework checks that carry Django's ``deploy`` flag stay silent until a deployment run asks for them, see :doc:`/content/deployment/checklist`.

.. code-block:: bash
   :caption: shell

   uv run python manage.py check --deploy

A skill for coding agents
~~~~~~~~~~~~~~~~~~~~~~~~~

The package ships a skill that teaches a coding agent the framework, and one command links it into the project, see :doc:`/content/howto/develop-with-a-coding-agent`.

.. code-block:: bash
   :caption: shell

   uvx library-skills install --skill next-dj-development --yes

Next steps
----------

The environment is ready for the tutorial.

.. seealso::

   :doc:`tutorial01` builds the first real page of the Notes application.
   :doc:`from-django` maps the Django idioms this settings block replaces onto their next.dj shapes.
   :doc:`/content/topics/project-layout` explains where files belong as the project grows.
