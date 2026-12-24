.. _security-overview:

Security overview
=================

next.dj relies on Django's middleware stack and template engine for the bulk of its security guarantees.
This page lists the Django mechanisms that apply unchanged and the framework specific surfaces that need extra attention.

.. contents::
   :local:
   :depth: 2

.. _security-overview-defaults:

Defaults at a glance
--------------------

A project that sets nothing gets the defaults below.
Each row names what the default leaves open and what reports it.
:doc:`/content/deployment/checklist` lists the values a production project reviews.

.. list-table::
   :header-rows: 1
   :widths: 26 16 34 24

   * - Setting
     - Default
     - What it leaves open
     - Reported by
   * - ``NEXT_FRAMEWORK["LOGIN_REQUIRED"]``
     - ``False``
     - A page or a page-tree action that no declaration covers answers every visitor.
     - ``manage.py permissions`` lists the rule of each entry, see `Auditing access`_.
   * - Access of a page-tree action
     - Open
     - An action with no page, ``Meta``, or login guard runs for anonymous visitors.
     - :checkcode:`next.forms.W018`, silent until the project declares access somewhere.
   * - Access of an action outside every page tree
     - Refused with 403
     - Nothing until the form states its access.
     - :checkcode:`next.forms.W019`
   * - ``DEFER["TOKENS"]["OPTIONS"]["SEAL"]``
     - ``"next.defer.SignedSeal"``
     - The props of a client-trip boundary travel signed but readable in the page.
     - No check, ``EncryptedSeal`` hides them, see `Boundary tokens`_.
   * - ``DEFER["TOKENS"]["OPTIONS"]["BINDING"]``
     - ``"auto"``
     - A token opens its boundary for the user it was minted for, and a shell minted for anonymous visitors stays shareable.
     - :checkcode:`next.defer.W014` for ``"none"``.
   * - ``DEFER["TOKENS"]["OPTIONS"]["MAX_AGE"]``
     - ``600`` seconds
     - A boundary shown under a template condition keeps reloading for a visitor who lost that access until its token expires.
     - :checkcode:`next.defer.W004` for a call with no access rule.
   * - ``REALTIME["TICKET_MAX_AGE"]``
     - ``60`` seconds
     - A WebSocket ticket stays reusable for its lifetime.
     - No check, see :ref:`security-realtime-tickets`.
   * - Throttling
     - None
     - Form actions and boundary reloads answer as many requests as a client sends.
     - No check, see :doc:`/content/howto/rate-limit-form-actions`.
   * - ``NEXT_FRAMEWORK["CSP_NONCE"]``
     - ``True``
     - Nothing, a response whose render reads a nonce is sent private.
     - :checkcode:`next.assets.W013` beside a page a shared cache may keep.
   * - ``NEXT_FRAMEWORK["CSRF_DELIVERY"]``
     - ``"auto"``
     - Nothing, a page a shared cache may keep fetches its token from ``/_next/csrf/``.
     - :checkcode:`next.pages.E054` for an unknown mode.

Django guarantees used unchanged
--------------------------------

Every view of the framework runs behind the project's standard :doc:`Django middleware <django:topics/http/middleware>`, with the exemptions named below.

- CSRF tokens flow through the standard :doc:`CsrfViewMiddleware <django:ref/csrf>`.
- Session management uses the standard :doc:`SessionMiddleware <django:topics/http/sessions>`, and two subsystems write into the session, the form wizard for its drafts and the realtime ticket negotiation, which creates a session for a visitor who has none, see :doc:`sessions-and-auth`.
- Authentication uses ``AuthenticationMiddleware`` and the standard :doc:`auth backends <django:topics/auth/index>`.
- Authentication, password hashing, and signed cookies remain unchanged, and the one addition to authorization is ``ObjectPermissionBackend``, see :doc:`/content/topics/permissions`.
- Django template engine :doc:`auto escaping <django:ref/templates/language>` is active for every page and component template.

.. _security-overview-open-views:

The framework views below carry ``login_not_required``, so ``LoginRequiredMiddleware`` lets them through, and each one runs its own check instead.

