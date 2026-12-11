.. _topics-assets:

Assets
======

In plain Django a stylesheet or script for one page or component costs a static file path, a tag repeated in every template that needs it, and the discipline to remove the tag when the markup goes.
The asset pipeline discovers the CSS, JS, and module files that sit beside a page, layout, or component, deduplicates them within a request, and injects them into HTML.
A page then loads the assets of what it rendered, and a component that does not render adds no tag.

.. rubric:: Read first

:doc:`overview` gives the steps a project takes and the reasons behind co-location, :doc:`co-located-files` names the files, and :doc:`template-tags` places them in the layout.
The pages under Mechanics and Extending serve a project that changes how the pipeline behaves.

.. rubric:: Concepts

:doc:`overview`
   The steps a project takes, what co-location costs, and the parts of the pipeline.

:doc:`co-located-files`
   How asset files are paired with pages and components.

.. rubric:: Authoring

:doc:`template-tags`
   Template tags that emit the collected output.

:doc:`name-resolution`
   When an asset reference is a staticfiles name and when it is a finished URL.

:ref:`Named assets via module lists <topics-assets-module-lists>`
   Declaring further assets from ``page.py`` and ``component.py``.

:doc:`js-context`
   Exposing context to the browser through the ``Next`` object.

.. rubric:: Mechanics

:doc:`deduplication`
   How the framework avoids emitting the same asset twice.

:doc:`asset-kinds`
   Built-in kinds and how to register new ones.

:doc:`custom-stems`
   Recognise additional filenames as page, layout, or component assets.

.. rubric:: Extending

:doc:`backends`
   Resolving asset URLs and customising the rendered tags through an asset backend.

:doc:`signals`
   Every signal the asset subsystem emits.

.. toctree::
   :hidden:
   :maxdepth: 1

   overview
   co-located-files
   template-tags
   name-resolution
   js-context
   deduplication
   asset-kinds
   custom-stems
   backends
   signals
