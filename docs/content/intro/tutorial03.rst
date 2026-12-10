.. _intro-tutorial03:

Components and assets
=====================

Goal
----

By the end of this part the index page renders each note through a reusable component.
The component ships its own CSS and JS, and both files load through the asset collector without any manual ``<link>`` or ``<script>`` plumbing.

Prerequisites
-------------

You have finished :doc:`tutorial02`.
The root layout publishes ``site_name``, ``tagline``, and ``note_count``.
The detail page at ``/notes/<id>/`` renders one note from the URL.

Walkthrough
-----------

Create the component folder
~~~~~~~~~~~~~~~~~~~~~~~~~~~

The :term:`component` backend looks for component folders under the configured root.
The default ``COMPONENTS_DIR`` is ``_components``, as the settings block in :doc:`install` spells out, so a component named ``note_card`` lives at ``notes/pages/_components/note_card/``.
The folder sits inside the page tree because the file router registers each ``_components/`` folder it walks past during page discovery.
A ``_components/`` folder placed beside ``pages/`` rather than inside it is never discovered, and the ``{% component %}`` tag then reports the name it could not resolve.
Under ``DEBUG`` the tag emits an HTML comment such as ``<!-- next: component 'note_card' not found (not-found) -->`` in place of the component, carrying a did-you-mean hint when a near name exists.
The framework treats the folder name as the component name.

Create the directory and a starter template.

.. code-block:: jinja
   :caption: notes/pages/_components/note_card/component.djx

   <article class="note-card">
     <header>
       <a href="{% url 'next:page_notes_int_id' id=note.id %}">{{ note.title }}</a>
       <time datetime="{{ note.created_at|date:'c' }}">{{ note.created_at|date:'Y-m-d H:i' }}</time>
     </header>
     {% if note.body %}<p>{{ note.body }}</p>{% endif %}
   </article>

Components reference variables by name, so ``note`` resolves from the surrounding template context.

Use the component
~~~~~~~~~~~~~~~~~

Replace the inline markup in the index template with a call to ``note_card``.

.. code-block:: jinja
   :caption: notes/pages/template.djx

   <ul class="note-list">
     {% for note in notes %}
       <li>{% component "note_card" %}</li>
     {% endfor %}
   </ul>

The ``{% component "note_card" %}`` tag does three things in one line.
It resolves the component by name, runs any context functions declared in a ``component.py``, and renders the component template inside the loop iteration.

Reload ``/`` and confirm that the page still lists both notes.
The markup of each note now lives in the component and the loop keeps only the ``<li>`` wrapper.

Add co-located CSS
~~~~~~~~~~~~~~~~~~

Place a CSS file next to ``component.djx`` and the :doc:`asset pipeline </content/topics/assets/index>` picks it up automatically.

.. code-block:: css
   :caption: notes/pages/_components/note_card/component.css

   .note-card {
     border: 1px solid #ddd;
     border-radius: 8px;
     padding: 1rem;
     margin-bottom: 0.75rem;
   }

   .note-card header {
     display: flex;
     justify-content: space-between;
     gap: 1rem;
   }

   .note-card time {
     color: #888;
     font-size: 0.85rem;
   }

   .note-card--expanded {
     transform: scale(1.02);
     background: #f5f5f5;
   }

The framework finds ``component.css`` by :term:`stem`, the filename without its extension.
When a page renders a component that has co-located styles, the asset collector adds the file to the styles :term:`collector slot` of the current request.
See :doc:`/content/topics/components` for the full component model.

Reloading the page now changes nothing, and that is expected.
Nothing in the layout emits the collected slot yet, which is what the next section adds.

Wire the collector into the layout
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Tell the layout where to emit the collected style and script tags.

.. code-block:: jinja
   :caption: notes/pages/layout.djx

   <!doctype html>
   <html>
     <head>
       <title>{{ site_name }}</title>
       {% collect_styles %}
     </head>
     <body>
       <header>
         <a href="{% url 'next:page_' %}"><h1>{{ site_name }}</h1></a>
         <p>{{ tagline }} ({{ note_count }} notes)</p>
       </header>
       <main>
         {% template %}
       </main>
       {% collect_scripts %}
     </body>
   </html>

The ``{% collect_styles %}`` tag emits one ``<link>`` per discovered stylesheet.
``{% collect_scripts %}`` does the same for JavaScript.
Each asset is deduplicated by its URL, so the same file referenced from two components is emitted once.

