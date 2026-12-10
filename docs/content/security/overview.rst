.. _security-overview:

Security overview
=================

next.dj relies on Django's middleware stack and template engine for the bulk of its security guarantees.
This page lists the Django mechanisms that apply unchanged and the framework specific surfaces that need extra attention.

.. contents::
   :local:
   :depth: 2

Django guarantees used unchanged
--------------------------------

The framework does not bypass any standard :doc:`Django middleware <django:topics/http/middleware>`.

- CSRF tokens flow through the standard :doc:`CsrfViewMiddleware <django:ref/csrf>`.
- Session management uses the standard :doc:`SessionMiddleware <django:topics/http/sessions>`, and the wizard is the one subsystem that writes into the session, see :doc:`sessions-and-auth`.
- Authentication uses ``AuthenticationMiddleware`` and the standard :doc:`auth backends <django:topics/auth/index>`.
- Authentication, password hashing, and signed cookies remain unchanged, and the one addition to authorization is ``ObjectPermissionBackend``, see :doc:`/content/topics/permissions`.
- Django template engine :doc:`auto escaping <django:ref/templates/language>` is active for every page and component template.

A standard ``MIDDLEWARE`` block in ``settings.py`` inherits the middleware half of that baseline.
The rest does not travel through middleware at all, template auto escaping being the largest part.
A middleware list can also hold every entry in the wrong order, which is the classic way a standard block still leaves a gap.
Follow the ordering Django's :doc:`middleware reference <django:ref/middleware>` prescribes and confirm the result with ``manage.py check --deploy``.

Framework specific surfaces
---------------------------

The framework adds six surfaces that warrant attention.

File router input.
   Captured URL parameters and query values reach Python through the dependency resolver.
   Treat them as untrusted, see :doc:`di-and-untrusted-input`.

Form dispatch path.
   ``/_next/form/<uid>/`` is the dispatch endpoint for every action.
   See :doc:`csrf-and-forms` for the CSRF flow.

Co-located assets.
   Component and page level CSS and JS ship through the asset collector.
   See :doc:`assets` for origins, hashes, and integrity.

Partial rendering endpoints.
   Zone GET requests and the SSE stream answer partial clients.
   See :doc:`/content/topics/partial-rendering/sse` for the streaming surface and `Access control`_ for the guard model of both.

Realtime socket.
   The WebSocket serves topic streams, upstream events, and, for actions that opt in, tunneled form requests.
   See `The WebSocket tunnel`_ and :doc:`/content/topics/realtime`.

Client router navigations.
   A page URL also answers navigation envelopes, and the browser keeps layouts and snapshots between requests.
   See `The client router`_.

Common threats
--------------

CSRF.
   Django middleware plus the framework ``{% form %}`` tag covers the standard form path.
   Manual ``<form>`` elements need explicit ``{% csrf_token %}``.

XSS.
   Django template auto escaping prevents most cases.
   Context functions that return ``mark_safe`` strings or HTML strings bypass escaping.
   Apply ``mark_safe`` only to values you fully control, and never to untrusted input as covered in :doc:`di-and-untrusted-input`.
   The framework escapes ``<``, ``>``, ``&``, U+2028, and U+2029 in the inline init payload, so a serialised value that contains ``</script>`` cannot break out of the tag.
   The HTML carried by ``morph``, ``replace``, ``inner``, and ``append`` patches is inserted unescaped, so untrusted text must be escaped before it enters a patch, see :doc:`/content/ref/partial`.
   The remaining risk is that serialised values appear in the page source, so never mark a secret ``serialize=True``, see :doc:`assets`.

SQL injection.
   The :doc:`Django ORM <django:topics/db/queries>` uses parameterised queries.
   Raw SQL inside a custom provider must use ``params``.
   See :doc:`di-and-untrusted-input` for the custom-provider validation pattern.

Mass assignment.
   Whitelist editable fields on ``ModelForm``, see :doc:`di-and-untrusted-input` for the rule.

File uploads.
   An upload writes attacker-supplied bytes that the server keeps and later hands to another visitor.
   The dispatch passes ``request.FILES`` into the form and adds no size check, no content sniff, and no filename rewrite of its own, so every limit is Django field validation plus project code.
   Cap the request, validate the bytes rather than the declared media type, generate the stored name on the server, and serve user media from a separate origin as an attachment.
   An accepted SVG is the sharpest edge, because the browser runs script inside it.
   See :doc:`file-uploads`.

