.. _ref-client-extras:

Client consent, scripts, and navigation reference
=================================================

Module summary
--------------

Further members of ``window.Next`` serve third-party scripts, consent, and navigation, beside the partial surface :doc:`client` records.
``Next.navigation`` lives in the core bundle, ``next.min.js``.
``Next.consent`` and ``Next.scripts`` live in the scripts chunk, ``next.scripts.min.js``.
The runtime fetches it when the init payload carries ``$scripts`` or ``$consent``, when a router navigation brings the scripts or the consent of its page, or when page code calls ``Next.ready("scripts")``.
Both stay ``undefined`` until the chunk loads, and nothing answers for them before it does.

Public API
----------

Next.ready("scripts")
~~~~~~~~~~~~~~~~~~~~~

``Next.ready("scripts")`` returns a ``Promise<ScriptsChunk>`` that resolves with ``{consent, scripts}`` once the chunk has loaded and taken the page's init payload.
It fetches the chunk on a page that did not, and a call made before the init payload arrives waits for it, rejecting when the document finishes parsing with no init payload at all.
It rejects when the chunk cannot load or has not loaded within 15 seconds, and a failed fetch also fires ``partial:error`` of kind ``asset``.
A banner that waits on the promise therefore never offers a choice no chunk is there to store.
A later call after a failure fetches the chunk again.
The chunk takes the latest payload ``Next._init`` received, even one that arrived while it was still loading.

.. code-block:: javascript
   :caption: static/site/banner.js

   window.Next.ready("scripts").then(({ consent }) => {
     document.querySelector("#consent-banner").hidden = consent.decided();
   });

Next.consent
~~~~~~~~~~~~

.. list-table::
   :header-rows: 1
   :widths: 44 22 34

   * - Member
     - Returns
     - Description
   * - ``get()``
     - ``Readonly<Record<string, boolean>>``
     - Every category with whether it is granted, from the stored decision in the consent cookie, else from the ``$consent`` payload.
   * - ``decided()``
     - ``boolean``
     - Whether the visitor has chosen, on this page or through the consent cookie.
   * - ``update(choice, {reload}?)``
     - ``void``
     - Grant or deny the named categories, keep the others, write the cookie, reveal the consented markup, and fire ``next:consent``.
       ``reload: true`` reloads the page when a category changed.
       A call that changes nothing for a visitor who already decided is a no-op, with no cookie write and no event, so a banner that repeats the decision on every load changes nothing.
   * - ``acceptAll()``, ``rejectAll()``
     - ``void``
     - ``update`` with every category granted or denied.

The cookie the runtime writes is described by the ``cookie`` entry of ``$consent``, its name, ``max_age``, ``samesite``, ``domain``, ``path``, and ``secure``, which follows the page scheme when ``null``.
A backend whose ``client_config()`` adds no ``cookie`` entry leaves the runtime writing ``next_consent`` with the default age.
The runtime writes the cookie value as ``2:<a>|<b>:<seconds>``, the granted categories other than ``necessary`` and the time of the choice in seconds.

A revoke stops the manifest scripts still waiting on their strategy, which move to ``blocked`` and reject any ``load()`` waiting on them, and a later grant schedules them again.
A script that already runs keeps running, and the cookies it set stay until a ``next:consent`` listener clears them, see :doc:`/content/howto/write-a-vendor-adapter`.

Next.scripts
~~~~~~~~~~~~

.. list-table::
   :header-rows: 1
   :widths: 30 26 44

   * - Member
     - Returns
     - Description
   * - ``load(name)``
     - ``Promise<void>``
     - Load a script of the page's manifest now, whatever its strategy, resolving once it loaded and rejecting on an error or a denied category.
       For a tag the server rendered it waits for that tag's ``load`` and rejects on its ``error``, resolving at once when the tag already loaded.
   * - ``status(name)``
     - ``ScriptStatus | undefined``
     - ``rendered`` for a tag the server wrote, then ``pending``, ``loading``, ``loaded``, ``error``, or ``blocked`` for a manifest entry, and ``undefined`` for an unknown name.

The runtime inserts a manifest entry once its strategy fires and its category is granted, the ``init`` body first and the ``src`` after it, each carrying the nonce the page loaded with.
Entries arrive in the order ``scripts.py`` declares them, and a ``BLOCKING`` or ``DEFER`` entry keeps that order among the entries inserted with it.

Next.navigation
~~~~~~~~~~~~~~~

