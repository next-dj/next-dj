.. _topics-forms-backends:

Action backends
===============

A form action backend stores registered actions, generates their URL patterns, and dispatches submissions to handlers.
The framework ships ``RegistryFormActionBackend`` and lets a project subclass it.

.. contents::
   :local:
   :depth: 2

Overview
--------

A backend owns the full lifecycle of every action it registers.
It is not a middleware step in a chain.
The setting ``NEXT_FRAMEWORK["FORM_ACTION_BACKENDS"]`` lists the active backends, each as a dict with a ``BACKEND`` dotted path.

The default value registers one backend.

.. code-block:: python
   :caption: framework default

   NEXT_FRAMEWORK = {
       "FORM_ACTION_BACKENDS": [
           {
               "BACKEND": "next.forms.RegistryFormActionBackend",
               "OPTIONS": {"SHAPER": "next.partial.FormShaper"},
           },
       ]
   }

Most projects never change this.
A custom backend is the right tool when every dispatch needs an extra step such as audit logging or rate limiting.

How backends are instantiated
-----------------------------

``FormActionManager`` builds one backend instance per entry in ``FORM_ACTION_BACKENDS``, through the same loading helper every backend family shares.
The helper imports the ``BACKEND`` dotted path, checks the class against ``FormActionBackend``, and calls it with the whole config dict, including ``BACKEND`` and any ``OPTIONS``.

.. code-block:: python
   :caption: what the loader does per entry

   backend_class = import_class_cached(config["BACKEND"])
   backend = backend_class(config)

The constructor receives the full entry, not only ``OPTIONS``.
``FormActionBackend.__init__`` reads the response shaper from ``OPTIONS["SHAPER"]``, and ``RegistryFormActionBackend.__init__`` forwards the entry to it, so a subclass that reads no options needs no constructor at all.
A backend that reads an option declares a constructor, forwards the entry to ``super().__init__``, and pulls ``OPTIONS`` out of it.

.. code-block:: python
   :caption: reading OPTIONS in a custom backend

   from typing import Any

   from next.forms import RegistryFormActionBackend

   class ThrottledBackend(RegistryFormActionBackend):
       def __init__(self, config: dict[str, Any] | None = None) -> None:
           super().__init__(config)
           options = (config or {}).get("OPTIONS", {})
           self._rate = options.get("RATE_PER_MINUTE", 60)

An entry that names no importable ``FormActionBackend`` subclass is logged and skipped, so one broken entry costs its own backend and the rest of the list still loads.
A backend that answers ``ImproperlyConfigured`` from its own ``__init__`` is skipped the same way, while any other exception a constructor raises is a bug in that backend and reaches the caller.

When every entry fails, the manager keeps rereading the setting instead of caching an empty list, so a corrected dotted path takes effect on the next access.
Asking such a manager for a backend raises ``ImproperlyConfigured`` naming how many entries were tried, and the ``next.backends`` logger holds the reason each one was skipped.
The action lookups ``get_action_url``, ``get_action_meta``, and ``require_action_meta`` raise the same error rather than reporting an unknown action, so a load failure never reads as a missing ``@action`` import.

Every entry that builds sends ``form_backend_loaded``, the one observable hook in the loader.
The sender is the resolved backend class, and the payload carries ``config``, a copy of the settings entry, and ``instance``, the object the loader built from it.
A skipped entry sends nothing, so a receiver counting the signal counts the backends the site actually serves.
See :ref:`topics-forms-signals-form-backend-loaded` for the receiver contract.

The manager rebuilds the list from ``NEXT_FRAMEWORK`` on the first access after every change to it, whether ``override_settings``, :func:`next.testing.override_next_settings`, or a settings reload makes the change, and leaving an override rebuilds the earlier configuration.
It records every action declared through it or through the decorators, and registers each one again on the first backend of the new list in declaration order, which sends ``action_registered`` and ``form_backend_loaded`` again.
An action registered directly on a backend instance stays with that instance and does not survive a rebuild.

The backend contract
--------------------

A backend subclasses ``next.forms.FormActionBackend``, an abstract base class with the abstract methods below.

