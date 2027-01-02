.. _ref-forms:

Forms reference
===============

Module summary
--------------

``next.forms`` exposes form base classes, the ``@action`` decorator, formset helpers, frozen field and form specs, and a curated set of commonly used Django form fields and widgets.
Any public ``django.forms`` name is also importable from ``next.forms``, see `Fields and widgets`_ for the contract.

API tiers
---------

The forms surface splits into tiers that describe the intended audience for each name.
The lists below are representative.
The autodoc blocks under `Public API`_ are the exhaustive surface.

Stable.
   ``Form``, ``ModelForm``, ``BaseForm``, ``BaseModelForm``, ``@action``, ``redirect_back``, ``FormWizard``, ``DForm``, ``FormActionNotFoundError``, and ``autodiscover_forms``.
   Use these in application code.
   Form classes self-register, so reach for ``@action`` only for form-less handlers.

Advanced.
   Use these when writing a custom backend or a form renderer.

   .. list-table::
      :header-rows: 1
      :widths: 30 70

      * - Area
        - Names
      * - Backends
        - ``FormActionBackend``, ``RegistryFormActionBackend``, ``RegistryBackendSnapshot``, ``ActionRegistration``, ``ActionGuard``
      * - Outcomes
        - ``ActionOutcome``, ``ActionOutcomeKind``
      * - Specs
        - ``FieldSpec``, ``FormsetSpec``, ``FormSpec``, ``FormSectionSpec``, ``FormsetRowSpec``, ``FieldKind``, and the helpers ``field_spec``, ``form_spec``, ``formset_spec``
      * - Origin helpers
        - ``OriginMatch``, ``form_origin``, ``return_path``, ``resolve_url_to_match``, ``resolve_url_to_page``, ``render_origin_page``
      * - Wizard storage
        - ``FormWizardBackend``, ``SessionFormWizardBackend``, ``CacheFormWizardBackend``, ``WizardDraft``
      * - Form runs
        - ``FormRunBackend``, ``CacheFormRunBackend``, ``RunRecord``, and the helper ``form_number``
      * - Rendering and formsets
        - ``ComponentWidget``, ``ComponentSelect``, ``ComponentRadioSelect``, ``ComponentSelectMultiple``, ``ComponentCheckboxSelectMultiple``, ``ComponentCheckboxInput``, ``ComponentFileInput``, ``cleanup_extra_initial``
      * - Permissions and signals
        - ``PermissionOutcome`` for the dynamic permission hooks, ``ActionAnswer`` for ``on_valid`` and ``on_invalid``, and the ``signals`` submodule

Framework machinery.
   The wiring lives on the owning submodules and is not re-exported at the package level.
   ``FormActionDispatch`` lives in ``next.forms.dispatch``, whose ``effects``, ``permissions``, ``responses``, ``runs``, and ``wizard`` submodules carry the pipeline bodies.
   ``next.forms.build`` holds the form construction that rendering and dispatch share.
   ``FormActionManager``, the ``form_action_manager`` instance, ``build_form_namespace_for_action``, ``resolve_component_anchor``, and ``resolve_page_anchor`` live in ``next.forms.manager``.
   ``resolve_page_anchor`` answers the anchor a page template looks an action name up under, the page itself, or for an intercepting page the page and then its target, with the meta registered there.
   ``ActionMeta``, ``record_possible_collision``, and ``declaring_files`` live in ``next.forms.backends``.
   ``build_action_guard`` lives in ``next.forms.guards``.
   ``file_to_dotted_module`` and ``scope_key_for`` live in ``next.forms.uid``.
   ``wire_errors``, ``error_message_count``, and ``error_field_names`` live in ``next.forms.formsets`` and name the errors of a form or a formset the way the signals and the partial form meta report them.
   The ``wizard_backend_manager`` instance lives in ``next.forms.wizard``.
   ``FormProvider`` and ``CleanedDataProvider`` live in ``next.forms.markers``.
   ``bind_component_widgets``, ``ComponentChoiceWidget``, ``WidgetOptions``, ``WidgetOptionGroup``, and ``WidgetOption`` live in ``next.forms.widgets``.
   ``render_form_page_with_errors`` and the ``ErrorRenderParams`` bundle it takes live in ``next.forms.rendering``.
   ``FormNode``, the node ``{% form %}`` compiles to, and ``anchor_lookup_from_context`` live in ``next.forms.nodes``, which is where the partial checks reach the node without importing the tag library.
   ``RegistrationDiagnostics`` and the ``registration_diagnostics`` instance live in ``next.forms.registration``.
   ``next.forms.transport`` holds the ``Transport`` alias, the ``TRANSPORTS`` it admits, the ``data-next-transport`` and ``X-Next-Transport`` names, and the tunnel refusals ``http_only`` and ``rotation_refused`` the dispatch answers with.
   ``next.forms.runs`` holds the ``run_backend_manager`` instance, ``NUMBER_FIELD_NAME``, the wire name ``_next_form_number`` of the hidden field with the number of a form, and ``FormRefusal``, whose values are the codes of a submission that is turned away, see :ref:`topics-forms-actions-repeats`.
   ``next.forms.passes`` holds ``WIZARD_FIELD_NAME``, the wire name ``_next_form_pass`` of the hidden field a wizard step carries, see :ref:`topics-forms-wizard-passes`.
   The forms system checks live in ``next.forms.checks``, a package of one-word submodules, ``actions``, ``caches``, ``config``, ``csrf``, ``protocol``, ``tags``, ``widgets``, and ``wizards`` for the checks themselves and ``sources`` for the registration readers they share.
   The framework application config imports the package at startup, and the forms package re-exports it, so ``next.forms.checks`` names the same package either way.
   ``next.forms.ports`` holds ``ActionOwnersImpl``, which binds the ``action_owners`` reader of ``sources`` to the ``ActionOwners`` port of :doc:`ports`.
   ``FormActionNotFoundError``, ``FormStoreError``, ``SessionRotationError``, and ``UnregisteredComponentError`` live in ``next.forms.errors`` and are re-exported at the package level.
   The UID helpers ``FORM_ACTION_REVERSE_NAME``, ``URL_NAME_FORM_ACTION``, ``ORIGIN_FIELD_NAME``, ``KEY_FIELD_NAME``, ``MAX_ORIGIN_LENGTH``, ``reverse_form_action``, ``current_origin_path``, ``is_path_only``, ``validated_origin_path``, and ``posted_origin_path`` live in ``next.forms.uid``.

