.. _intro-tutorial02:

Tutorial part 2: Adding layouts and context
===========================================

This is part 2 of the Notes tutorial, and it continues from :doc:`tutorial01`.

Goal
----

This part wraps every page in a shared layout, adds a detail page at ``/notes/<id>/``, and uses ``inherit_context`` to publish data once for the entire page tree.
By the end the index links to each note and the detail page renders a single note pulled from the URL.

Prerequisites
-------------

The index page at ``/`` lists two seeded notes from the database.

Walkthrough
-----------

Add a root layout
~~~~~~~~~~~~~~~~~

A ``layout.djx`` placed in any directory is a :term:`layout` that wraps every page below it.
For the Notes application the most common layout sits at the root of the page tree, ``notes/pages/layout.djx``.

.. code-block:: jinja
   :caption: notes/pages/layout.djx

   <!doctype html>
   <html>
     <head>
       <meta charset="utf-8">
       <title>{{ site_name }}</title>
     </head>
     <body>
       <header>
         <a href="{% url 'next:page_' %}"><h1>{{ site_name }}</h1></a>
         <p>{{ tagline }}</p>
       </header>
       <main>
         {% template %}
       </main>
     </body>
   </html>

Every ``layout.djx`` carries exactly one ``{% template %}`` placeholder, and it marks where the page body lands.
The framework substitutes the body of each page into that placeholder.
A layout that carries none is dropped from composition whole, the pages under it render without its markup, and ``manage.py check`` reports the layout as :checkcode:`next.pages.W001`.

Reverse names such as ``next:page_`` come from the file router.
See :doc:`/content/topics/file-router` for how directories become URLs and :doc:`/content/topics/url-reversing` for helpers such as ``page_reverse``.

Remove the now redundant HTML envelope from ``notes/pages/template.djx`` and keep only the page body.

.. code-block:: jinja
   :caption: notes/pages/template.djx

   <ul>
     {% for note in notes %}
       <li>
         {{ note.title }}
         <small>{{ note.created_at|date:"Y-m-d H:i" }}</small>
       </li>
     {% endfor %}
   </ul>

Refresh ``http://127.0.0.1:8000/`` and confirm that the layout renders the title above the list.

Share site context
~~~~~~~~~~~~~~~~~~

The layout references ``site_name`` and ``tagline``, but no page module produces them yet.
Extend the existing ``notes/pages/page.py`` with a :term:`context function` for each value.
A context function is a callable decorated with ``@context("key")`` that publishes a value to the template scope.

.. code-block:: python
   :caption: notes/pages/page.py

   from notes.models import Note

   from next import context

   @context("site_name", inherit_context=True)
   def site_name() -> str:
       return "Notes"

   @context("tagline", inherit_context=True)
   def tagline() -> str:
       return "A small tutorial application."

   @context("notes")
   def recent_notes() -> list[Note]:
       return list(Note.objects.all())

``inherit_context`` defaults to ``False``, so a value published in ``page.py`` reaches only the page that declares it.
Passing ``inherit_context=True`` publishes it to every descendant page as well, which is what lets the root layout read ``site_name`` on the detail page added below.

Add the detail page
~~~~~~~~~~~~~~~~~~~

Create a new directory ``notes/pages/notes/[int:id]/`` with the path in quotes.

.. code-block:: bash
   :caption: shell

   mkdir -p "notes/pages/notes/[int:id]"

The quotes keep zsh, the default shell on macOS, from reading the brackets as a glob pattern and failing with ``no matches found``.
Windows refuses a colon in a directory name, so on Windows the directory is ``[id]`` instead, as :ref:`intro-limitations-windows-segments` explains.

The bracketed segment is a URL parameter that the file router captures as ``id``, and the ``int:`` prefix names the Django path converter that matches it.
A typed segment rejects a non-numeric URL at routing time, before any page code runs, so ``/notes/abc/`` is a 404 rather than a request that carries the string ``abc`` into the query.
The untyped ``[id]`` form matches any non-slash string instead and leaves every decision about the value to the page, see :doc:`/content/topics/file-router`.

