.. _internals-action-dispatch:

Action dispatch
===============

A form submission travels from the template ``{% form %}`` tag through the validation chain to the handler and the re-render path.

.. contents::
   :local:
   :depth: 2

Overview
--------

The dispatcher runs at ``/_next/form/<uid>/`` where the UID is 20 hex characters, a 12-character SHA-256 digest of the scope key followed by an 8-character digest of the scope key and the action name.
The dispatcher loads the action handler, claims the number of the form or repeats the answer of its first press, asks the login of the declared access guard, asks the admission of the pages the action answers to, enforces the permissions of the guard, builds the form, runs the validation chain, and either calls the handler or re-renders the origin page.
A verb outside GET and POST is refused with HTTP 405 before the UID is looked up.
A GET reaches the lookup, so an unknown UID answers HTTP 404 and a registered one answers HTTP 405.
Every action is declared before the first request, so an unknown UID answers 404 at once, see :doc:`/content/topics/forms/backends`.
The UID is an address rather than a secret, derived from public inputs and rendered into every page that carries the form, so knowing one grants nothing and the guards described below are the whole access boundary, see :doc:`/content/security/overview`.

Pipeline
--------

.. mermaid::

   flowchart TB
       Template["form tag in template"] --> Endpoint["form dispatch endpoint"]
       Endpoint -- "not GET or POST" --> NotAllowed["HTTP 405"]
       Endpoint --> Lookup["Resolve action by UID"]
       Lookup -- unknown UID --> NotFound["HTTP 404"]
       Lookup -- "found, non-POST" --> NotAllowed
       Lookup -- "found, POST" --> RunOnce{"FormRun.of claims the number"}
       RunOnce -- "kept answer" --> Replay["Repeat the redirect or the body"]
       RunOnce -- "malformed number" --> BadRequest["HTTP 400"]
       RunOnce -- "claimed, no number, or a repeat without a kept answer" --> Origin0{"Origin resolves"}
       Origin0 -- no --> BadRequest
       Origin0 -- yes --> Login{"Static guard login"}
       Login -- anonymous --> LoginRedirect["Redirect to LOGIN_URL, a refused visit under the runtime"]
       Login -- pass --> Tree{"Owner and origin page admission"}
       Tree -- anonymous --> LoginRedirect
       Tree -- "refused, sends form_access_denied" --> Forbidden["HTTP 403"]
       Tree -- pass --> Guard{"Static guard permissions"}
       Guard -- "missing permission" --> Forbidden
       Guard -- "pass, no form_class" --> HandlerOnly["Run handler only"]
       Guard -- "pass, form_class" --> ViewHook{"check_permissions hook"}
       Guard -- "pass, wizard_class" --> ViewHook
       ViewHook -- "deny" --> HookDenied["HTTP 403 or response"]
       ViewHook -- "deny" --> AccessDenied["form_access_denied signal"]
       ViewHook -- "allow, repeat of None" --> Visit
       ViewHook -- "allow, form_class" --> Build["Build form"]
       ViewHook -- "allow, wizard_class" --> Await["Wait for the press that holds the pass"]
       Await -- "last step" --> Claim{"Claim the pass"}
       Await -- "earlier step" --> StepReach{"Every earlier step holds data"}
       Claim -- "lost, kept answer" --> Replay
       Claim -- "won, or lost without a kept answer" --> StepReach
       StepReach -- no --> Gap["HTTP 302 to the missing step, input dropped"]
       StepReach -- "no, page out of date" --> ActionRefused["action_refused signal"]
       StepReach -- yes --> WizardStep["Bind current wizard step"]
       HandlerOnly --> HandlerOnlyResponse["Handler response or HTTP 204"]
       HandlerOnly --> ActionDispatched["action_dispatched signal"]
       Build --> RegisteredPerms{"Registered permissions on the bound row"}
       RegisteredPerms -- "deny" --> RegisteredDenied["HTTP 403"]
       RegisteredPerms -- "deny" --> AccessDenied
       RegisteredPerms -- allow --> ObjectHook{"has_object_permission hook"}
       WizardStep --> ObjectHook
       ObjectHook -- "deny" --> ObjectDenied["HTTP 403 or response"]
       ObjectHook -- "deny" --> AccessDenied
       ObjectHook -- allow --> ValidateOnly{"Validate-only intent"}
       ValidateOnly -- yes --> ValidateEnvelope["Validation envelope, no handler"]
       ValidateOnly -- "no, form_class" --> Repeated{"Repeat turned away"}
       Repeated -- yes --> Refused
       Repeated -- no --> Validate{"Form valid"}
       ValidateOnly -- "no, wizard_class" --> Outdated{"Page out of date, or the claim lost"}
       Outdated -- yes --> Refused
       Outdated -- no --> WizardValid{"Step valid"}
       Validate -- yes --> Handler["Run handler"]
       Handler -- returns --> Response["Handler response"]
       Handler -- returns --> ActionDispatched
       Handler -- "raises ValidationError" --> Refused["Roll back, lay errors on the form"]
       Handler -- "raises PermissionDenied" --> HandlerDenied["Roll back, HTTP 403"]
       HandlerDenied --> AccessDenied
       Refused --> ActionRefused
       Refused --> OnInvalid
       Validate -- no --> OnInvalid{"on_invalid answers"}
       OnInvalid -- "a response" --> HookResponse["Hook response"]
       OnInvalid -- "None or no hook" --> Origin{"Origin resolves"}
       Origin -- no --> BadRequest["HTTP 400"]
       Origin -- yes --> Visit["GET visit of the origin, dep cache of its own"]
       Visit --> RenderOrigin["Render origin page"]
       RenderOrigin --> RerenderHTML["HTTP 200 with bound form"]
       Validate -- no --> FormFailed["form_validation_failed signal"]
       WizardValid -- no --> OnInvalid
       WizardValid -- no --> FormFailed
       WizardValid -- yes --> StepsLeft{"Another step follows"}
       StepsLeft -- yes --> SaveStep["Save step draft"]
       SaveStep --> StepSubmitted["wizard_step_submitted signal"]
       SaveStep --> Advance["HTTP 302 to next step"]
       SaveStep -- "draft not saved" --> Refused
       StepsLeft -- "no, a step is missing" --> Gap
       StepsLeft -- "no, every step held" --> Done["Run done with merged data and the last step form"]
       Done -- "returns, commit" --> Completed["Mark the pass completed, drop the draft, wizard_step_submitted and wizard_completed signals"]
       Done -- "raises ValidationError" --> Release["Release the claim, drafts kept"]
       Release --> Refused
       Advance --> ActionDispatched
       Completed --> ActionDispatched