``register_action(registration)``.
   Records an action from the ``@action`` decorator, a class-bound form, or a ``FormWizard``.
   The single argument is an ``ActionRegistration`` carrying the ``name``, the declaration-site ``file_path``, the ``scope``, and the action target as one of ``handler``, ``form_class``, or ``wizard_class``.
   A lookup that carries no page scope resolves a bare name to the first registration that used it.
   A registration whose ``claims_name_binding`` is ``True`` takes that binding over instead, which is how :func:`next.testing.override_form_action` displaces the action it stands in for.
   The flag defaults to ``False``, so every ordinary registration keeps the first-wins rule.

``get_action_url(action_name, *, page_path=None)``.
   Returns the reverse URL for an action name.
   With ``page_path=None`` the lookup uses the global name index.
   Passing the declaring page file path narrows the lookup to that page's scope, which disambiguates page-scoped actions that share a name across pages.

``generate_urls()``.
   Returns the URLconf entries for every registered action.
   It returns the same view objects on each call, because :checkcode:`next.urls.E020` identifies the form action endpoint by its view.
   The bundled backend contributes a single catch-all route even while it holds no actions, so a submission reaches its ``dispatch`` before the declaring module has run.
   The ``registry_empty`` hint of ``FormActionNotFoundError``, described in :doc:`/content/ref/forms`, names an empty registry on a lookup by name.

``dispatch(request, uid)``.
   Runs the handler for the given action UID and returns an ``HttpResponseBase``.

The base class also offers the optional override points below.

- ``get_meta``
- ``iter_actions``
- ``clear_registry``
- ``snapshot``
- ``restore``
- ``render_invalid_page``
- ``shape_response``

``get_meta`` and multi-backend routing
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

``get_meta(action_name, page_path=None)`` returns the stored ``ActionMeta`` for a name, or ``None`` when this backend does not own it.
``ActionMeta`` is a frozen dataclass.
The fields ``name``, ``uid``, ``file_path``, and ``scope`` are required.
The fields ``handler``, ``form_class``, ``wizard_class``, ``guard``, ``public``, ``requires_runtime``, ``repeatable``, ``transport``, and ``atomic`` take defaults.
The ``guard`` value is the ``ActionGuard`` built from the declared ``login_required`` and ``permission_required`` requirements, ``None`` when the action declares none, so a custom backend can inspect the access rules of any action it stores.

The base implementation returns ``None``.
``RegistryFormActionBackend`` returns the meta from its in-memory registry.

``get_meta`` is the routing key for the namespace build and the uid stamping when more than one backend is configured.
``FormActionManager`` asks each backend's ``get_meta`` in order and routes those concerns to the first backend that answers with a non-``None`` meta.
The URL reverse takes a different path.
The manager calls each backend's ``get_action_url`` in order and returns the first answer, collecting ``FormActionNotFoundError`` suggestions along the way, so ``get_meta`` plays no part in it.
The delegating method ``FormActionManager.get_action_meta`` exposes the meta resolution, and the ``{% form %}`` tag calls it to stamp the meta's ``uid`` onto the ``data-next-action`` attribute of the rendered ``<form>`` element.
A custom backend whose ``get_meta`` returns ``None`` for its own actions still resolves their URLs through ``get_action_url``, so the ``{% form %}`` tag renders the form element.
That form renders without ``data-next-action`` and without a bound form instance, and the dispatch-time signals carry ``uid=None``.
Return a truthy meta for owned names to restore the attribute, the bound form, and the uid.
A backend that defers entirely to ``RegistryFormActionBackend`` need not override ``get_meta``.

``iter_actions`` and the system checks
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

``iter_actions()`` yields the ``ActionMeta`` of every action the backend owns.
The base implementation yields nothing, and ``RegistryFormActionBackend`` yields its registry entries in registration order.
The forms system checks that inspect registered actions, the wizard checks including :checkcode:`next.forms.E012`, the component-widget checks, the guard check, and the message check, walk every configured backend through this hook, so a backend that stores its own actions should implement it, or those actions stay invisible to ``manage.py check``.
A subclass of ``RegistryFormActionBackend`` inherits a working implementation.