.. code-block:: python
   :caption: notes/pages/notes/[int:id]/page.py

   from django.shortcuts import get_object_or_404
   from notes.models import Note

   from next import context
   from next.urls import DUrl

   @context("note")
   def fetch_note(note_id: DUrl["id", int]) -> Note:
       return get_object_or_404(Note, pk=note_id)

The ``DUrl["id", int]`` annotation is a :term:`DI marker`, the mechanism :doc:`overview` introduces and :doc:`/content/topics/dependency-injection` covers in full.
It tells the resolver to read the ``id`` segment captured by the ``[int:id]`` directory and hand it over as an ``int``.
The segment name is given explicitly because the parameter ``note_id`` differs from the captured segment.

The :func:`~django.shortcuts.get_object_or_404` shortcut is the standard Django way to fetch a row or return a 404 response.
An ``id`` that matches no note returns Django's standard 404 response.
See :doc:`/content/howto/customize-error-pages` for customising what the visitor sees.

Add the matching template.

.. code-block:: jinja
   :caption: notes/pages/notes/[int:id]/template.djx

   <article>
     <h2>{{ note.title }}</h2>
     {% if note.body %}<p>{{ note.body }}</p>{% endif %}
     <small>{{ note.created_at|date:"Y-m-d H:i" }}</small>
     <p><a href="{% url 'next:page_' %}">Back to all notes</a></p>
   </article>

Now that the route exists, link the index to it.
Update the list item inside ``notes/pages/template.djx``.

.. code-block:: jinja
   :caption: notes/pages/template.djx, the list item

   <li>
     <a href="{% url 'next:page_notes_int_id' id=note.id %}">{{ note.title }}</a>
     <small>{{ note.created_at|date:"Y-m-d H:i" }}</small>
   </li>

Click a note from the index and confirm that the detail page renders the captured note.
The URL name ``next:page_notes_int_id`` reverses with a single keyword argument ``id`` and is generated from the directory shape, converter prefix included.

.. note::

   On Windows the ``[id]`` directory produces the name ``next:page_notes_id``, so every ``next:page_notes_int_id`` in the tutorial reads ``next:page_notes_id`` there.

Trace the layout stack
~~~~~~~~~~~~~~~~~~~~~~

The detail page renders inside the same root layout because every ancestor ``layout.djx`` wraps every descendant page.
Drop a second layout inside ``notes/pages/notes/`` to wrap only the detail pages.

.. code-block:: jinja
   :caption: notes/pages/notes/layout.djx

   <section>
     <nav>
       <a href="{% url 'next:page_' %}">All notes</a>
     </nav>
     {% template %}
   </section>

Reload ``/notes/1/`` and both layouts show at once.
The root layout wraps the inner layout which wraps the detail template.
Composition works by folding each descendant body into the parent ``{% template %}`` placeholder, so adding ancestor layouts never requires changes to the inner templates.
A layout that opens with ``{% layout root %}`` ends the chain instead, see :doc:`/content/topics/layouts`.

Use counts across pages
~~~~~~~~~~~~~~~~~~~~~~~

Add a small bit of inherited context that the layout reads on every page.
Append the ``note_count`` function to the existing ``notes/pages/page.py``.

.. code-block:: python
   :caption: notes/pages/page.py, the note count context

   @context("note_count", inherit_context=True)
   def note_count() -> int:
       return Note.objects.count()

Reference the count in the layout.
Update the ``<header>`` block inside ``notes/pages/layout.djx``, leaving the rest of the file unchanged.

.. code-block:: jinja
   :caption: notes/pages/layout.djx, the header block

   <header>
     <a href="{% url 'next:page_' %}"><h1>{{ site_name }}</h1></a>
     <p>{{ tagline }} ({{ note_count }} notes)</p>
   </header>

Every page now shows the running count without any per-page wiring.

Checkpoint
----------

The index links to each note, the detail page renders the note its URL names, and inherited context flows from the root ``page.py`` to every page below it.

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
         layout.djx
         page.py
         template.djx
         notes/
           layout.djx
           [int:id]/
             page.py
             template.djx