- The form dispatch view at ``/_next/form/<uid>/`` applies the login rule of the action and of its origin page, see `Access control`_.
- The token view at ``/_next/csrf/`` answers only a same-origin ``GET`` or ``HEAD`` that carries ``X-Next-Request: 1``, see :doc:`csrf-and-forms`.
- The route table at ``/_next/routes/<digest>/`` lists only the pages the visitor may open, and answers 404 unless the router is on under the ``"pages"`` scope, see `The client router`_.
- ``/sitemap.xml`` leaves out every route an anonymous visitor cannot reach, and ``/robots.txt`` publishes the rules of the robots module, see :doc:`/content/topics/seo/sitemaps`.
- The ticket introspection view for gateways, once a URLconf includes it, also carries ``csrf_exempt`` and accepts only the ``REALTIME['GATEWAY_TOKEN']`` bearer, see :ref:`security-realtime-gateway`.

``manage.py permissions`` lists each of them among its view rows, see :ref:`security-overview-auditing-access`.

A standard ``MIDDLEWARE`` block in ``settings.py`` inherits the middleware half of that baseline.
The rest does not travel through middleware at all, template auto escaping being the largest part.
A middleware list can also hold every entry in the wrong order, which is the classic way a standard block still leaves a gap.
Follow the ordering Django's :doc:`middleware reference <django:ref/middleware>` prescribes and confirm the result with ``manage.py check --deploy``.

Framework specific surfaces
---------------------------

The framework adds the surfaces below that warrant attention, and :ref:`deployment-framework-paths` lists the paths it serves under ``/_next/``.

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
   See :doc:`realtime`.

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
   A substituted origin lifts neither the declared rules nor the guard steps of the owner page.
   The only page identity a submission carries is the ``_next_form_origin`` path, and the dispatcher checks it in the order below, see :doc:`csrf-and-forms` and :doc:`actions`.

   - The login of the ``Meta`` guard is asked first, so an anonymous POST meets one redirect whatever origin it names.
   - A missing value, or one that fails the path-only rule, resolves to no route, or resolves to a page outside the protocol, raises :exc:`~django.core.exceptions.BadRequest` and answers 400.
   - The page the origin names then admits the request with its declared rule, its guard steps, and its ``DObject`` rows, and an ``Http404`` it raises becomes the same 400.
   - The owner page of the action admits it last, and when it runs a guard step or loads a row a POST whose serving page lies outside its directory, a route with no page included, answers 403.
   - A denial raised as ``PermissionDenied`` emits ``form_access_denied`` with ``layer="page"``.
   - A ``render()`` takes no part, and :checkcode:`next.pages.E060` reports one that refuses on a page with an action or a zone and no declared guard step.

   A proxy rule or a middleware keyed on a page prefix does not reach the actions of those pages, see :ref:`security-actions-path-controls`.

Caching and content negotiation.
   A full page response and a partial response can answer the same URL with different bodies, so the framework declares what it negotiated on.
   Every page in the protocol the routed view renders carries ``Vary: X-Next-Request, X-Next-Zone, X-Next-Merge, X-Next-Version, X-Next-Boundary, X-Next-Navigate, X-Next-Layouts, X-Next-Prefetch``, stamped by ``set_partial_vary``, and the partial responses and navigation envelopes carry the same set.
   A shared cache keyed on the URL alone must honour ``Vary`` or it can store a patch envelope under the URL and hand it to a plain browser visit.
   A ``render`` function that returns its own response short-circuits before the stamp, so a page that answers that way and is cached publicly sets the header itself.
   A page gated by a login, a permission, a guard step, or a ``DObject`` row its admission loads is always sent private, whatever ``cache`` it declares, and :checkcode:`next.pages.E059` reports a shared one.

Server-side request forgery.
   The framework issues no outbound HTTP request of its own.
   Its one outbound connection is the realtime Redis broker, which connects to the URL its settings name.
   A project provider or handler that fetches a URL derived from request input carries the risk, and checks the destination against an allow list.

Open redirect.
   ``HttpResponseRedirect`` accepts any URL.
   Validate destinations with ``django.utils.http.url_has_allowed_host_and_scheme`` before passing user input into a redirect target.
   A routing check is not enough, because a protocol-relative value such as ``//evil.com`` can resolve against a wildcard route and still leave the site.
   See :doc:`di-and-untrusted-input` for the worked pattern.
   The partial ``redirect(href, external=True)`` patch is the same escape hatch on the client side, see `Server-authored redirects`_.

