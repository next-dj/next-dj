.. _topics-router-browser:

In the browser
==============

This page follows one navigation through the browser, from the click to the moment it settles, and lists what a page can hook into on the way.

.. contents::
   :local:
   :depth: 1

The bundles
-----------

The router ships as lazy bundles, so a page pays for the first click alone until it is idle.

``router``
   The link and form takeover, the navigation of a ``GET`` form, the navigation request, the commit, the progress marks and bar, the events, and ``Next.router``.
   The history with the snapshots, the scroll restore, and the default focus move and announcement.
   Persisted elements, view transitions, and the retirement of page stylesheets.
   The inline scripts a navigation runs, and the reading of a ``text/html`` answer under ``ROUTER["FOREIGN"] = "extract"``.
   It loads as an ``async`` script right after the runtime on every routed document, and ``Next.router`` exists once it has evaluated.

``intent``
   The intent, press, and viewport prefetch and the cache of prefetched answers, see :doc:`prefetch`, and the client pass of :doc:`active-links`.

The ``$router`` payload entry names the ``intent`` bundle and the stream reader by URL, and the router loads both through the runtime, with its nonce, once the page is idle, or after two seconds at the latest where the browser has ``requestIdleCallback``.
A browser without ``requestIdleCallback`` loads them right after the router starts, and a document holding an active-link container no render marked fetches the ``intent`` bundle at once.
A navigation never waits for the ``intent`` bundle, and ``Next.router.prefetch()`` loads it first.
A bundle that fails to load fires ``partial:error`` of kind ``asset`` and is requested again on its next need, three attempts in all.

One navigation
--------------

The router runs one navigation at a time.
A second click aborts the first, which ends with the status ``superseded``.
A form submit stops a navigation as well, see `Which answer leads the page`_.

#. ``router:before`` fires.
   It is cancelable, and cancelling it leaves the page as it is.
   A Back or Forward step skips it, since the browser has already moved.
#. Every open layer closes as a dismissal with the reason ``navigate``, and a navigation that starts with a layer in the address bar replaces the history entry instead of pushing one.
#. ``router:start`` fires, and the link or form that started the navigation gains ``data-next-pending``.
#. Once ``ROUTER["PROGRESS_DELAY"]`` seconds pass without an answer, ``<html>`` gains ``data-next-navigating`` and the element around the slot that will change gains ``aria-busy="true"``, so a quick navigation shows no progress at all.
#. The answer arrives, and ``router:before-swap`` fires before anything in the page changes.
#. The envelope applies, the address and the title update, the marks of steps 3 and 4 are removed, and ``router:commit`` fires.
#. ``router:end`` fires with the status of the navigation.

A navigation that finds a prefetched answer marked ``complete`` applies it at once, commits on it, and sends no request.
A prefetched answer that is not complete, the shell of a page with deferred boundaries, is applied and committed at once while the request for the page leaves at the click.
The first frame of the fresh render morphs over the shell and refills its boundaries, so a prefetched page never stays on screen stale.
That morph runs no second transition, snapshot, scroll, or focus move.
The deadline of the request goes on until the whole page has landed, and a whole page that never comes loads as a document.
A navigation to a URL whose prefetch is still in flight sends its own request at once and takes the answer that comes first, see :doc:`prefetch`.
A press of a link sends the page request before the click, and the navigation adopts that response and sends no request of its own, see :doc:`prefetch`.

Each answer below ends in a hard load with the status ``hard``.

A ``2xx`` response that is no navigation envelope
   Loads the URL hard, unless ``ROUTER["FOREIGN"] = "extract"`` reads a ``text/html`` answer in the browser, see :ref:`topics-router-foreign`.

The ``409`` of another asset version
   Loads the URL hard, so the document of the new version replaces the page.

A redirect to another origin
   Loads the URL hard, since the router follows no answer off the site.

An envelope the page cannot swap in
   Loads the URL hard.

A ``visit`` operation
   Loads the URL it names hard.

