.. _internals-request-lifecycle:

Request lifecycle
=================

This page traces an HTTP request from the Django entry point through next.dj to the rendered response.
It covers the regular page request flow, the zone branch for partial requests, and the parallel path used for form submissions.

.. contents::
   :local:
   :depth: 2

Overview
--------

A request enters through Django middleware as in any Django project.
Once the request reaches ``next.urls`` the framework takes over for resolution, context evaluation, layout composition, asset collection, and response building.

Pipeline
--------

.. mermaid::

   flowchart TB
       Browser(["Browser"]) -- HTTP request --> Django["Django middleware"]
       Django --> Resolver["Django URL resolver"]
       Resolver -- form dispatch path --> FormDispatch["Form dispatcher"]
       Resolver -- file routed path --> PageView["Page view"]
       PageView --> Admission{"Admission<br/>access rule, guard steps"}
       Admission -- refused --> Response
       Admission -- admitted --> Loader["Page loader"]
       Loader --> BodySource{"Body source"}
       BodySource -- "render() function" --> RenderFn["Call render(), resolve its arguments"]
       BodySource -- "template / template.djx" --> StaticBody["Read static body string"]
       RenderFn --> ZoneIntent{"Partial intent"}
       StaticBody --> ZoneIntent
       ZoneIntent -- "zone request" --> ZoneResp["Zone response"]
       ZoneResp --> Response
       ZoneIntent -- "full page" --> Policy["Response policy<br/>cache, headers, CSRF delivery"]
       Policy -- "render() returned a response" --> Stamp
       Policy --> LayoutChain["Compose layout chain"]
       LayoutChain --> ContextCtx["Run context functions"]
       ContextCtx --> Metadata["Fold page metadata as the head renders"]
       Metadata --> CollectAssets["Asset collector"]
       CollectAssets --> InjectTags["Emit collected tags"]
       InjectTags --> Stamp["Stamp headers, cache, X-Robots-Tag"]
       Stamp --> Response(["HTTP response"])
       FormDispatch --> OriginAdmission{"Admission of the origin page<br/>access rule, guard steps"}
       OriginAdmission -- refused --> Response
       OriginAdmission -- admitted --> Validation{"Form valid"}
       Validation -- yes --> Handler["Run handler"]
       Handler --> Response
       Validation -- no --> Loader

Implementation notes
--------------------

Django middleware
~~~~~~~~~~~~~~~~~

Django middleware runs first.
Authentication, sessions, CSRF, common middleware, and any project specific middleware all see the request before the framework does.

URL resolver
~~~~~~~~~~~~

The framework registers its URL patterns through ``include("next.urls")`` in ``config/urls.py``, which hands Django the framework's ``TrieURLResolver``.
The resolver narrows the request path to a few candidate patterns and matches them with standard Django pattern resolution, as :doc:`url-router` describes.
A file routed match dispatches to the page view.
A match on ``/_next/form/<str:uid>/`` dispatches to the form dispatcher instead.

Page view
~~~~~~~~~

The page view first classifies the request and asks the admission of the page, its access rule and then its guard steps, so a refused request reads no page and opens no transaction.
The refusals of the protocol, such as a cross-site navigation or a stale client version, are answered after the admission.
An admitted request loads the page module and resolves the body source.
When the module exposes a ``render`` function the view calls it before context runs, resolving its arguments through the dependency resolver.
``render`` may return a string body or an ``HttpResponseBase`` that short-circuits the layout and asset pipelines.
When the body comes from the ``template`` attribute or a ``template.djx`` file the view reads that source as a plain string.
The view then reads the response policy of the page, the ``cache`` of its ``page.py`` and the ``headers`` of every ``page.py`` along its chain, memoised per module reload.
A callable ``cache`` runs through the render's dependency cache, and is skipped when the response ``render()`` returned is neither a success nor a 304 or names its own ``Cache-Control``.
A policy that lets a shared cache keep the response defers the CSRF token under ``CSRF_DELIVERY="auto"`` and marks the render shared, so the forms carry no token and a ``Consent`` parameter reads an undecided visitor.
After the body is in hand the view builds the render context and runs every ``@context`` function in order.
Captured URL kwargs from the matched route are seeded into the context dict before any ``@context`` function runs.
The render context also carries a deferred fold of the page metadata, which ``{% metadata %}`` in the root layout resolves as the composed template renders, so a ``@page.metadata`` callable runs after every ``@context`` function and reads the same dependency cache.