``clear_registry`` and test isolation
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

``clear_registry()`` drops every action the backend stores.
``FormActionManager.clear_registries`` calls it on each configured backend and also drops the declarations the manager records, so a later rebuild registers nothing again.
``FormActionManager.reload()`` rebuilds the backend list from settings instead and registers every recorded declaration on the new first backend.
The base implementation does nothing, because a backend that answers each lookup from its source holds nothing to drop.
Implement it in a backend that keeps its own store, or its actions survive an isolation reset and leak into the next test.

``snapshot`` and ``restore``
~~~~~~~~~~~~~~~~~~~~~~~~~~~~

``snapshot()`` returns an opaque token holding the actions the backend stores, and ``restore(token)`` puts them back.
The token is never inspected by the framework, so a backend returns whatever suits its storage and receives its own object back.
The base implementation returns ``None`` and ignores it again on restore, which is the right behaviour for a backend that keeps no state of its own.
``RegistryFormActionBackend`` returns a ``RegistryBackendSnapshot``, an immutable copy of its registry maps, and raises ``TypeError`` for a token it never handed out rather than restoring part of a state it cannot read.

The pair is what lets a test register extra actions and roll them back afterwards, which is how :func:`next.testing.override_form_action` restores the registry when its block ends.
It reaches the pair through ``form_action_manager.snapshot_actions()`` and ``restore_actions(snapshot)``, which cover every configured backend rather than the first one and keep the ``version`` token in step.
The ``ActionsSnapshot`` that ``snapshot_actions()`` returns holds the declarations the manager records and the token of every loaded backend.
``restore_actions`` puts the declarations back, and hands each token back to its backend when the same backends are still loaded.
When the backends were rebuilt since the snapshot, it drops them instead, and the next access rebuilds the list from settings and registers the restored declarations on it.

Shaping the response
~~~~~~~~~~~~~~~~~~~~

Every outcome of the dispatch pipeline leaves through a call to the backend's ``shape_response(request, outcome)``.
A value an ``on_invalid`` hook returns answers in place of the ``INVALID`` outcome, a redirect as a ``RESULT`` outcome and any other value without that call, see :ref:`topics-forms-actions-on-invalid`.
A denial makes an outcome only when it is a redirect, so a 403 or another response of a guard step or a permission hook skips the call as well.
The ``outcome`` is an ``ActionOutcome``, a frozen keyword-only dataclass whose ``kind`` field is an ``ActionOutcomeKind`` member.
``RESULT`` marks a handler return value or the redirect of an ``on_invalid`` hook, ``INVALID`` marks a failed validation or a refusal shown on its form, and ``WIZARD_ADVANCE`` marks a wizard that sends the visitor to another step.
``DENIED`` marks a redirect sent in place of an action that never ran or did not run to its end, such as the login redirect of a guard, and ``raw`` holds that redirect.
``RUNNING`` marks a repeat of a form whose first press is still under way, and the page it shows keeps the number of the posted form, see :ref:`topics-forms-actions-repeats`.
A repeat that gets the first answer is a ``RESULT`` with ``replayed`` set, and its ``form`` is ``None``.
A successful submission is always a ``RESULT`` outcome, including a handler that returns ``None``, so a backend keying off ``INVALID`` only ever sees a form that carries errors.
The other fields carry what each kind needs.

- The ``action_name`` and ``uid``.
- The ``raw`` handler return value, or the redirect of a denial or of an ``on_invalid`` hook.
- The bound failing ``form``.
- The resolved ``url_kwargs``.
- The wizard ``redirect_to`` target.
- The live ``wizard`` instance.
- The ``replayed`` flag of an answer that repeats an earlier press.

On ``INVALID`` and ``RUNNING`` outcomes the ``page_path`` and ``origin`` fields carry the identity of the origin page that the dispatcher resolved from the posted ``_next_form_origin`` field, and a ``page_path`` of ``None`` makes the default envelope answer HTTP 400.
The dataclass may grow fields over time, so construct an ``ActionOutcome`` with keywords only.