A request that throws, or an envelope that fails to apply, fires ``router:error`` first.
The page never stays half-swapped, because a failure falls back to the browser.

A redirect the page answers with, such as the login redirect of a protected page, is followed by the fetch itself, and the router commits the final URL.
A redirect past a login, a logout, a changed session key, or a rotated CSRF token comes back as a ``visit`` operation instead, so the change reaches a fresh document, see :doc:`sessions`.

.. _topics-router-browser-leads:

Which answer leads the page
---------------------------

A form, a link, and a prefetch can be on their way at the same time, and more than one answer may ask for another page.
The latest action of the visitor decides which page is shown.
When a form and a prefetch cross, the form wins, because a prefetch never moves the page.

An action is something the visitor asked for.

- A form or ``@action`` submit.
- A navigation of the router, or a Back or Forward step.
- A click on a ``data-next-layer`` link, a pagination link, or a ``data-next-fetch`` or ``data-next-retry`` control.
- A change or a submit of a filter form.

Everything else is background work, such as a poll, a ``refresh``, a pagination sentinel, a ``load`` or ``visible`` boundary, a stream, an inline validation, or a layer the server opened.
Background work waits until the action is over and its page has opened.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - What crosses
     - What the visitor sees
   * - A link, then a form
     - The navigation stops, and the page the form asks for opens.
       A form that stays on its page lets the navigation run again, so the target shows what the form wrote.
   * - A form, then a link
     - The page of the link.
       A redirect of the form waits for that page, and is not followed once it opens.
       A second click takes the place of the first, so the last link clicked opens.
       A layer the link opens stays open the same way.
   * - A form, then a filter, a pagination link, or a fetch control
     - The page the form asks for, once the later answer has filled its zone.
   * - Two forms
     - The page the later form asks for.
       When the later form stays on its page, a redirect of the earlier one is followed.
   * - A form and a prefetch or a press
     - The page the form asks for.
       Prefetched answers from before the form are dropped, and none is requested while the form is in flight, see :doc:`prefetch`.
   * - An action and a background answer that asks for another page
     - The page of the action.
       The background answer waits until no action is open, and a navigation that lands drops it.

A background answer asks for another page when a poll meets a login redirect, a ``load`` or ``visible`` boundary is refused, the server runs a new release, or a stream sends a ``visit``.
A poll or a ``refresh`` the server refuses with any other ``4xx`` than the ``409`` of a new release asks for none, see :ref:`ref-partial-protocol-refusals`.
When a stream sends several ``visit`` operations, the last one leads, and it also takes the place of a page an earlier one is still loading.
While the redirect of a form waits for a later action, ``<html>`` carries ``data-next-navigating``.

A mutation page code sends with ``background: true`` is background work too, a fit for an autosave, see :doc:`/content/ref/client`.

A form the server refuses instead of running, such as one sent after the session ended, leads to the login page.
A layer link, a filter, or another click that asks for a part of the page leads there the same way when it meets a login redirect, and loads its page the same way when the server refuses it with any ``4xx`` but a ``429`` or another release of the server answers it.
A ``data-next-fetch`` or ``data-next-retry`` control that fetches a component by its token loads no page for a ``4xx``, the ``409`` of the token aside, see :doc:`/content/topics/boundaries/loading`.
That page opens once no other action is open, and not at all when a newer action has moved the page.
When a logout in the same tab caused the refusal, the page the logout leads to stays.
That holds for a logout an action performs, since the runtime reads the end of the session from the answer of that action.

An answer can also write the address or open a layer, through a ``url`` or a ``layer.open`` operation.
Once a newer action has moved the page, the ``layer.open`` of an older action is ignored, and so is its ``url``, unless the page it came from is still at the address it was sent from, such as one under a layer opened since.
The other operations of the older action still apply.