Origin spoofing.
   The only page identity a form submission carries is the ``_next_form_origin`` URL path, which a path-only rule checks before the dispatcher resolves it through the URLconf, see :doc:`csrf-and-forms`.
   A POST without the field, or with a value that does not resolve, raises :exc:`~django.core.exceptions.BadRequest` before any access check, guard, or handler runs, which the project :data:`~django.conf.urls.handler400` answers with HTTP 400.
   Before any handler runs, the dispatcher asks the page the origin names for its admission, its declared rule and its guard steps, and a denial raised as ``PermissionDenied`` emits ``form_access_denied`` with ``layer="page"``, while a response a guard step returns answers without it.
   The page that owns the action is asked too, so an action of a ``page.py`` that runs a guard step is refused with HTTP 403 for an origin outside the directory of that page, a route with no page included, and an origin below it meets those guard steps before the handler.
   Substituting a public origin therefore lifts neither the declared rules nor the guard steps of the owner page.
   A ``render()`` is no part of that answer, since it runs only when its own page is visited, and ``manage.py check`` reports one that refuses on a page with an action or a zone and no guard step with :checkcode:`next.pages.E050`, whatever access rule the page declares, see `Access control`_, :doc:`/content/topics/pages` and :doc:`/content/topics/forms/validation-rerender`.

Caching and content negotiation.
   A full page response and a partial response can answer the same URL with different bodies, so the framework declares what it negotiated on.
   Every page the routed view renders carries ``Vary: X-Next-Request, X-Next-Zone, X-Next-Merge, X-Next-Version, X-Next-Boundary, X-Next-Navigate, X-Next-Layouts, X-Next-Prefetch``, stamped by ``set_partial_vary``, and the partial responses and navigation envelopes carry the same set.
   A shared cache keyed on the URL alone must honour ``Vary`` or it can store a patch envelope under the URL and hand it to a plain browser visit.
   A ``render`` function that returns its own response short-circuits before the stamp, so a page that answers that way and is cached publicly sets the header itself.
   A page gated by a login, a permission, or a guard step is always sent private, whatever ``cache`` it declares, and :checkcode:`next.pages.E059` reports a shared one.

Open redirect.
   ``HttpResponseRedirect`` accepts any URL.
   Validate destinations with ``django.utils.http.url_has_allowed_host_and_scheme`` before passing user input into a redirect target.
   A routing check is not enough, because a protocol-relative value such as ``//evil.com`` can resolve against a wildcard route and still leave the site.
   See :doc:`di-and-untrusted-input` for the worked pattern.
   The partial ``redirect(href, external=True)`` patch is the same escape hatch on the client side, see `Server-authored redirects`_.

Object-level authorization.
   A lookup keyed only on a URL value loads whatever row matches, regardless of who owns it.
   The ModelForm ``Meta.instance_from_url`` lookup reads through ``visible_to(scope)`` and refuses to run without a ``visible_to`` on the model manager and a registered ``scope``, which :checkcode:`next.forms.E026` reports.
   See :doc:`/content/topics/forms/modelforms` for the ownership-scoped pattern and :doc:`di-and-untrusted-input` for the posted origin path that feeds the lookup.

Server-authored redirects
-------------------------

A partial response can drive a full client navigation with the ``visit`` verb.
The default ``redirect(href)`` admits a path the origin rule accepts and tests any other href with :func:`django.utils.http.url_has_allowed_host_and_scheme` against the host and scheme of the request in flight, so it cannot leave the site and raises ``CrossSiteHrefError`` when it would.
The origin rule comes first so a same-site path longer than Django's 2048-character URL cap still passes, up to the 16384-character origin cap.
The ``external=True`` flag promotes the navigation to a full visit and bypasses that same-host check, which is what an OAuth or a payment-gateway handoff needs.