.. _internals-request-lifecycle-participants:

The view skeleton and its participants
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

``next.views.pages`` holds a skeleton that names no feature.
Every feature that takes part in a page request is a participant registered in ``next.lifecycle.lifecycle``, and the skeleton runs the points the participants named for the page, the kind of request, and the safety of its method.
The skeleton runs the same steps for every request.

Why a skeleton
^^^^^^^^^^^^^^

A Django middleware sees every request but not the page it resolves to, so it cannot tell whether that page defers, streams, or opens a transaction.
A view decorator sees the page but fixes its order by decoration, and an access check written as one would be repeated for the form dispatch, the zone request, and the boundary reload that reach the same page.
The skeleton keeps one admission, ``Page.admits``, that every entry to a page asks, runs the participants in registry order with the finishes reversed, and decides once per page which points a request calls, so a page no participant takes part in pays for none.
The price is a protocol of the framework's own, so a feature takes part only at the points the skeleton names, and work that must see every request of the site, a page or not, stays in middleware.

Terms
^^^^^

The steps below use these terms, which ``next.lifecycle`` defines.

Participant.
   One feature's part in page requests, such as ``partial`` or ``defer``, registered under a name.

Kind.
   What a request asks of a page view, one of the ``RequestKind`` values ``page``, ``zone``, ``navigate``, ``boundary``, and ``bare``.

Gate.
   What a participant does to a request of one kind before the page is read.
   Its ``pick`` names the page whose access is asked as ``PageCall.served``, its ``visit`` names the URL the page access asks with, its ``refuse`` shapes a refusal, its ``preempt`` answers an admitted request without a render, and its ``serves`` flag says the participant answers the kind with no page template.

Point.
   A call the skeleton makes on behalf of a participant at one step, an ``around``, a ``block``, a ``serve``, a ``respond``, or a ``finish``.
   A ``Share`` holds the points of one participant for one page, kind, and method, and ``Points`` merges the shares of every participant in run order.

Plan.
   What ``PagePlans`` holds for one page, the composed template and the ``Points`` of each kind and method, built once and read by every request.

Steps
^^^^^

1. Classify.
   ``route_request`` reads the partial switch, asks each participant's claim for a partial request, and keeps the most specific kind, ``boundary`` before ``zone`` before ``navigate``.
   A request no participant claims is a ``page``.
   A page outside the protocol takes ``bare_request`` instead, which answers ``bare`` and asks no claim.
   The view picks one of the two when it is built, so a request tests nothing.
   The exception is a page whose module, or a ``page.py`` above it, fails to import at that point.
   ``page_classifier`` then reads the declaration on every request, see :ref:`ref-pages-protocol`.
2. Admit.
   The gates of the kind run before the page is read and before any transaction opens.
   Each ``pick`` runs first, then the page access, then each ``preempt``.
   The page access asks with a GET visit of the URL the first ``visit`` names, when a gate names one, and each ``refuse`` shapes a refusal.
   An ``Http404`` the access raises passes to Django unshaped after ``page_access_denied``.
   When an intercepting page refuses, the access of its target is asked as well, and an ``Http404`` of the target passes to Django the same way, while any other refusal keeps its headers.
   A ``preempt`` answers an admitted request that needs no render.
   A kind whose gate ``serves`` it is answered from its ``serve`` point with no page template read.
3. Plan.
   ``PagePlans`` composes the page, analyses the template once, and asks every participant for its ``Share`` of each kind and method.
   The plan holds the result as ready tuples, so a request reads one ``Points`` and calls nothing to decide.
4. Around.
   The ``around`` blocks open in registry order and wrap the rest of the request.
5. Serve.
   A kind with a ``serve`` point answers from it inside the ``block`` points.
   Any other kind resolves the body, sync or in one drive, builds the response policy, and renders inside the ``block`` points.