When the navigation runs again
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A form stops a navigation whose page is not on screen in full, a prefetched shell included.
A navigation that has shown nothing yet waits for every form submitted after its click and before the first of them is answered.
A form stops a navigation once and lets its second run go on, so a mutation on a timer never holds a link back for good.
The router asks for the page again under the conditions below.

- Each form was answered with no error, or it was never sent, because the same form was already in flight or a newer submit replaced it.
- No answer asked for another page.
- No newer action has moved the page or started a navigation of its own.

When one of the forms is invalid or fails, the visitor stays on the page with its message, and the link is forgotten.
A Back or Forward step runs again after those answers too, because the browser has already changed the address.
The second run replaces the history entry when the first run did, such as one that started from an open layer.

A prefetched shell a form found on screen is completed after the form, an invalid or a failed one included.

- The page of the shell is asked for whole at the address it has, which a filter may have moved, and a field the visitor has changed in the shell keeps its value.
- A layer opened over the shell stays open and keeps the address bar, unless the answer replaces the whole body, which loads the page as a document.
- The fresh render morphs over the shell, with no history entry, no scroll or focus move, and no second ``router:commit``.
- A form that asks for another page leaves the shell as it is, and when that page turns out to be a file, the shell loads as a document after the deadline of a request.

A link clicked while a form is in flight asks for its page at once.
When every such form is answered before the whole page comes, the router asks for the page once more, provided that one of the forms succeeded and none asked for another page.
A whole page that comes first is shown and stays as it is, so it may lack what the form wrote.

Each further request fires ``router:start`` and ``router:end`` of its own.
``router:before`` fires once for each navigation, however often its page is requested.
A listener that cancels it ends the navigation for good, one that waited for the route table or for a form included.

An answer that ends the session
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A form answer that carries ``X-Next-Router: clear``, such as the answer to a logout, waits for no other action.
A navigation still on its way was asked in the old session, so its target loads as a new document, unless its whole page is already on screen.
When a newer action has already moved the page, the runtime loads the page on screen again, and no later action cancels that load, see :doc:`sessions`.

Pages the browser loads itself
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A link the router does not own loads as the browser loads it, and background answers wait for that page as well.
A form answer that comes before the new page replaces it.

While a document is on its way, such as a link of that kind or the page a form redirects to, a link or a ``GET`` form of the router loads as a document too, so the last click wins.
``router:before`` still fires for it once, and ``router:start`` and ``router:end`` do not.

The browser does not tell the runtime whether a page is slow to open or the link ended in a file download.
The runtime therefore counts a document as on its way for the deadline of a request, 30 seconds unless ``$timeout`` sets another one.
A ``$timeout`` of ``0`` keeps that time at 30 seconds.

- A background answer waits that long and then opens its page by itself.
- The first link of the router clicked within that time after a download loads as a document.
- Forms, filters, and layer links work as usual.
- A login redirect one of them meets waits that long for a link the browser loads when the visitor clicked it after the form or the filter, and a link clicked before does not hold it.

A link with a ``download`` attribute causes no such wait.
A browser without the Navigation API does not report the loads it starts itself, so a background answer may replace one there.

Progress styling
----------------

Every routed document carries a default progress bar, a thin line across the top of the window drawn from ``html[data-next-navigating]::before``.
The router puts it in a ``<style>`` in the head as it boots, with the CSP nonce of the runtime script, so a policy whose ``style-src`` allows that nonce shows it, and a policy without a style nonce turns it off with ``ROUTER["PROGRESS"] = False``.
The document itself carries no style, so the bar costs a page the router does not serve nothing.
Under ``prefers-reduced-motion: reduce`` the bar stands still across the full width.
The custom properties below restyle it.

.. code-block:: css

   :root {
     --next-progress-color: #e11d48;
     --next-progress-height: 2px;
     --next-progress-duration: 12s;
   }

The color defaults to the ``LinkText`` system color, the height to ``3px``, and the duration of the growth from a tenth of the width to most of it to ``8s``.