Modules
-------

``next.forms.decorators``.
   ``@action`` decorator implementation.
   An ``@action`` may also live in a ``component.py``, which the components backend imports during component discovery, so the action registry is populated before the first request regardless of where the decorator runs.
   See :doc:`/content/internals/component-pipeline` for the discovery walk.

``next.forms.manager``.
   ``FormActionManager`` aggregates the configured backends and yields their URL patterns.
   The per-action registry lives on each ``RegistryFormActionBackend``, and the manager keeps only the declarations it registers again on backends rebuilt from settings.
   A registration that moves an action route drops Django's URL caches, delayed until the end of a resolver populate, so ``reverse()`` and ``{% url %}`` follow the routes of a custom backend too.

``next.forms.dispatch``.
   ``FormActionDispatch`` runs the pipeline per request.
   Manages the bound form, the dependency cache of the POST, and the response selection.
   It is also the sender of ``form_access_denied``, ``action_dispatched``, ``action_hook_failed``, ``action_refused``, and ``form_validation_failed``.

``next.forms.build``.
   Form construction and hook invocation shared by rendering and dispatch, through ``resolve_form_class``, ``build_form``, ``construct_form``, ``initial_form_kwargs``, ``resolve_and_call``, and ``form_action_context_callable``.

``next.forms.dispatch.permissions``, ``next.forms.dispatch.responses``, ``next.forms.dispatch.runs``, ``next.forms.dispatch.wizard``.
   The pipeline bodies behind ``FormActionDispatch``, split by concern.
   Guard and permission enforcement, outcome types and response coercion, the claim of a form and the answer of a repeat, and wizard step dispatch.

``next.forms.backends``.
   ``FormActionBackend`` abstract contract and ``RegistryFormActionBackend`` default implementation.
   Turning the configured entries into instances is not the module's job.
   ``FormActionManager`` delegates that to the shared ``load_backends`` helper every backend family uses.

``next.forms.errors``.
   ``FormActionNotFoundError``, ``SessionRotationError``, and ``UnregisteredComponentError``, re-exported from the package.

``next.forms.base``.
   The form base classes, the ``__init_subclass__`` auto-registration gate, and the permission-hook presence flags the dispatcher reads.

``next.forms.checks``.
   The package of one-word submodules holding the forms system checks, which read the registration diagnostics and walk every configured backend, see :ref:`ref-forms`.

``next.forms.uid``.
   ``reverse_form_action``, ``current_origin_path``, ``is_path_only``, ``validated_origin_path``, and ``posted_origin_path`` helpers for the origin page round trip, plus the ``MAX_ORIGIN_LENGTH`` cap, the ``ORIGIN_FIELD_NAME`` wire constant, and the ``ORIGIN_HEADER`` name.

``next.forms.origin``.
   ``form_origin``, the resolution of the posted origin path into the form page module and the typed URL kwargs, memoised per request.
   ``return_path`` and ``redirect_back``, the return page a POST sends its user to, the host a layer names in ``X-Next-Origin`` or else the form page.
   ``visit_of``, the GET visit of the URL of an ``OriginMatch``.

``next.forms.rendering``.
   ``render_origin_page``, the one call through which every shaper re-renders the origin page of an action, on a GET visit of its URL.

``next.forms.guards``.
   ``ActionGuard`` and ``form_guard``, the guard the ``Meta`` of a form class states, the row form of a formset included.

``next.forms.wizard``.
   ``FormWizard`` base class and the ``wizard_backend_manager`` holder.

``next.forms.drafts``.
   ``WizardDraft``, its JSON codec, the ``FormWizardBackend`` contract, and the session and cache backends.

``next.forms.runs``.
   The numbers of ``_next_form_number``, ``FormRunBackend`` with its cache backend, the claim a form and a wizard take through it, and the ``FormRefusal`` codes of a submission that is turned away, see `Form runs`_.

``next.forms.passes``.
   The token of ``_next_form_pass`` and the comparison of a wizard page with the stored draft, see `Wizard passes`_.

``next.forms.widgets``.
   ``ComponentWidget``, its choice, checkbox, and file subclasses, and the ``bind_component_widgets`` binder the ``{% form %}`` tag calls before rendering.

``next.forms.markers``.
   ``DForm`` annotation plus the ``FormProvider`` and ``CleanedDataProvider`` classes.

``next.forms.nodes``.
   ``FormNode``, the template node the ``{% form %}`` tag compiles to, which lives beside the forms area so the partial checks can walk it without importing a tag library.

``next.forms.registration``.
   ``RegistrationDiagnostics`` buffers that the registration paths fill and the system checks read.

``next.forms.serializers``.
   ``FormSpec``, ``FormsetSpec``, ``FormsetRowSpec``, ``FormSectionSpec``, ``FieldSpec`` plus the builders ``form_spec``, ``formset_spec``, ``field_spec``.

``next.forms.formsets``.
   ``cleanup_extra_initial`` for blank extra rows, and ``wire_errors`` with its counters for the error names the signals and the partial envelope report.

``next.forms.transport``.
   The transports an action admits and the tunnel refusals ``http_only`` and ``rotation_refused``, see :ref:`topics-forms-actions-transport`.