6. Respond.
   The ``respond`` point of the innermost participant that names one turns the HTML into a response.
   With none the HTML becomes a plain ``HttpResponse``.
7. Finish.
   One step stamps the page headers by the kind of request, then runs every ``finish`` point, last participant first.
   A stream passes the step inside a block that closes it on failure.

The participants of the framework and their points, in registry order.

.. list-table::
   :header-rows: 1
   :widths: 14 22 64

   * - Participant
     - Kind
     - Points
   * - ``transactions``
     - every kind
     - ``around`` opens the transaction the method rule or ``page.transaction()`` gives the request, with the lazy savepoint session of the error boundaries.
       A safe request that opens a transaction on no alias gets no point.
   * - ``partial``
     - ``zone``, ``navigate``, ``page``, ``bare``
     - Claims a request naming zones and ``serve`` answers it with the envelope, straight from the template for a plain page no intercept serves.
       Its ``zone`` gate picks the intercept that serves a safe zone read as ``PageCall.served``, so the admission asks the joined rule of that page.
       A navigation gets the stream ``block`` its deferred boundaries fill.
       A plain document that spells no layer link turns the layer pass off in a ``block``, and so does every ``bare`` request.
   * - ``defer``
     - ``boundary``, ``page``, ``navigate``, ``zone``, ``bare``
     - Claims a request carrying a token, its gate asks the page admission of the URL without the token, then checks the method and the site, and ``serve`` answers the reload.
       A render that may defer gets the gathering ``block``, the ``respond`` that streams the page, and the ``finish`` that settles the stream headers.
       A ``bare`` request gets a ``block`` that renders every deferred call in place.
   * - ``router``
     - ``navigate``, ``page``, ``zone``, ``bare``
     - Claims a navigation while the router is on and, once the page admits it, gates it on the site, the version, an intercept, a prefetch opt-out, and the pool load.
       Its ``block`` binds the router state, rendering the kept slot alone where fixed chrome lets it, ``respond`` answers with the envelope, and ``finish`` stamps ``X-Next-Router``.
       A document gets the router or the link-pass ``block`` and the stamp, a zone the marking ``block``, the ``X-Next-Origin`` mark while active links are on, and the stamp.
       A ``bare`` request gets the link-pass ``block`` alone.

The ``defer`` participant is the entry to the boundary machinery, and :doc:`boundary-pipeline` follows a boundary from its tag to its streamed fragment and a token reload from its claim to its answer.
The ``router`` participant is the entry to the client router, and :doc:`router-pipeline` follows a navigation through the gate, the cut, and the envelope.

A page none of them takes part in runs the bare render with no call on their behalf, so ``PagePlan.plain`` together with empty points is the fast path, not a second copy of the view.
The plan is built again when the page, a version it read, or ``lifecycle.version`` moves, and a settings change moves that version.

Zone requests
~~~~~~~~~~~~~

After the body source resolves, the view inspects the request for a partial intent.
A request that targets named zones receives a zone response instead of the full page render.
A zone body carries no head, so the metadata chain of the page is never folded and a ``@page.metadata`` callable never runs on this path, save the ``meta`` patch a zone an intercept serves carries.
See :doc:`/content/topics/partial-rendering/how-it-works` for the zone request wire format and the patch envelope.

Layout chain
~~~~~~~~~~~~

The framework collects every ancestor ``layout.djx`` walking upward from the page directory through every ancestor, bounded at 64 levels.
Each layout substitutes the wrapped content into its ``{% template %}`` placeholder.
The innermost layout wraps the page body, the outermost layout wraps everything.

Asset collector
~~~~~~~~~~~~~~~

The collector accumulates assets touched during the render.
Components contribute when they render through ``{% component %}``.
The collector finalises before the template tags emit their slot.

Tag injection
~~~~~~~~~~~~~