The marks are plain attributes, so a progress UI of the project's own is CSS too, with ``ROUTER["PROGRESS"] = False``.

.. code-block:: css

   html[data-next-navigating] .topbar::after {
     content: "";
     position: fixed;
     inset: 0 auto auto 0;
     height: 2px;
     width: 100%;
     animation: progress 2s ease-out;
   }

   a[data-next-pending] {
     opacity: 0.6;
   }

``aria-busy="true"`` tells assistive technology that the region is about to change.

History and scroll
------------------

Every history entry the runtime writes names the page it shows and itself in its state, beside whatever a page script keeps there.
Back and Forward between such entries stay in the document, and a step that changes only the fragment scrolls to it and fetches nothing.

While Back or Forward waits for the page of its entry, the address bar shows that entry and the page left stays on screen.
The polls, the forms, the filters, and the title of the page on screen go on at its own address, and ``Next.navigation.current()`` answers that address until the other page lands.
A layer opened meanwhile stays open, and the page lands under it.
A Forward back to the page on screen drops the request.

A filter and a batch of ``{% more url="replace" %}`` change the address of an entry and add none, so Back to it brings back its snapshot and its scroll.

The router sets ``history.scrollRestoration`` to ``manual`` and places the scroll itself.

- A forward navigation scrolls to the element the ``#fragment`` of the URL names, or to the top.
- A link inside an element carrying ``data-next-scroll="preserve"`` keeps the current scroll position, a fit for tabs and filters.
- Back and Forward restore the scroll of the window and of every element marked ``data-next-scroll-region``, in document order.
  The positions are saved per history entry in ``sessionStorage``, for as many recent entries as ``ROUTER["SNAPSHOTS"]`` allows, when the page is left and when the tab is hidden, so they survive a reload of the tab.
  A page that is still too short to reach the saved position is scrolled again once its fresh render lands.
  An entry left without a saved position opens at its fragment or at the top.

.. code-block:: jinja
   :caption: layout.djx

   <aside data-next-scroll-region class="sidebar">{% include "menu.html" %}</aside>
   <nav data-next-scroll="preserve">
     <a href="?tab=overview">Overview</a>
     <a href="?tab=activity">Activity</a>
   </nav>

.. _topics-router-browser-snapshots:

Snapshots
---------

Before a navigation replaces a slot or the body, the router keeps a detached copy of the nodes it replaces, the title, the description, the canonical link, the robots meta, the layout chain, the page stylesheets in use, and the page keys of ``Next.context`` as the snapshot of the page being left.
The entries of one page at one path and query, such as two fragments of it, share its snapshot.
An entry that still holds the address from before a filter, such as one a fragment left behind, has none, so Back to it fetches the page.
Back or Forward to an entry with a snapshot shows it at once and restores those head tags, the stylesheets, the context, and the scroll.
A snapshot younger than ``ROUTER["PREFETCH_TTL"]`` seconds is the page, and the page is not fetched again.
An older one is fetched again, and the fresh render morphs over the snapshot.
An entry without a snapshot waits for the fetch.

Each zone of a fresh snapshot comes back with its own state, so the page asks again only for the zones below.

- A zone the page still waited to refresh as the visitor left it, or one a ``refresh`` named since, see :ref:`topics-partial-rendering-zones-refresh`.
- A zone of a layout around the slot that a later answer has filled since or was about to fill, such as that of the page the visitor went to.
  The layout never left the screen, so its zones still show what that page brought.

A snapshot keeps the page at rest.
The answer of a navigation ends every GET of a zone it replaces, and a GET whose zones and boundaries have all left the page is aborted.
A zone inside an element the navigation keeps by ``data-next-persist`` goes on with its requests.
The fresh render that follows an older snapshot leaves a newer filter of the visitor and its address in place, one still on its way included, and so it does with the rows a ``{% more %}`` link has loaded since.
An element such a request marked busy comes back from a fresh snapshot in the state it had before the request.
A deferred boundary whose content had not arrived comes back with its loading UI and the token it already held.
A ``load`` boundary fetches again at once, a ``visible`` one once it scrolls into view, and a ``manual`` one waits for its control again.
An older snapshot keeps such an element busy, so nothing in it fetches what the fresh render replaces.
A boundary a streamed answer left loading, a zone a filter was about to fill, or a ``reload="loading"`` zone still being reloaded has nothing to fill it once its request ends, so the snapshot holding it counts as older than ``ROUTER["PREFETCH_TTL"]`` and the page is fetched again.

