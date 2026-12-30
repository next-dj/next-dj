.. _topics-router-prefetch:

Prefetch and speculation
========================

The router fetches a page the visitor is about to open before the click, so the navigation applies an answer that is already in memory.
The ``intent`` bundle carries this prefetch for the links the router owns, and Speculation Rules hand the links it does not own to the browser.

.. warning::

   A prefetch renders the target page, so its context callables run on a hover or a press the visitor may never follow, and at the full depth of a press its deferred jobs run too.
   A page whose context code acts on a visit, such as counting a view or consuming a one-time link, declares ``page.router(prefetch=False)``, see `Counting visits`_.

.. contents::
   :local:
   :depth: 1

Viewport and intent prefetch
----------------------------

``ROUTER["PREFETCH"]`` decides when a link is prefetched.

``"intent"``, the default
   A link the pointer rests on, or one that gains keyboard focus, is prefetched once ``ROUTER["PREFETCH_DELAY"]`` seconds pass, ``0.065`` by default.
   Movement of the pointer arms the wait, so content that scrolls under a resting pointer prefetches nothing.
   Leaving the link earlier cancels it, and a press of the pointer or a touch skips the wait, see `The press of a link`_.

``"viewport"``
   Every link the router owns is also prefetched once it scrolls into view.
   A touch screen has no hover, so the links in view are what makes its first tap land on a prefetched answer.
   Each prefetch is a render of the target page on the server, so the mode costs up to ``ROUTER["PREFETCH_ENTRIES"]`` renders for a page of links, and those requests run beside whatever the visitor does next.
   A browser test against a SQLite database shared in memory can meet a locked table when such a read overlaps a write, which is a reason to keep the test settings on ``"intent"``.

``"off"``
   No link is prefetched on its own, and ``Next.router.prefetch()`` still works.

``data-next-prefetch`` on a link or an element around it overrides the mode for the links inside.
``"viewport"`` turns the viewport prefetch on for a region under ``"intent"``, ``"intent"`` turns it off for a region under ``"viewport"``, and ``"off"`` turns every prefetch off for the region.
Under ``"off"`` the attribute turns nothing on.

.. code-block:: jinja
   :caption: layout.djx

   <aside data-next-prefetch="intent">
     {% for item in archive %}<a href="{{ item.url }}">{{ item.title }}</a>{% endfor %}
   </aside>
   <a href="/invites/accept/" data-next-prefetch="off">Accept the invite</a>

A link is prefetched only when the router would take it over, see :ref:`ref-router-takeover`, when its ``target`` stays in the page, and when it carries no ``download`` and no ``rel="external"``.
Under the default ``ROUTER["SCOPE"]`` of ``"pages"`` that rules out every route of the route table that is no page, so a hover never sends a request to a plain Django view.
A link on or inside an element with ``data-next-prefetch="off"``, ``data-next-confirm``, or ``data-next-action`` is never prefetched.
A link to the page on screen, ``href=""`` included, is prefetched neither on intent, in view, nor at a press, and one that names a place on it, such as ``#comments`` or ``#``, is left to the browser.
Nothing is prefetched while the tab is hidden, while the browser reports Save-Data, or on a connection the browser rates ``2g`` or ``slow-2g``.

Prefetches wait in one queue, and at most three run at once.
An intent prefetch goes ahead of every link in view, the latest intent first, and a link in view takes at most two of the three, so a hover never waits behind a page of links.
A URL already queued or in flight is not asked again.

A link that leaves the view, and an intent the pointer leaves, drop out of the queue unless their request has started.
A link in view is prefetched once for the life of the page, whatever its answer, and after that only an intent asks for its URL again, so an expired answer is never refetched in a loop.
A request a flush aborts leaves its link watched, and the link is prefetched again the next time it scrolls into view.

A link in view waits while the kept answers and the prefetches in flight reach ``ROUTER["PREFETCH_ENTRIES"]``, so a long page of links never evicts fresh answers.
When it needs room, the oldest kept shell older than ``ROUTER["PREFETCH_TTL"]`` gives way, except the answer for the link the pointer rests on, and a fresher answer never does.
The link of an answer that gave way is prefetched again only on intent.

.. _topics-router-prefetch-mutation:

Prefetch during a form submit
-----------------------------

A page rendered while a form is being saved could show the data from before the save, so prefetching pauses for every mutation.
A mutation is a form or ``@action`` submit or any other request with an unsafe method, while an inline validation is none.

- As the mutation starts, the cached answers, the prefetches in flight, and a press that waits for its click are dropped.
- Until it ends, a hover, a press, and ``Next.router.prefetch()`` send nothing, and the pointer has to enter the link again afterwards.
- A link in view keeps its place in the queue, and the queue goes on once no mutation is in flight and the last answer left the visitor on the page.

