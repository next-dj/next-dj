.. _intro-tutorial01:

Tutorial part 1: Building the first page
========================================

This is part 1 of the Notes tutorial, and it starts from the project :doc:`install` sets up.

Goal
----

By the end of this part the Notes application has a model, two seeded notes, and an index page at ``/`` that lists notes from the database.
The work uses the file router and a single ``@context`` function.

Prerequisites
-------------

The project from :doc:`install` serves a placeholder page at ``http://127.0.0.1:8000/``.
A Django application named ``notes`` is registered in ``INSTALLED_APPS``.
From :doc:`install` the ``config/urls.py`` already forwards URLs to next.dj through ``include("next.urls")``.
If ``/`` does not respond, revisit :doc:`install`.
A captioned code block holds the complete file, and a caption that names a fragment says so, as :doc:`install` explains.

Walkthrough
-----------

Model the note
~~~~~~~~~~~~~~

Create a single :doc:`Django model <django:topics/db/models>` that represents a note.
Keep the fields minimal so the tutorial stays focused on the framework.

.. code-block:: python
   :caption: notes/models.py

   from django.db import models

   class Note(models.Model):
       title = models.CharField(max_length=120)
       body = models.TextField(blank=True)
       created_at = models.DateTimeField(auto_now_add=True)

       class Meta:
           ordering = ("-created_at",)

       def __str__(self) -> str:
           return self.title

Apply the :doc:`migration <django:topics/migrations>` and seed two rows so the index page has something to render.

.. code-block:: bash
   :caption: shell

   uv run python manage.py makemigrations notes
   uv run python manage.py migrate
   uv run python manage.py shell <<'PY'
   from notes.models import Note
   Note.objects.create(title='First note', body='Hello, next.dj.')
   Note.objects.create(title='Second note', body='Pages are directories.')
   PY

Add the index page
~~~~~~~~~~~~~~~~~~

The file router treats the ``notes/pages/`` directory as the :term:`page root` for the application.
The directory that contains a ``page.py`` becomes a URL.
``notes/pages/page.py`` therefore answers the empty path ``/``.
The router scans each application in ``INSTALLED_APPS`` for a ``pages/`` directory, leaving out Django's own applications and ``next`` itself.

:doc:`install` already created ``notes/pages/page.py`` and ``notes/pages/template.djx`` to prove the wiring.
The two blocks below replace both files whole.
The ``title`` context from the installation page goes away with them, and the HTML envelope moves into a layout in :doc:`tutorial02`.

Replace the page module.
A function decorated with ``@context("notes")`` runs on every request to the page, and its return value reaches the template as ``notes``.

.. code-block:: python
   :caption: notes/pages/page.py

   from notes.models import Note

   from next import context

   @context("notes")
   def recent_notes() -> list[Note]:
       return list(Note.objects.all())

Replace the template.

.. code-block:: jinja
   :caption: notes/pages/template.djx

   <!doctype html>
   <html>
     <body>
       <h1>Notes</h1>
       <ul>
         {% for note in notes %}
           <li>
             <strong>{{ note.title }}</strong>
             {% if note.body %}<p>{{ note.body }}</p>{% endif %}
             <small>{{ note.created_at|date:"Y-m-d H:i" }}</small>
           </li>
         {% endfor %}
       </ul>
     </body>
   </html>

The framework composes the body of ``template.djx`` with any ancestor ``layout.djx``.
The project has no layout yet, so the page renders standalone.

Run the server
~~~~~~~~~~~~~~

Start the development server.

.. code-block:: bash
   :caption: shell

   uv run python manage.py runserver

Visit ``http://127.0.0.1:8000/`` and the page lists the two seeded notes.
The development server restarts itself on every Python edit, so reloading the browser page shows the change without a manual restart.

Trace the URL name
~~~~~~~~~~~~~~~~~~

Every file-routed page receives a stable URL name in the ``next`` namespace.
The name is ``page_`` followed by the directory path below the page root, with every run of slashes, brackets, colons, hyphens, and underscores turned into a single underscore.
The directory ``notes/[int:id]/`` of the next part becomes ``next:page_notes_int_id`` this way.
The index page has an empty path, so its name is the bare prefix ``next:page_``.
Open a Django shell and reverse it to confirm.