The restore puts back copies of the nodes, never markup parsed again.
Each copy keeps the style the page applied, so a style a script set through the CSSOM, the way chart libraries size what they draw, comes back as it was, a style the policy refused stays refused, and a policy without ``'unsafe-inline'`` in ``style-src`` reports nothing, see :doc:`/content/security/csp-and-nonce`.
A copy carries no event listener and no state a script keeps in memory, so a widget a script drew comes back as it looked but not as it worked.

A deferred component declared with ``snapshot=False`` asks the snapshot not to keep its content.
The page still comes back at once, and each such boundary the restore puts back ``ready`` fetches its content again with the token it holds, so the fresh content morphs over the copy and its scripts draw it as on the first visit.
The option applies to the ``load``, ``visible``, and ``manual`` modes, whose boundaries hold a token.

.. code-block:: python
   :caption: _components/traffic_chart/component.py

   from next import component

   component.defer("visible", props=("days",), snapshot=False)

A script can bring the widget back without a request instead.
The mount pass runs over the restored nodes as over any inserted ones, and a script that draws into an element draws again when it records the elements it drew in a ``WeakSet`` rather than an attribute and empties an element before it draws.

.. code-block:: javascript
   :caption: _components/traffic_chart/component.js

   const drawn = new WeakSet();
   Next.partial.onMount("[data-traffic-chart]", (box) => {
     if (drawn.has(box)) return;
     drawn.add(box);
     box.replaceChildren();
     new ApexCharts(box, options(box)).render();
   });

Snapshots live in the memory of the tab and are never written to storage.
``ROUTER["SNAPSHOTS"]`` bounds how many are kept, ``10`` by default, and the oldest goes first.

Every snapshot and every prefetched answer is dropped at once in the cases below.

- A navigation answer, a prefetch answer, or a partial answer carries ``X-Next-Router: clear`` after a login, a logout, a changed session key, or a ``router_clear`` call, see :doc:`sessions`.
  The page a clearing navigation leaves is not kept either.
- A mutation starts, and again when it has ended, since a write can make every snapshot stale.
  A mutation is a form or ``@action`` submit or any other request with an unsafe method, while an inline validation and the reload of a deferred boundary change nothing and drop nothing.
- A navigation answer carries a fresh CSRF token.
- The browser restores the page from its back-forward cache.
- A script calls ``Next.router.flush()``.

Every case but the back-forward restore also empties the list of URLs the tab remembers as answering no envelope, see :ref:`topics-router-foreign`.

A page the router asked for before or during a mutation may show the data from before the write, so it leaves no snapshot either.

A page that declares ``page.router(snapshot=False)`` carries the refusal in its document and in its navigation answers, and the router keeps no snapshot of it once it is left.

Persisted elements
------------------

An element marked ``data-next-persist`` survives a navigation that replaces the part of the page it sits in.
Before the swap the router lifts every such element out of the slot or the body it replaces, and after the swap it puts each one in place of the element of the new content that carries the same ``data-next-persist`` value.
A playing video, an embedded map, or a widget with state of its own stays as it was.

.. code-block:: jinja
   :caption: pages/watch/[int:id]/template.djx

   <video data-next-persist="player" src="{{ video.url }}" controls></video>

The first element of each value counts, and a marked element inside another marked one moves with its ancestor.
An element whose value the new content does not hold is removed, and its unmount hooks run.
A browser that supports ``moveBefore`` moves the element without resetting it, and another one inserts it again, which reloads an ``<iframe>``.
A snapshot shown on Back or Forward keeps persisted elements the same way.
An element in a layout the navigation keeps needs no mark, since nothing replaces it.

