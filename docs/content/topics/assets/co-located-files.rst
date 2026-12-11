.. _topics-assets-co-located:

Co-located files
================

A co-located file is an asset that lives in the same directory as the page, layout, or component that owns it.
Discovery pairs each file with its owner through a stem convention so the collector adds it when the owner renders.

.. contents::
   :local:
   :depth: 2

Stem convention
---------------

A stem is the filename without the extension.
Discovery groups stems into the roles below.

``template`` role.
   Default stem ``template``.
   Matches files next to a ``template.djx``.

``layout`` role.
   Default stem ``layout``.
   Matches files next to a ``layout.djx``.

``component`` role.
   Default stem ``component``.
   Matches files alongside the component's ``component.djx`` or ``component.py``.
   Simple components without a folder have no co-located directory, so discovery skips them.

.. code-block:: text
   :caption: directory layout

   notes/pages/
     _components/note_card/
       component.djx
       component.css
       component.js
     layout.djx
     layout.css
     page.py
     template.djx
     template.css
     template.js

Recognised extensions
---------------------

Each stem accepts the extension of every registered asset kind.
The framework ships the kinds in the table below.

.. list-table::
   :header-rows: 1
   :widths: 35 30 35

   * - Extension
     - Kind
     - Slot
   * - ``.css``
     - ``css``
     - ``styles``
   * - ``.js``
     - ``js``
     - ``scripts``
   * - ``.mjs``
     - ``module``
     - ``scripts``

A file named ``component.mjs`` is therefore picked up as a ``module`` asset.
Custom kinds extend the set through :doc:`asset-kinds`.
Custom stems extend the recognised filenames through :doc:`custom-stems`.

.. _topics-assets-module-lists:

Named assets via module lists
-----------------------------

Declare ``styles`` and ``scripts`` at module level in ``page.py`` or ``component.py`` to register further assets alongside co-located files.

.. code-block:: python
   :caption: notes/pages/_components/note_card/component.py

   styles = ["site/reset.css"]
   scripts = ["https://cdn.example.com/vendor.js", "site/widget.mjs"]

Each variable is a list of strings.
An entry is read the same way a template tag argument is, as a staticfiles name when it has the shape of one and as a finished URL otherwise, see :doc:`name-resolution`.
The slot is picked from the registered placeholder name, ``styles`` or ``scripts``.
Every registered placeholder slot works the same way, because discovery reads a module-level variable named after each slot.
A project that registers a ``preload`` slot may declare a module-level ``preload`` list next to it.

The kind is inferred through the kind registry from the extension of the authored entry, before any resolution happens, so a manifest hash in the final filename never changes the kind.
Entries with an unknown extension are dropped with a debug log.
An entry whose kind belongs to a different slot than the list name is also dropped with a debug log, so a stylesheet in ``scripts`` never renders.
A name that staticfiles cannot resolve raises out of the render, the same way a missing co-located file does.

How discovery pairs a file
--------------------------

The full disk-to-HTML trace lives in :doc:`overview`.
For co-located files the pairing rule is the part that matters.
A file is recognised only when its stem matches a registered stem for the owner's role and its extension matches a registered kind.

A file that does not match a registered stem and kind pair is ignored.
Discovery does not warn on unknown files because the folder may hold documentation or fixtures.

Editing during development
--------------------------

Discovery walks a page or a component folder once and reuses what it found there on later renders.
Under ``DEBUG`` it re-checks those directories on every render, so a file added or deleted under the dev server takes effect on the next request.

- A ``template.css``, ``layout.js``, or ``component.css`` added next to its owner is picked up by the next request.
- Deleting one of those files removes it from the next request.
- A ``layout.djx`` created in a directory between the page and the page root starts wrapping the page, and its co-located assets join on the same request.
- A stem or a kind registered after the first render joins the probe on the next one, because every plan carries the generation of the registries it read.

Module-level ``styles`` and ``scripts`` lists live in ``page.py`` and ``component.py``.
Editing one under a watched tree restarts the dev server, and the new list is read on the way back up.
Where no watch covers the module, the edit is read the next time the plan rebuilds.

With ``DEBUG`` off the directory checks do not run, and only a registration still invalidates a plan.
A production process is expected to publish assets with ``collectstatic`` and restart, so a file changed under a running server stays invisible until the next start.

Set ``ASSET_DISCOVERY_CACHE`` to ``False`` to drop the plans altogether, so every render walks the folder again and no invalidation rule applies.
The key defaults to ``True`` and is listed in :ref:`ref-settings`.

Asset ownership
---------------

Every asset belongs to one owner.
The owner determines when the collector adds the asset to the request.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Role
     - Trigger
   * - ``component``
     - The component is rendered through ``{% component %}``.
   * - ``layout``
     - The layout renders as part of the layout chain.
   * - ``template``
     - The page renders.

A component referenced twice on the same page contributes the asset once.
The collector deduplicates entries through its dedup strategy, see :doc:`deduplication`.

Loading order
-------------

The collector preserves insertion order.
Layout assets enter first as the layout chain unfolds from the root.
Page assets follow.
Component assets enter in the order the components appear in the template.

Common patterns
---------------

A ``layout.css`` at the root applies to every page under that layout because layout assets enter the collector first.
A ``layout.css`` at an inner layout scopes the styles to pages below that layout only.
:doc:`/content/howto/ship-a-site-wide-stylesheet` walks through the site-wide case and the other spellings that join it.
Use ``component.js`` for plain behaviour and ``component.mjs`` when the script depends on ECMAScript module imports.

See also
--------

.. seealso::

   :doc:`overview` for the pipeline trace.
   :doc:`name-resolution` for the rule that decides a name from a URL.
   :doc:`template-tags` for the injection point in the layout.
   :doc:`asset-kinds` for the kind to extension mapping.
   :doc:`custom-stems` for extra stem names.