The base implementation hands the outcome to ``self.shaper``, the ``ResponseShaper`` the entry's ``OPTIONS["SHAPER"]`` names, and the default ``next.partial.FormShaper`` answers a partial request with a patch envelope.
Only an outcome the shaper declines with ``None`` reaches ``FormActionDispatch.shape_response``, the default full-page envelope.
An override that calls neither ``super().shape_response`` nor ``self.shaper.shape`` therefore disables the partial envelopes for every action the backend dispatches, which :checkcode:`next.partial.W002` warns about, see :doc:`/content/topics/partial-rendering/how-it-works`.
On the default full-page path an invalid submission re-renders the origin page with HTTP 200, the ``X-Next-Form: invalid`` header, and the ``X-Next-Action`` header when the outcome carries a ``uid``.
A ``RUNNING`` outcome gets the same page and headers there, and the envelope of ``FormShaper`` for it is a 409 with ``X-Next-Form: running`` and ``Retry-After``.
A wizard advance redirects with HTTP 302, and a denial sends its redirect as it is.
All of them are behaviour of the default backend, not a guarantee of the endpoint.
A custom backend may answer with any envelope.
The ``X-Next-*`` header namespace is reserved for the framework.

A ``RESULT`` outcome that carries a bound ``form`` and a ``raw`` value of ``None`` makes the default envelope re-render the origin page internally, through ``render_invalid_page`` with ``form=None``.
A handler-only action carries no form, so the same ``None`` answers HTTP 204 instead.
That success re-render carries no ``X-Next-*`` headers and never re-enters ``shape_response``, so an envelope override observes it only as the original ``RESULT`` call.

A shaper of its own changes the envelope without a backend subclass.
The one below answers an invalid submission that asks for JSON with the form errors and leaves every other outcome to ``FormShaper``.

.. code-block:: python
   :caption: api/shapers.py

   from django.http import HttpRequest, HttpResponseBase, JsonResponse

   from next.forms import ActionOutcome, ActionOutcomeKind, FormActionBackend
   from next.partial import FormShaper

   class JsonErrorShaper(FormShaper):
       def shape(
           self, backend: FormActionBackend, request: HttpRequest, outcome: ActionOutcome
       ) -> HttpResponseBase | None:
           form = outcome.form
           wants_json = request.headers.get("Accept") == "application/json"
           if wants_json and outcome.kind is ActionOutcomeKind.INVALID and form is not None:
               return JsonResponse({"errors": form.errors.get_json_data()}, status=422)
           return super().shape(backend, request, outcome)

.. code-block:: python
   :caption: settings.py

   NEXT_FRAMEWORK = {
       "FORM_ACTION_BACKENDS": [
           {
               "BACKEND": "next.forms.RegistryFormActionBackend",
               "OPTIONS": {"SHAPER": "api.shapers.JsonErrorShaper"},
           }
       ],
   }

The backend builds the shaper without arguments and shares it across requests, so a shaper keeps no state of its own.
A shaper written without ``FormShaper`` defines ``shape``, ``partial``, ``validating``, and ``validate``, see :doc:`/content/ref/forms`.
One that patches the page for a client of its own answers true from ``partial`` for the requests of that client, since a body kept for a repeat goes back only to a request answered the same way.
:checkcode:`next.forms.E024` reports a path that does not name a ``ResponseShaper`` class.

Customisation splits by what changes.
Override ``render_invalid_page`` when only the page HTML changes.
The default envelope calls it on the invalid branch with the bound failing form, and again on the ``None``-result success re-render described above with ``form=None``.
Override ``shape_response`` when the envelope itself changes, such as a different status code, extra headers, or a response other than a redirect on a wizard advance.

Building a backend from scratch
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Most backends subclass ``RegistryFormActionBackend``.
Implementing ``FormActionBackend`` directly is for a backend that stores actions somewhere other than the in-memory registry, such as a database or an external service.
Every abstract method must be present.