View transitions
----------------

``ROUTER["TRANSITIONS"] = True`` runs each swap of a slot or the body inside ``document.startViewTransition``, when the browser supports it and the visitor has not asked for reduced motion with ``prefers-reduced-motion: reduce``.
Before the transition starts, ``<html>`` gains ``data-next-transition`` with the direction, ``forward``, ``back`` for a Back or Forward step, or ``replace``, and a browser that supports transition types receives the same word as the type.
The attribute comes off once that transition finishes or is skipped, unless a later navigation has set its own direction by then, so a view transition the page starts itself inherits none.
The swap waits until the browser has captured the old state.
A snapshot shown on Back or Forward appears without a transition, and the fresh render that follows an older one runs in one.

.. code-block:: css

   ::view-transition-old(root),
   ::view-transition-new(root) {
     animation-duration: 0.2s;
   }

   html[data-next-transition="back"]::view-transition-new(root) {
     animation-direction: reverse;
   }

Page stylesheets
----------------

A routed document writes ``data-next-asset="page"`` on every stylesheet the asset injector renders, the co-located CSS of the page, its layouts, and its components.
After each swap the router disables every such stylesheet the asset list of the new page does not name, and enables again one it names, so the CSS of a page left behind stops applying while the CSS the next page shares stays loaded.
A ``<link>`` written by hand in a template carries no mark and is never disabled.

Focus and announcements
-----------------------

After a forward navigation the router moves focus into the new content, so a keyboard or screen reader user starts where the page changed.
It picks the first element marked ``data-next-focus``, else the first ``<h1>``, else the first element the navigation inserted.
An element that cannot take focus receives ``tabindex="-1"`` until it loses focus again, and focusing never scrolls.

A move to a target that is no Tab stop passes ``focusVisible: false`` to ``focus()``, so a browser that reads the option draws no focus ring around it, and the next Tab draws the ring as usual.
A ``data-next-focus`` target a keyboard user can Tab to, a field or a button, keeps the browser's own ``:focus-visible`` heuristic, so its ring is never lost.
A browser that ignores the option falls back to its own ``:focus-visible`` heuristic, which draws the ring when the navigation started from the keyboard, and a stylesheet that outlines ``:focus`` draws it after a click as well.
A target the router made focusable carries ``tabindex="-1"``, which keeps it out of the Tab order, so its ring marks no stop a keyboard user tabs to and a stylesheet may drop it.

.. code-block:: css
   :caption: static/base.css

   [tabindex="-1"]:focus {
     outline: none;
   }

The narrower ``[tabindex="-1"]:focus:not(:focus-visible)`` keeps the ring wherever the heuristic shows it, so it hides the ring after a click but not after a navigation started from the keyboard.

When focus does not move, on Back and Forward, under ``data-next-scroll="preserve"``, or when no target is found, the router announces the new document title through a polite live region.
The region is a ``<div aria-live="polite">`` the router bundle puts beside the body as it loads, so a morph of the whole body leaves it in place, and each announcement replaces its text.

``Next.router.configure()`` replaces either behaviour, see `The Next.router API`_.

.. _topics-router-browser-scripts:

Scripts after a navigation
--------------------------

A navigation applies its markup as every patch does, with each ``<script>`` element removed before insertion.
The one exception is an inline script in the swapped slot or body whose ``nonce`` equals the CSP nonce of the response, with no ``src`` and a JavaScript or module type.
The router lifts such a script out before the swap and runs it after the swap as a fresh script carrying the nonce of the page.

