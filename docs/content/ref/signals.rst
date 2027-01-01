.. _ref-signals:

Signals reference
=================

Module summary
--------------

``next.signals`` is an aggregator that re-exports every framework signal.
Importing a signal from ``next.signals`` is equivalent to importing it from its subpackage.
Receivers connect through Django's :func:`~django.dispatch.receiver`, and :ref:`topics-signals` shows how a receiver waits for the commit.

Signal catalog
--------------

Every signal below is a Django ``Signal``.
The ``sender`` column lists the value passed to ``Signal.send``.
Receivers connected with a matching ``sender`` only fire for that sender.

A receiver that raises behaves differently by signal, and :ref:`topics-signals` states the failure contract.

Most of the catalog is built with ``use_caching=True``, which makes Django key the receiver lookup on a weak reference to the sender.
Code that sends one of those signals itself has to pass a weak-referenceable sender, so ``None``, a string, and an instance of a slots class without ``__weakref__`` all raise ``TypeError``.
Some signals stay uncached and accept any sender.
``provider_registered`` and ``settings_reloaded`` fire rarely enough that the weak-key bookkeeping buys nothing, and ``upstream_received`` keeps no cache.

The dispatch-time form signals (``action_dispatched``, ``action_hook_failed``, ``action_refused``, ``form_validation_failed``, ``wizard_step_submitted``, ``wizard_completed``, ``form_access_denied``) share the keyword arguments below.
``uid`` is the registry identity of the action, the value the dispatch URL and the ``data-next-action`` markup attribute carry, or ``None`` when a custom backend stores no uid in its meta.
``request`` is the live ``HttpRequest`` being dispatched and must not be retained past the receiver call.

Signals announce backends the framework builds from settings.
The shared-loader signals send the resolved class as the sender and carry ``config``, a copy of the settings entry, and ``instance``, the object the loader built from it.
``broker_backend_loaded`` uses the same payload shape for the selected realtime broker.
Each family owns its own signal rather than sharing one, so a receiver connected with ``sender=`` does not have to sort one family's classes out of another's.
``page_backend_loaded`` and ``component_backend_loaded`` are skipped on a reload that asks not to notify, which is what a caller reloading from inside a receiver passes.