Compression and BREACH.
   A compressed response that holds a secret beside input an attacker controls leaks the secret through its length, which the BREACH attack exploits.
   The compression of next.dj pads its bodies and streams with random filler, Django masks the CSRF token per response, and a page that renders a secret beside reflected input opts out with ``page.compress(enabled=False)``, see :ref:`ref-compression-breach`.

Object-level authorization.
   A lookup keyed only on a URL value loads whatever row matches, regardless of who owns it.
   The ModelForm ``Meta.instance_from_url`` lookup reads through ``visible_to(scope)`` and refuses to run without a ``visible_to`` on the model manager and a registered ``scope``, which :checkcode:`next.forms.E026` reports.
   See :doc:`/content/topics/forms/modelforms` for the ownership-scoped pattern and :doc:`di-and-untrusted-input` for the posted origin path that feeds the lookup.

Server-authored redirects
-------------------------

A partial response can drive a full client navigation with the ``visit`` verb.
The default ``redirect(href)`` admits a path the origin rule accepts and tests any other href with :func:`django.utils.http.url_has_allowed_host_and_scheme` against the host and scheme of the request in flight, so it cannot leave the site and raises ``CrossSiteHrefError`` when it would.
The origin rule comes first so a same-site path longer than Django's 2048-character URL cap still passes, up to the 16384-character origin cap.
An admitted href resolves into an absolute path against the page the form was rendered on for a POST and against the request URL for a GET.
A leading run of slashes or backslashes folds into one, so the visit never reads as a protocol-relative URL.
A same-site URL whose scheme differs from the scheme of the request stays whole, so an ``https`` target never lands on ``http``.
A relative href on a request other than GET or HEAD that posts no origin page raises ``RelativeHrefError``.
A handler redirect with a relative ``Location`` resolves the way the browser resolves it, against the posted origin or else the request URL.
The ``external=True`` flag promotes the navigation to a full visit and bypasses that same-host check, which is what an OAuth or a payment-gateway handoff needs.

The flag trusts the caller to author the href.
Pass only a server-controlled destination through it, never a value derived from URL, query, or form input.
A user-supplied href behind ``external=True`` turns the page into an open redirect, the same risk Django guards against in :doc:`its login next-page handling <django:topics/auth/default>`.
The rule mirrors the plain ``HttpResponseRedirect`` case above.
An external visit only takes an ``http`` or ``https`` URL that names its host, so ``redirect(external=True)`` raises ``UnsafeHrefError`` for a relative path, for a ``javascript:`` or ``data:`` href, and for one that parses as no URL, such as ``https://[::1``, and the client drops one a response carries.
A redirect response with such a ``Location`` raises it too wherever the framework packs it into a visit, on a form action and on a navigation whose redirect clears the router or rotates the CSRF token, answered as a 400 like Django's own ``DisallowedRedirect``, logged on ``django.security.UnsafeHrefError``.
Validate or whitelist any destination that traces back to a request value before it reaches the patch.

Access control
--------------

Every form action answers at ``/_next/form/<uid>/``, an endpoint any visitor can POST to.
What it admits by default depends on where the action is declared, and :doc:`actions` states the rule in full.

.. list-table::
   :header-rows: 1
   :widths: 30 45 25

   * - Declared
     - Default
     - Check
   * - In a page tree
     - The access its page and the ``page.py`` files above it declare, which a forged origin does not lift.
     - None
   * - In a page tree with no requirement above it, no ``Meta`` guard, and no default login
     - Runs for anonymous visitors.
     - :checkcode:`next.forms.W018` in a project that declares access
   * - Outside every page tree, such as an application's ``forms.py``
     - HTTP 403 until the action states its access through a ``Meta`` guard or ``public``.
     - :checkcode:`next.forms.W019`

Enforce access at one of these layers.