A click is no prefetch and navigates as usual, and a shell already on screen is completed after the mutation, see :ref:`topics-router-browser-leads`.

The prefetch cache
------------------

Each answer is kept under its URL without the fragment and the layout chain on screen when it was asked for, so a prefetch made under another chain is never applied.
An answer marked ``complete`` stays usable for ``ROUTER["PREFETCH_TTL"]`` seconds, ``30`` by default, and a shell, any other answer, for ``ROUTER["PREFETCH_SHELL_TTL"]`` seconds, ``300`` by default, since the navigation that applies a shell fetches the page beside it and morphs the fresh render over it within one round trip.
A URL with a usable answer is not asked again.
``ROUTER["PREFETCH_ENTRIES"]`` bounds the answers kept, ``16`` by default, and the oldest goes first.
Only a ``2xx`` navigation envelope that names a layout chain and was not redirected is kept.
A hover or viewport prefetch does not follow a redirect at all, so the link to a closed page never renders the login page.

The first navigation to the URL takes the answer out of the cache and applies it at once.
An answer the server marked ``complete`` is the whole page, so the navigation stops there and sends no request.
For any other answer the navigation asks for the page at the click, beside the prefetched shell it applies, and the fresh render morphs over the shell as it arrives, see :doc:`browser`.

A navigation to a URL whose prefetch is still in flight never waits for it.
It sends its own request at once and takes the answer that comes first.

- A complete prefetched answer that comes first is the page, and the request stops.
- A shell that comes first is shown, and the answer of the request morphs over it.
- An answer of the request that comes first is the page, and the prefetch stops.

A quick click or a tap therefore may cost the server two renders of the page.
A URL still waiting in the queue leaves it, and the navigation asks for the page alone.
A URL the router is already navigating to is not prefetched.

The press of a link
-------------------

A press of a link starts the page request before the click, so the click adopts an answer that is already on its way.
``ROUTER["PRESS"]`` decides which pointers do it.

``"mouse"``, the default
   A press of a mouse sends the full request.
   A touch or a pen keeps the shell prefetch it had.

``"all"``
   Every pointer sends the full request at its press.

``"off"``
   Every press stays at the shell depth.

``data-next-press`` on a link or an element around it overrides the setting for the links inside, with the same values.
The press follows the other prefetch rules of this page, so ``ROUTER["PREFETCH"] = "off"``, ``data-next-prefetch="off"``, a hidden tab, Save-Data, and a ``2g`` connection turn it off with every other prefetch.
A path the router fetches as a plain document sends no press request either.

.. code-block:: jinja
   :caption: layout.djx

   <nav data-next-press="all">
     <a href="/reports/">Reports</a>
   </nav>
   <a href="/search/" data-next-press="off">Search</a>

A press with the main button and no modifier key sends the page request at once, ahead of the queue, with ``X-Next-Prefetch: full``.
The request keeps its response unread.
A press with another button, or with Shift, Ctrl, Alt, or Meta held, keeps the shell prefetch, since the click would not navigate in place.

The click that follows takes that response as its navigation and sends no request of its own.
When a hover left a shell for the URL in the cache, the click lands that shell first and the response of the press morphs over it as it arrives.
When the response streams, the navigation commits on its envelope and the boundaries fill as their jobs settle.
A press sends nothing when the link leads to the page on screen, when the cache holds a fresh ``complete`` answer for the URL, when the URL was refused with ``204`` earlier, while a mutation is in flight, and while prefetches are paused.
A shell prefetch of the URL that waits in the queue is dropped by the press, and one already in flight runs on.

A press that does not become a click ends in one of these ways.

- The browser fires ``pointercancel``, as it does for a touch that turns into a scroll, ``dragstart``, or ``contextmenu``.
- The pointer is released outside the link.
- Another navigation or a mutation starts.
- One second passes without a click.

An answer that arrived whole as a navigation envelope is kept in the prefetch cache, under the rules above, unless a mutation ended the press.
A response that is still streaming, or was redirected, is closed.
A navigation that a ``router:before`` listener cancels closes the request of its press as well.

A full request runs the deferred jobs of the page, and a job that started is not interrupted when the visitor leaves.
That cost is why a touch keeps the shell depth by default, since a scroll that starts on a link begins with the same event as a tap.