.. list-table::
   :header-rows: 1
   :widths: 18 18 34 30

   * - Signal
     - Sender
     - Keyword arguments
     - When it fires
   * - ``action_dispatched``
     - ``FormActionDispatch``
     - ``action_name``, ``uid``, ``request``, ``form``, ``url_kwargs``, ``duration_ms``, ``response_status``, ``dep_cache``
     - After an action handler runs and its answer is built, once per stored wizard step, and once for the last step of a completed pass.
       A refusal sends ``action_refused`` instead, and an action whose transaction is rolled back without an exception sends neither.
       ``response_status`` is the status of the answer.
       A render that raises after the action has run sends the signal too, with the status its exception answers with.
       ``form`` is the bound form, or ``None`` for handler-only actions.
       ``duration_ms`` times the handler call and is ``0.0`` on a wizard step advance, which runs no handler.
       ``dep_cache`` is a copy of the dispatch dependency-injection cache.
   * - ``action_hook_failed``
     - ``FormActionDispatch``
     - ``action_name``, ``uid``, ``request``, ``url_kwargs``, ``event``, ``using``, ``hook``, ``error``
     - Once per commit hook or rollback hook of an action that raises.
       ``event`` is ``"commit"`` or ``"rollback"``.
       ``using`` is the database alias whose commit ran the hook, or ``None`` for a rollback hook.
       ``hook`` is the callable and ``error`` the exception it raised.
       See :ref:`topics-forms-signals-action-hook-failed`.
   * - ``action_refused``
     - ``FormActionDispatch``
     - ``action_name``, ``uid``, ``request``, ``form``, ``url_kwargs``, ``error``, ``step``
     - Once per refusal, after its transaction rolled back, for a ``ValidationError`` from the body of an ``on_valid``, a wizard ``done``, or a handler that takes a form, for a repeat of a form or of a last wizard step that is turned away, for a wizard page whose earlier answers changed, whose draft is gone, or whose pass is completed, and for a wizard step whose draft could not be saved.
       ``error`` is that ``ValidationError``.
       ``form`` is the bound form with the errors on it, or ``None`` for an action without a form, for a repeat whose first press used up the row or the right its form asks for, and when a wizard sends the visitor to another step.
       ``step`` is the wizard step, or ``None`` for an action that is no wizard.
       See :ref:`topics-forms-signals-action-refused` for the codes.
   * - ``action_registered``
     - Form action backend class
     - ``action_name``, ``uid``, ``form_class``, ``wizard_class``, ``file_path``, ``scope``, ``handler``
     - After the backend stores an action target for a name, and again for every declared action when the form action backends are rebuilt from a change to ``NEXT_FRAMEWORK``.
       Exactly one of ``handler``, ``form_class``, or ``wizard_class`` identifies the target, except the ``@action(form_class=...)`` path which supplies a handler and a form factory together.
       ``file_path`` is the module the form, wizard, or handler was declared in and ``scope`` is ``"page"`` or ``"shared"``, which together give a receiver a grouping key under the file-scoped model.
   * - ``asset_backend_loaded``
     - The asset backend class
     - ``config``, ``instance``
     - After one ``ASSET_BACKENDS`` entry is instantiated.
       An empty setting falls back to one default entry, which is announced the same way.
   * - ``asset_registered``
     - The asset backend that registered the file
     - ``asset``, ``collector``
     - After a file is registered with a backend and added to the collector.
   * - ``asset_unresolved``
     - ``AssetDiscovery``, or ``NextStaticFilesFinder`` for a static lookup
     - ``reference``, ``kind``, ``error``
     - When the asset backend cannot answer a reference a page or component names, or the finder meets a ``next/`` path no co-located source maps to.
       ``kind`` and ``error`` are ``None`` for a finder lookup.
       Fired only when a receiver for the sender is connected.
   * - ``batch_finished``
     - ``next.deps.Loader``
     - ``loader``, ``keys``, ``duration``, ``error``
     - As that batch call ends, ``duration`` in seconds and ``error`` the exception it raised or ``None``.
       Timed only while a receiver is connected when the call begins.
   * - ``batch_started``
     - ``next.deps.Loader``
     - ``loader``, ``keys``
     - As one batch call of a ``Loader`` begins, ``keys`` the number of keys it loads.
   * - ``boundary_failed``
     - The ``next.boundaries.contain`` function
     - ``id``, ``name``, ``addressing``, ``kind``, ``digest``, ``exception``, ``request``
     - Once per failure an error boundary contained, after it was logged or handed to ``BOUNDARIES["REPORTER"]`` and before its ``error.djx`` renders.
       ``addressing`` is ``"component"`` for a component boundary and ``"page"`` for a page boundary, ``kind`` is the ``ErrorKind`` before ``BOUNDARIES["KINDS"]`` hides it, and ``id`` is the boundary id its wrapper carries.
       ``name`` is the name of the component for a component boundary.
       A page boundary is named by the path of its ``loading.djx`` when it has one, streamed or rendered inline, and by the path of its ``error.djx`` otherwise, relative to ``BASE_DIR`` and absolute only for a file outside it, so ``boundary_settled`` and ``boundary_gate(page=...)`` name it the same way.
       ``request`` may be ``None`` outside a request.
       A deferred job that raised past its own boundary is announced the same way once its error UI renders, with the wire id of its wrapper.
   * - ``boundary_job_finished``
     - ``next.defer.Job``
     - ``id``, ``name``, ``addressing``, ``mode``, ``lane``, ``reason``, ``error``, ``run_ms``
     - Right after the body of a deferred job returned or raised, through ``send_robust``, on the same thread and in the same context as ``boundary_job_started``, once for every job that started.
       ``error`` is what the body raised past its error boundary and ``None`` when it returned, its error UI rendered or not, and ``run_ms`` the time the body ran.
   * - ``boundary_job_started``
     - ``next.defer.Job``
     - ``id``, ``name``, ``addressing``, ``mode``, ``lane``, ``reason``
     - Right before the body of a deferred job runs, through ``send_robust``, on the thread and in the context of that body, under its deadline and the connection state a pool thread replayed.
       A receiver that sets a context variable, such as the span of a tracer, leaves it set for the body and for ``boundary_job_finished`` of the same job.
       ``lane`` is the ``Lane`` the body runs on and ``reason`` the rule or verdict that placed it.
   * - ``boundary_jobs_cut``
     - ``next.defer.coordinator.machine.Machine``
     - ``response_id``, ``totals``, ``hung``
     - Once per response whose stream ran ``WRITE_GRACE`` past ``DEFER["DEADLINE"]`` and was cut.
       ``totals`` holds the counts ``page_stream_closed`` reports, and ``hung`` counts the request-lane jobs the cut left running.
   * - ``boundary_jobs_hung``
     - ``next.defer.coordinator.machine.Machine``
     - ``response_id``, ``jobs``, ``hung``
     - When a response ends while jobs still run on the loop lane, which the process keeps as orphans rather than holding the response.
       ``jobs`` names the ids of those jobs and ``hung`` is the number of orphans the process holds now, a gauge.
   * - ``boundary_settled``
     - ``next.defer.Job``
     - ``id``, ``name``, ``addressing``, ``mode``, ``state``, ``kind``, ``lane``, ``reason``, ``queue_ms``, ``run_ms``, ``request``
     - Once per deferred job of a response, on the request thread, as its outcome is spliced into the page, a nested job after its parent.
       ``state`` is ``"ready"`` or ``"error"``, ``kind`` the ``ErrorKind`` of an error and ``None`` otherwise, ``lane`` the ``Lane`` the job ran on and ``None`` for one that never started.
       ``reason`` is the rule or verdict that chose the lane, such as ``atomic``, ``pool``, or ``request_full``, both string enums that compare equal to their values.
       ``queue_ms`` is the time the job waited for its lane and ``run_ms`` the time its body ran.
       ``request`` may be ``None`` for a render outside a request.
   * - ``boundary_state_written``
     - ``next.defer.Job``
     - ``id``, ``written``, ``request``
     - Once per kind of request state a deferred job wrote, beside a warning on the ``next.defer`` logger.
       ``written`` is ``"session"`` for a session write, ``"session_key"`` for a new session key, ``"messages"`` for messages read and marked used, and ``"csrf"`` for a CSRF secret the job rotated, as ``rotate_token()`` does.
       Jobs share the request, so such writes are unsupported, and the signal names the job that made them.
   * - ``boundary_token_rejected``
     - The token backend class
     - ``reason``, ``request``, ``component``
     - Once per refused request, garbage included, through ``send_robust`` beside a log record on the ``next.defer`` logger at a bounded rate, so a receiver must stay cheap or it amplifies a flood.
       The record is an ``ERROR`` for a token storage that failed to answer and an ``INFO`` for an expired token, a version change, or claims the storage lost, while any other refusal logs a ``WARNING`` there and on ``django.security.BoundaryTokenError``.
       ``reason`` is a ``TokenRejection``, one of ``malformed``, ``signature``, ``expired``, ``version``, ``binding``, ``url_mismatch``, ``too_large``, ``storage_miss``, and ``storage_down``, and ``component`` the component the server resolved the request to.
       The client is told only whether the token expired, so the reason reaches logs and receivers alone.
   * - ``broker_backend_loaded``
     - The realtime broker class
     - ``config``, ``instance``
     - After the configured broker is created on first use.
       The manager lock is already released, so a receiver may read the broker again from any thread.
   * - ``coding_negotiated``
     - ``next.compression.manager.CompressionManager``
     - ``request``, ``response``, ``coding``
     - Once a response or stream negotiates a content coding from ``Accept-Encoding``.
       Fired only when a receiver is connected.
   * - ``collector_finalized``
     - The asset manager
     - ``collector``, ``page_path``, ``request``
     - When the asset manager begins injection, after template rendering completes.
       ``page_path`` is the file path of the rendered page.
       A standalone zone render does not fire this signal.
       ``request`` may be ``None`` outside a request.
   * - ``component_backend_loaded``
     - The component backend class
     - ``config``, ``instance``
     - After a component backend is created from its ``COMPONENT_BACKENDS`` entry.
       A ``reload(notify=False)`` builds the backends without sending it.
   * - ``component_registered``
     - ``ComponentRegistry``
     - ``info``
     - After a single component is registered.
       Not fired from the bulk path.
   * - ``component_rendered``
     - ``ComponentsManager``
     - ``info``, ``template_path``
     - After a component is rendered to HTML.
       ``template_path`` may be ``None`` for components without a template file.
   * - ``components_registered``
     - ``ComponentRegistry``
     - ``infos``
     - After a batch of components is registered.
       ``infos`` is the tuple of added components.
   * - ``compression_backend_loaded``
     - The codec backend class
     - ``config``, ``instance``
     - After one ``COMPRESSION["BACKENDS"]`` entry is instantiated, when the compression manager first needs its codecs and again once the ``COMPRESSION`` mapping changes.
       ``config`` is that entry as the project writes it, such as ``{"BACKEND": "next.compression.GzipBackend", "OPTIONS": {"LEVEL": 4}}``.
       A path that names no backend is skipped without it.
   * - ``consent_backend_loaded``
     - The consent backend class
     - ``config``, ``instance``
     - After the single ``CONSENT`` backend is built, on the first read of it and again after a settings reload drops the cached one.
   * - ``context_registered``
     - ``PageContextRegistry``
     - ``file_path``, ``key``
     - After a context function is attached to a page module.
   * - ``defer_backend_loaded``
     - The deferred-execution backend class
     - ``config``, ``instance``
     - After one ``DEFER`` backend is built from its ``EXECUTOR``, ``ADMISSION``, ``DELIVERY``, ``SERVER``, ``TOKENS``, or ``DEADLINE_CARRIER`` entry, on its first use and again after a settings reload drops it.
       ``config`` is that entry with its defaults filled in, ``BACKEND`` and ``OPTIONS`` included.
   * - ``field_validated``
     - The active partial protocol backend class
     - ``action_name``, ``uid``, ``request``, ``field_names``, ``error_count``
     - After a validate-only blur pass runs, always behind the action guard so unauthenticated validate traffic never reaches telemetry.
       ``field_names`` is the validated subset.
       ``error_count`` is the number of error messages that survived the scrub, across every row of a formset.
   * - ``form_access_denied``
     - ``FormActionDispatch``
     - ``action_name``, ``uid``, ``request``, ``layer``, ``reason``
     - When the access rule of the page tree, the origin page, a dynamic permission hook, a registered permission checked on the bound form, or the body of the action denies a request, never on the static guard path.
       ``layer`` is ``"page"``, ``"view"``, ``"object"``, or ``"handler"``, and a registered permission refused on the bound form is ``"object"`` with ``"denied"``.
       A ``PermissionDenied`` from the body of a handler, an ``on_valid``, or a wizard ``done`` is ``"handler"`` with ``"raised"``.
       ``reason`` is ``"raised"``, ``"denied"``, or ``"response"``, and a ``"page"`` denial is always ``"denied"``, for a refused access rule, a guard step that raised a 403, or a POST whose serving page lies outside the directory of an owner page that runs a guard step or loads a ``DObject`` row, a route with no page included.
       It is sent outside any transaction of the dispatch, once a denial on the bound row or from the body of the action has rolled back, so a receiver's writes and its :func:`~django.db.transaction.on_commit` hooks persist.
   * - ``form_backend_loaded``
     - The form action backend class
     - ``config``, ``instance``
     - After one ``FORM_ACTION_BACKENDS`` entry is instantiated, once per entry on the first load and again on every rebuild that a change to ``NEXT_FRAMEWORK`` triggers.
   * - ``form_validation_failed``
     - ``FormActionDispatch``
     - ``action_name``, ``uid``, ``request``, ``error_count``, ``field_names``
     - When the bound form fails validation during dispatch.
       A refusal sends ``action_refused`` instead.
   * - ``html_injected``
     - An ``AssetManager`` instance
     - ``html_before``, ``html_after``, ``collector``, ``placeholders_replaced``, ``injected_bytes``, ``request``
     - After placeholder replacement completes.
       ``placeholders_replaced`` is the tuple of replaced slot names.
       ``injected_bytes`` is the length delta.
   * - ``intercept_access_denied``
     - ``Intercept``
     - ``file_path``, ``target_file``, ``request``, ``status``, ``reason``
     - When the joined access rule of an intercept page refuses a zone GET over its target, or a form or action POST that the intercept serves, a refusal by the rule of the target included.
       ``file_path`` is the page of the intercept and ``target_file`` the ``page.py`` of the target.
       ``status`` is the status code of the refusal, and ``reason`` is ``"raised"`` for a ``PermissionDenied`` or an ``Http404`` and ``"response"`` for a login redirect or a response a guard step returned.
       A zone GET sends it once the refusal is rendered, and a POST sends it before the action runs.
   * - ``intercept_registered``
     - ``FilePageBackend``
     - ``target_file``, ``file_path``, ``marker``
     - Once per intercept rule, after the file router publishes the rules of a page tree to the intercept table.
       ``target_file`` is the ``page.py`` of the routed page the rule sits over, ``file_path`` is the page of the intercept, and ``marker`` is the prefix of its directory name, ``(.)``, ``(..)`` repeated once per level, or ``(...)``.
       A walk that began before a router reload and finished after it publishes nothing and sends nothing.
       A publish that repeats the rules the tree already holds sends nothing.
   * - ``message_dropped``
     - The realtime broker class
     - ``topic``, ``message``, ``count``
     - When a message reaches full stream queues and each of them drops its oldest message to make room.
       ``message`` is the new message, and ``count`` is the number of queues that dropped one for it.
       The hub of each event loop reports its own queues, and ``MemoryBroker`` reports the queues of its blocking streams.
   * - ``message_published``
     - The realtime broker class
     - ``topic``, ``message``, ``ephemeral``
     - After the broker accepts a publication.
       ``ephemeral`` is ``True`` for an unnumbered message, a presence snapshot, whose ``message.numbered`` is ``False`` and which never enters the replay log.
   * - ``metadata_registered``
     - ``PageMetadataRegistry``
     - ``file_path``, ``inherit``
     - After a ``@page.metadata`` callable is attached to a page module.
       ``inherit`` is the flag the registration carried.
   * - ``navigation_rendered``
     - ``next.router.navigation.Routing``
     - ``page_path``, ``purpose``, ``depth``, ``cut``, ``kept``, ``diverged_at``, ``reason``, ``streamed``, ``request``
     - Once per client router navigation or prefetch the page view rendered and answered with an envelope, never for one refused or answered before any render.
       ``purpose`` is ``navigate`` or ``prefetch``, ``depth`` is the ``PrefetchDepth`` of the prefetch, ``shell`` or ``full``, and ``None`` for a navigation, and ``cut`` is ``slot``, ``body`` or ``visit``, and ``kept`` the ids of the layouts kept on screen, outer first.
       ``diverged_at`` names the first layout that did not match, ``reason`` why, ``id``, ``digest``, ``head`` or ``declaration``, or ``clear`` for a response that clears the router and so keeps no layout, and both are ``None`` when every layout matched.
       ``streamed`` is ``True`` when deferred boundaries follow the envelope as an event stream.
   * - ``page_access_denied``
     - ``next.pages.access.PageAdmission``
     - ``file_path``, ``request``, ``status``, ``reason``
     - Once per request a page refuses, on every entry, the page, a zone, a navigation, a boundary reload, and a form action naming the page.
       ``reason`` is ``"login"``, ``"permission"``, ``"guard"``, ``"not_found"``, or ``"bad_request"``, and ``status`` the status of the answer.
       An intercepting page that serves a zone GET or a form POST and refuses it is the ``file_path``, whether its own chain or the rule of its target refused, and ``intercept_access_denied`` follows.
       A guard step asked again after a form handler sends nothing, and neither does a broken access chain, which answers its import error.
       It is sent with ``send_robust``, so a raising receiver is logged and never turns the refusal into a 500.
   * - ``page_backend_loaded``
     - The page backend class
     - ``config``, ``instance``
     - After one ``PAGE_BACKENDS`` entry is instantiated, once per entry on the first load and on every manager reload.
       A ``reload(notify=False)`` builds the backends without sending it.
   * - ``page_rendered``
     - ``Page``
     - ``file_path``, ``duration_ms``, ``styles_count``, ``scripts_count``, ``context_keys``, ``purpose``, ``depth``
     - After ``Page.render`` produces HTML and injects assets.
       ``duration_ms`` times the render.
       ``context_keys`` is the tuple of context keys.
       ``purpose`` is the ``Purpose`` of ``request.next``, ``document`` by default, ``navigate``, ``prefetch`` or ``speculation``.
       ``depth`` is the ``PrefetchDepth`` of ``request.next``, ``shell`` or ``full`` for a router prefetch and ``None`` for any other request.
       ``depth`` does not count visits, so see :ref:`topics-router-prefetch-visits` for how to count them.
       Fired only when a receiver for ``Page`` is connected, and the ``duration_ms`` timer runs under the same gate.
   * - ``page_stream_closed``
     - ``next.defer.StreamingPageResponse``, or ``next.defer.PartialStream`` for a partial response
     - ``page_path``, ``sent``, ``failed``, ``late``, ``shed``, ``timeouts``, ``abandoned``, ``cancelled``, ``dropped``, ``flushed``, ``cut``, ``duration_ms``, ``aborted``, ``partial``, ``request``
     - Once per streamed page or streamed partial response when its body ends, after the closing tags or the ``end`` event are written or when the reader left.
       ``sent`` counts the chunks or boundary frames written and ``failed`` those settled as an error, ``late`` and ``shed`` count the jobs that missed the deadline or were shed.
       ``timeouts`` counts the jobs settled as ``timeout``, ``abandoned`` the running jobs left behind when the stream ended, ``cancelled`` the queued jobs that never started, and ``dropped`` the settled outcomes never written.
       ``cut`` is ``True`` when the stream ran ``WRITE_GRACE`` past ``DEFER["DEADLINE"]`` and was ended, which also logs a ``WARNING`` on the ``next.defer`` logger and sends ``boundary_jobs_cut``.
       A cut writes every settled outcome in its last write, which ``flushed`` counts, and closes each boundary still loading with its timeout UI.
       ``aborted`` is ``True`` when the reader left before the end or the jobs were cancelled.
       Under ASGI it is sent through ``asend_robust`` from the server loop, unless the server closed the response from a thread, which sends it there.
       The response owns the stream slot counted against ``MAX_STREAMS`` from the moment the view admits it, and releases it exactly once, as the body ends, as the response closes, or as a response never read is garbage collected.
   * - ``page_stream_declined``
     - ``next.defer.DeliveryPolicy``
     - ``delivery``, ``reason``, ``server_reason``, ``partial``, ``request``
     - Once per page or partial response whose deferred jobs are assembled inline, as the delivery is settled.
       The delivery is decided once per response, so a response sends either this signal or ``page_stream_opened``, and a router navigation that streams as a partial response sends only the latter.
       ``delivery`` is ``Delivery.INLINE``, ``reason`` the row of the delivery policy that held the stream back, such as ``buffered`` or ``sync_worker``, and ``server_reason`` the fact behind the answer of the server probe, such as ``wsgi.multithread`` or a buffering mark.
       A ``HEAD`` request, a shell prefetch, and a streamed response send nothing.
       Fired only when a receiver for ``DeliveryPolicy`` is connected.
   * - ``page_stream_opened``
     - ``next.defer.StreamingPageResponse``, or ``next.defer.PartialStream`` for a partial response
     - ``page_path``, ``delivery``, ``reason``, ``boundaries``, ``request_lane``, ``partial``, ``request``
     - Once per streamed page or streamed partial response, when the server starts reading its body and before the first byte is written.
       A response closed or dropped before its body starts sends neither this signal nor ``page_stream_closed``.
       ``partial`` is ``True`` for a zone, poll, layer or boundary reload answered as an event stream.
       ``delivery`` is ``Delivery.STREAM`` and ``reason`` the policy's reason for it.
       ``boundaries`` is a tuple of ``(name, mode)`` pairs, one per boundary of the shell, the pairs the ``X-Next-Boundaries`` debug header lists.
       ``request_lane`` is the request-lane rule that pins a job of the page, such as ``atomic``, and ``None`` when no rule does.
       It is read as the body starts, once the transactions the view closed have committed, so it names the lane the jobs run on.
       Under ASGI it is sent through ``asend_robust`` from the server loop, so a synchronous receiver runs on the request thread and an async one on the loop.
   * - ``partial_backend_loaded``
     - The partial protocol backend class
     - ``config``, ``instance``
     - After the single configured protocol backend is built, on the first read of it and again after a settings reload drops the cached one.
   * - ``patch_op_registered``
     - ``PatchOpRegistry``
     - ``name``
     - After a custom patch verb is registered through ``register_patch_op``.
   * - ``permission_registered``
     - ``PermissionRegistry``
     - ``name``, ``predicate``
     - After ``add_perm`` binds a predicate to a permission name or rebinds the name to a redefined one, and not when the same predicate is added again.
       ``predicate`` is the ``Predicate`` the registry holds for ``name``.
   * - ``provider_registered``
     - The ``RegisteredParameterProvider`` subclass
     - none
     - When a ``RegisteredParameterProvider`` subclass is added to the auto-registry.
   * - ``publish_failed``
     - ``BrokerBackend``
     - ``topic``, ``envelope``, ``error``, ``deferred``
     - When the broker refuses a publication, which the next publication on the topic owes as a gap.
       ``deferred`` is ``True`` for a publication that waited for the commit of its transaction.
   * - ``response_compressed``
     - ``next.compression.manager.CompressionManager``
     - ``response``, ``coding``, ``size``, ``compressed_size``
     - Once a buffered body is compressed, before the framework keeps the smaller of the two bodies.
       Fired only when a receiver is connected.
   * - ``route_registered``
     - ``FilePageBackend``
     - ``url_path``, ``file_path``
     - After a URL pattern is created for a discovered page.
   * - ``router_backend_loaded``
     - The cut, digest or shed backend class
     - ``config``, ``instance``
     - After the ``ROUTER["CUT"]``, ``ROUTER["DIGEST"]`` and ``ROUTER["SHED"]`` backends are built, once each, on the first navigation or routed document and again after a settings or route reload drops them.
       ``config`` holds the one ``ROUTER`` key the backend was built from, such as ``{"CUT": "next.router.VerifiedCut"}``.
   * - ``router_cleared``
     - ``next.router.navigation.Routing``
     - ``reason``, ``request``
     - Once per request whose response tells the client router to drop its snapshots and its prefetched answers with ``X-Next-Router: clear``.
       ``reason`` is ``login`` or ``logout`` from the auth signals, ``session`` for a session key that changed during the request, or what ``router_clear(request, reason)`` passed, ``policy`` by default.
       A login, a logout, and a ``router_clear`` call send it whether the router is on or off.
       With the router off a changed session key sends it only from an action.
   * - ``routes_reloaded``
     - The route manager class
     - none
     - After ``route_manager.reload()`` rebuilds the pattern set, and after a first load only when that load read the routes itself.
   * - ``scripts_registered``
     - ``ScriptsRegistry``
     - ``root``, ``source``, ``scripts``
     - When the scripts manager registers the ``scripts.py`` of a page tree, on discovery, after a reload, and again when the file changes under ``DEBUG``.
       ``source`` is the ``ScriptsSource``, with the ``path`` of the file and any import ``error``, and ``scripts`` its tuple of ``Script`` values.
       A tree without a ``scripts.py`` sends nothing.
   * - ``settings_reloaded``
     - ``NextFrameworkSettings``
     - none
     - After ``NextFrameworkSettings.reload`` drops its caches.
       Every receiver runs even when one raises, so a receiver that validates a settings value never leaves the managers behind it holding state built from the settings that reload discarded.
       The first error reaches the caller that asked for the reload once the chain is done.
   * - ``sitemap_backend_loaded``
     - The sitemap backend class
     - ``config``, ``instance``
     - After one ``SEO["SITEMAP_BACKENDS"]`` entry is instantiated, once per entry on every manager reload.
   * - ``sitemap_items_registered``
     - ``SitemapItemsRegistry``
     - ``entry``
     - On every registration of an ``@sitemap.items`` callable, with the entry the registry stored.
   * - ``sse_stream_closed``
     - The concrete stream class
     - ``request``, ``duration_ms``, ``envelopes_sent``
     - When a patch event stream ends, its source exhausted or the client gone.
       ``envelopes_sent`` counts envelope frames yielded to Django's response iterator.
       It does not confirm network delivery after a disconnect.
       A streamed partial response sends ``page_stream_closed`` instead.
   * - ``sse_stream_opened``
     - The concrete stream class
     - ``request``
     - When iteration starts and the first stream frame is about to be sent.
       A streamed partial response sends ``page_stream_opened`` instead.
   * - ``stream_subscribed``
     - ``type(connection)``, so ``TopicStream`` or ``TopicSocket``
     - ``transport``, ``topics``, ``connection``, ``request``, ``subject``, ``user``
     - Right after a stream enters its broker subscription.
       ``transport`` is ``"sse"`` or ``"ws"``, ``topics`` the tuple of topics the subscription joined, and ``connection`` the ``TopicStream`` or ``TopicSocket`` itself.
       An SSE stream carries its ``HttpRequest``, the ``user`` of that request, which is ``None`` without ``AuthenticationMiddleware``, and a ``subject`` of ``None``.
       The stream puts the request's session behind a view that ignores a rotation and a flush, so a receiver that loads ``request.user`` leaves the session key as it is.
       A user set by any middleware stays on the request untouched.
       A WebSocket carries the opaque ``subject`` and the ``user`` of its handshake and a ``request`` of ``None``.
       No argument carries the credential, though ``connection`` is the ``TopicSocket``, so server code reaches ``connection.handshake.credential`` only on purpose.
       The request must not be retained past the receiver call.
   * - ``stream_unsubscribed``
     - ``type(connection)``, so ``TopicStream`` or ``TopicSocket``
     - ``transport``, ``topics``, ``connection``, ``duration``, ``reason``
     - When a stream that opened while a receiver listened to either lifecycle signal leaves its topics, once per stream.
       ``duration`` is the seconds the subscription stayed open on the bound clock and ``reason`` an ``UnsubscribeReason``.
   * - ``template_loaded``
     - ``Page``
     - ``file_path``
     - After a template source is registered on a page.
   * - ``upstream_received``
     - The handler of the matched ``@on``
     - ``upstream``
     - Before the handler of an ``up`` frame runs, once the topic grant and the access recheck passed.
       ``upstream`` is the ``Upstream`` the handler gets, and a raising receiver is logged while the handler still runs.
   * - ``upstream_rejected``
     - ``type(socket)``, so ``TopicSocket``
     - ``topic``, ``name``, ``reason``, ``connection``, ``subject``
     - When an ``up`` frame is not delivered.
       Every reason but ``limit`` is reported before the ``ack`` goes out, while a ``limit`` refusal sends its ``ack`` or ``error`` frame first and reports from a task.
       ``reason`` is the ``UpstreamError`` the ack carries, ``limit``, ``too_big``, ``topic``, ``denied``, ``unknown``, ``timeout``, or ``internal``, and an event without an ``id`` is reported too.
       ``topic`` and ``name`` are what the client sent, unchecked, so a receiver that labels metrics with them bounds their values first.
       ``connection`` and ``subject`` are the ``Upstream.connection`` and ``Upstream.subject`` a handler would have seen.
   * - ``watch_specs_ready``
     - ``iter_all_autoreload_watch_specs``
     - ``specs``
     - After the reloader resolves the full list of watch specs.
   * - ``wizard_backend_loaded``
     - The wizard backend class
     - ``config``, ``instance``
     - After the single ``FORM_WIZARD_BACKEND`` entry is built, on the first read of it and again after a settings reload drops the cached one.
   * - ``wizard_completed``
     - The wizard class
     - ``cleaned_data``, ``uid``, ``request``
     - Once the wizard ``done`` method returned for the final step and the action transaction committed, whatever status its response carries.
       A refusal, an exception from ``done``, and a failed commit skip the signal and keep the saved drafts.
       ``cleaned_data`` is the merged mapping passed to ``done``.
   * - ``wizard_step_submitted``
     - The wizard class
     - ``step``, ``cleaned_data``, ``uid``, ``request``
     - After a ``FormWizard`` step validates and is stored, and for the last step once the pass completes.
       ``cleaned_data`` is a copy of that step's validated data.
   * - ``zone_registered``
     - The compiled page template class
     - ``template``, ``zone_name``, ``reload``
     - Once per zone of a compiled composed template, when its named zones are first read.
       ``reload`` is ``"keep"`` or ``"loading"``.
   * - ``zone_rendered``
     - ``ZoneRenderResult``
     - ``zone_name``, ``page_path``, ``request``, ``duration_ms``
     - After a zone body renders for a partial request.
       ``duration_ms`` times the render of that zone's body alone, without the context build, and the timer runs only while a receiver is connected.
   * - ``zone_shed``
     - ``next.router.navigation.Routing``
     - ``page_path``, ``waited_ms``, ``request``
     - Once per client router prefetch or safe zone read answered ``429`` before any render, because ``ROUTER["SHED"]`` shed it, by default as the oldest job in the pool queue waited past ``QUEUE_TIMEOUT``.
       ``waited_ms`` is the wait the shed reported.

