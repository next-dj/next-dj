.. _contributing-style-guide:

Documentation style guide
=========================

Every documentation page follows the rules on this page.
Reviewers cite this guide during pull request review.

.. contents::
   :local:
   :depth: 2

Language and tone
-----------------

The documentation is written in English.
The voice is third person present tense.
Avoid marketing tone, exclamation marks, and the words ``obviously``, ``simply``, ``just``, ``easily``, and ``of course``.
Prose never counts the members of a set, such as the shortcuts of a client or the mechanisms of an extension system.
It names the set and points at the list, table, or reference that holds it, so the page stays true when the set grows.
A value that is part of a contract, such as the length of an identifier or an HTTP status, stays a number.

Punctuation
-----------

Prose uses periods, commas, and question marks only.

Forbidden in running prose.
   ``;``
   ``:`` outside of a list lead in (such as ``See also:``)
   Em dash ``—``
   En dash ``–``

Allowed everywhere.
   These characters belong in code, paths, RST role syntax, directive options such as a ``:caption:``, headings, and inside list items that name two parallel items.

.. _contributing-style-guide-replacing-punctuation:

Replacing forbidden punctuation
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

One sentence states one claim.
A semicolon, a colon, or a dash marks a second claim, and the replacement gives that claim its own place.
A chain of ``and``, ``so``, and ``which`` clauses is not a replacement.

- Two independent clauses become two sentences.
- A rule with exceptions states the rule as one sentence, then lists the exceptions after a lead-in.
- An aside that explains a term moves to the glossary, a ``:term:`` link, or a ``.. note::``.
- A sentence that carries more than one subordinate clause splits at the first one.

ASCII art and pipes
-------------------

ASCII art is forbidden in running prose.
Tables use ``.. list-table::`` or ``.. csv-table::``.
The ``|`` character appears only in code blocks and in RST substitutions.

Diagrams
--------

Every diagram is a ``.. mermaid::`` block inside the page.
External Excalidraw, PlantUML, and SVG sources are not used.

Sentences
---------

One sentence per line (semantic newlines).
A sentence is never wrapped onto a second physical line, however long it runs, because ``doc8`` disables ``D001`` and no line length limit applies.
Two sentences never share one line.
The same rule holds inside a ``list-table`` cell, where the second and later sentences of a cell repeat the indentation of the cell body.
Running prose is written in complete sentences, while a table cell or a definition term may be a noun phrase.
``make docs-lint`` checks this rule, and :doc:`quality-gates` records where else it runs.

Paragraphs
----------

Two to five sentences per paragraph.
When the scope changes, introduce a new heading rather than a sixth sentence.

Headings
--------

RST underlines use ``=``, ``-``, ``~``, ``^``.
One H1 per file.
Sentence case for every heading.
Capitalize the first word, proper nouns (Django, Python, Sphinx, Vite), and acronyms (URL, DI, CSRF).
Code identifiers in headings keep their exact spelling.
A heading never ends with punctuation.

Code blocks
-----------

Use ``.. code-block:: <language>`` with an explicit language.
Add a ``:caption:`` that names the file.
DJX and Django templates use ``jinja`` as the language for syntax highlighting.

Example.

.. code-block:: jinja
   :caption: notes/pages/template.djx

   <h1>{{ title }}</h1>

Forbidden inside code blocks meant to be runnable.
   ``...`` ellipses.
   Shell prompts (``$``, ``>>>``) except in transcript blocks.

Cross references
----------------

Use ``:doc:`` for whole page links.
Use ``:ref:`` for anchors.
A system check is named with the ``:checkcode:`` role, as :checkcode:`next.router.E001`, which links to its row in :doc:`/content/ref/system-checks`.
Every topic page declares an anchor at the top in the form ``.. _topics-<area>:``.

Admonitions
-----------

Do not use ``.. versionadded::`` or ``.. versionchanged::`` in user-facing documentation.
Release history belongs in the description of each pull request and in the release notes on GitHub Releases, not in the manual.
This matches the version policy in :doc:`writing-documentation`.

Allowed types.

- ``.. note::`` for nonessential context.
- ``.. warning::`` for foot guns.
- ``.. seealso::`` for sibling links.

Each admonition holds one paragraph.

Inline code
-----------

Double back ticks for code, paths, configuration keys, and signal names.

Lists
-----

Each list item is a complete sentence ending in a period.
Items in one list share grammar (all noun phrases, all verb phrases, all complete sentences).

Page templates
--------------

Read :doc:`writing-documentation` for the section specific templates.
Templates apply consistently inside each section.

Pull request checklist
----------------------

A documentation pull request lands under these conditions.

- ``make docs`` is green.
- ``uv run pre-commit run doc8 --all-files`` is green.
- ``make docs-lint`` reports no semantic newline violation.
- Every new section follows its template.
- Every page under ``content/internals/`` includes a ``.. mermaid::`` diagram, the section index excepted.
- Cross references resolve.
- Runnable excerpts follow the Notes tutorial paths or name another reference project.
- Blurbs for ``examples/`` stay aligned with ``examples/README.md``.

Repository Markdown
-------------------

``README.md`` and ``CONTRIBUTING.md`` follow a relaxed subset of these rules.
Em dashes are allowed inside list items and table cells as separators between a term and its description.
Running prose paragraphs avoid em dashes and semicolons, the same as RST prose.
Semicolons do not join independent clauses in any context.
Each independent clause begins a new sentence.

See also
--------

.. seealso::

   :doc:`writing-documentation` for the broader workflow.
   :doc:`/content/internals/contributing-notes` for code conventions.