The flag trusts the caller to author the href.
Pass only a server-controlled destination through it, never a value derived from URL, query, or form input.
A user-supplied href behind ``external=True`` turns the page into an open redirect, the same risk Django guards against in :doc:`its login next-page handling <django:topics/auth/default>`.
The rule mirrors the plain ``HttpResponseRedirect`` case above.
A visit only takes an ``http`` or ``https`` URL or a relative path, so ``redirect(external=True)`` raises ``UnsafeHrefError`` for a ``javascript:`` or ``data:`` href and for one that parses as no URL, such as ``https://[::1``, and the client drops one a response carries.
A redirect response with such a ``Location`` raises it too wherever the framework packs it into a visit, on a form action and on a navigation whose redirect clears the router or rotates the CSRF token, answered as a 400 like Django's own ``DisallowedRedirect``, logged on ``django.security.UnsafeHrefError``.
Validate or whitelist any destination that traces back to a request value before it reaches the patch.

Access control
--------------

Every form action answers at ``/_next/form/<uid>/``, an endpoint any visitor can POST to.
An action declared in a page tree answers to the access its page and the ``page.py`` files above it declare, and a forged origin lifts none of it.
An action nothing guards, declared under no requirement, with no ``Meta`` guard, and without the default login, runs for anonymous visitors, which :checkcode:`next.forms.W018` reports in a project that declares access.
:doc:`actions` states the rule in full.

Enforce access at one of these layers.

- Declare ``page.login_required()`` or ``page.permission_required()`` in a ``page.py`` for one page, or with ``inherit=True`` for a section, which also bind its actions and its zones, see :ref:`topics-access`.
- Declare ``Meta.login_required`` and ``Meta.permission_required`` on the form class, or the same keywords on ``@action``, for a static guard checked before any application code, with a permission registered in ``permissions.py`` checked on the bound row once the form binds, see :ref:`topics-forms-actions-guards`.
- Override ``check_permissions`` or ``has_object_permission`` on the form class for a per-request decision against the database, the tenant, or the loaded row, see :ref:`topics-forms-actions-dynamic-guards`.
- Check ``request.user.is_authenticated`` and ownership inside ``on_valid`` before ``self.save()``.
- Declare a guard step, a ``@context(..., guard=True)`` callable or one that takes a ``DObject`` row, in the ``page.py`` that carries the form, which a visit, the dispatcher, a zone morph, and a boundary reload run before any handler or component, so one check covers the visit, every action posted from that page, and every reload of its boundaries, see :doc:`/content/topics/pages`.
  A check written inside ``render()`` guards a visit of the page alone, since no other entry runs it.
- Apply a project-wide login requirement through ``NEXT_FRAMEWORK["LOGIN_REQUIRED"]`` or Django's ``LoginRequiredMiddleware``, see :doc:`/content/howto/require-login-on-pages`.
- Enforce a policy in a custom form action backend that wraps every dispatch.

An action that mutates data and an action that loads an instance through ``instance_from_url`` both need this guard.
The :ref:`howto-enforce-object-level-permissions` recipe shows the owner-only edit on a ``ModelForm``.

Rate limiting.
   The ``/_next/form/<uid>/`` endpoint ships no built-in throttling, so a guarded action still answers as many requests as a client sends.
   A custom ``FormActionBackend`` that wraps every dispatch is the documented extension point for rate limiting, see the ``FORM_ACTION_BACKENDS`` example in :doc:`/content/deployment/settings`.

A zone GET carries no endpoint of its own.
It travels the page's own URL through the same routed view, so the page's access rule, its middleware, and its ``render`` function all apply exactly as they do on a full visit, and a page that is closed to a visitor stays closed for every zone inside it.
A zone inside a ``{% has_perm %}`` block of the page, or in the body of a component that decides what it shows, is refused to every partial request as an unknown zone, so the decision about a permission lives inside the zone, see :ref:`topics-permissions-zones`.

An SSE stream is a response the project returns from one of its own pages, not an endpoint the framework adds.
The authorization of that page is therefore the first gate on the stream.
Row-level access that a topic callback does not express belongs in that guarded page.

An importable ``authorize(user, topic)`` callback on ``TopicStream`` keeps protecting the stream after the page guard ran, over SSE and WebSocket alike.
Each connection rechecks its session and calls the callback at most once per heartbeat interval, so a revocation is noticed within about two heartbeat intervals plus the callback's latency.
A topic denial ends an SSE stream with a terminal ``next-end`` frame, while a revoked session ends it without one so the reconnect meets the page guard again.
A denied socket closes with ``4401`` for a session problem or ``4403`` for a topic denial.