.. code-block:: python
   :caption: notes/backends.py, a minimal from-scratch backend

   from typing import Any

   from django.contrib.auth.decorators import login_not_required
   from django.http import HttpRequest, HttpResponseBase, HttpResponseNotFound
   from django.urls import path, reverse
   from django.views.decorators.http import require_http_methods

   from next.forms import ActionRegistration, FormActionBackend
   from next.forms.backends import ActionMeta, csrf_enforced
   from next.forms.dispatch import FormActionDispatch
   from next.forms.transport import ACTION_KIND
   from next.transactions import skip_atomic_requests

   class CustomBackend(FormActionBackend):
       def __init__(self, config: dict[str, Any] | None = None) -> None:
           super().__init__(config)
           self._actions: dict[str, ActionMeta] = {}

       def register_action(self, registration: ActionRegistration) -> None:
           self._actions[registration.name] = ActionMeta(
               name=registration.name,
               uid=registration.name,
               handler=registration.handler,
               form_class=registration.form_class,
               wizard_class=registration.wizard_class,
               guard=registration.guard,
               file_path=registration.file_path,
               scope=registration.scope,
               public=registration.public,
               requires_runtime=registration.requires_runtime,
               repeatable=registration.repeatable,
               transport=registration.transport,
               atomic=registration.atomic,
           )

       def get_action_url(self, action_name: str, *, page_path: str | None = None) -> str:
           return reverse("custom_form_action", kwargs={"uid": action_name})

       def generate_urls(self) -> list:
           guarded = require_http_methods(["GET", "POST"])(csrf_enforced(self.dispatch))
           view = login_not_required(guarded)
           view.next_access_kind = ACTION_KIND
           view = skip_atomic_requests(view)
           return [path("_next/custom/<str:uid>/", view, name="custom_form_action")]

       def dispatch(self, request: HttpRequest, uid: str) -> HttpResponseBase:
           meta = self._actions.get(uid)
           if meta is None:
               return HttpResponseNotFound()
           return FormActionDispatch.dispatch(self, request, meta.name, meta)

The skeleton keys its dispatch URL and its ``uid`` by the plain action name, where the bundled backend derives a hashed UID from the scope key and the name.

.. _topics-forms-backends-duties:

A from-scratch backend owes the security duties below, the ones the bundled backend performs, see :doc:`/content/security/actions`.

- It wraps the dispatch view in ``csrf_enforced``, so a cross-site post fails even without ``CsrfViewMiddleware``, and a route no CSRF check guards is :checkcode:`next.forms.E030`.
- It wraps the view in ``skip_atomic_requests``, because the pipeline opens the transaction itself once the access checks pass.
- It marks the view ``login_not_required``, because the pipeline applies the page rule and the default login itself.
- It marks the view with ``next_access_kind = ACTION_KIND`` of ``next.forms.transport``, because the WebSocket tunnel sends a request only to a view with that mark, so an action with ``transport="any"`` stays on HTTP without it.
- It copies every field of the registration into the ``ActionMeta``, because the pipeline reads ``file_path``, ``scope``, ``public``, ``transport``, ``atomic``, and ``repeatable`` to choose the owner rule, the transport, the transaction, and the guard against repeats.
- It answers an unknown ``uid`` with a 404 and hands a known one to ``FormActionDispatch.dispatch``, which runs the owner rule, the admission of the origin page, and the guards before any handler.

A backend that drives the pipeline by hand instead of delegating answers submissions no page ever approved.
``dispatch`` answers a miss by returning ``HttpResponseNotFound`` or by raising :exc:`~django.http.Http404` with a message.
Every action is declared before the first request, as `RegistryFormActionBackend`_ describes, so a miss is a form rendered before its action was renamed or removed or a UID that was never issued.
A from-scratch backend that keeps its own store fills it from the same declarations.
The declared return type is ``HttpResponseBase``, because a page that refuses the submission answers with its own response, which may be a streaming one.

RegistryFormActionBackend
-------------------------