Every page on screen has an address of its own, the base page and each layer over it, and the address bar shows one of them.
``Next.navigation`` answers those addresses and names the history they are written to.

.. list-table::
   :header-rows: 1
   :widths: 30 22 48

   * - Member
     - Returns
     - Description
   * - ``current(el?)``
     - ``NavigationState``
     - ``{url, path, title}``, the absolute address, its path with the query, and the title.
       With an element it answers for the page the element is on, so a share button under an open layer copies the address of its own list.
       An element of a layer that has no address answers with the page under that layer, and an element outside the document counts as part of the base page.
       Without an element it answers for the page the visitor sees, the topmost one with a history entry.
       A layer whose body is still on its way is not that page yet, and neither is the page a slow Back is loading.
   * - ``configure({history?})``
     - ``void``
     - Replace the history the addresses are written to, see `The history port`_.
       Without ``history`` the call changes nothing.
       It throws a ``TypeError`` that names the method the port lacks, and the previous history stays in use.

.. code-block:: javascript
   :caption: static/site/share.js

   Next.partial.onMount("[data-share]", (button) => {
     button.addEventListener("click", () => {
       navigator.clipboard.writeText(Next.navigation.current(button).url);
     });
   });

.. _ref-client-history-port:

The history port
^^^^^^^^^^^^^^^^

A page inside an ``<iframe>`` or the web view of a native application can hand its history to the shell around it.
``Next.navigation.configure({history})`` takes an object with the methods below, and the runtime then reads and writes its entries through that object alone.

.. list-table::
   :header-rows: 1
   :widths: 30 20 50

   * - Method
     - Returns
     - Contract
   * - ``url()``
     - ``string``
     - The address of the current entry, on the origin of the page.
       A relative one is read against the address of the document, and the runtime writes absolute ones.
   * - ``state()``
     - ``unknown``
     - The state of the current entry as it was written, ``null`` for an entry without one.
       The runtime names its entries in the state, so a port that drops it loses every Back.
   * - ``push(state, url)``
     - ``void``
     - Add an entry after the current one and make it current.
   * - ``replace(state, url)``
     - ``void``
     - Replace the current entry.
   * - ``listen(on)``
     - ``() => void``
     - Call ``on`` after each move the runtime did not make, once ``url()`` and ``state()`` answer for the new entry, and return the function that stops it.

An error thrown by ``push`` or ``replace`` fires ``partial:error`` of kind ``op`` with ``op: "url"``, and the page keeps the address it moved to.
Call ``configure`` as the page loads, ahead of the first navigation, since the entries written before stay in the previous history.

.. code-block:: javascript
   :caption: static/site/shell.js

   const SHELL = "https://shell.example.com";
   const entries = [{ state: null, url: location.href }];
   let at = 0;

   const tell = () =>
     parent.postMessage({ url: entries[at].url, canGoBack: at > 0 }, SHELL);

   Next.navigation.configure({
     history: {
       url: () => entries[at].url,
       state: () => entries[at].state,
       push(state, url) {
         entries.splice(++at, Infinity, { state, url });
         tell();
       },
       replace(state, url) {
         entries[at] = { state, url };
         tell();
       },
       listen(on) {
         const move = ({ origin, data }) => {
           if (origin !== SHELL || !entries[at + data?.step]) return;
           at += data.step;
           tell();
           on();
         };
         addEventListener("message", move);
         return () => removeEventListener("message", move);
       },
     },
   });

The shell draws its own Back button from ``canGoBack`` and posts ``{step: -1}`` when the visitor presses it.
The port covers the entries alone.
The browser still loads documents by itself, and a link to a fragment still moves its own address and adds an entry to its own history.
The client router fetches the page of an entry by the ``url()`` of the port, while without the router a Back onto another page reloads the document at the address the browser holds.

Next.partial.mount
~~~~~~~~~~~~~~~~~~

``Next.partial.mount(nodes)`` runs the mount pass, the ``onMount`` callbacks and the ``next:mounted`` event, over elements inserted outside an envelope, such as a revealed consent block or markup a widget builds.

Events
------

Each event fires on the document as a ``CustomEvent`` and on the ``Next.on`` bus with the same payload.
None of them is replayed, so a listener receives only the events that follow its registration.