Internal hooks.
   Underscore-prefixed helpers inside the submodules, such as the helpers of ``next.forms.build`` that only that module calls, are implementation details.
   ``next.forms.__all__`` is the source of truth for the curated package surface and exports no underscore names.
   Do not import underscore names in application code.

.. _ref-forms-meta-keys:

``Meta`` keys
-------------

The framework reads the ``Meta`` keys below on a ``Form``, a ``ModelForm``, or a ``FormWizard``, beside Django's own ``model``, ``fields``, and the rest.
The access keys are read along the class hierarchy key by key, so an own ``Meta`` overrides only the keys it states.
``abstract`` is never inherited, and every other key follows Django, where an own ``Meta`` replaces the inherited one unless it subclasses it.

.. list-table::
   :header-rows: 1
   :widths: 20 25 15 15 25

   * - Key
     - Value
     - Default
     - Inherited
     - Detail
   * - ``scope``
     - ``"page"`` or ``"shared"``
     - From the owning file
     - With ``Meta``
     - :ref:`topics-forms-actions-owner`
   * - ``abstract``
     - ``bool``
     - ``False``
     - Never
     - :ref:`topics-forms-actions-abstract`
   * - ``login_required``
     - ``bool``
     - ``False``
     - Per key
     - :ref:`topics-forms-actions-guards`
   * - ``permission_required``
     - A permission name or an iterable of names
     - ``None``
     - Per key
     - :ref:`topics-forms-actions-guards`
   * - ``public``
     - ``bool``
     - ``False``
     - Per key
     - :ref:`topics-forms-actions-guards`
   * - ``success_url``
     - A path, a lazy object, or a zero-argument callable
     - ``None``, the return page
     - With ``Meta``
     - :ref:`topics-forms-actions-success`
   * - ``success_message``
     - A ``%`` template over ``cleaned_data``
     - ``""``
     - With ``Meta``
     - :ref:`topics-forms-actions-success`
   * - ``instance_from_url``
     - A URL kwarg named like the model field, or a dict of URL kwarg to model field, on a ``ModelForm``
     - ``None``
     - With ``Meta``
     - :doc:`/content/topics/forms/modelforms`
   * - ``atomic``
     - ``True``, ``False``, ``"writes"``, ``None``, or an ``AtomicOverride``
     - ``None``, the method rule
     - With ``Meta``
     - :ref:`topics-forms-actions-transactions`
   * - ``transport``
     - ``"http"`` or ``"any"``
     - ``"http"``
     - With ``Meta``
     - :ref:`topics-forms-actions-transport`
   * - ``requires_runtime``
     - ``bool``
     - ``False``
     - With ``Meta``
     - :ref:`topics-forms-actions-requires-runtime`
   * - ``repeatable``
     - ``bool``, refused with a ``TypeError`` on a ``FormWizard``
     - ``False``
     - With ``Meta``
     - :ref:`topics-forms-actions-repeatable`
   * - ``steps``
     - A list of ``(name, form class)`` pairs, on a ``FormWizard``
     - ``[]``
     - With ``Meta``
     - :doc:`/content/topics/forms/wizard`
   * - ``url_param``
     - The URL kwarg that carries the step, on a ``FormWizard``
     - ``"step"``
     - With ``Meta``
     - :doc:`/content/topics/forms/wizard`
   * - ``shared_fields``
     - A field name or a list of them, on a ``FormWizard``
     - ``()``
     - With ``Meta``
     - :doc:`/content/topics/forms/wizard`
   * - ``push_steps``
     - ``bool``, on a ``FormWizard``
     - The ``PUSH_WIZARD_STEPS`` option of the partial backend
     - With ``Meta``
     - :doc:`/content/topics/forms/wizard`

Public API
----------

Autodiscover
~~~~~~~~~~~~

.. autofunction:: next.forms.autodiscover_forms

.. autofunction:: next.forms.declare_every_action

``NextFrameworkConfig.ready`` calls ``declare_every_action`` once the app modules are imported unless ``LAZY_COMPONENT_MODULES`` is true.
A ``request_started`` receiver repeats the walk before the first request after the routes or the framework settings move, so every action is declared before any request reaches a backend, see :doc:`/content/topics/forms/backends`.

``autodiscover_forms`` imports the ``forms`` module of each app outside Django and next.dj, so re-runs are no-ops while Python caches the imported modules.
It imports nothing while ``FORM_AUTODISCOVER`` is false, see :doc:`settings`.
A test that registers an action for one block wraps it in :func:`next.testing.override_form_action`, which restores the registries and the registration diagnostics on exit, see :doc:`/content/ref/testing`.