- Declare ``page.login_required()`` or ``page.permission_required()`` in a ``page.py`` for one page, or with ``inherit=True`` for a section, which also bind its actions and its zones, see :ref:`topics-access`.
- Declare ``Meta.login_required`` and ``Meta.permission_required`` on the form class, or the same keywords on ``@action``, for a static guard checked before any application code, with a permission registered in ``permissions.py`` checked on the bound row once the form binds, see :ref:`topics-forms-actions-guards`.
- Override ``check_permissions`` or ``has_object_permission`` on the form class for a per-request decision against the database, the tenant, or the loaded row, see :ref:`topics-forms-actions-dynamic-guards`.
- Check ``request.user.is_authenticated`` and ownership inside ``on_valid`` before ``self.save()``.
- Declare a guard step, a ``@context(..., guard=True)`` callable, in the ``page.py`` that carries the form, which a visit, the dispatcher, a zone morph, and a boundary reload run before any handler or component, so one check covers the visit, every action posted from that page, and every reload of its boundaries, see :doc:`/content/topics/pages`.
  A check written inside ``render()`` guards a visit of the page alone, since no other entry runs it, and a check in the body of a callable without ``guard=True`` runs only when a render reads its key.
  The admission also loads the row of every ``DObject`` parameter, so a row the scope cannot see is refused on every entry without a guard step.
  A visit answers 404, and an action POST that names the page as its origin answers 400.
- Apply a project-wide login requirement through ``NEXT_FRAMEWORK["LOGIN_REQUIRED"]`` or Django's ``LoginRequiredMiddleware``, see :doc:`/content/howto/require-login-on-pages`.
- Enforce a policy in a custom form action backend that wraps every dispatch.

An action that mutates data and an action that loads an instance through ``instance_from_url`` both need this guard.
The :ref:`howto-enforce-object-level-permissions` recipe shows the owner-only edit on a ``ModelForm``.

.. _security-overview-hidden-pages:

Hiding that a page exists
~~~~~~~~~~~~~~~~~~~~~~~~~

A page outside the protocol, and a page whose admission raises ``Http404``, answer through the 404 of Django as a missing address does, see :doc:`/content/howto/hide-a-page`.
The table below separates what such a page hides from what any Django view and any next.dj project reveal.

.. list-table::
   :header-rows: 1
   :widths: 34 33 33

   * - The page hides
     - Any Django view reveals
     - A next.dj project reveals
   * - The answers of the protocol to ``X-Next-*`` headers and the ``_nb`` field.
     - The 403 of ``CsrfViewMiddleware`` to a ``POST`` without a token.
     - The ``/_next/`` endpoints.
   * - Its row in the route table and the speculation rules, when it is outside the protocol or ``ROUTE_VISIBILITY`` leaves it out.
     - The 301 of ``APPEND_SLASH`` on a URL without the slash, which a page outside the protocol turns off for itself.
     - The ``next.min.js`` script, ``Next._init``, and ``data-next-*`` attributes in a document.
   * - Its entry in the sitemap, when it is outside the protocol or ``exclude`` names it.
     - ``Vary: Cookie`` when its code reads the session.
     - ``Vary`` over the ``X-Next-*`` headers and the refusals of the protocol on other pages.
   * - Its address as the origin of a form action or of a link that opens a layer.
     - The redirect of ``LocaleMiddleware`` to the language prefix.
     - The uid of an action whose file and name a client guesses.

A guard step leaves the page in the protocol, so the route table and the sitemap need their own settings.
:ref:`deployment-checklist-fingerprint` lists the answers that reveal the framework.

.. _security-overview-auditing-access:

Auditing access
~~~~~~~~~~~~~~~

``uv run python manage.py permissions`` prints the access rule of every page, action, component, and other view, with the declarations each rule comes from, see :doc:`/content/ref/management`.
Read it before a deployment and after every change to a ``page.py`` that declares access.
``NEXT_FRAMEWORK["LOGIN_REQUIRED"] = True`` makes a login the default, so a page or action nobody declared stays closed rather than open, and ``page.public()`` opens the pages that must stay reachable, such as the login page.
``page.login_required()`` and ``page.permission_required()`` bind their own page alone unless they pass ``inherit=True``, so a page added under a guarded page without that flag stays open.
``page.public(inherit=True)`` lifts every requirement declared above it for the whole subtree, and ``manage.py permissions`` shows the result on every page below it.

