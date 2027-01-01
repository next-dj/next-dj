.. _topics-partial-rendering-framework-islands:

Framework islands
=================

A framework island is a Vue or React root mounted into one element of an otherwise server-rendered page.
The island owns its own subtree, the server owns everything around it, and a partial update has to mount the island when its element appears and unmount it when that element leaves.
An island that mounts but never unmounts leaks its listeners, timers, and observers every time a morph removes its host.

The runtime ships the events and the attribute an adapter needs.
It does not ship a compiled Vue or React adapter, because a plugin that imports a framework cannot live in the page-wide bundle and would pull a framework release into the support matrix.
The React and the Vue block below are each a whole adapter.

.. contents::
   :local:
   :depth: 1

The mount and unmount pair
--------------------------

``next:mounted`` fires on the nodes a patch touches, see :doc:`co-located-js`, and ``next:removed`` fires on a node immediately before it detaches, for every detach the runtime performs.
Both bubble to the document, so one delegated listener sees every event.

Mount through :ref:`Next.partial.onMount <topics-partial-rendering-co-located-js>`.
The registry runs its callback over the matching elements present at load and over every matching element a later patch inserts, descendants included.
Unmount through ``next:removed``, walking the detached subtree for islands, because the event fires on the detached root rather than on each descendant.

A React island
--------------

.. code-block:: javascript
   :caption: a React root that mounts on appear and unmounts on remove

   import { createElement } from "react";
   import { createRoot } from "react-dom/client";
   import { Chart } from "./Chart.js";

   const roots = new WeakMap();

   Next.partial.onMount("[data-chart]", (el) => {
     if (roots.has(el)) return;
     const root = createRoot(el);
     root.render(createElement(Chart, JSON.parse(el.dataset.props ?? "{}")));
     roots.set(el, root);
   });

   document.addEventListener("next:removed", (event) => {
     const node = event.target;
     if (!(node instanceof Element)) return;
     const islands = node.matches("[data-chart]")
       ? [node]
       : node.querySelectorAll("[data-chart]");
     for (const el of islands) {
       const root = roots.get(el);
       if (root !== undefined) {
         root.unmount();
         roots.delete(el);
       }
     }
   });

The ``roots.has(el)`` guard keeps the mount idempotent, because ``onMount`` re-runs its callback over a matching element the morph reconciled in place.
The ``next:removed`` handler walks the subtree because a morph that removes the zone containing the chart fires the event on the zone, not on the chart inside it.
Matching the node itself and its descendants covers both the island-as-root and the island-inside-a-removed-zone cases.

A Vue island
------------

.. code-block:: javascript
   :caption: the same shape with a Vue application

   import { createApp } from "vue";
   import Chart from "./Chart.js";

   const apps = new WeakMap();

   Next.partial.onMount("[data-chart]", (el) => {
     if (apps.has(el)) return;
     const app = createApp(Chart, { ...el.dataset });
     app.mount(el);
     apps.set(el, app);
   });

   document.addEventListener("next:removed", (event) => {
     const node = event.target;
     if (!(node instanceof Element)) return;
     const islands = node.matches("[data-chart]")
       ? [node]
       : node.querySelectorAll("[data-chart]");
     for (const el of islands) {
       const app = apps.get(el);
       if (app !== undefined) {
         app.unmount();
         apps.delete(el);
       }
     }
   });

Preserving the island through a morph
-------------------------------------

A morph of the surrounding zone walks into the island and reconciles its DOM against the server markup, which fights the framework for ownership of that subtree.
Mark the island root ``data-next-keep`` so the morph leaves it untouched.
A keep node pairs only with a keep node of the same tag, the same ``id``, and the same ``data-next-key``.
Any other element the server renders in its place is inserted new, and the keep node fires ``next:removed`` and leaves.
So an island that shows one record takes an ``id`` or a key of that record, and the island of another record mounts from its own markup.

A keep node needs no name.
Without one it pairs with the first keep node without a name among its siblings, so two such islands side by side need names to stay apart.

.. code-block:: html
   :caption: an island root kept out of the morph

   <div data-chart data-next-keep></div>

A deferred component inside the kept node stays as it is as well, see :ref:`topics-boundaries-loading-zone-reload`.

For a node the runtime should reconcile in some cases and not others, the per-node ``next:morph-element`` event carries a veto.
The morph fires it only under a target or an ancestor marked ``data-next-morph-events``, as an event per node costs a large patch dearly, so the island root or its zone carries the attribute.
A listener that calls ``preventDefault`` on it skips the morph of that node and its subtree, which lets a framework apply its own diff while the runtime stays out of the way.

Kinds of atomicity
------------------

The runtime treats the markers below as morph boundaries, and they differ.

A ``data-next-keep`` node is fully opaque.
The morph syncs no attributes and walks none of its children, so a framework that owns both the attributes and the subtree keeps total control.

A custom element, a tag with a hyphen, and any node carrying a shadow root are atomic in a narrower sense.
The morph still syncs their attributes, then stops at the boundary and never enters the children or the shadow tree.
The attribute sync is the point.
A server re-render that ships a stale attribute on a custom element overwrites the live one the framework was managing.
A custom element that shows one record takes the ``data-next-key`` of that record, since the content of an element without a key stays on screen when the next record takes its place.

A zone inside a ``data-next-keep`` node or a custom element is out of reach of the zone around it, so a ``refresh`` has to name the inner zone to bring it up to date.

Use ``data-next-keep`` for an island whose attributes the framework drives after mount.
Lean on the built-in custom-element atomicity only when the server attributes and the framework attributes never disagree, for example a web component the server seeds once and never re-authors.

The island needs stable identity
--------------------------------

An island must carry a stable ``data-next-key`` or ``id``, or ``data-next-keep``, on its own root.
Without one the morph pairs it by position, and a keyless re-sort of its siblings reuses a different node for it.

The cost is churn and lost state.
A morph that drops the old island node fires ``next:removed`` on it and the unmount runs.
The replacement node is revived only by the ``onMount`` registry pass over the morphed zone, so the island remounts from scratch and its client state is gone.
An adapter bound to the raw ``next:mounted`` event never sees the replacement at all.
A keyless re-sort can also soft-match the island root to a different row, binding the mounted framework root to the wrong data.
A stable key pins the island to its data so the morph reuses the same node, and ``data-next-keep`` leaves that node untouched.
An island in a list takes both, as ``data-next-keep`` alone tells no two islands apart.

See also
--------

.. seealso::

   :doc:`co-located-js` for the simpler idioms a widget without a framework root uses.
   :doc:`/content/ref/partial-protocol` for the lifecycle events in tables.
   :doc:`/content/ref/client` for the runtime surface an island adapter is written against.