Presence puts what a visitor shows into the stream of everyone else.
With ``presence=True`` the stream stores and sends a number only, and no data about people leaves the server.
With an ``identify`` callable every subscriber of the topic that identifies its own members receives the whole mapping it returns for every attendee, in the ``members`` list of the ``next:presence`` event, so ``identify`` is the privacy boundary.
The server cuts ``members`` from the event for a stream with ``presence=True`` or without presence, over SSE and WebSocket alike.

Return only public fields such as a display name or a handle, and never an e-mail address, a primary key, or a permission.
Only those who may open the stream see the attendance, because the event passes the page guard and the ``authorize`` callback like any message.
The mapping is capped at ``REALTIME['PRESENCE']['MEMBER_BYTES']`` bytes and the list at ``REALTIME['PRESENCE']['SIZE']`` members.
Over WebSocket the ticket carries the dotted path of ``identify`` and the socket calls it with the session user of the handshake, never with a value from the client.

WebSocket negotiation issues a short-lived session-bound ticket through that guarded page.
The ticket is sent in the first socket frame, never in the URL, and carries the stream's topics, transform, and authorizer reference.
A ticket is signed from ``SECRET_KEY`` and stays reusable until ``REALTIME['TICKET_MAX_AGE']``, see :doc:`/content/ref/realtime`.
If the stream cannot be represented by stable importable callbacks, negotiation falls back to SSE.
The default binding needs a server-side session engine, and :checkcode:`next.realtime.W002` reports the signed-cookie engine, see :ref:`topics-realtime-signed-cookie`.

``SignedCookieBinding`` serves the signed-cookie engine, keeps an open socket running after logout, and :checkcode:`next.realtime.W006` reports it next to a server-side engine.
A handler sees an opaque ``subject`` digest of the identity and never the session key or another credential.
Under the default binding the socket loads its session from the cookie and reads it without writing, so rotating ``SECRET_KEY`` with ``SECRET_KEY_FALLBACKS`` does not log an open socket out.
The WebSocket Origin check follows Django's CSRF rule, so the Origin has to name the validated ``Host`` or match ``CSRF_TRUSTED_ORIGINS``, and a connection with no Origin is refused, see :doc:`/content/deployment/wsgi-asgi`.
The SSE GET carries no Origin check, so SSE access rests on the page guard, ``authorize=``, and SameSite cookies.

The ticket introspection endpoint for gateways outside Python is off until a URLconf includes it.
It accepts only a POST with the ``REALTIME['GATEWAY_TOKEN']`` bearer and compares the token in constant time.
A malformed body answers ``400`` after the bearer check, and a wrong caller or an invalid ticket gets the same single ``403`` body.
See :doc:`/content/howto/stream-over-websockets`.

Published topic operations must not carry rendered HTML.
Publish a ``refresh`` and let each subscriber's guarded HTTP request render the response for that user.

Every zone morph enforces page-level access on its own.
A ``morph(zone=..., page=...)`` onto a foreign page asks that page for its admission, its access rule and its guard steps, and raises ``ForeignPageNotAuthorizedError`` on a refusal or ``DynamicForeignPageError`` for a page whose body comes from ``render()``, see :doc:`/content/topics/partial-rendering/reference`.
A ``morph(zone=...)`` without ``page=`` renders the posted origin page and asks it the same way, raising ``ForeignPageNotAuthorizedError`` when that page refuses the requester.
A ``morph_url(href, ...)`` takes only a same-site ``href`` and asks the page it routes to against a GET visit of that URL, so a guard step reading the query answers for the query the zones render with.

.. _security-boundary-tokens:

Boundary tokens
~~~~~~~~~~~~~~~