Rate limiting.
   The ``/_next/form/<uid>/`` endpoint ships no built-in throttling, so a guarded action still answers as many requests as a client sends.
   A custom ``FormActionBackend`` that wraps every dispatch is the documented extension point for rate limiting, see :doc:`/content/howto/rate-limit-form-actions`.

A zone GET carries no endpoint of its own.
It travels the page's own URL through the same routed view, so the page's access rule, its middleware, and its ``render`` function all apply exactly as they do on a full visit, and a page that is closed to a visitor stays closed for every zone inside it.
A zone inside a ``{% has_perm %}`` block of the page, or in the body of a component that decides what it shows, is refused to every partial request as an unknown zone, so the decision about a permission lives inside the zone, see :ref:`topics-permissions-zones`.

Streams, presence, WebSocket tickets, and the gateway endpoint follow the rules in :doc:`realtime`.

Every zone morph enforces page-level access on its own.
A ``morph(zone=..., page=...)`` onto a foreign page asks that page for its admission, its access rule and its guard steps, and raises ``ForeignPageNotAuthorizedError`` on a refusal or ``DynamicForeignPageError`` for a page whose body comes from ``render()``, see :doc:`/content/ref/partial-protocol`.
A ``morph(zone=...)`` without ``page=`` renders the posted origin page and asks it the same way, raising ``ForeignPageNotAuthorizedError`` when that page refuses the requester.
A ``morph_url(href, ...)`` takes only a same-site ``href`` and asks the page it routes to against a GET visit of that URL, so a guard step reading the query answers for the query the zones render with.

.. _security-boundary-tokens:

Boundary tokens
~~~~~~~~~~~~~~~

A client-trip component boundary reloads through the page URL with a signed token, and a reload renders only that component.
The runtime follows no redirect with that request, so the token never reaches a login page or another address, and it loads the page again instead.
Every reload asks these rules again for the current user.

- The access rule of the page and its guard steps.
- The access rule of the component, with ``obj=`` naming the prop for the right to one object.
- The ``{% has_perm %}`` permissions recorded at the call site.

A reload never runs the ``render()`` of the page, so the visibility of the boundary rests on those rules alone.
The token itself carries the guarantees below.

Binding.
   The token is bound by default, ``"auto"``, to the user ``AuthenticationMiddleware`` put on the request, so a token minted for a signed-in user opens the boundary for that user alone.
   A logout or a password change revokes it.
   Every anonymous visitor proves one subject, so a shell minted for anonymous visitors stays shareable.
   A component whose props name an object of an anonymous session, such as a cart or a draft, declares ``tokens={"binding": "session"}``.

No binding.
   ``DEFER["TOKENS"]["OPTIONS"]["BINDING"]`` set to ``"none"`` binds nobody, so within ``MAX_AGE`` any client that holds such a token replays it and reads what its own account may see of that boundary.
   :checkcode:`next.defer.W014` reports that setting in a project running ``AuthenticationMiddleware``.

Lifetime.
   A token lives ``MAX_AGE`` seconds, ten minutes by default, and ``EPOCH`` revokes every token issued before it.
   A visitor who loses access keeps loading the boundary with the token in the page until it expires, which :checkcode:`next.defer.W004` reports.

Props.
   The token names the component, its props, the URL, and the permissions of the call site.
   The props travel signed and readable, so keep a secret out of a prop of a client-trip component, or set ``SEAL`` to ``EncryptedSeal``, which hides them.
   The props are a snapshot of the call, so a ``{% if %}`` or a ``{% for %}`` around the call holds only when the token is minted.

Keys.
   Both seals use ``SECRET_KEY`` and ``SECRET_KEY_FALLBACKS``.
   A token that outgrows ``MAX_BYTES`` is refused before any key is tried.

Storage.
   ``CacheStorage`` keeps claims in the cache that ``DEFER["TOKENS"]["OPTIONS"]["CACHE_ALIAS"]`` names, the ``default`` cache when it is unset, and ``SpillStorage`` keeps there the claims that outgrow ``MAX_BYTES``.
   Django unpickles a cache entry before the token MAC is checked, so whoever can write that cache can run code in every process.
   Point ``CACHE_ALIAS`` at a cache whose writers are trusted like those of the session cache, and :checkcode:`next.defer.W012` reports the alias left unset.