.. _ref-signals-stream-lifecycle:

Stream lifecycle
----------------

A stream announces itself once it holds a broker subscription and again when it lets go, over SSE and over a WebSocket alike.
The pair brackets the life of one ``TopicStream`` response or one ``TopicSocket``, so a receiver counts live streams, times their length, or tells how they ended.
A stream sends ``stream_unsubscribed`` at most once, and only if it opened while a receiver listened to ``stream_subscribed`` or ``stream_unsubscribed``.
A receiver of ``stream_unsubscribed`` alone therefore hears every stream that opened after it connected.

A receiver connected while a stream is open sees that stream close only when another receiver listened to either signal as the stream opened.
A counter never drops below zero when its receivers listen to both signals from the start.
A stream refused before it subscribes, by a failed ticket or a denied topic, sends neither signal.
Nothing is sent or timed while no receiver listens.

``reason`` is a member of ``UnsubscribeReason``, a ``StrEnum`` that compares equal to its string.

.. list-table::
   :header-rows: 1
   :widths: 16 42 42

   * - Reason
     - SSE
     - WebSocket
   * - ``client``
     - The browser disconnected.
       Django cancels the response on ``http.disconnect``, and a cancellation reads as the client leaving.
     - The peer closed, stopped reading, or a send failed.
   * - ``cancelled``
     - Never used.
     - The serving task was cancelled.
   * - ``revoked``
     - The session or the topic grant failed a recheck.
     - The socket closed with ``4401`` or ``4403``.
   * - ``error``
     - The broker connection failed, a stage raised, or an access recheck got no answer with no grant to stand on.
     - The broker connection or the transport failed, a stage raised, or an access recheck got no answer with no grant to stand on.
   * - ``server``
     - The broker subscription ended on its own.
     - The broker subscription ended, ``WebSocketApp.shutdown()`` sent the socket away, or the socket closed for a protocol violation, a rate limit, or an oversized frame.
       A server that closes its sockets itself, as uvicorn does at shutdown, reads as ``client``.