A client-trip component boundary reloads through the page URL with a signed token, and every reload asks the access rule of the page, its guard steps, the access rule of the component, and the recorded ``{% has_perm %}`` permissions again for the current user.
The token names the component, its props, the URL, and the permissions of the call site, and a reload renders only that component.
It is bound by default, ``"auto"``, to the user ``AuthenticationMiddleware`` put on the request, so a token minted for a signed-in user opens the boundary for that user alone, and a logout or a password change revokes it.
Every anonymous visitor proves one subject, so a shell minted for anonymous visitors stays shareable, and a component whose props name an object of an anonymous session, such as a cart or a draft, declares ``tokens={"binding": "session"}`` so the token opens that object for its own session alone.
``DEFER["TOKENS"]["OPTIONS"]["BINDING"]`` set to ``"none"`` binds nobody, and within ``MAX_AGE`` any client that holds such a token replays it and reads what its own account may see of that boundary, which :checkcode:`next.defer.W014` reports in a project running ``AuthenticationMiddleware``.
A token lives ``MAX_AGE`` seconds, ten minutes by default, and ``EPOCH`` revokes every token issued before it.
The props travel in the token signed and readable, so keep a secret out of a prop of a client-trip component, or set ``SEAL`` to ``EncryptedSeal``, which hides them.
The props are a snapshot of the call when the page rendered, and a reload never renders the page template, so a ``{% if %}`` or a ``{% for %}`` around the call holds only when the token is minted.
A visitor who loses that access keeps loading the boundary with the token in the page until it expires after ``MAX_AGE``, which :checkcode:`next.defer.W004` reports.
The visibility of a client-trip boundary is therefore an access rule of its component, with ``obj=`` naming the prop for the right to one object, the access rule of the page, or a page callable declared ``@context(..., guard=True)``, since a reload checks all three again and never runs the ``render()`` of the page.
Both seals use ``SECRET_KEY`` and ``SECRET_KEY_FALLBACKS``, and the token is refused before any key is tried when it outgrows ``MAX_BYTES``.

A guard in the context of a page that has a ``loading.djx`` runs before the first byte only when its callable is declared ``@context(..., guard=True)``, or has a parameter whose provider answers a status by contract.
Every other callable under a ``loading.djx`` is deferred, so a status it raises reaches the visitor as an error UI under ``200``, and a reload of a client-trip boundary does not run it again.
Mark each access check of such a page ``guard=True``, and :checkcode:`next.pages.W031` reports one that is not.
See :doc:`/content/topics/boundaries/loading` for the rule and :doc:`/content/topics/boundaries/errors` for what the visitor sees.

A token that is expired, minted under another version of the claims, or whose claims the storage lost or could not answer for answers ``409`` with ``X-Next-Reload: token_expired``, which reloads the page once.
Any other refusal of a token answers one empty ``403`` that names a reason only under ``DEBUG``, and every refusal sends ``boundary_token_rejected``.
No setting limits the rate of reloads, so a project that must cap them does so at the proxy by the ``X-Next-Boundary`` header, see :doc:`/content/deployment/boundaries`.

What a custom backend must preserve
-----------------------------------

Replacing a backend replaces the code that enforces a guarantee, so each family carries an obligation the bundled implementation meets for you.

- A ``FormActionBackend`` whose ``dispatch`` drives the pipeline by hand rather than delegating to ``FormActionDispatch.dispatch`` asks no page admission and runs no ``ActionGuard`` check, so the page declarations, ``Meta.login_required``, and ``Meta.permission_required`` stop applying to every action it serves, and ``check_permissions`` and ``has_object_permission`` stop running with them.
- The same hand-rolled ``dispatch`` also skips the admission of the resolved origin page, so the guard steps of a page stop covering the submissions that backend serves.
- A ``FormWizardBackend`` keeps each draft reachable only by the requester that wrote it, which both bundled backends get by keying on the session, so a store keyed on anything a client supplies hands one visitor another's partially entered data.
- An ``AssetBackend`` that overrides a tag renderer takes on the URL escaping, because the finished tag is spliced past the template engine and the bundled renderers escape ``str(url)`` through :func:`html.escape`, see :doc:`assets`.
- A page backend that contributes patterns of its own sends requests to views the file router never built, so those views carry no page guard of the framework's and their authorization lives in the view itself or in middleware.
- A partial protocol backend serialises the envelope a page already produced, so it inherits the access decisions above and adds one of its own only when it reads values the shaper did not put there.
- A port implementation rebound in ``AppConfig.ready`` replaces framework code rather than wrapping it, so it owns every check the shipped implementation ran, see :doc:`/content/ref/ports`.
- A ``ResponseShaper`` named under a form backend's ``OPTIONS["SHAPER"]`` replaces ``FormShaper`` rather than wrapping it, so it owns the foreign-page authorization of the patch envelopes it builds, while the pipeline still runs both permission layers before it asks the shaper to validate.

The client router
-----------------

A navigation runs the page view a document request runs, so the access rules, the guard steps, and the ``render()`` of the page answer it unchanged, and a redirect or a denial they answer with is sent ``private, no-store``.
The router adds the guarantees below, each enforced on the server, see :doc:`/content/topics/router/sessions`.