.. code-block:: bash
   :caption: shell

   uv run python manage.py shell -c "
   from django.urls import reverse
   print(reverse('next:page_'))
   "

The shell prints ``/``.
Templates use these names through the standard ``{% url %}`` tag.

Inspect through system checks
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

next.dj contributes Django system checks for the page configuration.
They confirm each ``page.py`` has a render function or a paired template, that a parameter directory carries a page file or a child page, and that the request context processor is installed.
See :doc:`/content/ref/system-checks` for the full catalog.

.. code-block:: bash
   :caption: shell

   uv run python manage.py check

The run reports nothing about the page tree.
Any message it does print names the file it read and the fix it wants.
The same command imports every ``page.py`` and ``component.py`` and compiles every composed template.

Checkpoint
----------

The index page lists notes from the database, and the URL name ``next:page_`` reverses to ``/``.
The tree leaves out the files ``startproject`` and ``startapp`` wrote that the tutorial never edits.

.. code-block:: text
   :caption: project tree

   notes-site/
     manage.py
     config/
       settings.py
       urls.py
     notes/
       models.py
       migrations/
         0001_initial.py
       pages/
         page.py
         template.djx

The files this part created or changed read as follows, and ``makemigrations`` wrote ``0001_initial.py``.

.. dropdown:: notes/models.py

   .. code-block:: python
      :caption: notes/models.py

      from django.db import models

      class Note(models.Model):
          title = models.CharField(max_length=120)
          body = models.TextField(blank=True)
          created_at = models.DateTimeField(auto_now_add=True)

          class Meta:
              ordering = ("-created_at",)

          def __str__(self) -> str:
              return self.title

.. dropdown:: notes/pages/page.py

   .. code-block:: python
      :caption: notes/pages/page.py

      from notes.models import Note

      from next import context

      @context("notes")
      def recent_notes() -> list[Note]:
          return list(Note.objects.all())

.. dropdown:: notes/pages/template.djx

   .. code-block:: jinja
      :caption: notes/pages/template.djx

      <!doctype html>
      <html>
        <body>
          <h1>Notes</h1>
          <ul>
            {% for note in notes %}
              <li>
                <strong>{{ note.title }}</strong>
                {% if note.body %}<p>{{ note.body }}</p>{% endif %}
                <small>{{ note.created_at|date:"Y-m-d H:i" }}</small>
              </li>
            {% endfor %}
          </ul>
        </body>
      </html>

Common pitfalls
---------------

Page module is not discovered.
   Confirm that ``pages/`` sits directly inside the ``notes`` package and that ``notes`` is listed in ``INSTALLED_APPS``.
   A project that defines its own ``NEXT_FRAMEWORK["PAGE_BACKENDS"]`` also keeps ``"APP_DIRS": True`` in that entry, the default the tutorial relies on.

The page module raises while importing.
   A ``page.py`` that fails to import keeps its URL, and every request to it answers 500 with ``PageModuleImportError``, the technical page under ``DEBUG`` naming the original error.
   Run ``uv run python manage.py check``, which imports every page module and reports the failure as :checkcode:`next.pages.E007`, naming the module path and the exception that stopped it.

Template renders without the notes loop.
   Make sure ``notes/pages/template.djx`` sits next to ``notes/pages/page.py``.
   The framework pairs a ``page.py`` with the ``template.djx`` in the same directory.

ModuleNotFoundError for ``notes``.
   Confirm ``notes`` is listed in ``INSTALLED_APPS``.

OperationalError: no such table.
   Run ``uv run python manage.py migrate`` after adding the app.

Next steps
----------

The project now has a page that renders dynamic data.
The next part wraps every page in a layout and shares site-wide context.

.. seealso::

   :doc:`tutorial02` adds a layout and shared context.
   :doc:`/content/topics/file-router` covers route shapes, captured parameters, and virtual routes.
   :doc:`/content/topics/pages` documents the rules behind ``pages/``.
   :doc:`/content/ref/pages` lists every public API on ``next.pages``.