The receiver below keeps the number of live streams per transport in each process.
Connect it from ``AppConfig.ready`` by importing the module there.

.. code-block:: python
   :caption: observability/streams.py

   import logging
   import threading
   from collections import Counter

   from django.dispatch import receiver

   from next.realtime.signals import UnsubscribeReason
   from next.signals import stream_subscribed, stream_unsubscribed

   logger = logging.getLogger(__name__)
   live: Counter[str] = Counter()
   lock = threading.Lock()

   @receiver(stream_subscribed)
   def stream_opened(sender, transport, topics, **kwargs) -> None:
       with lock:
           live[transport] += 1

   @receiver(stream_unsubscribed)
   def stream_closed(sender, transport, topics, duration, reason, **kwargs) -> None:
       with lock:
           live[transport] -= 1
       if reason is UnsubscribeReason.ERROR:
           logger.warning("stream on %s failed after %.1fs", topics, duration)

A receiver of a WebSocket or of an async stream runs on the event loop when it is async, and a synchronous one runs on a worker thread, so a receiver shared by both guards its state with a lock as above.
A receiver that raises an ``Exception`` does not end the stream, because both signals go out with ``send_robust``.
Every other realtime signal except ``broker_backend_loaded`` goes out the same way.
The error is logged at ``ERROR`` on the ``next.realtime.signals`` logger with the transport and the topics, and Django logs it on ``django.dispatch`` as well.
A ``CancelledError`` from a receiver is not swallowed.