Posted fields
~~~~~~~~~~~~~

.. autofunction:: next.forms.posted_fields

``posted_fields(request)`` returns what a submission carries for its form, as a mapping of each name to a tuple of values.
It leaves out the fields of Django and next.dj, meaning ``csrfmiddlewaretoken`` and every name that starts with ``_next_``.
A custom backend or a receiver that logs the posted data reads it through this function.
A secret among the fields of the project stays in the mapping, so the caller drops it before it stores anything.

Decorator
~~~~~~~~~

.. autofunction:: next.forms.action

``atomic=`` decides whether the action runs inside a request transaction and wins over ``TRANSACTIONS``, see :doc:`settings`.
``True`` and ``False`` turn the transaction on or off on ``TRANSACTIONS["ALIASES"]``, ``"writes"`` opens it right before the first write, and an ``AtomicOverride`` of ``next.transactions`` names its own ``aliases``, ``"all"`` or a list of database aliases.
Without it a ``POST`` runs inside a transaction by the default rule, with or without ``ATOMIC_REQUESTS``.
The dispatch view is marked with :func:`~django.db.transaction.non_atomic_requests` on every alias and runs the access checks of the action before it opens the transaction, so a refused request opens none.
The transaction commits once the handler returns, whatever the status of a returned response, and an exception rolls it back.
The response is shaped after the commit, so it renders what was saved.
The checks on the bound row run inside the transaction, and ``form_access_denied`` is sent once it has closed.
A check that denies or raises rolls the transaction back, while a ``has_object_permission`` that returns a response commits it.
A tunneled action refused for rotating the session rolls its transaction back.
Any other ``atomic=`` value, or an ``AtomicOverride`` holding a value of the wrong shape, applies nothing and is reported as :checkcode:`next.transactions.E001`.
A ``Form``, ``ModelForm``, or ``FormWizard`` registered through its own ``Meta`` declares the same choice as ``Meta.atomic``, read once at registration into the ``atomic`` field of its ``ActionRegistration`` and checked by the same rule.
``Meta.atomic`` is inherited like the other ``Meta`` options, and an ``@action(form_class=F)`` without ``atomic=`` takes ``F.Meta.atomic``, while an ``atomic=`` on the decorator wins over it.
A :func:`~django.db.transaction.on_commit` hook registered inside the action fires when the action's transaction commits, not when it is registered.
An action whose handler does slow work outside the database, such as a sleep, an outbound HTTP call, or sending mail, opts out with ``atomic=False`` or ``Meta.atomic = False``, so it holds no connection inside an open transaction while that work runs.
``page.transaction()`` does not cover the actions its page declares, see :ref:`topics-forms-actions-transactions`.

Exceptions
~~~~~~~~~~

``FormActionNotFoundError`` is raised when no registered action matches a requested name.
``FormActionManager.get_action_url`` and ``FormActionManager.require_action_meta``, the ``{% form %}`` and ``{% action_url %}`` tags, and the testing helpers ``resolve_action_url`` and ``build_form_for`` all raise it.
``get_action_url`` composes the same refusal whether one backend is configured or several, so the shape of the failure never follows the length of the settings list.
It subclasses ``LookupError`` and carries the failing ``name``, the ``page_path`` that was searched, the close-match ``suggestions`` tuple, the ``declared_in`` tuple, and the ``registry_empty`` flag.
Every raising surface renders the suggestions into the message as ``Closest matches: 'x', 'y'``, computed by close-match comparison against the other registered names.
When the name is registered but not in the searched scope, ``declared_in`` holds the files that declare it and the message lists them.
The comparison and the message run on first render, so probing for an action by catching the exception costs no close-match work.
When ``registry_empty`` is true the message also explains that no actions are registered at all and points at autodiscovery.

.. autoexception:: next.forms.FormActionNotFoundError
   :members:

``SessionRotationError`` is raised by ``cycle_key()``, ``flush()``, ``create()``, ``delete()``, their async forms, and an attribute write of the session in an action that runs over the WebSocket tunnel, before the store writes, see :ref:`topics-realtime-tunnel`.
``UnregisteredComponentError`` is a ``LookupError`` raised while a ``ComponentWidget`` renders a component name nothing registered, with the closest visible component names rendered into the message on first read.

``FormStoreError`` stands for the failure a cache client hides, as one with ``ignore_exc`` or ``IGNORE_EXCEPTIONS`` does.
Such a client answers as if another request held the key and then finds nothing under it.
``unavailable`` of a run backend receives the error, and a wizard step raises it when ``CacheFormWizardBackend`` cannot store the draft.

.. autoexception:: next.forms.FormStoreError

.. autoexception:: next.forms.SessionRotationError

.. autoexception:: next.forms.UnregisteredComponentError
   :members:

Form base classes
~~~~~~~~~~~~~~~~~

``get_form_kwargs`` is the opt-in classmethod that returns the constructor kwargs, see :ref:`topics-forms-actions-form-kwargs`.
``on_valid``, ``on_invalid``, and ``done`` of a wizard return ``ActionAnswer``, the ``HttpResponseBase | str | Model | None`` alias re-exported from ``next.forms``, and an override may name any one of them.
An override that hands on ``super().on_valid(request)`` names the alias itself.
``on_invalid`` is the opt-in answer to an invalid or refused submission, called after the action transaction closed with the parameters the override names, see :ref:`topics-forms-actions-on-invalid`.
``check_permissions`` and ``has_object_permission`` are the opt-in dynamic permission hooks.
Each returns ``PermissionOutcome``, the ``bool | HttpResponse | None`` alias re-exported from ``next.forms``.
See :ref:`topics-forms-actions-dynamic-guards` for the authoring contract and the ordering against the static guard.