``{% collect_styles %}``, ``{% collect_head %}``, and ``{% collect_scripts %}`` emit placeholder tokens during template rendering.
After the layout chain finishes, the asset manager replaces every placeholder token with the rendered tags accumulated by the request-scoped ``AssetCollector``, each carrying the CSP nonce of the request.
The head slot receives the ``scripts.py`` scripts the visitor may run at once, before ``</head>`` when the layout carries no ``{% collect_head %}``.
The framework injects the ``Next`` JS context script before any other script in the page, its payload carrying ``$csrf``, ``$chunks``, and, when the page has any, ``$scripts`` and ``$consent``.

Response headers
~~~~~~~~~~~~~~~~

The table names the headers each kind of page response carries when it leaves the view.
The partial set is the list of ``X-Next-*`` request headers that the end of this section names.

.. list-table::
   :header-rows: 1
   :widths: 19 27 27 27

   * - Response
     - ``Cache-Control``
     - ``Vary``
     - ``X-Robots-Tag``
   * - Full page
     - The declared ``cache`` on a successful ``GET`` or ``HEAD``, with ``private`` ahead of it.
       ``private`` alone on a page that declares none and on an answer to another method.
       ``private, no-store`` when the render contained a failure.
     - The partial set, plus the marked headers, ``Cookie`` when the page read the consent cookie and ``X-Next-Origin`` when it asked ``in_layer``.
     - ``noindex, nofollow`` on a site closed to search, otherwise the robots directives of the page when they block.
       None on a status of 400 or above.
   * - Full page with a shared ``cache``
     - The private form, which ``SharedCacheGuardMiddleware`` turns into the shared form when the page is open and the response follows no visitor.
     - As a full page.
     - As a full page.
   * - Zone response
     - ``private, no-store`` unless the response names its own.
     - The partial set, plus the marked headers.
     - ``noindex, nofollow`` on a site closed to search, never the robots of the page.
   * - Response a ``render()`` returns
     - Its own value.
       When it names none, a success and a 304 take the one of a full page, and any other status takes ``private`` or ``private, no-store`` with no age.
     - The marked headers as a full page, and the partial set only on an ``HttpResponse`` that is a success or a 304.
     - ``noindex, nofollow`` on a site closed to search, otherwise its own value or the static robots directives of the page when they block.
       The framework adds none on a status of 400 or above.
   * - Response a ``render()`` returns to a zone request
     - ``private, no-store``, whatever it names.
     - The partial set, plus the marked headers.
     - None on a status of 400 or above, ``noindex, nofollow`` on a site closed to search.

The view stamps the policy in a fixed order.
The ``headers`` go on first, and a header the response already set wins.
A response without a ``Cache-Control`` of its own then takes the private form of the ``cache`` of a successful ``GET`` or ``HEAD``, or ``private`` alone.
A ``GET`` or ``HEAD`` that is neither a success nor a 304 takes no age, and ``private, no-store`` where the page declares ``cache = False`` or ``no_store``.
A final step sets ``X-Robots-Tag``.
The failure mark ``private, no-store`` comes last, so a callable ``SITE["INDEXABLE"]`` that fails while the robots header is computed still keeps the response out of every cache.
A lazily rendered ``TemplateResponse`` runs the final step in a post-render callback, where a status that left the success range drops the age.
The guard reads the nonce and the token later, so what the template read still keeps a shared page private.
Wherever the framework stamps ``private`` it removes the ``CDN-Cache-Control``, ``Cloudflare-CDN-Cache-Control``, and ``Surrogate-Control`` headers, which a CDN reads first.

The view never stamps a shared ``cache`` in its shared form.
It stamps the private form and leaves the shared form on the request as an offer.
``SharedCacheGuardMiddleware`` grants the offer on the response that leaves the middleware stack, the 304 of ``ConditionalGetMiddleware`` included.
It withholds the grant when that response sets a cookie, or when its request read the session, a CSRF token, the consent cookie, or a CSP nonce, or carries ``Authorization``.

No engine indexes an error, so the view sets ``X-Robots-Tag`` on a status below 400 alone.
On a site closed to search the header is ``noindex, nofollow``, and otherwise it repeats the robots directives the ``{% metadata %}`` resolve published on the request when they block, or those of the static fold when no head rendered.
A ``render()`` that returns its own response passes the same stamping, its own headers winning.