When an answer lands, each stylesheet it lists that the document holds no ``<link>`` for is fetched ahead with a ``<link rel="preload" as="style">`` carrying the nonce of the router script, so the navigation does not wait on the stylesheet gate.
An answer asked for by the viewport alone uses ``rel="prefetch"`` instead, since a link in view is a weaker hint than an intent.
An answer for an asset version other than the one the page holds is dropped unused.

The cache is emptied with the snapshots, as :doc:`browser` lists.
The start and the end of a mutation, a clearing answer, a fresh CSRF token on a navigation, a restore from the back-forward cache, and ``Next.router.flush()`` each empty it.
All but the restore also abort a prefetch in flight.

Layer links
-----------

A link with ``data-next-layer`` opens a layer rather than navigating, see :doc:`/content/topics/partial-rendering/layers`, and the same intent, viewport, and press rules prefetch the zone that layer shows.
The request is the zone ``GET`` the layer would send, with ``X-Next-Zone`` naming the zone, ``X-Next-Origin`` naming the page on screen, and ``X-Next-Prefetch: full``.
It asks for a JSON envelope and never a stream, since the layer shows the answer as it arrives.
A hover, a link in view, and a press all send this one full request, and a ``data-next-press`` mode decides only whether it leaves at the press.

The answer is kept under the URL, the zone, and the page on screen, apart from a navigation answer for the same URL, and the layer that opens takes it once.
It stays usable for ``ROUTER["PREFETCH_TTL"]`` seconds, and only a ``2xx`` envelope that was not redirected is kept.
A layer that opens while its prefetch is in flight sends its own request at once, shows the usable answer that comes first, and stops the other request.
A layer that opens while its press is in flight waits for that answer, and sends its own request when none came.
A layer that closes first stops the request of its press.
The refusals, the pause, the asset version check, and the flushes of this page apply to the layer answers as well.

Under ``ROUTER["PREFETCH"] = "viewport"`` a layer link is observed only when it or an element around it carries an explicit ``data-next-prefetch="viewport"``.
A layer link is prefetched by its URL alone, so ``ROUTER["SCOPE"] = "opt_in"`` and ``data-next-router="off"`` around it do not turn it off.
``data-next-prefetch="off"`` and ``data-next-press`` on the link or around it do.
A link whose ``data-next-layer`` is empty opens no layer and is prefetched by neither path.
The client router owns the prefetch, so a page without it opens each layer with its own request.

What a prefetch renders
-----------------------

A prefetch is a navigation request that also carries ``X-Next-Prefetch``.
A script cannot set ``Sec-Purpose``, which the browser reserves for its own prefetches, so a proxy or a view tells a router prefetch apart by ``X-Next-Prefetch``.
The server renders the page through the same view, with its access rules and context callables, and ``request.next.purpose`` is ``prefetch`` at both depths.
``request.next.depth`` tells them apart, ``PrefetchDepth.SHELL`` for ``X-Next-Prefetch: 1`` and ``PrefetchDepth.FULL`` for ``X-Next-Prefetch: full``.
It is ``None`` for a request that is no router prefetch.

A zone prefetch of a layer reads every ``X-Next-Prefetch`` value as ``PrefetchDepth.FULL`` and renders the zone exactly as the layer open does.
The zone request keeps the purpose of any zone request, so ``request.next.depth`` stays ``None`` there as well.

At the shell depth a deferred boundary renders its loading content and no deferred job runs, so the answer is the shell of the page, and it never streams.
The navigation that applies it shows that loading content until the fresh render fills the boundaries.
A shell that skipped no deferred job and left no client-trip boundary is marked ``complete`` in its envelope, since a navigation would render the same page.

At the full depth the server answers as it answers a navigation.
The deferred jobs run, and the answer streams when the delivery policy lets a navigation stream, see :doc:`/content/topics/boundaries/streaming`.
Otherwise it is the assembled page in a JSON envelope.
Either way the first frame is marked ``complete`` unless the answer skipped a deferred job or left a client-trip boundary.

.. _topics-router-prefetch-visits:

Counting visits
---------------

The context callables of a prefetched page do run, and a prefetch answer may be shown to the visitor with no further request, a complete one after a hover and a full one after a press.
A press the visitor abandons still sent its full request, so ``request.next.depth`` counts neither the visits that were shown nor those that never happened.
The browser counts visits on ``router:commit``, which fires when a navigation lands whatever answer it used.
Server code that must act once per visit, such as consuming a one-time link, declares ``page.router(prefetch=False)``, and the page is then never prefetched, so the click navigates with its own request.
The declaration refuses a layer prefetch of the page too, and of an intercept that serves the zone when the intercept declares it, so such a layer opens with its own request.

The server's answers
--------------------

The server refuses a prefetch before any render in the cases :doc:`sessions` lists.
The browser reacts to each.

