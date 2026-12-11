.. _intro:

Getting started
===============

This section goes from zero to a running next.dj project.
Decide whether next.dj fits the project, read the overview to learn the mental model, map the Django vocabulary onto it, then install the package.
The Notes tutorial is the learning path from there, in numbered parts that each build on the part before.

.. rubric:: Read first

:doc:`why`
   Which projects next.dj fits, which it does not, and what a team gives up by adopting it.

:doc:`overview`
   The mental model behind next.dj.
   Read it once to understand pages, layouts, components, and actions.

:doc:`from-django`
   A mapping table from familiar Django concepts to their next.dj counterparts.

:doc:`install`
   Install the package, register it in Django, and serve a single page.

.. rubric:: The Notes tutorial

Work through the parts in order.
Each part closes its walkthrough with a checkpoint that prints the project tree and every file the part created or changed.

:doc:`tutorial01`
   Create the Notes application, model the data, and serve the index page.

:doc:`tutorial02`
   Wrap pages in a layout and share data through context.

:doc:`tutorial03`
   Extract a component and ship co-located CSS and JS.

:doc:`tutorial04`
   Give each note an owner, close the pages to anonymous visitors, and dispatch actions that create, edit, and delete the notes of the signed-in user.

:doc:`tutorial05`
   Test pages end to end and use the development server.

:doc:`tutorial06`
   Make the index live with zones and partial rendering, with a no-JavaScript fallback.

:doc:`tutorial07`
   Add a slow block that shows a loading UI first and contains its own failure with an error UI.

.. rubric:: After the tutorial

:doc:`limitations`
   The deliberate boundaries of the framework, from the sync-only action handlers to the single partial backend.

:doc:`whatsnext`
   Where to go for deeper topics, recipes, and reference material.

.. toctree::
   :hidden:
   :maxdepth: 1

   why
   overview
   from-django
   install
   tutorial01
   tutorial02
   tutorial03
   tutorial04
   tutorial05
   tutorial06
   tutorial07
   limitations
   whatsnext