``next.forms.rendering``.
   The HTML rendering of a validation-error response.

``next.forms.ports``.
   ``ActionOwnersImpl``, the owner reader bound into the ``next.ports`` slot at startup.

``next.forms.signals``.
   The signals the forms area sends.

``next.forms.autodiscover``.
   The import of the ``forms`` module of every installed app outside Django and next.dj, so shared forms register on startup.

``next.partial.shaping.shaper``.
   ``FormShaper``, the default ``ResponseShaper`` a backend imports from its ``OPTIONS["SHAPER"]`` dotted path on first use, so the forms path never imports ``next.partial``.

``next.partial.shaping``.
   The package behind ``FormShaper``, which turns a dispatch outcome into a patch envelope for a partial request, see `Partial shaping`_.

Form runs
---------

The tag draws a number per form through ``FormNumbers``, one random start for the response with an order behind it, and asks no store.
It writes an empty field on a page whose CSRF token is deferred and on one ``prepare_page_render`` marked as reused by the browser, see :ref:`topics-caching-forms`.
``FormRun.of`` of ``next.forms.dispatch.runs`` claims the posted number before any access check and before the form is built, because the first press may have taken away the row or the right a repeat would be asked for.
The slot is a SHA-256 digest of the action UID and the number, so it depends on no session.
A ``repeatable`` action, a validate-only pass, and a wizard, which claims its pass later, skip the claim.

A form and a wizard therefore take the same stages in a different order.

- A form waits, claims, passes the access checks, and is built inside the transaction.
- A wizard passes the access checks, waits, opens the transaction, claims on the last step, and is built after that.

``wait`` of the backend lets a run under way end, before any transaction opens and before the dispatcher reads who sends the form.
A claim that is held makes the send a repeat, and ``Submission.met`` of ``next.forms.dispatch.runs`` leads its record to one of the results below.

- The same visitor with the same content gets the kept answer, as long as ``replays`` of the backend agrees.
  A redirect and a body leave at once through ``shape_response`` with ``replayed`` set.
  A kept ``None`` renders the page anew after the admission, the guards, and ``check_permissions``.
- Any other finished run is refused with ``finished``, on the bound form after the object check, or through ``django.contrib.messages`` for an action without a form.
- A run still under way is refused with ``running``.
  The outcome has the kind ``RUNNING``, and the page shows the posted number again.

``FormRun.end`` turns the answer of the handler into a ``RunRecord`` with keyed digests of the visitor and the content, and the dispatcher owes the write to the commit, ahead of every other effect.
A render or an effect that raises after the commit therefore leaves the run finished.
The record also names a session without a user that the action started, never one of the ``signed_cookies`` engine.
``hand_session`` of ``next.identity`` gives it to a repeat of the same visitor whose own session is missing or dead, with what the request wrote beneath it.
A repeat left with no session, whose cookie names an ended one, leaves that cookie to the answer of the first press and answers ``X-Next-Router: clear``.
A live session, and any session of the ``signed_cookies`` engine, is not touched, so ``SessionMiddleware`` treats it as in any request.
The receiver ``mark_signing`` counts a login or a logout as ``user_logged_in`` and ``user_logged_out`` report it, and ``Submission.signed`` reads the count.
An action that did not commit, one that signed the visitor in or out, one whose answer is an error, and one whose answer leaves the form on the screen frees the number.
A moved session key alone frees nothing.
Under a transaction around the request the write waits for its commit, and the claim stays until then.
A ``SystemExit`` or another exception outside ``Exception`` that comes during the commit leaves the claim to its lease, since the action may have committed.

A store that raises on a claim or a read is handed to ``unavailable`` of the backend, and one that raises on the end or the release is logged, see :doc:`/content/howto/change-what-a-repeated-submission-does`.
See :ref:`topics-forms-actions-repeats` for what the visitor sees.

Page admission
--------------

The login of the static guard runs first, ahead of origin resolution, since it reads no row and no origin, so an anonymous user gets one answer whatever origin the POST names.
The admission check runs right after origin resolution.
The action endpoint is not the page URL, so no page view runs on a submission and the pipeline asks the pages directly, through ``Page.admits`` of ``next.pages.access``, the admission a page view, a zone morph, a wizard step, and a boundary reload ask too.
It asks the page serving the resolved origin first and the file the action is declared in second, so an owner refusal never tells a hidden page from no page, and a forged origin adds its admission and lifts none, see :doc:`/content/security/actions`.
An ``Http404`` the origin admission raises becomes the ``BadRequest`` of a missing origin, which ``next.forms.dispatch.responses.refused_origin`` builds.
It marks the session as read, so the 400 carries ``Vary: Cookie`` whether or not the guard of the page asked for the user.

A file of a page tree answers to the page of its directory.
A page-scoped action asks that page for its rule, its guard steps, and its ``DObject`` rows, and a page that runs a guard step or loads a row refuses a POST whose serving page lies outside its directory, since both read the URL kwargs of the origin.
A ``component.py`` reaches the directory above its ``_components`` folder, which every page seeing the component sits in.
The serving page of a POST from a modal is the intercepting page, so an action whose directory holds that page reaches the modal, and a POST of the target origin without the zone of the modal is served by the target, which an owner page running a guard step or loading a row refuses.
Any other action of a tree file asks the rule of that page alone, a ``component.py`` adds what it declares itself, and a file outside every tree that states no access is refused with a 403.
The page serving the origin is asked for its rule, its guard steps, each run with the callables it reads and no other, and the rows of the other callables, loaded without their bodies.
That page is the origin page itself, or the intercepting page whose zone the POST names over it, picked through the ``served_page_slot`` port of ``next.ports``, and its joined rule holds the rule of the origin.
A page asked once as the origin is not asked again as the owner, and the grant the admission keeps on the request answers a later ``Patches.morph`` against the same page.
The re-render after an invalid submission takes what the guard steps and the callables they read returned from that grant, and the rows the admission loaded, so a guard step runs once before the handler, and every other callable runs in the re-render on a visit of the origin.
The dispatcher drops those values right before a handler, an ``on_valid``, or a wizard step write runs, so every render after it calls the context callables again, loads the rows again, and shows what the handler wrote.
A guard step the grant holds no answer for runs on the visit of that render, like every other callable, see `Rendering after an action`_.
An action stated public, with ``Meta.public = True`` or ``@action(public=True)``, lifts the default login of its owner, as ``page.public()`` lifts it for a page.