A swap would lose any other script a document load runs, an inline one without that nonce or a ``<script src>`` such as the one ``{{ form.media }}`` or a widget renders.
The server finds such a script in the slot or body it is about to send, outside ``<template>`` and ``<noscript>`` and apart from the tags the injector writes, and answers with a ``visit`` instead, so the browser loads the page and every script runs as on a first load.
The page renders once more for that load, and a script inside a zone of the kept chrome, which the document already ran, never sends the page to load.

Under ``DEBUG`` the envelope names the script and the page or layout template whose source holds it in its ``dropped`` field, the router writes both to the console, and ``X-Next-Navigate`` reads ``visit script``.
A plain ``text/html`` answer read under ``ROUTER["FOREIGN"] = "extract"`` loads as a page on the same rule, as it names no nonce.
:checkcode:`next.router.W002` reports an inline script without a nonce in a page or layout template while the router is on, a page the router then always loads whole.

The scripts of the page arrive through the asset operations of the envelope instead, and code that should run on every page lives in a co-located script, whose mount hooks run for the inserted content, see :doc:`/content/topics/partial-rendering/co-located-js`.
A script a ``{% use_script %}`` or ``{% use_module %}`` declares runs after the swap, once the new markup is in place, and the runtime inserts it with ``async`` off, so the scripts one navigation brings run in the order the server lists them.
Each source runs once per page, so a script the document already ran, on its first load or on an earlier navigation, does not run again, and work it must repeat for each page belongs in a mount hook.
The third-party scripts a ``scripts.py`` declares travel in the ``scripts`` field of a navigation envelope rather than as head tags, and after the swap the scripts chunk loads each one the page has not loaded yet, under the consent the envelope carries, see :doc:`/content/topics/scripts/index`.
A page that always holds such a script opts out with ``page.router(navigate=False)``, or its links with ``data-next-router="off"``, which spares the render a refused swap costs.

Scripts that render once on load
--------------------------------

A widget loader such as a captcha or an embed scans the document once when it loads, so the widgets a navigation, a zone morph, or a layer brings later stay empty.
The co-located script of the component renders each widget explicitly through ``Next.partial.onMount``, which runs over the document on ``ready`` and over everything each swap inserts, a slot or body swap, a zone of the kept chrome, and the content of a layer alike.
The callback runs once for each element a swap brings and again for an element the morph reconciled in place, which has lost the markup the vendor rendered into it unless it carries ``data-next-keep``.
``next:removed`` fires on the root of every subtree that leaves the document, so a widget inside it is released there.

.. code-block:: javascript
   :caption: components/captcha/component.js

   const widgets = new WeakMap();

   Next.partial.onMount("[data-captcha]", (el) => {
     const id = widgets.get(el);
     if (id !== undefined && el.hasChildNodes()) return vendor.reset(id);
     if (id !== undefined) vendor.remove(id);
     widgets.set(el, vendor.render(el, { sitekey: el.dataset.sitekey }));
   });

   document.addEventListener("next:removed", (event) => {
     for (const el of [event.target, ...event.target.querySelectorAll("[data-captcha]")]) {
       if (!widgets.has(el)) continue;
       vendor.remove(widgets.get(el));
       widgets.delete(el);
     }
   });

The vendor script loads with the ``explicit`` render mode its documentation describes, so it renders nothing on its own, and a callback that may run before it has loaded waits for it with ``Next.scripts.load(name)``, see :doc:`/content/topics/scripts/declaring`.
``Next.scripts.load`` takes the name of a script a ``scripts.py`` declares and rejects any other name, so the vendor script belongs in ``scripts.py``, since a ``{% use_script %}`` asset has no name to wait on.
``next:mounted`` fires only on the roots a swap touches, such as the top elements of a slot, so a widget deep inside a slot is reached through ``onMount``, see :doc:`/content/topics/partial-rendering/co-located-js`.

Events
------

Every router event fires on the document as a ``CustomEvent`` and on the ``Next.on`` bus with the same payload.
Only the document event of ``router:before`` can cancel a navigation.