A zone response goes through ``finish_zone_response``, which stamps the page ``headers``, ``private, no-store`` where the response names no ``Cache-Control`` of its own, and the robots header of a site closed to search.
It never stamps the page's own robots, and the ``no-store`` keeps a CDN that ignores ``Vary`` from storing the zone.
A response ``render()`` returns to a zone request is sent ``private, no-store`` with the partial ``Vary`` set, whatever ``Cache-Control`` it names.
A zone request reads the page ``headers`` alone, so a callable ``cache`` is never called for it.

The view of a page in the protocol then stamps the partial ``Vary`` set on the finished response, whether or not the project declares a single zone.
A page outside the protocol sends none of it.
The header names ``X-Next-Request``, ``X-Next-Zone``, ``X-Next-Merge``, ``X-Next-Version``, ``X-Next-Boundary``, ``X-Next-Navigate``, ``X-Next-Layouts``, and ``X-Next-Prefetch``, because a full page and a zone envelope answer the same URL and a shared cache that ignores those headers would serve one where the other belongs.
A project using no partial rendering therefore still ships those names on every file-routed HTML response of a page in the protocol, which narrows what a shared cache may reuse across clients that send different values.
An ``HttpResponse`` with a 2xx or a 304 status that a ``render`` function returns itself receives the stamp too, because a browser could otherwise serve a stored copy in place of a zone fetch, while a redirect or a streaming response is left alone.
See :doc:`/content/ref/partial-protocol` for the request headers behind that set and what a shared cache does with them.

.. _internals-request-lifecycle-vary:

Marked headers
~~~~~~~~~~~~~~

Code that answers by a request header marks the request with that header through ``mark_vary`` of ``next.requests``, which collects the names on ``request.next``.
The consent reads mark ``Cookie``, and ``in_layer`` and the zone finish of the router mark ``X-Next-Origin``.
A render on a visit hands its marks back to the live request, and ``vary_of(request)`` reads them.
The view passes every answer through ``stamp_vary`` of ``next.pages.responses`` as its last step, a full page, a zone, a navigation, a boundary reload, a refusal, and an answer of a gate, after the finish points, which may mark or replace the answer.
A lazily rendered response takes them in its post-render callback, since its template may still mark.
An exception the view lets through to Django takes none.

Form submission path
--------------------

A form submission enters at ``/_next/form/<str:uid>/``.
The dispatcher resolves the UID to the registered handler and form class.
After the login of the ``Meta`` guard it resolves the posted origin and asks the page that origin names to authorize the request, so a submission never reaches a handler on behalf of a visitor that page would refuse.
On valid form the handler runs and returns a response that goes back to the browser.
On invalid form the dispatcher loads the origin page and re-renders it through the same pipeline used for a fresh page request, on a GET visit of the posted origin, with the bound form in the template scope.

That render has a dependency cache of its own, so a named dependency the dispatch resolved is resolved again.

.. _internals-request-lifecycle-render-paths:

Render paths and what each one runs
-----------------------------------

The entries that reach a page do not run the same steps.
The table below is the reference for deciding where an access check belongs.

.. list-table::
   :header-rows: 1
   :widths: 30 14 18 18 20

   * - Entry
     - Runs ``render()``
     - Asks the access rule
     - Runs the guard steps
     - Asked with
   * - Full page GET
     - Yes
     - Yes
     - Before the page is read
     - The request
   * - Zone GET on the page's own URL
     - Yes
     - Yes
     - Before the page is read
     - The request
   * - Action POST, for the origin page and the page that owns the action
     - No
     - Yes
     - Before the handler
     - A visit of the origin
   * - Form re-render and origin zone morph
     - No
     - Yes
     - Before the zone renders
     - A visit of the origin
   * - Wizard step morph into the next step
     - No
     - Yes
     - Before the zone renders
     - A visit of the step URL
   * - Out-of-band foreign morph
     - No
     - Yes
     - Before the zone renders
     - A visit of the named URL
   * - ``Patches.morph_url``
     - No
     - Yes
     - Before the zones render
     - A visit of the URL it names
   * - Boundary reload
     - No
     - Yes
     - Before the token opens
     - A visit of the page URL