An anonymous user is redirected to the login page with the return page as ``next``, the host of the layer for a POST fired inside one and the posted origin otherwise.
The admission of a page asks a GET visit of the posted origin, so the dispatcher answers its login refusal with a redirect of its own to the return page.
A chain holding a broken file raises its ``PageModuleImportError``, a 500, and under the default login the redirect comes before that judgement.
A refusal raises ``PermissionDenied`` after sending ``form_access_denied`` with ``layer="page"`` and ``reason="denied"``, whether the rule refused or a guard step raised it.
Every refusal of a page sends ``page_access_denied`` first, and a refusal of an intercepting page that serves the POST sends ``intercept_access_denied`` too, the pair a zone GET of the same modal sends.
A response a guard step returns answers the POST as the login redirect does, see `Denials`_.
A render after the handler asks the guard steps again on the visit, and a response one of them returns there answers the POST too.
Inside the transaction such an answer rolls the block back, and after the commit it keeps what the handler wrote.
Each ``obj=DObject[Model]`` loads its row through ``url_lookup`` from the URL kwargs of the posted origin, through the same dependency cache the handler reads, so the check and the handler see one row.
An origin whose route does not capture the kwarg of the model raises ``UnboundObjectError``.
A row the scope does not see is refused before any permission is asked, with the 400 of a missing origin from the origin page and with a 404 from the owner page.
Under the default login an owner or origin rule that declares nothing and is not public still requires a login.
An action outside any tree that states no access is refused with a 403 at any origin, with or without the default login.

A page ``render()`` is no part of the admission and never runs for a submission.
It builds the body of its own page inside the view of that page, so a redirect or a refusal it returns guards a visit alone, and ``manage.py check`` reports one on a page that hosts an action and declares no guard step as :checkcode:`next.pages.E060`, whatever access rule the page declares and whatever rows its admission loads.

The rule and the guard steps do not see the POST to ``/_next/form/<uid>/``.
``next.pages.visits.visit_request`` builds a new request of the same class for a GET of the posted origin, from an ``environ`` or an ASGI ``scope`` of its own, so ``method``, ``path``, ``path_info``, ``GET``, ``COOKIES``, ``headers`` and ``META`` are the ones a handler would derive for that visit and ``resolver_match`` is the match of the origin.
Everything a middleware attached to the live request, the user and the session included, reaches the visit as the same object.
The visit carries no body, so its ``body``, its stream, and its ``FILES`` are empty and its ``encoding`` is unset, while the live request keeps its own.
A page with an open rule and no guard step is asked nothing, so no visit is built for it.
The copy leaves the method, the path, and the POST of the live request alone, so the dispatcher reads its own POST afterwards.
Once the page answers, the visit hands back the render flags, the CSP nonce, and the CSRF cookie state, so the response the dispatcher sends stays private where a guard step read the visitor and sets the CSRF cookie where it read a token.
A guard step that reads the request method, a query parameter, or the path therefore answers a submission exactly as it answers a visit.

One call at the boundary covers the handler, and some admissions live outside it.
A wizard step advance asks the page of the next step before rendering the zone of that step, and ``Patches.morph_zone``, ``Patches.morph(zone=..., page=...)``, and ``Patches.morph_url`` carry their own because they are public API a handler reaches with any page behind it.
``Patches.morph(zone=..., page=...)`` names a URL only when the caller addressed the foreign page by URL, and a caller addressing it by file path asks on a GET visit of the posted origin.
A backend whose ``dispatch`` drives the pipeline by hand rather than delegating to ``FormActionDispatch.dispatch`` runs none of this.

Access guard
------------

An action that declares ``login_required`` or ``permission_required``, or whose ``form_class`` states them in its ``Meta``, carries an ``ActionGuard`` in its registry metadata under the ``guard`` key.
The ``Meta`` of a class a ``form_class`` factory returns is known only once the factory ran, so ``produced_rule`` asks its guard there, before the form binds.
``guard_rule(meta)`` turns it into the ``AccessRule`` the dispatcher enforces, the same rule ``manage.py permissions`` prints, a registered permission on the form branch as ``perm <name> on form``.
The shared pipeline asks the login of this static guard before the page admission and its permissions right after it, both ahead of ``get_initial`` and form binding, so no handler, form, or permission hook runs for a request the static guard denies.
An anonymous user receives a redirect to ``LOGIN_URL`` whose ``next`` is the return page, and an authenticated user missing a permission raises ``PermissionDenied``.

On the form-class branch the guard leaves out every permission ``next.permissions`` has registered, and the dispatcher checks them once the form binds, as ``user.has_perm(perm, obj)``.
``obj`` is the instance of a ``ModelForm`` that edits a saved row and ``None`` otherwise, and a refusal raises ``PermissionDenied`` and sends ``form_access_denied`` with ``layer="object"`` and ``reason="denied"`` once the transaction has rolled back.
The split is kept per permission tuple until the registry version moves.
The wizard and handler-only branches bind no form at the guard, so the guard checks every permission there with no object.
Every backend that delegates to ``FormActionDispatch.dispatch`` inherits the enforcement.

Dynamic permission hooks
------------------------

Opt-in hooks layer per-request permission decisions on top of the static guard, and unlike the static guard they intentionally run application code.
A request the static guard denies never reaches a dynamic hook.