``RegistryFormActionBackend`` is the bundled implementation.
It keeps an in memory registry, builds dispatch URLs of the form ``/_next/form/<uid>/``, and runs the validation pipeline through ``FormActionDispatch``.
The route is mounted before any action registers.
A ``page.py`` registers its actions only when it runs, so the framework runs every routed ``page.py`` and every ``component.py`` through :func:`next.forms.declare_every_action` as it starts, and again before the first request after the routes or the framework settings change.
Any instance therefore answers any form of its deployment, under WSGI and ASGI alike, a page it never rendered included, and an unknown UID costs a dictionary lookup.

Subclass it to keep all of that behaviour and add a step of the project's own.

Writing a custom backend
------------------------

The most common customisation overrides ``dispatch`` to wrap the standard dispatch with extra work.

.. code-block:: python
   :caption: notes/backends.py

   from django.http import HttpRequest, HttpResponseBase
   from notes.models import AuditEntry

   from next.forms import RegistryFormActionBackend

   class AuditedFormActionBackend(RegistryFormActionBackend):
       """Registry backend that writes an audit row per dispatch."""

       def dispatch(self, request: HttpRequest, uid: str) -> HttpResponseBase:
           response = super().dispatch(request, uid)
           AuditEntry.objects.create(
               action_uid=uid,
               response_status=response.status_code,
           )
           return response

The override calls ``super().dispatch`` to run the standard pipeline and records the dispatch UID against the response status.
An unknown UID raises ``Http404`` from the parent dispatch, so no audit row is written for a stale URL.
See :doc:`/content/howto/write-a-form-action-backend` for the guarded pattern that recovers the action name from the UID index.

An override that keeps the posted data in its audit row reads it through :func:`next.forms.posted_fields`, which leaves out ``csrfmiddlewaretoken`` and every ``_next_`` field, see :ref:`ref-forms`.

A ``dispatch`` override that needs to know which page initiated the submission reads the validated origin from the pipeline rather than parsing POST fields.
On the invalid branch the ``ActionOutcome`` passed to ``shape_response`` carries the resolved ``page_path`` and ``origin``, and a custom redirect target keyed off the origin page is one such use.

List the dotted path of the class under ``BACKEND`` in ``FORM_ACTION_BACKENDS``, in place of the default entry.

FormActionDispatch
------------------

The validation pipeline lives in ``next.forms.dispatch.FormActionDispatch``.
``RegistryFormActionBackend.dispatch`` calls into it to authorize the origin page, bind the form, run ``is_valid``, invoke the handler, and emit the signals.
A custom backend that overrides ``dispatch`` reuses this pipeline through ``super().dispatch``.

Override the validation pipeline itself only when subclassing ``RegistryFormActionBackend`` is not enough, which is rare.

A custom ``dispatch`` that drives the pipeline by hand reuses one static helper on ``FormActionDispatch``.

``ensure_http_response(response, request=None, action_name=None, backend=None, uid=None)``.
   Coerces a handler return value into a response.
   Any ``HttpResponseBase`` passes through, a streamed or file response included, a string becomes a 200 body, a model instance with ``get_absolute_url`` becomes a redirect to it, and ``None`` re-renders the origin page when ``request``, ``action_name``, and ``backend`` are all passed, otherwise it returns a 204.
   Pass the ``uid`` of the dispatched action as well, or the re-render of an action a ``component.py`` declares finds no meta and falls back to the bare form.
   Any other return type raises ``TypeError``, which names the action when ``action_name`` is passed.
   The ``None`` re-render follows the behaviour under `Shaping the response`_, through ``backend.render_invalid_page`` and never re-entering ``shape_response``.

Every outcome funnels into the single ``shape_response`` call described under `Shaping the response`_, so a layer that must reshape responses globally overrides that one hook.
Only a response other than a redirect that an ``on_invalid`` hook or a denial answers with goes past it.

Backend vs signal
-----------------

An override runs inside the dispatch and can change or block the response.
A signal receiver runs decoupled and only observes.
Use the override when the side effect must be transactional with the dispatch.

FormActionManager
-----------------