Every row asks one function, ``Page.admits`` in ``next.pages.access``.
It refuses a broken ``page.py`` chain, asks the declared access rule, runs the guard steps, the ``@context(..., guard=True)`` callables, each with the callables it reads and no other, and loads the ``DObject`` rows of the other callables without their bodies.
A guard step that returns a response, a redirect, a 403, or a 401 alike, answers the request with it, and the guard steps after it do not run.
A page that admitted a request keeps a grant on ``request.next``, held by ``next.pages.grants`` for the page, its URL kwargs, and the user, so a second ask of the same request asks nothing again.
The grant holds what each guard step returned and the rows a visit loaded, and a context render that follows takes those values in place of a second call, the view after its guard steps and the re-render of an invalid submission alike.
A form dispatch drops the values right before its handler runs and keeps the verdict, so a zone morph or a re-render after the handler calls every callable again and shows what the handler wrote, while the page is not asked for its admission again.
A guard step that refuses on that later render, such as one whose row the handler deleted, answers as it does on a visit.
No render runs a callable of the section over an intercepting page, so where that section passes a check down the render context of the page first asks what its admission asks, the section included, and takes the answers in place of a second call.

The GET rows run the routed view, so a ``render`` function runs with its arguments resolved and a response it returns short-circuits everything after it.
The view asks the rule and runs the guard steps before it reads the page and before the blocks of the request open, so the order is the rule, the guard steps, then the body on every row, and a refusal opens no transaction.
A zone GET resolves the body first and only then reads the partial intent, which is why a zone named on a page whose body comes from ``render()`` is answered with a 400 rather than rendered.

No other row runs the routed view of the page, and none of them calls ``render()``.
They compose the markup from ``composed_template_for``, the compiled static body plus its layout chain, so a refusal written inside ``render()`` holds on a visit of the page alone.
``manage.py check`` reports such a ``render()`` on a page that hosts a form action or a zone and declares no guard step as :checkcode:`next.pages.E060`, whatever access rule the page declares and whatever rows its admission loads, since neither refuses a visitor the ``render()`` refuses.

The refusal each row sends differs, deliberately.
An action POST answers what a visit of the origin answers, the login redirect of the rule, a response a guard step returned, a 403, or the 404 of a missing row.
A redirect among them reaches the client runtime as a ``visit`` marked ``refused``, see :doc:`action-dispatch`, and a client without the runtime as the redirect itself.
Only a raised ``PermissionDenied`` sends ``form_access_denied``, so a 403 response a guard step returns answers the POST without the signal.
The wizard row asks the page of the next step before it renders the zone of that step, and a refusal falls back to the plain step redirect the runtime-free path already sends, carrying the partial ``Vary`` set.
``Patches.morph_zone``, ``Patches.morph(zone=..., page=...)``, and ``Patches.morph_url`` raise ``ForeignPageNotAuthorizedError`` with the status of the refusal, because they are public API a handler can call with any posted origin behind it.
The error is a ``PermissionDenied``, so a handler that lets it propagate answers 403.
A boundary reload answers the refusal privately, a response as it is and any 403 carrying ``X-Next-Reload: refused``.

The foreign morph names the page in the call rather than in the POST.
A foreign page whose module declares ``render()`` has no template source for its zones, so the morph raises ``DynamicForeignPageError`` without running it.

Every row but the GET rows asks with the same kind of request.
It builds that request with ``next.pages.visits.visit_request``, a new request of the same class for a GET of the URL under admission, the posted origin on an action POST and an origin zone morph, the next step's URL on a wizard advance, the named URL on a foreign morph that was given one, the URL a ``morph_url`` names, and the page URL as sent on a boundary reload.
A guard step keyed on identity, on ``request.GET``, on ``request.method``, or on a canonical-URL comparison therefore answers the same on every row as it does on a visit.
The one gap is a foreign morph whose caller named the page by file path, which carries no URL of that page and presents the posted origin, see :doc:`/content/topics/pages`.
A render that follows an action runs on a visit of the same kind, so its context callables read the request its guard steps read, see :ref:`topics-forms-validation-rerender-visit`.