.. autoclass:: next.forms.Form
   :members:

.. autoclass:: next.forms.ModelForm
   :members:

.. autoclass:: next.forms.BaseForm
   :members: get_initial, get_form_kwargs, get_success_message, on_valid, on_invalid, check_permissions, has_object_permission

.. autoclass:: next.forms.BaseModelForm
   :members: get_initial, get_form_kwargs, get_success_message, on_valid, on_invalid, check_permissions, has_object_permission

Form wizard
~~~~~~~~~~~

``FormWizard`` routes a sequence of step forms across requests.
``FormWizardBackend`` is the draft-persistence contract of ``load``, ``save``, and ``clear``, ``SessionFormWizardBackend`` is the bundled default, and ``CacheFormWizardBackend`` is the cache-backed alternative.
``WizardDraft`` is the value they store, the id of the pass, the version, and the posted data of each saved step, every step but the last, and ``encode_draft`` and ``decode_draft`` of ``next.forms.drafts`` are the JSON codec every bundled backend stores it by.
The wizard ``check_permissions`` classmethod is the view-level dynamic permission hook, enforced per step POST.
See :doc:`/content/topics/forms/wizard` and :doc:`/content/topics/forms/wizard-backend` for the topic guides.

.. autoclass:: next.forms.FormWizard
   :members:

.. autoclass:: next.forms.FormWizardBackend
   :members:

.. autoclass:: next.forms.WizardDraft
   :members: fresh, with_step, follows

.. autoclass:: next.forms.SessionFormWizardBackend
   :members:

.. autoclass:: next.forms.CacheFormWizardBackend
   :members:

``wizard_backend_manager`` in ``next.forms.wizard`` is the lazy holder for the single configured wizard backend, a ``SingleBackendManager`` bound to ``FORM_WIZARD_BACKEND``.
It reads the setting on first use and caches the result.
A malformed entry, an unimportable path, or a class outside the ``FormWizardBackend`` family raises ``ImproperlyConfigured`` out of ``get``, since a family with one backend has nothing to fall back to.

.. autoclass:: next.backends.SingleBackendManager
   :members:
   :no-index:

The canonical entry for the class lives in :doc:`backends`.

Form runs
~~~~~~~~~

``FormRunBackend`` lets the number of a rendered form run its action once, and ``CacheFormRunBackend`` is the bundled backend over the Django cache.
``claim``, ``read``, ``finish``, and ``release`` are the store, and ``wait``, ``replays``, and ``unavailable`` are the decisions a project overrides, see :doc:`/content/howto/change-what-a-repeated-submission-does`.
``claim`` returns the value of the claim it took, or the ``RunRecord`` of the claim that holds the number.
``run_backend_manager`` of ``next.forms.runs`` holds the instance ``FORM_RUN_BACKEND`` names, see :doc:`settings`.

``form_number(request)`` returns the number a POST carries in ``_next_form_number``, and ``None`` for a form without one or with an empty field.
A value of another shape than 16 to 128 characters from ``[A-Za-z0-9-]`` raises :exc:`~django.core.exceptions.BadRequest`.
``FormWizard.pass_id`` names the pass of a wizard, see :ref:`topics-forms-actions-outside-key` for both.

.. autofunction:: next.forms.form_number

.. autoclass:: next.forms.FormRunBackend
   :members:

.. autoclass:: next.forms.CacheFormRunBackend
   :members:

.. autoclass:: next.forms.RunRecord
   :members:

Fields and widgets
~~~~~~~~~~~~~~~~~~

The framework re-exports a curated set of commonly used Django form fields and widgets through ``next.forms`` so a single import covers most form definitions.
The package surface is a superset of ``django.forms`` by construction.
Any public ``django.forms`` name resolves through ``next.forms``, with the framework versions winning where next.dj overrides a name such as ``Form`` or ``ModelForm``, and every other name resolving to the Django original.
The factories ``formset_factory``, ``modelformset_factory``, ``inlineformset_factory``, and ``modelform_factory`` plus ``BoundField`` are re-exported statically so type checkers see them.
The rest of the passthrough resolves at runtime through the module ``__getattr__``.
The submodules ``next.forms.widgets`` and ``next.forms.formsets`` carry the same passthrough for the public names of ``django.forms.widgets`` and ``django.forms.formsets`` respectively.

.. automodule:: next.forms.base
   :members:
   :exclude-members: BaseForm, BaseModelForm, Form, ModelForm

``ComponentWidget`` renders a field through a registered next.dj component instead of a Django widget template.
See :doc:`/content/topics/forms/field-components` for the topic guide.

``field_context`` is the extension point of a component widget.
It returns the names that describe the state of the field, ``value`` on the base class, and ``render`` adds ``name`` and ``errors`` to them.
These names win over a prop or an attribute of the same name.
The ``attrs`` it receives hold their ``{{ ... }}`` strings resolved.
When an attribute carries such a string, an extra call that gets the strings as written supplies the names the string resolves against.

.. autoclass:: next.forms.ComponentWidget
   :members:

``ComponentChoiceWidget`` is the base of the choice widgets and adds ``options``, a ``WidgetOptions``, to the field context.
It mixes with a Django choice widget, which decides how the posted data is read and which markup the component draws.
The classes below cover the common ones, and a project mixes the base with another one the same way.