A guard in the context of a page that has a ``loading.djx`` runs before the first byte only when its callable is declared ``@context(..., guard=True)``.
The row of a ``DObject`` parameter loads at the admission before the first byte, while the body of its callable stays deferred.
Every other callable under a ``loading.djx`` is deferred, so a status it raises reaches the visitor as an error UI under ``200``, and a reload of a client-trip boundary does not run it again.
Mark each access check of such a page ``guard=True``, and :checkcode:`next.pages.W033` reports one that is not.
See :doc:`/content/topics/boundaries/loading` for the rule and :doc:`/content/topics/boundaries/errors` for what the visitor sees.

A token that is expired, minted under another version of the claims, or whose claims the storage lost or could not answer for answers ``409`` with ``X-Next-Reload: token_expired``, which reloads the page once.
Any other refusal of a token answers one empty ``403`` that names a reason only under ``DEBUG``, and every refusal sends ``boundary_token_rejected``.
No setting limits the rate of reloads, so a project that must cap them does so at the proxy by the ``X-Next-Boundary`` header, see :doc:`/content/deployment/boundaries`.

.. _security-overview-custom-backend:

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

A navigation runs the page view a document request runs, so the access rules, the guard steps, and the ``render()`` of the page answer it unchanged.
A redirect or a denial they answer with is sent ``private, no-store``, while a raised ``Http404`` is the 404 of Django with no header of the framework.
The router adds the guarantees below, each enforced on the server, see :doc:`/content/topics/router/sessions`.

- A navigation whose ``Sec-Fetch-Site`` names anything but ``same-origin`` is refused ``403`` with an empty body after the access check of the page and before any render.
  A request without the header, from a client that sends none, is not refused on that ground, so the custom navigation headers, the ``SameSite`` attribute of the session cookie, and the access rules of the page carry that case.
- Every navigation answer, an envelope, a streamed navigation, and each empty refusal, is sent ``Cache-Control: private, no-store``, and the browser keeps its snapshots in tab memory alone, never in the HTTP cache.
- ``X-Next-Layouts`` is parsed against a strict grammar and ignored past 32 entries or 1 KB, and it only decides how much of the render of the request in flight the answer carries.
- The slot and zone markers carry an id minted per response, so page content cannot pose as a marker.
- A login, a logout, and a session whose key changed during the request set ``X-Next-Router: clear`` on the response, a form action response included.
  A navigation answered under it morphs the whole body rather than keep chrome rendered for the old session, and the router drops every snapshot and every prefetched answer it holds once it reads the directive.
  ``router_clear(request)`` sets the same directive for a change the session does not show.
- A redirect a navigation meets after such a change, or after a CSRF rotation, is answered with a ``visit`` envelope that carries the directive, the cookies of the redirect, and every header that does not describe its body, so the change reaches a fresh document instead of a redirect the fetch follows unseen.
- A form answer carries the directive with the router off as well, since the runtime decides by it which answer leads the page.
- An answer to a form, a zone, or a poll that carries the directive also drops what the old session requested, so a navigation whose page is not on screen in full loads as a new document, see :doc:`/content/topics/router/sessions`.
- Every mutation drops the snapshots and the prefetched answers as it starts and as it ends, and no prefetch leaves in between.
- An inline script in navigated HTML runs only when its ``nonce`` is the CSP nonce of the response.
- ``X-Next-Origin`` is read only as a same-site path, and any other value is ignored.
- A path that opens with ``//`` is answered with a hard load of the single-slash path, and the router follows no answer to another origin.

The router also sends requests the visitor did not click, and the entries below state what each one runs.

Prefetch.
   A prefetch runs the context callables of the page, and a full one, sent at the press of a link, runs its deferred jobs too, which a job that started keeps doing when the visitor leaves.
   ``ROUTER["PRESS"] = "off"`` keeps every press at the shell depth, and ``data-next-press="off"`` does the same for the links inside one element.
   An answer may be shown to the visitor with no further request, so code that acts on a visit declares ``page.router(prefetch=False)``, see :ref:`topics-router-prefetch-visits`.