The head is rendered on the rows that compose the whole document, the full page GET and the form re-render, so a ``@page.metadata`` callable runs on those rows and on no zone row.
``Patches.meta`` is the one caller outside the head, and it runs the inherited callables of the origin chain only after the origin page has admitted the request.

The rows also differ in which ``@context`` callables run.
The form re-render builds the context of the whole page, so every callable runs.
The zone GET, the origin zone morph, the wizard step morph, and the foreign morph render zones alone and pass the keys those zones read, so a callable they do not need is skipped before its dependencies resolve, see :ref:`topics-context-zone-render`.

What is cached between requests
-------------------------------

Every stage above keeps a structure that outlives the response it served, and each of those structures carries the key that invalidates it.

Route index.
   The resolver holds a static route map and a segment trie built from the concatenated CSRF, route table, form-action, page, and SEO pattern list, versioned by a token built from the router, form-action, and SEO route versions.
   See :doc:`url-router` for the index layout and for what a reload does to it.

Page modules.
   An executed ``page.py`` is memoised by the nanosecond mtime of its file, so the pattern build, the loader probe, and the view share one module object instead of executing the file again.
   See :doc:`page-discovery` for the render path that reads the memo.

Layout compositions.
   A page keeps the composed template string, the compiled ``Template`` built from it, and, for a page whose body comes from ``render()``, the layout skeleton whose body slot is filled per request.
   Each entry is keyed by the page path and carries an mtime snapshot of the sources and the directories the composition read.
   See :doc:`page-discovery` for that snapshot and the staleness check around it.

Dependency introspection.
   The signature and the type hints of a callable are read once per process rather than once per call.

Injection plans.
   The plan the resolver replays for a callable is compiled once and stamped with the providers version it was built against, so only a change to the provider list recompiles it.
   See :doc:`di-resolver` for both memos and the bounds they are held under.

Component lookup.
   The component registry holds an ordered list with a name index and a version drawn from the process-wide ``SERIALS`` source, the visibility resolver derives its scope index from that version, and the one loader in ``next.components.modules`` keeps each loaded ``component.py`` per file path.

Compiled component templates.
   A component template is parsed once and kept under the files that define the component, revalidated against the mtime of the file the body was read from.
   See :doc:`component-pipeline` for the loader and the visibility resolver.

Asset plans.
   Asset discovery remembers, per page path and per component, what the filesystem walk found, together with the generations of the registries that decide which filenames count as an asset.
   See :doc:`asset-pipeline` for the contents of a plan and for what invalidates it.

The caches hold structures and compilations, never a rendered answer.
Every request still runs each ``@context`` function in order, resolves the parameters the compiled plan left as runtime candidates, renders the body and the layout chain against a freshly assembled scope, and fills an ``AssetCollector`` created for that request alone.
The dependency cache lives for a single page render, shared by its ``render()``, ``@context``, and metadata callables.
The form dispatch path shares one such cache across the stages of a single POST, and each render after the action starts another.

An edit to a source file reaches the next request rather than the next restart.
The module memo compares mtimes on every load, the versions behind the route index, the component registry, and the asset plans are compared on every read, and under ``DEBUG`` the composition, component-template, and asset-plan caches re-stat their sources before a hit counts.

Extension points
----------------

- Add an entry to ``MIDDLEWARE`` to intercept the request before next.dj sees it.
- Register a participant with ``next.lifecycle.register_participant`` to take part in the page request itself, see :doc:`/content/topics/extending`.
- Subscribe to ``page_rendered`` to observe render duration, asset counts, and the context keys of each response.
- Subclass ``AssetBackend`` to change how the collector renders.
- Subclass ``PageBackend`` to feed the resolver from a different source.

See also
--------

.. seealso::

   :doc:`page-discovery` for how the page is resolved.
   :doc:`url-router` for the URL dispatcher.
   :doc:`action-dispatch` for the form submission path.
   :doc:`boundary-pipeline` for deferred boundaries and their streams.
   :doc:`router-pipeline` for the client router navigation.
   :doc:`/content/topics/file-router` for the URL semantics.