.. list-table::
   :header-rows: 1
   :widths: 24 76

   * - Event
     - Payload
   * - ``next:navigated``
     - ``{url, path, title, action}``, where ``action`` is ``push``, ``replace``, ``pop``, or ``none``.
       It fires once per commit that changes the address or the title, after the history write, the head sync, the asset loads, and the mount pass.
       A change of the title alone fires with ``action: "none"``, and the page load fires nothing.
       ``pop`` marks a Back or Forward the runtime settles in place, and it fires once the page or the step of that entry is on screen.
       A Back or Forward that loads a document fires nothing, see :doc:`/content/topics/partial-rendering/limitations`.
   * - ``next:address``
     - ``{page, url, path}``, where ``page`` is the ``<body>`` or the ``<dialog>`` of the layer whose address changed in place.
       It fires for a filter, a batch of ``{% more %}`` with ``url=``, a ``url`` operation, and a pushed wizard step, also while the address bar shows another page.
       It does not fire for a navigation, for a layer that opens or closes, for Back and Forward, for an address that stays the same, or for a write a page script makes through ``history``.
   * - ``next:consent``
     - ``{granted, denied, changed, initial}``, category lists.
       ``initial: true`` marks the state the page starts from, fired once after the chunk takes the payload.
       A script that subscribes later reads the current state from ``consent.get()``.
   * - ``next:script-loaded``
     - ``{name}``, after a manifest script loaded.
   * - ``next:script-error``
     - ``{name, url}``, after a manifest script failed to load.

``ready`` and ``context-updated`` of :doc:`client` are the only runtime events that reach the bus alone.
The chunk reveals a consented block a patch brings in from the ``nodes`` of ``partial:applied``, the elements that patch touched.

A vendor adapter counts page views from ``Next.navigation.current()`` and ``next:navigated``, see :doc:`/content/topics/scripts/page-views`.

The init payload
----------------

The init payload carries the keys of the table below that this surface reads, beside ``$csrf`` and ``$dev``, and :doc:`/content/topics/assets/js-context` lists every reserved key.

.. list-table::
   :header-rows: 1
   :widths: 18 82

   * - Key
     - Value
   * - ``$chunks``
     - The URLs of the lazy chunks through the staticfiles storage, see :doc:`/content/topics/assets/js-context`.
   * - ``$realtime``
     - ``{protocol, transports, content_type}``, the stream protocol advertised by the server and the selected partial response content type used by registered stream parse hooks.
       The key is left out while ``sse`` is the only transport and the partial content type is the stock one, and the runtime then assumes those defaults, see :doc:`/content/topics/realtime`.
   * - ``$scripts``
     - The manifest, one ``{name, src?, init?, strategy, category, attrs}`` per script the server did not write, in declaration order.
       The runtime drops an ``attrs`` name outside the set :doc:`/content/topics/scripts/declaring` lists.
   * - ``$consent``
     - ``{categories, decided, granted, cookie?}`` and whatever else the backend's ``client_config()`` adds, where ``cookie`` comes from ``CookieConsentBackend``.

A zone or action response carries neither ``$scripts`` nor ``$consent``.
A navigation of the client router carries them in the ``scripts`` and ``consent`` fields of its envelope, see :doc:`router`.
A project key of one of these names is dropped from the automatic payload, the same as ``$csrf``, and a system check reports it.

Exported types
--------------

.. code-block:: typescript
   :caption: the types next/client/next.ts exports for this surface

   export type NavigationAction = "push" | "replace" | "pop" | "none";

   export interface NavigationState {
     url: string;
     path: string;
     title: string;
   }

   export interface NavigatedDetail extends NavigationState {
     action: NavigationAction;
   }

   export interface AddressDetail {
     page: Element;
     url: string;
     path: string;
   }

   export interface HistoryAdapter {
     url(): string;
     state(): unknown;
     push(state: unknown, url: string): void;
     replace(state: unknown, url: string): void;
     listen(on: () => void): () => void;
   }

   export interface ConsentChange {
     granted: string[];
     denied: string[];
     changed: string[];
     initial: boolean;
   }

   export interface ScriptsChunk {
     consent: Pick<Consent, "get" | "decided" | "update" | "acceptAll" | "rejectAll">;
     scripts: Pick<Scripts, "load" | "status">;
   }

   export interface NextChunks {
     scripts: ScriptsChunk;
   }

   export type ScriptStatus = "rendered" | "pending" | "loading" | "loaded" | "error" | "blocked";

See also
--------

.. seealso::

   :doc:`client` for the facade, the partial surface, and the module graph.
   :doc:`/content/topics/scripts/index` for the guides.
   :doc:`/content/howto/write-a-vendor-adapter` for an adapter built on these events.
   :doc:`scripts` for the server side.