.. code-block:: python
   :caption: app/widgets.py, a component over another Django choice widget

   from django.forms import NullBooleanSelect

   from next.forms.widgets import ComponentChoiceWidget

   class ComponentNullBooleanSelect(ComponentChoiceWidget, NullBooleanSelect):
       pass

``ComponentChoiceWidget`` stands first among the bases, so the constructor takes the component name.
Without ``choices=`` the widget keeps the options the Django class builds itself.

.. autoclass:: next.forms.widgets.ComponentChoiceWidget
   :members:

.. autoclass:: next.forms.ComponentSelect
   :members:

.. autoclass:: next.forms.ComponentRadioSelect
   :members:

.. autoclass:: next.forms.ComponentSelectMultiple
   :members:

.. autoclass:: next.forms.ComponentCheckboxSelectMultiple
   :members:

``WidgetOptions`` is the lazy sequence a component reads as ``options``.
It calls ``optgroups`` of the Django widget on the first read and keeps the result, so iterating it, indexing it, taking its length, and reading ``groups`` share one pass over the choices.
See :ref:`topics-forms-field-components-choices` for the attributes a template reads.

.. autoclass:: next.forms.widgets.WidgetOptions
   :members:

.. autoclass:: next.forms.widgets.WidgetOptionGroup
   :members:

.. autoclass:: next.forms.widgets.WidgetOption
   :members:

``ComponentCheckboxInput`` is the ``ComponentWidget`` of a :class:`~django.forms.BooleanField`.
It passes ``value`` as ``True`` or ``False``, see :ref:`topics-forms-field-components-booleans`.

.. autoclass:: next.forms.ComponentCheckboxInput
   :members:

``ComponentFileInput`` is the ``ComponentWidget`` of a :class:`~django.forms.FileField` or :class:`~django.forms.ImageField`.
It reads its value from the uploaded files and sets ``needs_multipart_form``, so the ``{% form %}`` tag emits the multipart enctype on its own.
A stored file reaches the component as ``value``, and the ``required`` attribute is dropped once one is stored.
See :ref:`topics-forms-field-components-files` for the component contract.

.. autoclass:: next.forms.ComponentFileInput
   :members:

``bind_component_widgets`` puts one render frame on every ``ComponentWidget`` of a form before rendering, plus the field errors when they are asked for.
The frame holds the template path of the page, the path of its page module, the anchor its actions are looked up under, the request of the render, and the asset collector.
The ``{% form %}`` tag calls it, so application code needs it only when rendering a component-widget form outside the tag.
It accepts a form or a formset and binds every member form of a formset, which is how formset rendering through ``{% form %}`` carries component widgets.
It returns the frame it bound, and the ``{% form %}`` tag publishes that frame around the body of the tag, so the widgets of ``formset.empty_form``, which the formset builds on access and therefore after the bind, render under the same anchors.
The frame is what lets a field component render further components, see :ref:`topics-forms-field-components-composition`.
It imports from ``next.forms.widgets`` directly.

.. autofunction:: next.forms.widgets.bind_component_widgets

Markers
~~~~~~~

``DForm`` is re-exported from ``next.forms``.
The provider classes import from ``next.forms.markers`` directly.
``FormProvider`` auto-registers through the ``__init_subclass__`` hook on ``RegisteredParameterProvider`` and resolves the bound ``form`` parameter, so application code never instantiates it.

.. automodule:: next.forms.markers
   :members:

Dispatch
~~~~~~~~

``FormActionDispatch`` is the only public member of ``next.forms.dispatch`` and is imported from that package directly.
It runs the POST pipeline and is the sender of ``action_dispatched``, ``action_hook_failed``, ``action_refused``, ``form_validation_failed``, and ``form_access_denied``, while the pipeline bodies live in the submodules of the package.
``wizard_step_submitted`` and ``wizard_completed`` carry the wizard class instead, which is the identity their receivers filter on.
``ActionOutcome`` and ``ActionOutcomeKind`` live in ``next.forms.dispatch.responses`` and are re-exported from ``next.forms``.
``ActionOutcome`` is the frozen keyword-only dataclass a backend's ``shape_response`` hook receives, with ``ActionOutcomeKind`` as its ``kind`` discriminator.
A ``DENIED`` outcome holds in ``raw`` the redirect a permission layer or a guard step sent in place of an action that never ran or did not run to its end.
A ``RUNNING`` outcome answers a repeat of a form whose first press is still under way, and ``replayed`` marks a ``RESULT`` that repeats the answer of an earlier press, see :ref:`topics-forms-actions-repeats`.
On ``INVALID`` and ``RUNNING`` outcomes the ``page_path`` and ``origin`` fields carry the resolved identity of the origin page.
The ``page_path`` field holds the source location of its ``page.py`` and the ``origin`` field holds the validated origin URL path.
``FormActionDispatch.shape_response`` builds the default envelope for one outcome, and the backend hook delegates to it unless overridden.
``ensure_http_response`` coerces a handler return value into a response for custom backends that drive the pipeline by hand, and is reachable as ``FormActionDispatch.ensure_http_response``.
An action registered with no handler, no ``form_class``, and no ``wizard_class`` has nothing to dispatch to, so the pipeline answers HTTP 400 with a body naming the action and logs a warning on the ``next.forms.dispatch`` logger that also names the declaring file.
The registration file is a server location, so it stays in the log and out of the response body.
The underscore-prefixed helpers are internal hooks per the ``Internal hooks`` tier described above.