The files this part created or changed read as follows.

.. dropdown:: notes/pages/layout.djx

   .. code-block:: jinja
      :caption: notes/pages/layout.djx

      <!doctype html>
      <html>
        <head>
          <meta charset="utf-8">
          <title>{{ site_name }}</title>
        </head>
        <body>
          <header>
            <a href="{% url 'next:page_' %}"><h1>{{ site_name }}</h1></a>
            <p>{{ tagline }} ({{ note_count }} notes)</p>
          </header>
          <main>
            {% template %}
          </main>
        </body>
      </html>

.. dropdown:: notes/pages/page.py

   .. code-block:: python
      :caption: notes/pages/page.py

      from notes.models import Note

      from next import context

      @context("site_name", inherit_context=True)
      def site_name() -> str:
          return "Notes"

      @context("tagline", inherit_context=True)
      def tagline() -> str:
          return "A small tutorial application."

      @context("notes")
      def recent_notes() -> list[Note]:
          return list(Note.objects.all())

      @context("note_count", inherit_context=True)
      def note_count() -> int:
          return Note.objects.count()

.. dropdown:: notes/pages/template.djx

   .. code-block:: jinja
      :caption: notes/pages/template.djx

      <ul>
        {% for note in notes %}
          <li>
            <a href="{% url 'next:page_notes_int_id' id=note.id %}">{{ note.title }}</a>
            <small>{{ note.created_at|date:"Y-m-d H:i" }}</small>
          </li>
        {% endfor %}
      </ul>

.. dropdown:: notes/pages/notes/layout.djx

   .. code-block:: jinja
      :caption: notes/pages/notes/layout.djx

      <section>
        <nav>
          <a href="{% url 'next:page_' %}">All notes</a>
        </nav>
        {% template %}
      </section>

.. dropdown:: notes/pages/notes/[int:id]/page.py

   .. code-block:: python
      :caption: notes/pages/notes/[int:id]/page.py

      from django.shortcuts import get_object_or_404
      from notes.models import Note

      from next import context
      from next.urls import DUrl

      @context("note")
      def fetch_note(note_id: DUrl["id", int]) -> Note:
          return get_object_or_404(Note, pk=note_id)

.. dropdown:: notes/pages/notes/[int:id]/template.djx

   .. code-block:: jinja
      :caption: notes/pages/notes/[int:id]/template.djx

      <article>
        <h2>{{ note.title }}</h2>
        {% if note.body %}<p>{{ note.body }}</p>{% endif %}
        <small>{{ note.created_at|date:"Y-m-d H:i" }}</small>
        <p><a href="{% url 'next:page_' %}">Back to all notes</a></p>
      </article>

Common pitfalls
---------------

A layout's markup does not appear on the page.
   A ``layout.djx`` that omits the placeholder is skipped during composition.
   Add ``{% template %}`` to the layout whose markup disappeared.

``DUrl`` reads the wrong segment.
   ``DUrl[T]`` reads the segment whose name matches the parameter and coerces the value to ``T``.
   The supported types are documented in :doc:`/content/topics/dependency-injection`.
   ``DUrl["name"]`` returns the captured segment in string form.
   When the Python parameter name differs from the segment, use ``DUrl["id", int]`` for an ``[int:id]`` directory.
   A ``DUrl`` segment whose name is not captured by the URL resolves to ``None``, so check that the segment name in ``DUrl["name"]`` matches the bracketed directory.

Inherited context not available in a descendant.
   Make sure the ``page.py`` that publishes the context sits in a directory above the page that consumes it, and the context function declares ``inherit_context=True``.

See :doc:`/content/faq/troubleshooting` for the full catalog of errors and fixes.

Next steps
----------

Pages are still inline HTML.
The next part extracts the note rendering into a reusable component with its own CSS and JS.

.. seealso::

   :doc:`tutorial03` adds components and assets.
   :doc:`/content/topics/layouts` covers layout composition rules.
   :doc:`/content/topics/context` covers ``inherit_context`` and serialization options.
