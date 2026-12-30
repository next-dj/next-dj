.. _misc-glossary:

Glossary
========

Terms used throughout the next.dj documentation.

.. glossary::
   :sorted:

   action
      A registered entry point for a form POST.
      Form classes register automatically through ``__init_subclass__`` with a ``snake_case`` name derived from the class name.
      Form-less functions register through ``@action("name")``.
      The framework derives a stable dispatch URL from the action name.

   action scope
      The keying rule for an action name, ``page`` or ``shared``.
      Not the :term:`scope dependency`, which names the owner of rows.
      A page-scoped action is keyed to the path of its declaring ``page.py`` or ``component.py`` inside its app or below ``BASE_DIR``, while a shared action is keyed to its dotted module name and is reachable project-wide.
      The resulting key is the scope key that the UID hashes together with the action name.
      See :doc:`/content/topics/forms/actions`.

   active link
      A navigation link the server marks with ``aria-current="page" data-next-current="page"`` when it points at the current page and with ``data-next-current="ancestor"`` when it points at an ancestor.
      The client router keeps the marks current after each navigation.
      See :doc:`/content/topics/router/active-links`.

   admission
      The check every entry of a page passes before the page serves it, the declared access rule followed by the :term:`guard steps <guard step>` and the ``DObject`` rows the context callables take, loaded without their bodies.
      A visit, an action posted from the page, a zone request, a wizard step, and the reload of a client-trip boundary all ask it.
      It asks as a GET visit of the page URL, whatever endpoint the request came through, see :ref:`topics-pages-admission-request` and :doc:`/content/topics/access`.

   asset
      A file registered with the asset pipeline.
      Has a stem, an extension, and an owner (page, layout, or component).

   asset kind
      A combination of extension and renderer that decides how an asset becomes HTML.
      Bundled kinds are ``css``, ``js``, and ``module``.

   asset name
      An asset reference carrying no scheme, no host, no query, and no fragment, whose path is relative.
      The pipeline resolves it through Django staticfiles, while every other reference reaches the document as written.
      See :doc:`/content/topics/assets/name-resolution`.

   backend
      A subsystem implementation named by a dotted path in ``NEXT_FRAMEWORK``.
      Used for the router, the components backend, the asset backend chain, the form action chain, the form wizard drafts, the partial protocol, the sitemap sections, the consent store, the realtime broker, and the ticket binding.

   boundary
      A page body or a component call that owns a loading UI, an error UI, or both, through the ``loading.djx`` and ``error.djx`` beside it.
      See :doc:`/content/topics/boundaries/index`.

   boundary token
      The signed value on the wrapper of a client-trip boundary that names the component, its props, the URL, and the permissions the call site rendered it under.
      The browser sends it back to fetch the component, and the server refuses an expired or altered one.
      See :doc:`/content/topics/boundaries/loading`.

   broker
      The realtime backend that numbers, stores, and fans out topic messages, ``MemoryBroker`` by default and ``RedisBroker`` across processes.
      Selected through ``NEXT_FRAMEWORK["REALTIME"]["BROKER"]``, see :ref:`topics-realtime`.

   client-trip
      The delivery of a deferred boundary on a later request instead of in the same response, in the modes ``load``, ``visible``, and ``manual``.
      It renders from the declared props alone, since the context of the call site does not travel.
      See :doc:`/content/topics/boundaries/loading`.

   collector
      The request scoped object that accumulates assets touched by the current render.

   collector slot
      A named collection inside the asset collector.
      ``{% collect_styles %}`` emits the ``styles`` slot, ``{% collect_scripts %}`` emits the ``scripts`` slot.

   component
      A reusable template fragment under the components root.
      Has a template and optional Python module.

   ComponentFileInput
      A ``ComponentWidget`` for a ``FileField`` or ``ImageField`` that reads its value from the uploaded files and makes the form multipart.
      A stored file reaches the component as ``value``, and an in-flight upload never does.

   ComponentWidget
      A form widget that renders a field through a registered next.dj component instead of a Django widget template.
      One field maps to one component, and the component owns the markup.
      Its subclasses bind a choice, a boolean, and a file, see :ref:`topics-forms-field-components-widgets`.

   consent category
      A name in ``NEXT_FRAMEWORK["CONSENT"]["CATEGORIES"]`` a script or a ``{% #consented %}`` block waits for, ``necessary`` always granted and every other one denied until the visitor chooses.
      See :doc:`/content/topics/scripts/consent`.

   context function
      A Python callable decorated with ``@context("key")`` that publishes a value to the template scope.
      Also written ``@context`` callable.

   declaring page.py
      A ``page.py`` with no body that declares access with ``inherit=True`` for the pages below its directory and routes no URL of its own.
      See :ref:`topics-access-declaring-page`.

   deferred boundary
      A boundary with a ``loading.djx``, whose content renders after the shell, either in the same response as a ``stream`` boundary or on a later request as a client-trip one.
      See :doc:`/content/topics/boundaries/loading`.

   DI marker
      A typed annotation or default-value object that asks the resolver for a specific source of data.
      An annotation marker is written in the type position, for example ``param: DUrl[int]``, and covers ``DUrl``, ``DQuery``, and ``DForm``.
      A default-value marker is written as the parameter default, for example ``param: str = Context()``, and covers ``Context`` and ``Depends``.
      ``DObject`` is an annotation marker as well.

   discovery
      The filesystem walk that builds the asset registry, the components registry, and the page registry at startup.

   dispatch
      The pipeline that turns a form submission into a handler invocation.
      A failed validation skips the handler and re-renders the origin page instead.

   DObject
      The annotation that injects the model row whose primary key a URL kwarg holds, read through ``visible_to(scope)``, and names the row of an access declaration as ``obj=DObject[Model]``.
      See :ref:`topics-di-dobject`.

   dynamic permission hook
      A per-request access check declared on a form, ``check_permissions`` for the view level and ``has_object_permission`` for the bound instance.
      Both resolve through the dependency injector and return ``PermissionOutcome``, the ``bool | HttpResponse | None`` alias.
      They run as an additive layer after the static :term:`guard`.
      See :ref:`topics-forms-actions-dynamic-guards`.

   epoch
      The random token a broker draws whenever the counter of a topic starts again, after a restart, an evicted key, or a flushed cache.
      A ``seq`` is unique only within its epoch, and a new epoch tells the client to resync, see :ref:`topics-realtime`.

   error UI
      The ``error.djx`` of a component or a page directory, which replaces a subtree whose render failed and leaves the rest of the response as it was.
      It reads ``error``, with the kind, the digest, and whether a retry is possible.
      See :doc:`/content/topics/boundaries/errors`.

   form wizard backend
      The draft-persistence contract for a ``FormWizard``, a ``FormWizardBackend`` subclass that stores the posted data of each step another step follows between requests.
      Selected through ``NEXT_FRAMEWORK["FORM_WIZARD_BACKEND"]``, with the bundled ``SessionFormWizardBackend`` as the default and ``CacheFormWizardBackend`` as the cache-backed alternative.

   FormSpec
      A frozen dataclass that describes a form layout.
      Used to render forms in custom templates.

   FormWizard
      A multi-step form that routes a sequence of step forms across requests.
      Steps are declared as ``(name, FormClass)`` tuples in ``Meta.steps``, and ``done`` runs after the final step validates.

   framework island
      A Vue or React root mounted into one element of an otherwise server-rendered page.
      An adapter mounts it through ``Next.partial.onMount`` or the ``next:mounted`` event and unmounts it on ``next:removed``, so a partial update never leaks its listeners.
      See :doc:`/content/topics/partial-rendering/framework-islands`.

   gate
      What one :term:`participant` does to a request of one :term:`request kind` before the page is read, a ``next.lifecycle.Gate``.
      Its ``pick`` names the page whose access is asked, its ``visit`` names the URL that access asks as a GET visit, its ``refuse`` shapes an access refusal, its ``preempt`` answers an admitted request without a render, and ``serves`` answers the kind with no page template.
      See :ref:`internals-request-lifecycle-participants`.

   guard
      The access requirement declared on an action through ``Meta.login_required`` and ``Meta.permission_required``, or the matching ``@action`` keywords.
      Stored as an ``ActionGuard`` on the registry metadata and enforced before the form is built.
      See :ref:`topics-forms-actions-guards`.
      A page checks its own entries through its :term:`guard steps <guard step>` instead.

   guard step
      A ``@context`` callable declared ``guard=True``, which every entry of a page runs after the access rule and before the page serves anything.
      It answers for its own page, and with ``inherit_context=True`` for every page below its file.
      A ``DObject`` parameter makes no callable a guard step, since the admission loads its row without the body.
      It refuses by raising ``Http404``, ``PermissionDenied``, or ``BadRequest``, or by returning an ``HttpResponse``, and the guard steps after it do not run.
      Part of the :term:`admission` of the page, see *The guard flag* in :doc:`/content/topics/context`.

   inherit_context
      The ``inherit_context=True`` flag on ``@context`` in ``page.py``.
      Publishes the context value to every descendant page under that directory, not only to the page that declares it.
      The value of the outermost file wins a key two files publish, while a callable reads what its own file gives, see :ref:`topics-context-inheritance`.

   intercepting route
      A directory named with a ``(.)``, ``(..)`` or ``(...)`` marker and a segment, whose page answers a zone request of the page it targets.
      The router never routes it.
      Its page reads the context of the target, answers to the rule of the target joined with its own chain, and renders the actions of the target.
      See :ref:`topics-file-router-intercepts`.

   job
      The work that fills one deferred boundary.
      It runs on a lane, and its result settles the boundary as ready, as an error, or as a timeout.
      See :doc:`/content/topics/boundaries/async`.

   JS context policy
      Algorithm class that resolves duplicate serialised keys for ``window.Next.context``.
      Selected through ``JS_CONTEXT_POLICY`` inside asset backend ``OPTIONS``, see :doc:`/content/topics/assets/js-context`.

   JSON serializer
      Implementations of ``next.serializers.JsonSerializer`` that write the values a project sends to client code, in ``window.Next.context`` and in patches.
      Selected through ``JSON_SERIALIZER``, see :doc:`/content/ref/serializers`.
      Not the frozen form specs in ``next.forms.serializers``.

   lane
      Where a job runs.
      The pool lane is a bounded process-wide thread pool, and the request lane is the thread that ran the view, where jobs run one after another.
      See :doc:`/content/topics/boundaries/async`.

   layer
      A server-initiated overlay stacked above the current page, opened by the ``layer.open`` patch verb or a ``data-next-layer`` link.
      The client runtime hosts each layer in its own ``<dialog>`` element and closes it on accept, dismissal, or Back.
      See :doc:`/content/topics/partial-rendering/layers`, and :doc:`/content/topics/router/index` for how the router treats a link that opens one.

   layout
      A ``layout.djx`` file in an ancestor directory.
      Wraps every descendant page.
      It holds markup alone, and the access of its directory and every page below it lives in the ``page.py`` of the directory, under ``inherit=True``.

   layout placeholder
      The ``{% template %}`` opening a ``layout.djx`` leaves for the wrapped body.
      Composition fills the first one a layout carries, and a layout that carries none is dropped whole, see :doc:`/content/topics/layouts`.

   lifecycle point
      One hook a participant names for a kind of request, such as ``around``, ``block``, ``serve``, ``respond``, or ``finish``.
      The page view runs the points of every participant in registry order, see :ref:`internals-request-lifecycle-participants`.

   loader
      A ``Loader`` over a batch function, which gathers the keys one request scope asks for into a few calls of that function.
      See :doc:`/content/topics/boundaries/async`.

   loading UI
      The ``loading.djx`` of a component or a page directory, which the response shows in place of content that renders later.
      See :doc:`/content/topics/boundaries/loading`.

   logical name
      The path under which the pipeline publishes a co-located asset, served below the ``next/`` staticfiles namespace.
      The ``note_card`` component of the ``notes/pages`` tree publishes as ``components/notes/pages/note_card``, and one in a ``DIRS`` root as ``components/note_card``.
      See :doc:`/content/topics/assets/name-resolution`.

   manager
      The singleton orchestrator for one subsystem.
      Examples include ``page``, ``components_manager``, ``route_manager``, and ``next.forms.manager.form_action_manager``.

   morph
      The default patch verb.
      Reconciles the target element in place instead of replacing it, and ``data-next-key`` lets it reuse the node a keyed child already owns.

   multi-project layout
      Multiple Django applications or explicit ``DIRS`` entries each contributing page trees while optionally sharing component directories through ``COMPONENT_BACKENDS``.
      See :doc:`/content/topics/multi-project`.

   NextScriptBuilder
      Constructs the ``next.min.js`` tag, preload link, and ``Next._init`` shell.
      Controlled through ``NEXT_FRAMEWORK["NEXT_JS_OPTIONS"]``.

   object permission
      A predicate registered in ``permissions.py`` that ``ObjectPermissionBackend`` answers for ``user.has_perm(perm, obj)``.
      See :doc:`/content/topics/permissions`.

   origin page
      The page that rendered a form.
      Identified at dispatch time by resolving the hidden ``_next_form_origin`` URL against the URLconf, which ignores the query string the field carries.

   outcome
      The ``ActionOutcome`` dataclass a form action backend produces from a dispatch, shaped into the HTTP response by ``shape_response``.
      See :doc:`/content/topics/forms/backends`.

   page
      A directory under the page root whose ``page.py`` carries a body source, such as a ``render`` function, a ``template`` attribute, or a sibling ``template.djx``, or a virtual route with only a ``template.djx``.

   page metadata
      The title, the description, and the rest of the head a page declares through a ``metadata`` dict or a ``@page.metadata`` callable in ``page.py``, deep-merged down the page tree, resolved against the request, and rendered by ``{% metadata %}``.
      Only the pages the file router serves carry it.
      Distinct from the registry metadata of an action, which is the guard and the dispatch data stored on a registration.
      See :doc:`/content/topics/seo/metadata`.

   page plan
      What the page view keeps for one page after its first request, the composed template and the points each participant contributes for each kind of request and method.
      A request reads the plan and decides nothing again, and the plan is rebuilt when the page or a version it read moves, see :ref:`internals-request-lifecycle-participants`.

   page root
      A directory that the router walks for page discovery.
      Comes from ``APP_DIRS`` and ``DIRS`` in ``PAGE_BACKENDS``.
      A ``sitemap.py`` or ``scripts.py`` at its top serves the tree's sitemap or declares its third-party scripts.

   pager
      An object that cuts the rows of a list into the ``Window`` the query string of the request asks for, ``NumberPager`` by ``?page=N`` and ``KeysetPager`` by ``?cursor=<token>``.
      A context callable names it in an ``Annotated[Paging, <pager>]`` parameter.
      See :doc:`/content/ref/partial-protocol`.

   partial request
      A request the client runtime marks with the ``X-Next-Request`` header.
      ``is_partial_request`` detects it on the server, so a handler can answer with a patch envelope instead of a redirect.

   participant
      A feature that takes part in a page request, such as the transactions, partial rendering, deferred boundaries, or the client router.
      It is registered in ``next.lifecycle.lifecycle`` and claims the kinds of request it serves, see :ref:`internals-request-lifecycle-participants`.

   patch
      One addressed DOM operation inside a patch envelope.
      Carries a verb such as ``morph`` or ``remove``, a target selector, and optional HTML.

   patch envelope
      The wire object of a partial response.
      Carries the asset version, the ordered patch ops, the co-located assets of the rendered targets, and the machine-readable form meta.

   prefetch
      A fetch of a page the visitor is about to open, made by the client router before the click so the navigation applies an answer already in memory.
      A shell prefetch asks for the page with every deferred boundary at its loading UI.
      See :doc:`/content/topics/router/prefetch`.

   presence
      The live count or member list of the streams open on a topic, which a broker that implements ``PresenceBroker`` maintains.
      See :ref:`topics-realtime`.

   press
      The start of the page request at the press of a link, before the click, so the click adopts an answer that is already on its way.
      ``ROUTER["PRESS"]`` decides which pointers send the full request, and ``data-next-press`` overrides it for the links inside an element.
      See :doc:`/content/topics/router/prefetch`.

   provider
      A class that produces a value for a parameter.
      It implements ``can_handle``, ``resolve``, and ``static_can_handle``, and a ``RegisteredParameterProvider`` subclass inherits a ``static_can_handle`` that returns ``None``.

   re-render
      The dispatch path that re-renders the origin page after a failed form validation, on a GET visit of the posted origin.

   realtime topic
      A named broker channel to which an application publishes safe patch operations or events.
      A topic notification is ephemeral and not a durable event log.
      See :doc:`/content/topics/realtime`.

   replay
      The bounded best-effort catch-up of the messages a reconnecting stream missed, which the broker keeps per topic.
      See :ref:`topics-realtime`.

   request cache
      The dependency cache bound to a request.
      A form dispatch shares one between its access checks, form hooks, and handler, and each render after the action has another for its context functions, metadata callables, and components.

   request kind
      What a page request asks for, a ``page``, a ``zone``, a ``navigate``, a ``boundary``, or ``bare`` for a page outside the protocol, decided before the page is read.
      The page view runs the points the participants named for that kind, see :ref:`internals-request-lifecycle-participants`.

   request scope
      The ``RequestScope`` an async render opens around its callables, which computes each shared dependency once and hands every later reader the same value or the same error.
      It also bounds the batches of a ``Loader``.
      See :doc:`/content/topics/boundaries/async`.

   RESET
      The metadata marker that drops an inherited value at any depth, ``Replace()`` with no value.
      See :doc:`/content/topics/seo/merge`.

   resolver
      The singleton ``DependencyResolver`` that fills parameters from providers.

   resync
      The guarded HTTP zone request that restores current state after a realtime gap or reconnect.
      The server renders the response for each subscriber and its own cookies.

   robots source
      The module ``NEXT_FRAMEWORK["SEO"]["ROBOTS"]`` names by dotted path, which declares the ``RobotsRule`` groups ``/robots.txt`` serves.
      A site has at most one, and a page tree holds none.
      See :doc:`/content/topics/seo/robots`.

   root layout
      A ``layout.djx`` that opens with the ``{% layout root %}`` marker.
      Composition stops at it, so no layout further out wraps the pages below it, see :doc:`/content/topics/layouts`.

   route group
      A directory named with an identifier in parentheses, such as ``(auth)``.
      It adds nothing to the URL or the URL name and scopes layouts, access, context, and components below it.
      See :ref:`topics-file-router-route-groups`.

   route name
      The Django URL name string inside the ``next`` namespace (``app_name`` on ``next.urls``).
      Values come from ``NEXT_FRAMEWORK["URL_NAME_TEMPLATE"]``, default ``"page_{name}"``, where ``{name}`` is derived from the normalized filesystem path.
      Reverse from templates as ``{% url 'next:page_notes_int_id' id=note.id %}`` for a ``notes/[int:id]`` directory or from Python through :doc:`/content/topics/url-reversing`.

   scope dependency
      The named dependency a project registers with ``@current_resolver().dependency("scope")``, which ``DObject`` passes to ``visible_to`` on the default manager of a model.
      See :ref:`topics-di-dobject`.

   ScriptInjectionPolicy
      Controls whether the framework injects the runtime bundle automatically (``AUTO``), skips injection (``DISABLED``), or leaves the placement to the project templates (``MANUAL``).

   sequence number
      The per-topic ``seq`` value used to detect duplicate or missed realtime messages.
      It is unique within an ``epoch``, the random token a broker draws whenever a topic counter starts again.
      A gap or an epoch change causes the client to re-fetch the zones of the document over guarded HTTP.

   shared page
      A page whose ``cache`` lets a shared cache such as a CDN keep its response, through ``public`` or ``s_maxage``, so its HTML carries no CSRF token and shows no visitor's consent.
      A render that depends on one visitor anyway, through a cookie, the session, a CSP nonce, or an ``Authorization`` header, is sent with ``Cache-Control: private``.
      A response of ``render()`` that names its own ``Cache-Control`` keeps it, and the shared cache guard makes a shared one ``private`` when the response sets a cookie.
      See :doc:`/content/topics/caching`.

   shell
      The response as first rendered, with every deferred boundary replaced by its loading UI.
      A streamed response sends it at once and writes each boundary as its job settles.
      See :doc:`/content/topics/boundaries/streaming`.

   signal
      A Django signal emitted by one subsystem.
      Subscribers react without subclassing.

   site indexability
      The one answer of ``NEXT_FRAMEWORK["SITE"]["INDEXABLE"]`` every robots meta, ``X-Robots-Tag``, sitemap, and robots file follows, ``not DEBUG`` by default.
      See :doc:`/content/topics/seo/site`.

   sitemap section
      One Django sitemap served at ``/sitemap-<section>.xml``, the static routes and items of a page root, a route its items move with ``section=``, or a section a sitemap backend adds.
      ``/sitemap.xml`` is the section itself while there is one, and an index of every section otherwise.
      See :doc:`/content/topics/seo/sitemaps`.

   slot
      A named area inside a component template filled with caller content through the block form ``{% #component "name" %}`` … ``{% /component %}``, see :doc:`/content/topics/components`.
      The bare word means this mechanism and no other.
      The asset collector's named collections are :term:`collector slots <collector slot>`, and the ``{% template %}`` opening a layout leaves for the page body is a layout placeholder, see :doc:`/content/topics/layouts`.

   stem
      The filename without the extension.
      The recognised stem is ``component`` for a component file, ``layout`` for a layout file, and ``template`` for a page template file.
      No ``page`` stem is registered by default.
      A project adds one under the ``template`` role, see :doc:`/content/topics/assets/custom-stems`.

   strategy
      A swappable algorithm such as ``DedupStrategy`` for asset deduplication.

   stream frame
      One message of a realtime stream, such as ``next-hello``, ``next-patches``, ``next-skip``, or ``next-end``.
      A ``next-patches`` frame carries ``topic``, ``epoch``, ``seq``, and ``server_time`` beside the patch envelope, and SSE and WebSocket carry the same frames in their own wire framing.
      See :doc:`/content/topics/realtime`.

   template loader
      A ``TemplateLoader`` subclass registered through ``NEXT_FRAMEWORK["TEMPLATE_LOADERS"]`` that supplies template text for a ``page.py`` path.
      See :doc:`/content/howto/add-a-custom-template-loader`.

   ticket
      A signed token that carries the grant of a stream from the guarded page to the WebSocket handshake.
      It is short-lived under ``NEXT_FRAMEWORK["REALTIME"]["TICKET_MAX_AGE"]``, see :ref:`topics-realtime`.

   ticket binding
      The rule that ties a ticket to the identity of the browser, a ``TicketBinding`` subclass named by ``NEXT_FRAMEWORK["REALTIME"]["TICKET_BINDING"]``.
      ``SessionBinding`` is the default, see :ref:`topics-realtime`.

   transport
      The connection a realtime stream travels over, SSE or WebSocket, which the page negotiates from ``NEXT_FRAMEWORK["REALTIME"]["TRANSPORTS"]``.
      Both carry the same frames, and SSE takes over when negotiation or the socket fails, see :ref:`topics-realtime`.

   tunnel
      The path that carries a form action over the open WebSocket for an action declared with ``transport="any"``.
      See :ref:`topics-realtime-tunnel`.

   UID
      The 20 hex characters that name an action in its dispatch URL, a 12-character digest of its scope key followed by an 8-character digest of the scope key and the action name.

   upstream event
      A small event a page sends to the server over its WebSocket, delivered to a handler registered with ``@on``.
      See :ref:`topics-realtime-upstream`.

   virtual route
      A directory with only ``template.djx`` and no ``page.py``.
      No Python module is invoked for the route itself, but ancestor ``layout.djx`` files still wrap it and co-located assets are still collected.

   zone
      A named slice of a page template wrapped in ``{% zone %}``.
      The server re-renders the slice standalone, and patches address it by its name.

   zone batch
      The tuple of zone names one partial request asks the server to render, carried in the ``X-Next-Zone`` header.
      A full page render carries no batch, which is what tells a page callable that every zone is about to render, see :doc:`/content/topics/context`.

   zone refresh
      The mark that a zone is stale, set by ``Patches.refresh()``, ``Next.partial.refresh()``, an accepted layer, or a :term:`resync`, after which the browser fetches the zone again with its own cookies.
      Its ``within`` is the window in which the refreshes of one zone share a GET.
      See :ref:`topics-partial-rendering-zones-refresh`.

See also
--------

.. seealso::

   :doc:`/content/intro/overview` for the introductory mental model.
   :doc:`/content/internals/overview` for the subsystem map.