``check_permissions`` is a view-level classmethod.
For a declared wizard or form class the pipeline resolves it after origin resolution and the dependency-cache install, before the transaction opens.
A factory ``form_class`` may load the row its form edits, so the pipeline runs the factory inside the transaction and resolves the hook on the class ``resolve_form_class`` returns.
Either way it runs before ``get_initial`` and form binding.

``has_object_permission`` is an object-level instance method.
The pipeline resolves it after the form binds and before ``is_valid`` and the handler, so ``self.instance`` is the loaded target on a ``ModelForm``.
A denial here returns a bare HTTP 403 rather than re-rendering, because the form already bound.

The hooks are dependency-injected through ``current_resolver().resolve_dependencies`` with the per-request ``dep_cache`` and ``dep_stack`` the dispatcher binds to the request, so a provider resolved in a hook is shared with ``get_initial`` and ``on_valid``.
A return of ``None`` or ``True`` allows, ``False`` raises ``PermissionDenied``, an ``HttpResponse`` short-circuits, and any other type raises ``TypeError``.
On a denial the dispatcher records the layer and the reason on its state and emits ``form_access_denied`` once the transaction has closed, when a receiver is connected.
A wizard enforces ``check_permissions`` once per step POST before the step binds, and the step form's ``has_object_permission`` is enforced per step after the step form binds and before ``is_valid``.
A wizard step binds without ``get_initial`` or ``Meta.instance_from_url``, so a ``ModelForm`` step reads a fresh unsaved ``self.instance`` in that hook, not the URL-addressed target the standalone path loads.
The guide covers the authoring contract at :ref:`topics-forms-actions-dynamic-guards`.

Denials
-------

A layer that denies an action may answer with a response, the login redirect of a rule, or whatever a guard step or a permission hook returned.
``DispatchState.answer_denial`` sends that response on.

- A redirect becomes an ``ActionOutcome`` and leaves through ``shape_response`` of the backend, like every outcome.
- Any other response, such as a 402 page, passes as it is and skips ``shape_response``.

``DispatchState.committed`` turns true once the action has run to its end and its transaction has closed over its work with an outcome other than ``INVALID``.
A redirect that comes in place of the outcome while it is false has the kind ``DENIED``, whether the handler never ran, a guard step stopped it midway, or its ``ValidationError`` rolled the block back.
An action under ``atomic=False`` has no block to roll back, so a guard step that stops it midway answers ``DENIED`` while the rows written before that stay.
A guard step that redirects in the render after the commit denies nothing, so its redirect has the kind ``RESULT``.
The success signals and the success message then follow that answer, as they follow any other.
A render after the commit that raises sends the same signals with the status of its exception before the exception goes on, and an error status brings no success message.

The response of an ``on_invalid`` hook is no denial.
A redirect of the hook leaves through ``shape_response`` with the kind ``RESULT``, and any other response passes as it is.
Without the runtime both kinds answer the redirect itself, and `Outcome taxonomy`_ describes the envelopes of a partial request.

Transaction
-----------

The page admission, the static guard, and the ``check_permissions`` of a declared class run in autocommit, so a refused request opens no transaction.
The transaction opens once they pass and wraps the form factory, ``get_initial``, binding, the checks on the bound row, validation, and the handler.
The checks on the bound row stay inside because the row they judge is the row the handler writes, and a ``select_for_update()`` in ``get_initial`` raises outside a transaction.
A refusal inside the block is announced after the block exits, so a ``form_access_denied`` receiver never runs in a transaction its refusal rolls back.
A rotation a tunneled action swallowed raises ``SessionRotationError`` before the block exits, so the block rolls back.
The response is shaped once the block has exited, so an invalid re-render and the ``on_invalid`` hook run outside the transaction.

A :class:`~django.core.exceptions.ValidationError` from the body of a handler, an ``on_valid``, or a wizard ``done`` leaves the block as a ``RefusalError`` of ``next.forms.dispatch.responses``, which carries the bound form, the error, and the wizard.
The block rolls back, and the dispatcher catches the refusal after it.
It drops the effects the success would have run, lays the errors on the form, drops the wizard step the request held, sends ``action_refused``, and answers the ``INVALID`` outcome.
Every ``INVALID`` outcome drops the model rows and querysets of the dispatch cache, so an ``on_invalid`` hook and a later access check load them again.
``FormRun`` closes around the block and gives a won claim back whenever the work of the block is gone, a refusal included, and never after a commit that ended the run.

A :exc:`~django.core.exceptions.PermissionDenied` from the same bodies is recorded as a denial of the ``"handler"`` layer and raised on, so the transaction rolls back and ``form_access_denied`` goes out after it.
A ``PermissionDenied`` from a dependency of the handler raises without the signal, since only the call of the body is watched.

Commit, hooks, and effects
~~~~~~~~~~~~~~~~~~~~~~~~~~

The dispatcher enters the transaction through ``HookedBlock`` of ``next.transactions``, which follows the order below.

#. The action runs, and ``next.transactions.on_rollback`` collects its hooks.
#. Before the block exits, every commit hook registered inside it is wrapped, so an error is logged and sent as ``action_hook_failed`` instead of raising.
   The wrapping reaches Django's hooks, those of a library, and every alias, and leaves a hook registered before the block as it was.
#. The block commits and runs its commit hooks.
   Inside a transaction around the request they wait for that transaction.
#. A block whose work is gone runs the rollback hooks, the last one first.
   That is a block left by an exception, a failed commit included, and one that ends while a connection is marked for rollback.
#. The effects of the outcome follow the block, such as the end of a form run or a wizard pass and the success signals.
   Under a transaction around the request they wait for its commit.
   A block that was undone without an exception drops them, logs a warning, and leaves the outcome alone, which ``block.undone`` tells the dispatcher.

The wrapping keeps one failing hook from dropping the hooks after it, and from rolling back the transaction of the next alias.