- A navigation whose ``Sec-Fetch-Site`` names anything but ``same-origin`` is refused ``403`` with an empty body before any render.
- Every navigation answer, an envelope, a streamed navigation, and each empty refusal, is sent ``Cache-Control: private, no-store``, and the browser keeps its snapshots in tab memory alone, never in the HTTP cache.
- ``X-Next-Layouts`` is parsed against a strict grammar and ignored past 32 entries or 1 KB, and it only decides how much of the render of the request in flight the answer carries.
- The slot and zone markers carry an id minted per response, so page content cannot pose as a marker.
- A login, a logout, and a session whose key changed during the request set ``X-Next-Router: clear`` on the response, a form action response included.
  A navigation answered under it morphs the whole body rather than keep chrome rendered for the old session, and the router drops every snapshot and every prefetched answer it holds once it reads the directive.
  ``router_clear(request)`` sets the same directive for a change the session does not show.
- A redirect a navigation meets after such a change, or after a CSRF rotation, is answered with a ``visit`` envelope that carries the cookies and the directive, so the change reaches a fresh document instead of a redirect the fetch follows unseen.
- Every partial request other than a ``GET`` drops the snapshots and the prefetched answers before it leaves.
- An inline script in navigated HTML runs only when its ``nonce`` is the CSP nonce of the response.
- ``X-Next-Origin`` is read only as a same-site path, and any other value is ignored.
- A path that opens with ``//`` is answered with a hard load of the single-slash path, and the router follows no answer to another origin.

A prefetch runs the context callables of the page, and a full one, sent at the press of a link, runs its deferred jobs too, which a job that started keeps doing when the visitor leaves.
``ROUTER["PRESS"] = "off"`` keeps every press at the shell depth, and ``data-next-press="off"`` does the same for the links inside one element.
An answer may be shown to the visitor with no further request, so code that acts on a visit declares ``page.router(prefetch=False)``, see :ref:`topics-router-prefetch-visits`.
Under the default ``ROUTER["SCOPE"]`` of ``"pages"`` the router fetches and prefetches only the URLs a page answers, so a hover or a click never sends a request to a plain Django view with an effect on ``GET``, see :ref:`topics-router-scope`.
A route the route table cannot carry exactly loads as a document rather than through the router, and :checkcode:`next.router.W007` names the pages that lose the router that way.
The one gap is a converter of its own whose ``to_python()`` rejects a value its pattern matched, since Django then passes the path on to a later route the table does not consult.
Under ``"all"`` such a view runs from a hover prefetch and twice from a click, so its link carries ``data-next-router="off"`` or its prefix goes into ``ROUTER["EXCLUDE"]``, and :checkcode:`next.router.W006` names the prefixes.
The route table the router fetches lists the shape of each page route the visitor may open and of each route in front of one, served under a digest of that table and ``private`` unless every row shows to everyone, see :ref:`topics-router-visitor-table`.
A page a visitor may not open stays out of their table, so a stranger learns no route of a page behind a login or a permission.
``ROUTER["SPECULATION"]`` lets the browser prefetch every same-origin link the router does not own, which often includes a sign-out or a download link marked ``data-next-router="off"``.
A page or an endpoint that changes state on a ``GET`` declares ``page.router(prefetch=False)`` or carries ``data-next-prefetch="off"`` on its links, see :doc:`/content/topics/router/prefetch`.

A ``NavigationCut`` or ``ChromeDigest`` named in ``ROUTER`` sees the rendered page and decides only what the answer carries of it.
The view applies the session rule after the cut, so a response that clears the router keeps no layout whatever a replacement cut returns.

Production hardening
--------------------

Every production setting the framework cares about is a stock Django one, and ``uv run python manage.py check --deploy`` reports each one that is unset or unsafe, so run it and resolve every warning against Django's :doc:`deployment checklist <django:howto/deployment/checklist>`.
The one entry worth naming here is ``CSRF_TRUSTED_ORIGINS``, because the form dispatch path posts to ``/_next/form/<uid>/`` and a submission from another origin fails the middleware check without it, see :doc:`csrf-and-forms`.

The WebSocket tunnel
--------------------