Router scope.
   Under the default ``ROUTER["SCOPE"]`` of ``"pages"`` the router fetches and prefetches only the URLs a page answers, so a hover or a click never sends a request to a plain Django view with an effect on ``GET``, see :ref:`topics-router-scope`.
   A route the route table cannot carry exactly loads as a document, and :checkcode:`next.router.W007` names the pages that lose the router that way.
   The one gap is a converter of its own whose ``to_python()`` rejects a value its pattern matched, since Django then passes the path on to a later route the table does not consult.
   Under ``"all"`` such a view runs from a hover prefetch and twice from a click, so its link carries ``data-next-router="off"`` or its prefix goes into ``ROUTER["EXCLUDE"]``, and :checkcode:`next.router.W006` names the prefixes.

Route table.
   The table lists the shape of each page route the visitor may open and of each route in front of one, served under a digest of that table, see :ref:`topics-router-visitor-table`.
   It is ``private`` unless every row shows to everyone, and a page a visitor may not open stays out of their table, so a stranger learns no route of a page behind a login or a permission.

Speculation rules.
   ``ROUTER["SPECULATION"]`` lets the browser prefetch every same-origin link the router does not own, which often includes a sign-out or a download link marked ``data-next-router="off"``.
   A page or an endpoint that changes state on a ``GET`` declares ``page.router(prefetch=False)`` or carries ``data-next-prefetch="off"`` on its links, see :doc:`/content/topics/router/prefetch`.

A ``NavigationCut`` or ``ChromeDigest`` named in ``ROUTER`` sees the rendered page and decides only what the answer carries of it.
The view applies the session rule after the cut, so a response that clears the router keeps no layout whatever a replacement cut returns.

Production hardening
--------------------

A production project hardens two sets of settings.

- The stock Django settings follow Django's :doc:`deployment checklist <django:howto/deployment/checklist>`, and ``uv run python manage.py check --deploy`` reports each one that is unset or unsafe.
- The next.dj keys, such as ``LOGIN_REQUIRED``, the ``DEFER["TOKENS"]`` options ``SEAL``, ``BINDING``, and ``EPOCH``, ``CSP_NONCE``, and ``REALTIME["GATEWAY_TOKEN"]``, follow :ref:`deployment-checklist-access`.

``CSRF_TRUSTED_ORIGINS`` sits in both sets.
The form dispatch path posts to ``/_next/form/<uid>/``, so a submission from another origin fails the middleware check without it, see :doc:`csrf-and-forms`.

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
- :checkcode:`next.permissions.E001`, :checkcode:`next.permissions.E002`, :checkcode:`next.deps.E007`, :checkcode:`next.pages.E040`, :checkcode:`next.pages.E041`, :checkcode:`next.forms.E021`, :checkcode:`next.forms.E022`, :checkcode:`next.permissions.W001`, :checkcode:`next.permissions.W002`, :checkcode:`next.permissions.W003`, :checkcode:`next.forms.W018`, :checkcode:`next.forms.W019`, and :checkcode:`next.pages.E060` report access declarations that guard nothing, name no permission, or contradict the login default, and a ``render()`` that refuses where no guard step does, see :ref:`ref-system-checks`.

``uv run python manage.py check`` runs every check above.
Checks tagged for deployment run only under ``uv run python manage.py check --deploy``, among them the process-local token cache of :checkcode:`next.defer.E003` and the insecure consent cookie of :checkcode:`next.consent.W001`.
Run both commands before a release, as :doc:`/content/deployment/checklist` does.

See also
--------

.. seealso::

   :doc:`csrf-and-forms` for the form pipeline.
   :doc:`realtime` for streams, presence, tickets, and the WebSocket tunnel.
   :doc:`sessions-and-auth` for the session and the authenticated user.
   :doc:`assets` for the asset pipeline.
   :doc:`di-and-untrusted-input` for the dependency surface.
   :doc:`file-uploads` for user-supplied files and the media origin.
   :doc:`/content/topics/assets/js-context` for runtime script options that interact with CSP.
   :doc:`/content/deployment/checklist` for the full pre-deploy review.
   :doc:`reporting` for vulnerability disclosure.