Wizard passes
-------------

The ``{% form %}`` tag writes into ``_next_form_pass`` the random ``pass_id`` of the draft and an HMAC over the stored answers of the steps before the current one.
On a step POST the dispatcher compares the token with the draft and finds a ``FormRefusal`` for a page that is out of date.
The dispatcher then raises the same ``RefusalError`` a ``ValidationError`` of ``done`` becomes, with one of the results below.

- A step that can still show is refused on its bound form, after the object check and a validate-only pass.
- A step behind a gap, or one ``get_steps`` no longer lists, is refused before its form is built, so ``get_form_kwargs`` never runs over missing answers.
  The refusal carries a URL instead of a form, and the outcome is a ``WIZARD_ADVANCE``, or a ``RUNNING`` while another submission is inside ``done``, with the reason among the messages of ``django.contrib.messages``.

A re-render keeps the posted token, since a fresh one would pass answers another tab changed off as seen.
A refusal other than ``running``, a move to another step, a GET, and the re-render after a ``done`` that returned ``None`` carry a token of what is stored now.
A step whose draft could not be saved, because other requests kept moving it, is refused with ``unsaved``.

The dispatcher owns the completion of a pass and takes the steps below on the last step.

#. The page admission, the static guard, and ``check_permissions`` admit the request.
#. ``wait`` of the run backend waits for a completion of the posted pass ahead of the transaction, which held open could keep the first one from its commit.
#. The transaction opens, and the pass is claimed through ``FORM_RUN_BACKEND``, the store of the form runs, under a digest of the storage id and the pass id, for ``LEASE`` seconds.
   A page without a token has two names once a draft is stored, the pass id of the draft and the number of the form, and both are claimed.
#. A claim that is held loads the draft again, answers a repeat of the same content with the answer of ``done``, and refuses any other.
   The draft of a completed pass reads as empty for the rest of the request.
#. The page is compared with the draft, the form is built, and its object check and its validation run.
#. The stored steps are validated again and ``done`` runs.

``FormRun`` gives every claim back unless ``done`` ended the pass and its block kept the work, so an invalid form, a denial, and a refusal free it alike.
A step that only its own answer makes the last one claims the pass after its form is valid.
Each claim has a value of its own, which no other claim shares.
The bundled backend compares that value before it ends or releases a claim whose lease is over, so a ``done`` that outlived its lease never touches the claim of another request.
A last step sent again with the same content gets the answer of ``done``, the page path and the token of the step counting as content.
Neither the version of the draft nor the session key is part of the claim, so a login inside ``done`` and a step saved meanwhile open no second completion.
After the commit the pass is marked as completed first and its draft is dropped after that.
A ``done`` that signed the visitor in or out ends the pass without an outcome, so its repeat reads ``finished``.
A repeat writes nothing to the draft.

Validate-only short circuit
---------------------------

A partial request whose intent carries validate fields short-circuits the pipeline on the already bound form.
The branch fires in the form path and in the wizard step path only after the static guard, the ``check_permissions`` hook, the form binding, and the ``has_object_permission`` hook have all passed, so a guarded validator is never an anonymous oracle.
A redirect one of those layers answers with becomes an envelope with no operation, since a check in the background moves no page.
The dispatcher answers with the validation envelope, the handler never runs, the success signals never fire, and wizard storage stays untouched.
A request without validate fields falls through to the normal submit path.
See :doc:`/content/topics/partial-rendering/scenarios` for the client-side flow.

Origin resolution
-----------------

The hidden ``_next_form_origin`` field on every rendered form carries the URL path of the origin page.
At dispatch the field is validated as a same-site path, the script prefix from :func:`django.urls.get_script_prefix` is stripped, and the remainder is resolved through :func:`django.urls.resolve` with the per-request URLconf from ``request.urlconf`` when one is set.
The resolved match yields the typed URL kwargs and the origin page source.
The typed URL kwargs come through the real URL converters, and the origin page source comes from the ``next_page_path`` attribute that the file router sets on every routed view, including the synthesised ``page.py`` location of virtual ``template.djx`` routes.
The result is memoised on the request, because the access checks, the form construction, and the response shaping all read it.
``X-Next-Origin`` never reaches this resolution, the header names only the page ``return_path`` sends the user back to.

A missing field, an off-site value, a path that does not resolve, or a page outside the protocol yields no origin match.
The dispatcher then raises :exc:`~django.core.exceptions.BadRequest` with ``MISSING_ORIGIN``, ``Missing or invalid _next_form_origin``, before any origin or owner admission and before the handler, so the project :data:`~django.conf.urls.handler400` answers it.
A resolved view without ``next_page_path`` yields a match with no page.
A page-scoped action whose page runs a guard step or loads a ``DObject`` row refuses that match with :exc:`~django.core.exceptions.PermissionDenied` and ``form_access_denied`` with ``reason="denied"``, the refusal of any POST whose serving page lies outside the directory of the owner page.
Any other action hands the match to its handler, and the invalid branch and the re-render after a handler that returns ``None`` raise ``BadRequest`` with ``NO_ORIGIN_PAGE``, ``The _next_form_origin names no page to re-render``.
Both messages are constants of ``next.forms.dispatch.responses``.
A hand-written view opts into re-rendering by carrying its own ``next_page_path`` attribute, see :ref:`topics-forms-templates-handwritten-views`.

Backends
--------

The ``FORM_ACTION_BACKENDS`` setting lists the active backends.
Each backend is a full implementation of the ``FormActionBackend`` contract, not a step in a middleware chain.
A backend owns the registry, the URL generation, and the dispatch for every action it registers.

The default value registers ``RegistryFormActionBackend``.
Its ``dispatch`` method resolves the UID to an action and forwards the request to ``FormActionDispatch``, which resolves the posted origin, has that page authorize the request, builds the form, and runs the validation chain.