.. automodule:: next.forms.dispatch
   :members:

.. automodule:: next.forms.dispatch.responses
   :members:

Manager
~~~~~~~

``FormActionManager`` holds the configured backends behind the module-level ``form_action_manager`` instance.
``build_form_namespace_for_action`` builds the ``{form, wizard}`` namespace the ``{% form %}`` tag consumes, for code rendering that namespace by hand outside the tag.
All of them import from ``next.forms.manager``.
``FormActionManager.require_action_meta`` returns the resolved ``ActionMeta`` or raises ``FormActionNotFoundError`` with close-match suggestions, for callers that cannot proceed without the meta.
``reload`` rebuilds the backends from the current ``NEXT_FRAMEWORK`` and registers every action declared through the manager or the decorators on the new first backend, in declaration order.
``reset`` runs on every change to ``NEXT_FRAMEWORK`` and drops the backends only when the ``FORM_ACTION_BACKENDS`` entries differ from the loaded ones, so the next access rebuilds them.
An action registered directly on a backend instance stays with that instance and does not survive a rebuild.
``snapshot_actions`` returns an ``ActionsSnapshot`` of the declared actions and the token of every loaded backend, which ``restore_actions`` puts back.
``version`` is the cache token the lazy urlpatterns concat keys on, moved by every registration through the manager, registry clear, restore, and reload, and by a reset that drops the backends.

.. automodule:: next.forms.manager
   :members:

Backends
~~~~~~~~

``ActionRegistration`` is the value object passed to ``register_action``.
It carries the action ``name``, the ``file_path`` of the file that owns the action, the ``scope``, the optional access ``guard``, the ``public`` statement, the ``requires_runtime``, ``repeatable``, and ``transport`` values, the ``atomic`` override stored in the ``atomic`` field of ``ActionMeta``, the ``claims_name_binding`` flag, and the action target.
The target is one of ``handler``, ``form_class``, or ``wizard_class``, which lets a single ``register_action`` call serve the ``@action`` decorator, a class-bound form, and a ``FormWizard``.
``claims_name_binding`` defaults to ``False``, which keeps a bare name bound to the registration that claimed it first.
Setting it rebinds the name to this registration, which is what a test override needs to displace an action that is already registered.

``snapshot`` and ``restore`` round-trip an opaque state token so a caller can register extra actions and roll the backend back afterwards.

``ActionGuard`` is the frozen access-requirement record built from ``Meta.login_required`` and ``Meta.permission_required``, the matching ``@action`` keywords, or both.
It is stored in the ``guard`` field of ``ActionMeta`` and enforced by the dispatch pipeline before the form is built, so custom backends see the declared requirements without extra wiring.
``public`` records ``Meta.public`` or ``@action(public=True)`` in the ``public`` field of ``ActionMeta``, which :checkcode:`next.forms.W018` and :checkcode:`next.forms.W019` read and which lifts the default login of the owner of the action at dispatch.
``ActionMeta`` is a frozen dataclass, read-only once a registry holds it, and ``declares_access`` tells whether the action states who may post, through a guard or as public.

``iter_actions`` yields every stored ``ActionMeta``, which is how the forms system checks inspect any configured backend.
``FormActionManager`` instantiates one backend per ``FORM_ACTION_BACKENDS`` entry, passing the whole config dict to the backend constructor.
``scope_key_for`` derives the key the action uid and wizard storage hash from a declaration file path and a scope, tree-relative for a page inside an installed app or ``BASE_DIR``.
A file outside both keeps its absolute path.

``build_action_guard`` builds an ``ActionGuard`` from the declared ``login_required`` and ``permission_required`` values, or ``None`` when both are unset.
``record_possible_collision`` files a name collision into the registration diagnostics when a name is re-registered with a distinct handler, feeding the :checkcode:`next.forms.E001` check.
It takes the declaring file of each handler as ``old_file`` and ``new_file`` and tells handlers apart by file and qualname, so a page module that runs under a second module name, as when a test imports it by its dotted path, is no collision.
``declaring_files`` lists the files whose registered action carries a given name across the configured backends.
``ActionMeta``, ``record_possible_collision``, and ``declaring_files`` import from ``next.forms.backends`` directly, and ``build_action_guard`` from ``next.forms.guards``.
``file_to_dotted_module`` and ``scope_key_for`` import from ``next.forms.uid``.

A custom backend stores ``transport`` in the same field of ``ActionMeta``, because the dispatch and the ``{% form %}`` tag read the transport from there, ``"http"`` by default.
It stores ``repeatable`` the same way, because the tag writes no number into such a form and the dispatch claims none.
``csrf_enforced(view)`` wraps a dispatch view in :func:`~django.views.decorators.csrf.csrf_protect` and marks it, so :checkcode:`next.forms.E030` sees the route guarded, and the bundled backend wraps its own view in it.

``ResponseShaper`` is the strategy a backend asks before its default envelope, re-exported from ``next.forms``.
``shape`` answers one outcome, and a ``None`` leaves it to ``FormActionDispatch.shape_response``.
``partial`` tells whether the answer to a request patches its page rather than replaces it, so a body kept for a repeat goes back only to a request that is answered the same way.
``validating`` tells whether a request asks only to validate some fields, and the pipeline then leaves the number of the form alone and runs no action.
``validate`` answers such a request once both permission layers pass, is called for no other, and always returns a response.
Its ``form`` is ``None`` for an action without a form, whose handler such a request does not run either.