Subpackage signals
------------------

The aggregator ``next.signals`` forwards from the modules below.

Pages
~~~~~

.. automodule:: next.pages.signals
   :members:

Components
~~~~~~~~~~

.. automodule:: next.components.signals
   :members:

URLs
~~~~

.. automodule:: next.urls.signals
   :members:

Forms
~~~~~

.. automodule:: next.forms.signals
   :members:

Assets
~~~~~~

.. automodule:: next.assets.signals
   :members:

Realtime
~~~~~~~~

.. automodule:: next.realtime.signals
   :members:

Partial rendering
~~~~~~~~~~~~~~~~~

.. automodule:: next.partial.signals
   :members:

SEO
~~~

.. automodule:: next.seo.signals
   :members:

Scripts
~~~~~~~

.. automodule:: next.scripts.signals
   :members:

Consent
~~~~~~~

.. automodule:: next.consent.signals
   :members:

Dependencies
~~~~~~~~~~~~

.. automodule:: next.deps.signals
   :members:

Permissions
~~~~~~~~~~~

.. automodule:: next.permissions.signals
   :members:

Server
~~~~~~

.. automodule:: next.server.signals
   :members:

Configuration
~~~~~~~~~~~~~

.. automodule:: next.conf.signals
   :members:

Router
~~~~~~

.. automodule:: next.router.signals
   :members:

Boundaries, deferred boundaries, and compression
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

``boundary_failed`` is defined in ``next.boundaries.signals``.
``boundary_job_started``, ``boundary_job_finished``, ``boundary_jobs_cut``, ``boundary_jobs_hung``, ``boundary_settled``, ``boundary_state_written``, ``boundary_token_rejected``, ``page_stream_opened``, ``page_stream_closed``, ``page_stream_declined``, and ``defer_backend_loaded`` are defined in ``next.defer.signals``, and ``coding_negotiated``, ``compression_backend_loaded``, and ``response_compressed`` in ``next.compression.signals``.

See also
--------

.. seealso::

   :doc:`/content/topics/signals` for receiver patterns and testing helpers.