A project customises dispatch by subclassing ``RegistryFormActionBackend`` and overriding ``dispatch``.
The override calls ``super().dispatch`` to keep the standard pipeline.

.. _internals-action-dispatch-shaping:

Partial shaping
---------------

``next.partial.shaping`` is what the last step of dispatch becomes when the request is a partial one.
The base ``shape_response`` asks ``backend.shaper`` first, and the default ``FormShaper`` composes a patch envelope for a partial request instead of a full page.
The package splits into one-word submodules, ``outcomes`` for the routing of an outcome to its envelope, ``validate`` for the validate-only pass, ``scrub`` for error cleaning, ``targets`` for origin and zone resolution, ``csrf`` for the rotation marker, and ``responses`` for the serialisation.

Outcome taxonomy
~~~~~~~~~~~~~~~~

The shapes below cover every partial answer, the ``ActionOutcomeKind`` members plus the validate-only pass that short-circuits ahead of them.

``INVALID``.
   The failed form comes back as a morph.
   A zone the request names and the origin page declares re-renders with the bound form in the overrides, and without such a zone the envelope morphs the form by uid and asks the client to trim it out of the rendered page.
   The response carries ``X-Next-Form: invalid`` and ``X-Next-Action: <uid>`` alongside the envelope, and the machine-readable form meta rides in the patches.
   The pending ``contrib.messages`` turn into toast patches unless the zone printed them.

``RUNNING``.
   A repeat whose first press is still under way comes back as the same morph, with the status 409, ``X-Next-Form: running``, and ``Retry-After``.
   The header tells it from a 409 the action answered itself, so the client counts the send as unanswered and keeps its number.
   The envelope names no form outcome.
   An action without a form has its markup redrawn with the reason in a toast, and a wizard step that cannot show brings the toast alone.

``WIZARD_ADVANCE``.
   A step advance is a master-zone morph, never a redirect.
   An outcome with no target answers HTTP 204, and a wizard the shaper cannot resolve to a page falls back to a plain redirect, as does a next step whose page refuses to serve the request.
   The resolved case renders the next step's zone directly on a visit of the next step URL, so its form carries that URL, and pushes the URL to history only when the wizard opts in.
   A move to another step drains the pending ``contrib.messages`` into toast patches, a plain advance included, since no page load follows that would show them.
   A zone that prints the messages itself shows them there, and no toast follows.

``RESULT``.
   A handler response, or the redirect of an ``on_invalid`` hook.
   One that is already a patch envelope passes through untouched.
   A redirect of any ``3xx`` status becomes a ``visit`` patch, marked ``external`` when the target is not same-host.
   A ``307`` or ``308`` to the origin of the request passes as it is, since a ``visit`` is a ``GET`` and drops the body such a redirect asks to send again.
   The envelope takes over the cookies of the redirect and its headers, except the ``Location`` and the headers that describe a body, and joins the ``Vary`` of both.
   A ``None`` result runs the success funnel, which morphs the form or its zone in place and drains the pending ``contrib.messages`` into toast patches.
   A zone that prints the messages itself shows them there, and no toast follows.
   Anything else falls back to the default full-page envelope.

``DENIED``.
   A redirect sent in place of an action that never ran or did not run to its end, see `Denials`_.
   It becomes a ``visit`` patch marked ``refused`` whatever its status, with the cookies and headers a ``RESULT`` redirect keeps.
   The mark tells the client that the visitor asked for the action and not for that page, so the ``visit`` yields to a logout that caused the denial and to a later action that moved the page, see :ref:`topics-router-browser-leads`.
   A validate-only request gets an envelope with no operation instead.

Validate-only.
   The pass binds and validates the form, scrubs the errors, morphs the same target the invalid branch would, attaches the form meta, and sends ``field_validated``.
   No handler runs and no wizard storage is touched.

Error scrubbing
~~~~~~~~~~~~~~~

A validate pass answers for the fields it named and nothing else.
The scrubber keeps only the errors of the requested fields and deletes the rest off the bound form, so a blur on one field never surfaces an error the visitor has not reached yet.
Non-field errors follow the submit rather than the blur, so a ``clean()`` result is dropped from a validate pass, and a formset loses the non-form errors a cross-member clean produced.
File fields drop out of the requested set before the walk, because a multipart upload is never replayed on a blur, so naming one from the client cannot make the server answer for it.
A formset is scrubbed member by member, and every error name travels under the prefix of its row, the same wire name the client reads.

CSRF rotation
~~~~~~~~~~~~~

The rotation marker Django sets on ``request.META`` is read before any re-render runs.
A login on submit rotates the token, and reading the marker after a render would flag every response instead of the one that rotated.
When the marker is up, the fresh CSRF payload is stamped into the envelope, so the client runtime replaces the token it holds without a full navigation.

Target resolution
~~~~~~~~~~~~~~~~~

The origin target is the page serving the zones of the request over the resolved posted origin, with the URL kwargs of that origin, shared by the validate pass and the success funnel so both work off one resolution.
``served_target`` of ``next.partial.shaping.targets`` picks that page, the intercepting page whose zone the request names or the origin page itself, and asks no rule again, since the dispatcher admitted it before the handler ran.
The zone is the first name the partial intent asks for that the serving page actually declares, and a request naming no such zone falls through to the form-by-uid morph.
A wizard step target resolves the next step URL through the same URLconf without running that page's view, keeping the captured kwargs unfiltered so the step renders every parameter it declares.
The next step renders in the zone of the page serving it, so a wizard of an intercepting page advances inside its modal.
That page admits the advance before its zone renders, and a refusal answers with the plain step redirect a client without the runtime follows anyway, see :doc:`/content/topics/forms/wizard`.

Rendering after an action
-------------------------

