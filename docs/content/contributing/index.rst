.. _contributing:

Contributing
============

Code contributions start with :repo:`CONTRIBUTING.md <blob/main/CONTRIBUTING.md>` in the repository root, which covers environment setup, the project layout, the test commands, and the pull request process.
:doc:`quality-gates` states what continuous integration measures on every pull request, so a contributor knows what has to pass before a review starts.
For **internal framework conventions** (module layout, naming, signal and system-check rules) read :doc:`/content/internals/contributing-notes`.
Sponsorship funds the maintainer time behind review and triage, see :ref:`misc-project-status-sponsoring`.

.. _contributing-extension-or-core:

Extension or core
-----------------

A change that adds behaviour from outside the framework ships as an extension, an ordinary Django application.

- An extension builds on the public seams, and :ref:`topics-extending-first` is where to start.
- A new subsystem inside the framework meets the contract of :doc:`/content/internals/adding-an-area`.
- A patch to an existing area follows the module, naming, and check conventions of :doc:`/content/internals/contributing-notes`.

Documentation
-------------

Documentation contributions stay inside this section.
:doc:`writing-documentation` explains how to author, structure, and build a page, and :doc:`style-guide` states the prose rules a reviewer cites during review.

In this section
---------------

:doc:`quality-gates`
   The automated gates every pull request meets, from the coverage threshold to the benchmark report.

:doc:`writing-documentation`
   How to author, structure, and build the documentation.

:doc:`style-guide`
   Prose and formatting conventions the documentation follows.

.. toctree::
   :hidden:
   :maxdepth: 1

   quality-gates
   writing-documentation
   style-guide