.. list-table::
   :header-rows: 1
   :widths: 24 34 42

   * - Event
     - Detail
     - Fires
   * - ``router:before``
     - ``{url, trigger, cached}``
     - Once for each navigation, before it starts, cancelable.
       ``trigger`` is the link or form, ``undefined`` for ``Next.router.visit()``, and ``cached`` tells whether a prefetched answer is kept or a press request is in flight.
   * - ``router:start``
     - ``{url, trigger}``
     - Once the navigation request is about to leave.
       ``trigger`` is the one of ``router:before``, and ``undefined`` when the navigation runs again.
   * - ``router:before-swap``
     - ``{url, layouts, hold, nodes}``
     - Before the envelope applies.
       ``layouts`` is the new chain, ``nodes`` the nodes on screen the swap replaces, and ``hold()`` returns a release function the swap waits for, so an exit animation of ``nodes`` finishes first.
   * - ``router:commit``
     - ``{url}``
     - Once for each navigation, after its first content, the address, and the title are in place.
   * - ``router:end``
     - ``{url, status}``
     - Once a request of the navigation settled, with ``status`` ``complete``, ``error``, ``hard``, or ``superseded``.
       ``superseded`` means that a later navigation, a form, or an answer that ended the session stopped it.
       It also fires once when the router boots, with ``initial: true``.
   * - ``router:error``
     - ``{url, status}`` or ``{url, error}``
     - With ``status`` when the server answers with a 4xx or 5xx status, which lands in place with no second request and keeps no snapshot.
       With ``error`` when the request throws or the envelope fails to apply, before the hard load.

The commit also fires ``next:navigated`` with ``action: "push"`` or ``"replace"``, and a Back or Forward step fires it with ``action: "pop"``, so code written against ``next:navigated`` sees router navigations as well, see :doc:`/content/ref/client-extras`.
A Back or Forward step that a fresh snapshot answers sends no request, so it fires ``next:navigated`` alone, without ``router:start``, ``router:commit``, or ``router:end``.

.. code-block:: javascript

   document.addEventListener("router:before", (event) => {
     if (document.querySelector("form[data-dirty]") && !confirm("Leave this page?")) {
       event.preventDefault();
     }
   });

   document.addEventListener("router:commit", () => {
     window.analytics?.page(location.pathname);
   });

The Next.router API
-------------------

``Next.router.visit(url, options)``
   Navigates to ``url`` as a click would and returns a promise that settles with the navigation.
   A relative ``url`` resolves on the top page, the topmost one that has an address, a layer included.
   The promise also settles when a form stops the navigation, whether or not the router asks for it again.
   ``options.replace`` replaces the current history entry instead of pushing one, and ``options.scroll`` set to ``false`` keeps the scroll position.
   A URL that names a place on the page on screen, such as ``#comments``, scrolls there on every call and requests nothing.
   Any other URL the router does not take over loads hard, and one that does not parse or names a scheme other than ``http`` or ``https`` goes nowhere.

``Next.router.prefetch(url)``
   Prefetches ``url``, resolved as for ``visit``, and returns a promise that settles once the request ends, see :doc:`prefetch`.
   A URL that does not parse or names a scheme other than ``http`` or ``https`` prefetches nothing, and neither does a call made while a mutation is in flight.

``Next.router.flush()``
   Drops every snapshot and every prefetched answer.

``Next.router.configure(options)``
   ``options.focus(nodes)`` replaces the focus move and returns whether it moved focus, and ``options.announce(text)`` replaces the announcement.
   ``Next.navigation.configure()`` replaces the history the router reads and writes, such as for a page inside the shell of a native application, see :ref:`ref-client-history-port`.

.. code-block:: javascript

   Next.router?.configure({
     announce: (text) => myLiveRegion.say(text),
   });

.. seealso::

   :doc:`/content/ref/client` for the router events, attributes, and bundles in the runtime reference.
   :doc:`prefetch` for the prefetch the ``intent`` bundle carries.
   :doc:`/content/topics/partial-rendering/layers` for the layers a navigation closes.