A re-render, a zone or form morph, a wizard step advance, a field validation, and the context build behind ``Patches.meta`` and ``Patches.context`` run on a GET visit of a page URL.
``admitted_visit`` of ``next.pages.grants`` opens it, hands the visit the guard answers held for that URL and spends them, so a later render asks again.
An admission a render after the handler needs, of a foreign page or of the next wizard step, runs on an empty dependency cache as well, so a rule or a guard step reads what the handler wrote.
``visit_request`` of ``next.pages.visits`` builds the visit with the :class:`~django.urls.ResolverMatch` of the origin as its ``resolver_match``, and ``admitted_visit`` binds an empty dependency cache to it.
The handler, the form construction, and the form hooks run on the live POST.
The render flags, the CSP nonce, and the CSRF cookie state come back from the visit to the live request.

Dispatch dependency cache
-------------------------

The dispatcher creates a fresh dependency cache on every POST and shares it across each stage of the dispatch.
``get_initial``, the factory resolution, the handler call, and the ``on_invalid`` hook read and write the same cache.
The access rule of the owner and of the origin page reads and writes it too, so a row a rule loaded is the row the handler receives.
The guard steps and the ``DObject`` rows of the admission resolve on a copy of it, since they answer a GET visit of the origin, so a ``Depends`` value or a row they resolved never reaches the handler, which resolves its own on the live POST.
The grant keeps those rows for a re-render before the handler alone.
This has the consequences below.

- Custom providers are idempotent across the dispatch stages.
- A render after the action resolves over a cache of its own, so a named dependency resolves again there.

The cache hangs on ``request`` through ``bind_dep_cache``.
Read it through ``next.deps.render_dep_cache(request)``.

The origin-page re-render reuses the compiled page template.
The page manager caches the composed template source and its compiled ``Template`` keyed by source mtime, so a warm re-render performs no file reads and no template parsing.

Signals
-------

The forms subsystem sends the signals below.
``action_registered`` fires at import time, the dispatch signals fire per request, and the backend-load signals fire when the settings-driven backends are built.

- ``action_registered`` fires at import time, once per registration when the registry stores the action target, and again for every declared action when the backends are rebuilt from a change to ``NEXT_FRAMEWORK``.
  The target is a handler, a form class, or a wizard class.
- ``form_validation_failed`` fires at request time, once per submission whose form fails validation, a failing wizard step included.
- ``action_refused`` fires at request time after the rollback, once per refusal through ``ValidationError``, per repeat that is turned away, per wizard page that is out of date, and per step whose draft could not be saved, with the action name, the action uid, the live request, the bound form or ``None``, the URL kwargs, the error, and the wizard step in the payload.
- ``action_dispatched`` fires at request time, once per handler invocation whose work is kept even when its answer fails to render, once per stored wizard step, and once for the last step of a completed pass, with the action name, the action uid, the live request, the bound form (``None`` for form-less actions), the URL kwargs, the handler duration, the response status, and the dispatch dependency cache in the payload.
  A wizard step advance runs no handler and reports ``duration_ms`` as ``0.0``.
- ``wizard_step_submitted`` fires at request time after a wizard step validates and is stored, and for the last step once the pass completes, with the wizard class as the sender and the step name plus a copy of its cleaned data in the payload.
- ``wizard_completed`` fires at request time once the wizard ``done`` method returned and the action transaction committed, whatever status its response carries, with the wizard class as the sender and the merged cleaned data in the payload.
  A refusal, an exception from ``done``, a failed commit, and a transaction marked for rollback skip the signal and keep the saved drafts.
- ``action_hook_failed`` fires when a commit hook or a rollback hook of an action raises, once per failing hook, see :ref:`topics-forms-signals-action-hook-failed`.
- ``form_access_denied`` fires at request time when the admission of the owner or of the origin page, a dynamic permission hook, a registered permission on the bound form, or the body of the action denies a request, never on the static guard path, with the action name, the action uid, the live request, the ``layer`` (``"page"``, ``"view"``, ``"object"``, or ``"handler"``), and the ``reason`` (``"raised"``, ``"denied"``, or ``"response"``) in the payload.
  A ``"page"`` denial is always ``"denied"``, for a refused rule and for a guard step that raised a 403.
- ``form_backend_loaded`` fires once per ``FORM_ACTION_BACKENDS`` entry the loader turns into an instance, on first use and again on every rebuild a change to ``NEXT_FRAMEWORK`` triggers, and a skipped entry sends nothing.
- ``wizard_backend_loaded`` fires when the single ``FORM_WIZARD_BACKEND`` instance is built, on first use and again after a settings reload rebuilds it.

Every request-time signal carries ``uid`` and ``request``.
``uid`` is the registry identity also stamped on the ``data-next-action`` markup attribute, ``None`` for a backend whose meta stores no uid.
``request`` is the live ``HttpRequest`` and receivers must not retain it past the call.
The load-time signals carry neither, sending the resolved backend class as the sender with ``config``, a copy of the settings entry, and ``instance`` in the payload.

Extension points
----------------

- Subclass ``RegistryFormActionBackend`` and override ``dispatch`` to wrap the standard pipeline.
- Override ``render_invalid_page`` for custom validation-error HTML, or ``shape_response`` for a custom response envelope.
  The base ``shape_response`` asks ``self.shaper`` first and reaches the default full-page envelope only when the shaper answers ``None``, so an override that calls neither ``super().shape_response`` nor ``self.shaper.shape`` disables the patch envelopes.
- Name another ``ResponseShaper`` class under the entry's ``OPTIONS["SHAPER"]`` to change how every outcome and validate-only pass of the backend is shaped.
- Register the custom backend through ``FORM_ACTION_BACKENDS``.
- Subscribe to ``action_dispatched`` for audit and cache invalidation.
- Subscribe to ``form_validation_failed`` for alerting on failure rates, and to ``action_refused`` for the refusals of valid input.

See also
--------

.. seealso::

   :doc:`/content/topics/forms/index` for the topic subtree.
   :doc:`/content/topics/forms/validation-rerender` for the failure flow.