The module-level ``form_action_manager`` instance holds the active backends behind a thin facade.
Application code reaches it through ``from next.forms.manager import form_action_manager``.
The ``backends`` property returns the configured backends in consultation order, and ``default_backend`` returns the first one.
The system checks iterate ``form_action_manager.backends`` when they collect action metadata, which is why every backend's ``iter_actions`` participates.
See :doc:`/content/ref/forms` for the full member list of ``next.forms.manager``.

The companion ``build_form_namespace_for_action(action_name, request, page_path=None)`` builds the ``{form, wizard}`` namespace the ``{% form %}`` tag normally publishes.
Call it only when rendering that namespace outside the tag, such as a custom template tag or a view that injects a form into a non-form template.
It returns ``None`` when no backend owns the action.

Testing
-------

A test that registers an action for one block wraps it in :func:`next.testing.override_form_action`, which takes ``form_action_manager.snapshot_actions()`` and the registration diagnostics on entry and restores both on exit, so the action name does not leak into the next test.
A fixture that registers several actions calls ``snapshot_actions()`` and ``restore_actions(snapshot)`` of ``form_action_manager`` itself.
The pair covers the recorded declarations and every configured backend, and moves the ``version`` token on the way back, so a cache keyed on it sees the rollback exactly as it sees a registration, see `snapshot and restore`_.
A test that changes ``NEXT_FRAMEWORK`` needs no reload of its own, because the manager rebuilds its backends with every declared action on the next access and again when the override ends.

See :doc:`/content/topics/testing` for the surrounding helpers and fixtures.

System checks
-------------

The framework validates the backend configuration at startup.

- :checkcode:`next.forms.E028` reports a ``FORM_ACTION_BACKENDS`` value that is not a list or a tuple.
- :checkcode:`next.forms.E013` reports an entry that is not a dict.
- :checkcode:`next.forms.E014` reports an entry whose ``BACKEND`` is not a string.
- :checkcode:`next.forms.E015` reports a ``BACKEND`` dotted path that cannot be imported.
- :checkcode:`next.forms.E003` reports a backend class outside the ``FormActionBackend`` family.
- :checkcode:`next.forms.E024` reports an ``OPTIONS["SHAPER"]`` that names no buildable ``ResponseShaper`` class.
- :checkcode:`next.forms.E025` reports a loaded backend whose ``render_invalid_page`` override declares neither ``uid`` nor ``**kwargs``.

Run ``uv run python manage.py check`` after editing the backend list.

Custom invalid-page HTML
------------------------

Override ``render_invalid_page`` to return custom HTML for the validation error path.
The override signature is ``render_invalid_page(request, action_name, form, page_file_path=None, url_kwargs=None, overrides=None, *, uid=None)``.
Every caller in the pipeline passes ``uid`` as a keyword, so an override declares it even when it ignores the value.
``uid`` names the dispatched action, which tells apart an action a ``component.py`` declares from a page action of the same name.
The ``request`` the hook receives is a GET visit of the page, so an override reads the address from ``request.get_full_path()`` and the submitted data from ``form.data``.
A response shaper of a project keeps that rule by calling ``next.forms.render_origin_page`` instead of the hook, see :doc:`/content/ref/forms`.
The dispatcher passes the page source path and the URL kwargs of the visited URL, so the hook never resolves that URL itself.
``overrides`` carries context overrides that merge into the re-render context last, such as the wizard binding a partial step advance supplies.
The same hook renders the success re-render of a handler that returns ``None``, where ``form`` is ``None``, so an override must tolerate the missing form.
The abstract base returns an empty string, and the bundled implementation does the same when ``page_file_path`` is ``None``.
The bundled ``RegistryFormActionBackend`` re-renders the origin page through the page-template loader.
When no action meta or template body is found, it falls back to rendering the form with its ``<p>`` layout template.
Override ``render_invalid_page`` to replace this behaviour entirely.

See also
--------

.. seealso::

   :doc:`actions` for handler patterns.
   :doc:`signals` for the events the dispatcher emits.
   :doc:`/content/howto/write-a-form-action-backend` for a recipe.
   :doc:`/content/howto/rate-limit-form-actions` for a rate-limiting backend.
   :doc:`/content/internals/action-dispatch` for the dispatch pipeline.