A form action that declares ``transport="any"`` can be posted through an open WebSocket, see :ref:`topics-forms-actions-transport` and :doc:`/content/topics/realtime`.
The tunnel adds no second authorization model.
Each frame becomes an ordinary ASGI request to the same Django application, so the middleware stack, CSRF check, sessions, authentication, and the action's guards run as they do for HTTP.
An action that did not opt in answers ``421`` before its guards run, and the tunnel only reaches the form dispatch endpoint.

The request takes its cookies, host, origin, and proxy headers from the WebSocket handshake, and the page cannot replace them.
Cookies are frozen at the handshake, so a rotated session or CSRF token makes the reply ``stale`` and the client repeats the post over HTTP.
Every tunneled request runs the access recheck of the stream first, so a revoked session or grant closes the socket with ``4401`` or ``4403`` within one heartbeat.

A WebSocket cannot set a cookie, so the tunnel never applies one.
A reply that sets a cookie becomes the ``http_only`` refusal after the action has run, and ``cycle_key()`` and ``flush()`` raise ``SessionRotationError`` so ``login()`` and ``logout()`` leave the stored session intact.
Login, logout, and every action that sets its own cookie therefore keep the default ``transport="http"``.
:checkcode:`next.forms.W014` reports the cookie message storage that turns a success message into ``http_only``.

The framework limits each connection and caps no number of open streams per user, address, or process.
The proxy and the Redis ``maxclients`` and pool limits own that cap, see :ref:`deployment-capacity`.
One bucket serves every frame after ``sub``, and three refusals in a row close the socket with ``4429``, so the close slows a flood down rather than banning the client.
Upstream events, tunneled requests, and reply bodies carry their own concurrency, time, and size limits, see :doc:`/content/ref/realtime`.
Upstream events stay inside the topics of the ticket and the access recheck.
A handler treats ``data`` as untrusted input.

System checks
-------------

The framework system checks cover configuration mistakes that affect security.

- :checkcode:`next.forms.E001` reports two actions registered under the same name from different handlers.
- :checkcode:`next.forms.E003` reports a form action backend that does not subclass ``FormActionBackend``.
- :checkcode:`next.forms.E004` reports one shared action name declared by two different modules, where a lookup by bare name resolves to whichever module imported first.
- :checkcode:`next.forms.W008` reports an action that declares ``permission_required`` while ``django.contrib.auth`` is out of ``INSTALLED_APPS``, so the guard described under `Access control`_ cannot resolve users or permissions.
- :checkcode:`next.forms.W009` reports an action that declares ``Meta.success_message`` while the messages framework is not fully installed, which makes the submission raise ``MessageFailure``.
- :checkcode:`next.forms.W014` reports an action that opts in to the WebSocket tunnel while messages are stored in a cookie.
- :checkcode:`next.realtime.W005` reports an explicit ``WebSocketApp`` origin that ``CSRF_TRUSTED_ORIGINS`` does not cover, whose tunneled posts fail the CSRF check.
- :checkcode:`next.defer.W014` reports a project running ``AuthenticationMiddleware`` whose ``BINDING`` mints boundary tokens bound to nobody.
- :checkcode:`next.permissions.E001`, :checkcode:`next.permissions.E002`, :checkcode:`next.deps.E007`, :checkcode:`next.pages.E040`, :checkcode:`next.pages.E041`, :checkcode:`next.forms.E021`, :checkcode:`next.forms.E022`, :checkcode:`next.permissions.W001`, :checkcode:`next.permissions.W002`, :checkcode:`next.permissions.W003`, :checkcode:`next.forms.W018`, :checkcode:`next.forms.W019`, and :checkcode:`next.pages.E050` report access declarations that guard nothing, name no permission, or contradict the login default, and a ``render()`` that refuses where no guard step does, see :ref:`ref-system-checks`.

Run them with ``uv run python manage.py check``.

See also
--------

.. seealso::

   :doc:`csrf-and-forms` for the form pipeline.
   :doc:`/content/topics/realtime` for upstream events and form actions over WebSocket.
   :doc:`sessions-and-auth` for the session and the authenticated user.
   :doc:`assets` for the asset pipeline.
   :doc:`di-and-untrusted-input` for the dependency surface.
   :doc:`file-uploads` for user-supplied files and the media origin.
   :doc:`/content/topics/assets/js-context` for runtime script options that interact with CSP.
   :doc:`/content/deployment/checklist` for the full pre-deploy review.
   :doc:`reporting` for vulnerability disclosure.