``FormActionBackend.shaper`` holds the instance of the class the entry's ``OPTIONS["SHAPER"]`` names, resolved once on first use, and the default ``next.partial.FormShaper`` answers partial requests with patch envelopes.
``next.forms`` never imports ``next.partial``, the dotted path is the only link between them.
A backend that overrides ``shape_response`` keeps partial shaping by calling ``super().shape_response`` or ``self.shaper.shape``, which :checkcode:`next.partial.W002` checks.

.. automodule:: next.forms.backends
   :members:

.. _ref-forms-overridable-surface:

Overridable backend members
^^^^^^^^^^^^^^^^^^^^^^^^^^^

A backend subclass overrides the members below, and each is part of the public contract.

.. list-table::
   :header-rows: 1
   :widths: 35 65

   * - Member
     - Contract
   * - ``__init__(config)``
     - Receives the whole ``FORM_ACTION_BACKENDS`` entry, ``OPTIONS`` included, and forwards it to ``super().__init__``.
   * - ``register_action``, ``get_action_url``, ``generate_urls``, ``dispatch``
     - Abstract on ``FormActionBackend``, so a backend written from scratch implements each, and a ``RegistryFormActionBackend`` subclass wraps them with ``super()``.
   * - ``get_meta``, ``iter_actions``, ``clear_registry``, ``snapshot``, ``restore``
     - Defaults on ``FormActionBackend`` that hold nothing, which ``RegistryFormActionBackend`` answers from its registry.
   * - ``render_invalid_page``, ``shape_response``
     - The HTML of a failed submission and the response of every outcome, see :doc:`/content/topics/forms/backends`.
   * - ``action_name``
     - The name registered under a UID on ``RegistryFormActionBackend``, ``None`` for an unknown one.

The underscore members of ``RegistryFormActionBackend``, such as its registry maps and its cached dispatch view, are internal hooks.

Transport
~~~~~~~~~

``next.forms.transport`` holds the transport an action admits and the marks that carry the choice between the tag, the client runtime, and the tunnel.
``TRANSPORT_ATTR`` is the ``data-next-transport`` attribute the ``{% form %}`` tag writes for an opted-in action, and ``TRANSPORT_HEADER`` is the ``X-Next-Transport`` header the dispatch sets on its replies.
``http_only`` answers ``421`` with ``X-Next-Transport: http`` to a tunneled request for an action that stays on HTTP.
``rotation_refused`` answers ``421`` with ``X-Next-Transport: session`` when an opted-in action rotates or flushes the session over the tunnel, see :ref:`topics-forms-actions-transport`.

.. automodule:: next.forms.transport
   :members:

Rendering
~~~~~~~~~

``render_form_page_with_errors`` re-renders the origin page template with a bound form in context.
It is the body of ``FormActionBackend.render_invalid_page`` in the bundled backend and imports from ``next.forms.rendering`` directly.
Its first argument is the ``ActionMeta`` of the dispatched action, which the bundled backend finds by the ``uid`` keyword of ``render_invalid_page``, and ``None`` renders the bare form instead of the page.
The rendered HTML flows through the asset pipeline, so co-located CSS and JS land in the response.
``ErrorRenderParams`` is the frozen bundle it takes for the failed submission, carrying the ``action_name``, the bound ``form`` or formset, the ``url_kwargs`` of the origin page, and the optional context ``overrides``.

.. automodule:: next.forms.rendering
   :members:

Registration diagnostics
~~~~~~~~~~~~~~~~~~~~~~~~

``RegistrationDiagnostics`` buffers registration problems and the abstract forms for the forms system checks, exposed as the module-level ``registration_diagnostics`` instance.
The registration paths write into it and ``next.forms.checks`` reads it when ``manage.py check`` runs.
Both import from ``next.forms.registration`` directly.
``registration_diagnostics.snapshot()`` returns the buffers and ``override_form_action`` restores them when its block ends.

.. automodule:: next.forms.registration
   :members:

Action URL helpers
~~~~~~~~~~~~~~~~~~

``reverse_form_action`` resolves the dispatch URL for an action UID under either URL wiring, the namespaced ``next:form_action`` route or the bare ``form_action`` route.
It lives in ``next.forms.uid`` and is not re-exported at the package level.
``ORIGIN_FIELD_NAME`` is the wire name of the hidden origin field every rendered form carries, ``"_next_form_origin"``.
``KEY_FIELD_NAME`` is the wire name ``"_next_form_key"`` of the hidden field with the ``key=`` of a repeated form, which only a tag with that argument writes.
``current_origin_path`` names the URL a rendering request should return to, its query string included.
Its path is percent-encoded the way ``request.get_full_path()`` encodes it, so a ``?`` or a non-ASCII character inside a segment survives the round trip, and resolution decodes it back the way Django builds ``request.path``.
``validated_origin_path`` answers a posted value only when it is a same-site path of at most ``MAX_ORIGIN_LENGTH`` characters, and ``is_path_only`` is the path test it applies, see :doc:`/content/security/csrf-and-forms` for the rules.
``posted_origin_path`` answers the validated origin field of a POST and ``None`` for any other method.

.. automodule:: next.forms.uid
   :members:

Form page and return page
~~~~~~~~~~~~~~~~~~~~~~~~~

