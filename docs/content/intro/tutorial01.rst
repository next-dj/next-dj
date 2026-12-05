.. _intro-tutorial01:

Building the first page
=======================

Goal
----

By the end of this part the Notes application has a model, a fixture, and an index page at ``/`` that lists notes from the database.
The work uses the file router and a single ``@context`` function.

Prerequisites
-------------

You have followed :doc:`install` and you can serve a placeholder page at ``http://127.0.0.1:8000/``.
You have a Django application named ``notes`` registered in ``INSTALLED_APPS``.
From :doc:`install` your ``config/urls.py`` already forwards URLs to next.dj through ``include("next.urls")``.
If ``/`` does not respond, revisit :doc:`install`.

.. note::

   Throughout the seven parts, a captioned code block holds the complete content of the named file.
   A block that shows only a fragment says so in its caption, for example ``notes/forms.py, the create form``.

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
You do not have a layout yet, so the page renders standalone.

Run the server
~~~~~~~~~~~~~~

Start the development server.

.. code-block:: bash
   :caption: shell

   uv run python manage.py runserver

Visit ``http://127.0.0.1:8000/`` and you should see the two seeded notes.
The development server restarts itself on every Python edit, so reloading the browser page shows the change without a manual restart.

Trace the URL name
~~~~~~~~~~~~~~~~~~

Every file-routed page receives a stable URL name in the ``next`` namespace.
For ``notes/pages/page.py`` that name is ``next:page_``.
Open a Django shell and reverse it to confirm.

.. code-block:: bash
   :caption: shell

   uv run python manage.py shell -c "
   from django.urls import reverse
   print(reverse('next:page_'))
   "

The shell prints ``/``.
You will use these names from templates through the standard ``{% url %}`` tag.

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

At the end of this part the project layout looks like this.

.. code-block:: text
   :caption: notes/ layout

   notes/
     models.py
     migrations/
       0001_initial.py
     pages/
       page.py
       template.djx

The index page lists notes from the database.
The URL ``/`` responds with HTML and the URL name ``next:page_`` reverses cleanly.

Common pitfalls
---------------

Page module is not discovered.
   Confirm that ``NEXT_FRAMEWORK["PAGE_BACKENDS"][0]["APP_DIRS"]`` is ``True``.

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

You have a page that renders dynamic data.
The next part wraps every page in a layout and shares site-wide context.

.. seealso::

   :doc:`tutorial02` adds a layout and shared context.
   :doc:`/content/topics/file-router` covers route shapes, captured parameters, and virtual routes.
   :doc:`/content/topics/pages` documents the rules behind ``pages/``.
   :doc:`/content/ref/pages` lists every public API on ``next.pages``.