Reload ``/`` and confirm that the served HTML now contains ``<link rel="stylesheet" href="/static/next/components/notes/pages/note_card.css">``.
The served name comes from the component and its page tree rather than from the filename on disk.
The file is ``component.css`` inside the ``note_card`` folder of the ``notes/pages`` tree, and the pipeline publishes it under the logical name ``components/notes/pages/note_card`` in the ``next/`` staticfiles namespace.

Add co-located JavaScript
~~~~~~~~~~~~~~~~~~~~~~~~~

Co-located scripts work the same way.
Add a small enhancement that toggles a class when a card is clicked outside its title link.

.. code-block:: javascript
   :caption: notes/pages/_components/note_card/component.js

   const wired = new WeakSet();

   Next.partial.onMount(".note-card", (card) => {
     if (wired.has(card)) return;
     wired.add(card);
     card.addEventListener("click", (event) => {
       if (event.target.closest("a")) return;
       card.classList.toggle("note-card--expanded");
     });
   });

The collector emits one ``<script>`` tag for the file at the location of ``{% collect_scripts %}``.
The script registers its callback with ``Next.partial.onMount`` rather than on ``DOMContentLoaded``.
The client router swaps the page on a link click without loading a new document, so ``DOMContentLoaded`` fires once per tab and the cards a navigation brings would stay unwired.
``onMount`` runs the callback over the document when the runtime is ready and again over every subtree a navigation or a zone update inserts.
The callback can run twice for the same element, so the ``WeakSet`` keeps a card from gaining a second listener.
:doc:`/content/topics/partial-rendering/co-located-js` covers the mount hook in full.

Composite components with component context
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A component living in its own folder, like ``note_card``, is a composite component.
Composite components can add Python logic through a ``component.py`` module, which the note card does next.
The note card formats a short preview from the body when one is present.
Add a ``component.py`` next to the template.

.. code-block:: python
   :caption: notes/pages/_components/note_card/component.py

   from notes.models import Note

   from next import component

   @component.context("preview")
   def preview(note: Note) -> str:
       words = note.body.split()
       return " ".join(words[:12])

The framework resolves the ``note`` parameter from the surrounding template context.
Refer to the new value in the component template.

.. code-block:: jinja
   :caption: notes/pages/_components/note_card/component.djx

   <article class="note-card">
     <header>
       <a href="{% url 'next:page_notes_int_id' id=note.id %}">{{ note.title }}</a>
       <time datetime="{{ note.created_at|date:'c' }}">{{ note.created_at|date:'Y-m-d H:i' }}</time>
     </header>
     {% if preview %}<p>{{ preview }}</p>{% endif %}
   </article>

Reload ``/`` and confirm that each note shows a short preview, capped at twelve words.

Checkpoint
----------

Your project tree now looks like this.

.. code-block:: text
   :caption: notes layout

   notes/
     models.py
     migrations/
     pages/
       layout.djx
       page.py
       template.djx
       _components/
         note_card/
           component.djx
           component.py
           component.css
           component.js
       notes/
         layout.djx
         [int:id]/
           page.py
           template.djx

The index lists notes through the ``note_card`` component.
The component carries its own template, Python context, CSS, and JS.
The layout pulls both ``{% collect_styles %}`` and ``{% collect_scripts %}`` from the asset pipeline.

Common pitfalls
---------------

Component is not found.
   ``manage.py check`` reports the tag with a name no component answers as :checkcode:`next.components.E016`, with the closest name as a hint.
   Search the served HTML for ``next: component``, the comment names the typo.
   Check that the folder name matches the argument and that ``_components/`` sits inside ``pages/``, see the first section of this part.
   With ``DEBUG`` off and ``STRICT_LOADING`` left at its default the tag logs a warning and renders empty output instead, and with ``STRICT_LOADING`` set to ``True`` it raises ``TemplateSyntaxError`` on either setting of ``DEBUG``.

CSS does not load.
   Make sure ``{% collect_styles %}`` sits inside ``<head>`` and that the file is named ``component.css`` next to ``component.djx``.
   The default stem registry only collects assets that match the component stem.

JavaScript loads twice.
   Two ``{% collect_scripts %}`` calls in the same template emit duplicate tags.
   Place the directive only inside the outermost layout.

Component context not resolved.
   The framework forwards the parent template scope into the component, so ``note`` must be in scope where ``{% component "note_card" %}`` is called.
   Inside a ``{% for note in notes %}`` block the variable is in scope, outside the loop it is not.

Next steps
----------

The notes are visible but not editable.
The next part adds forms and actions for creating, editing, and deleting notes.

.. seealso::

   :doc:`tutorial04` adds forms and dispatch.
   :doc:`/content/topics/components` covers component composition and slots.
   :doc:`/content/topics/assets/index` covers deduplication, asset kinds, and serializers.