A POST names two pages.
The form page is the page that rendered the form, which the posted ``_next_form_origin`` field names.
It decides the access of the origin, the re-render of an invalid form, the URL kwargs of ``get_initial``, the wizard step page, and the base of a relative ``Location``.
The return page is the page the user stands on, the host a layer names in ``X-Next-Origin`` on a POST fired inside it, and the form page on any other POST.
A POST to the URL of a page outside the protocol reads no ``X-Next-Origin``, see :ref:`ref-pages-protocol`.
The return page decides only where the user goes back to, and it never takes part in access.
A handler that answers a layer and a page differently asks ``next.partial.in_layer`` rather than comparing the two, see :ref:`ref-partial-in-layer`.

.. list-table::
   :header-rows: 1
   :widths: 30 35 35

   * - Where the form renders
     - Form page
     - Return page
   * - A page
     - The page URL
     - The form page
   * - A layer over a page
     - The layer URL
     - The host of the layer
   * - The modal of an intercepting route
     - The target URL
     - The host of the layer
   * - A wizard step on a page
     - The step URL
     - The form page
   * - A wizard step in a layer
     - The step URL
     - The host of the layer
   * - A ``submit`` from JavaScript whose ``from`` sits inside a layer
     - The page the ``from`` element sits on
     - The host of the layer
   * - A page without the client runtime
     - The posted field
     - The posted field

``OriginMatch``, ``form_origin``, ``return_path``, ``redirect_back``, ``resolve_url_to_match``, and ``resolve_url_to_page`` are re-exported from ``next.forms``.
``form_origin`` resolves the form page into an ``OriginMatch`` and memoises the match on the request, so the access checks, the form construction, and the response shaping of a dispatch share one resolution.
The ``resolved`` field of an ``OriginMatch`` carries the :class:`~django.urls.ResolverMatch` of the URL, which a visit of the origin takes as its ``resolver_match``.
In a render after an action ``return_path`` answers ``None``, since that render runs on a GET visit, see :ref:`topics-forms-validation-rerender-visit`.
``return_path`` answers the return page of a POST as a same-site path, and ``None`` for any other method or a POST that names no page.
The header passes the same validation as the posted field, so a forged ``X-Next-Origin`` sends the user only to a path of the site, whose own GET is admitted on its own terms.
``redirect_back`` builds the success redirect to the return page.
It falls back to ``fallback``, ``/`` by default, when the request is not a POST, when no valid page is named, and when the path exceeds the length Django allows in a redirect ``Location``, which a non-ASCII path under the cap can still do once encoded.
The helper behind that last case is ``redirect_or_fallback`` in ``next.utils``, which the login redirect and the no-runtime ``Patches.response`` share, answering ``fallback`` whenever Django refuses the target as a ``Location``.
It stays out of every curated namespace.
The login redirect of an action sends the user back to the return page as well, and so does the no-runtime redirect of ``Patches.response`` without a queued visit or a ``fallback``.
``resolve_url_to_match`` resolves any same-site URL against the URLconf, decoding its path like ``request.path`` once the query is split off and refusing a path that decoding turns protocol-relative, such as ``/%2F/evil.example/``, and passing ``filter_reserved=False`` keeps the captured URL kwargs raw instead of dropping the names the dependency resolver reserves.
``resolve_url_to_page`` returns only the page path of the resolved view, or ``None`` when the URL does not name a routed page.
The ``origin`` field of an ``OriginMatch`` holds the posted URL as submitted, while its ``path`` property drops the query string for a caller that treats the origin as a page address.
``url_kwargs_for_request`` answers the URL kwargs of the page a request renders or re-renders, reading the resolver match on a page URL and falling back to the resolved origin on a dispatch URL or any other POST.
``filter_reserved_url_kwargs`` drops the captured names the dependency resolver reserves, which a caller holding raw kwargs applies before handing them to a guard or a provider.
Both sit in ``next.forms.origin`` and are not re-exported at the package level.

.. automodule:: next.forms.origin
   :members: OriginMatch, filter_reserved_url_kwargs, form_origin, redirect_back, resolve_url_to_match, resolve_url_to_page, return_path, url_kwargs_for_request

A response shaper of a project that re-renders the origin page calls ``render_origin_page``, which hands ``render_invalid_page`` of the backend a GET visit of the page rather than the POST.

.. autofunction:: next.forms.render_origin_page

Formset helpers
~~~~~~~~~~~~~~~

The Django factories ``formset_factory``, ``modelformset_factory``, and ``inlineformset_factory`` re-export through ``next.forms`` unchanged.
``cleanup_extra_initial`` is the exported framework addition, and the module forwards every other public ``django.forms.formsets`` name at runtime.
The module also holds ``wire_errors``, ``error_message_count``, and ``error_field_names``, the one walk behind the error names the signals and the partial form meta report, which stay outside its ``__all__``.

.. automodule:: next.forms.formsets
   :members:

Frozen specs
~~~~~~~~~~~~

.. automodule:: next.forms.serializers
   :members:

Signals
-------

See :doc:`signals` and :doc:`/content/topics/forms/signals` for the form signals (``action_registered``, ``action_dispatched``, ``action_hook_failed``, ``action_refused``, ``form_validation_failed``, ``wizard_step_submitted``, ``wizard_completed``, ``form_access_denied``, ``form_backend_loaded``, ``wizard_backend_loaded``).

See also
--------

.. seealso::

   :doc:`/content/topics/forms/index` for the topic subtree.
   :doc:`/content/topics/extending` for plugging custom backends.
   :doc:`/content/topics/testing` for helpers used when asserting handlers.
   :doc:`/content/internals/action-dispatch` for the dispatch pipeline.