``204`` with an empty body
   The browser asks for the URL no more for the life of the page.

``429`` or ``503``
   The browser pauses every prefetch for the time ``Retry-After`` names, five minutes at most, and a random extra on top, and drops the links waiting in the queue, which come back the next time they scroll into view.

A ``429`` or a ``503`` without a usable ``Retry-After`` pauses prefetches for a random time of up to one second, and the limit doubles with each further overload up to five minutes.
Every request the runtime sends to the same origin counts, a poll included, and an answer below ``500`` that comes after the pause resets the limit.
Any other ``5xx`` pauses nothing.

A full request meets the same answers.
After a ``204``, a ``429``, or a ``503`` the press leaves nothing to adopt, and the click navigates with its own request.
Any other answer that is no success, such as a ``404``, a ``403``, or a ``500``, goes to the click as it is, so the navigation shows the error page in place and sends no second request.
A prefetch answer that carries ``X-Next-Router: clear`` empties the prefetch cache and drops every snapshot.

Prefetching from code
---------------------

``Next.router.prefetch(url)`` loads the router bundles when they are not loaded yet and prefetches ``url``.
It ignores ``ROUTER["PREFETCH"]``, the hidden tab, and the connection.
It follows every other rule of this page, the cache, the refusals, the pauses, and the queue, where it counts as an intent.
A URL on another origin, under an excluded prefix, or remembered as an answer that is no envelope is not fetched.

.. code-block:: javascript
   :caption: static/site/prefetch.js

   document.addEventListener("router:commit", () => {
     Next.router?.prefetch("/checkout/");
   });

Speculation Rules
-----------------

``ROUTER["SPECULATION"]`` hands the links the router does not own to the browser's own prefetch.
It is ``None`` by default, which emits nothing.
An eagerness, ``"conservative"``, ``"moderate"``, or ``"eager"``, written as a string or as ``{"eagerness": ...}``, makes every routed document carry a ``<script type="speculationrules">`` in its head, with the CSP nonce of the response.

.. code-block:: python
   :caption: settings.py

   NEXT_FRAMEWORK = {
       "ROUTER": {"SPECULATION": "moderate"},
   }

The rules hold one ``prefetch`` rule at that eagerness and never a ``prerender`` one.
It covers every same-origin link the router does not own, and under the default ``"pages"`` scope only those that match a page route of the route table and no route that is no page, as URL patterns in the rule itself.
A URL pattern is coarser than the route, so the routes the rule leaves out are every route whose literal start meets that of a page, and a path a redirect to the trailing slash would hand to one of them is left out too.

- A link on or inside an element with ``data-next-router="off"``.
- A link on or inside an element with ``data-next-reload`` that is no zone and no boundary wrapper.
- A link whose path starts with an excluded prefix, the paths of ``STATIC_URL`` and ``MEDIA_URL``, under a scope other than ``"pages"`` the admin site, and every prefix of ``ROUTER["EXCLUDE"]``.
- Under ``ROUTER["SCOPE"] = "opt_in"``, a link outside every element with ``data-next-router``.

Under ``"pages"`` the rule names each page route, so its size grows with the number of pages, and a URLconf without a page route emits no rule.

A link on or inside an element with ``data-next-layer``, ``data-next-merge``, ``data-next-fetch``, ``data-next-retry``, ``data-next-confirm``, or ``data-next-prefetch="off"`` is left out.
The links the router owns stay with the intent prefetch.

.. warning::

   The rule prefetches the links the router does not own, and those often include a sign-out link or a download link marked ``data-next-router="off"``.
   An endpoint behind such a link must be safe to fetch with a speculative ``GET``, or the link, or an element around it, carries ``data-next-prefetch="off"``.
   Files under ``STATIC_URL`` and ``MEDIA_URL`` are covered too.

.. code-block:: jinja
   :caption: layout.djx

   <a href="/reports/export.csv" data-next-router="off" data-next-prefetch="off">Export</a>

A browser prefetch is a document request with ``Sec-Purpose: prefetch``.
``request.next.purpose`` is ``speculation``, and the page is assembled whole, every deferred job included, without a stream.

A string or a mapping that names another eagerness, asks for ``prerender``, or holds another key emits no rules and is reported as :checkcode:`next.router.E003`.
A value that is neither ``None``, a string, nor a mapping is reported as :checkcode:`next.conf.E005` and read as ``None``.

.. seealso::

   :doc:`browser` for the navigation that applies a prefetched answer.
   :doc:`sessions` for the prefetch refusals on the server.
   :doc:`/content/ref/settings` for the ``ROUTER`` keys.
