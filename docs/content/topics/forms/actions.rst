.. _topics-forms-actions:

Actions
=======

An action is a registered entry point for a form POST.
Either a form class or a plain function can act as an action.
Form classes register automatically through ``__init_subclass__``.
Plain functions register through the ``@action`` decorator.

.. contents::
   :local:
   :depth: 2

Your first form
---------------

Three steps put a working form on a page.
Declare a form class in the ``page.py`` of that page, write ``on_valid`` for what a valid submission does, and render the form with ``{% form %}`` in the page template.

.. code-block:: python
   :caption: notes/pages/note/page.py

   from django.http import HttpRequest
   from notes.models import Note

   import next.forms
   from next.forms import redirect_to_origin

   class NoteForm(next.forms.ModelForm):
       class Meta:
           model = Note
           fields = ["title", "body"]

       def on_valid(self, request: HttpRequest):
           self.save()
           return redirect_to_origin(request)

.. code-block:: jinja
   :caption: notes/pages/note/page.djx

   {% form "note_form" %}
     {{ form.title }}
     {{ form.body }}
     <button type="submit">Save</button>
   {% endform %}

The class registers itself, the action name ``note_form`` follows from the class name, and the tag reverses the dispatch URL at render time.
The rest of this page is the detail behind those three steps.

Class-bound forms
-----------------

Declaring a subclass of ``next.forms.Form`` or ``next.forms.ModelForm`` registers the class automatically, with no decorator, as ``NoteForm`` in `Your first form`_ shows.
The framework derives the action name from the class name and infers the scope from the file where the class is declared.

Name derivation
---------------

The action name is the ``CamelCase`` class name converted to ``snake_case``.
An underscore goes between a lowercase letter or digit and an uppercase letter, and an acronym stays one word.

.. list-table::
   :header-rows: 1

   * - Class name
     - Action name
   * - ``NoteForm``
     - ``note_form``
   * - ``ArticleEditForm``
     - ``article_edit_form``
   * - ``ContactForm``
     - ``contact_form``
   * - ``Note2Form``
     - ``note2_form``
   * - ``Form``
     - ``form``

For example ``HTTPLoginForm`` becomes ``http_login_form`` and ``HTMLForm`` becomes ``html_form``.

.. warning::

   Renaming a form class changes its action name.
   A ``{% form %}`` tag or reverse URL that names an action that is not registered fails at render time with ``FormActionNotFoundError``.
   The exception message lists the closest registered names, so a mistyped name is usually visible in the error itself.
   ``manage.py check`` reports a ``{% form %}`` whose literal name no registered action answers as :checkcode:`next.forms.E027`, before any render.
   Every template and reverse call names the action by the current class name.

.. _topics-forms-actions-owner:

The file that owns a form
-------------------------

Every registered form class has one owning file, which decides its scope and the page rule its action answers to.

A class belongs to the module that declares it.
For a ``page.py`` or a ``component.py`` that is the file the framework is loading, which the loader names, and for any other module it is the file of the imported module the class names in ``__module__``.

A class built another way while a ``page.py`` or a ``component.py`` loads belongs to that file.
A form returned by a factory in a helper module, by ``modelform_factory``, or by a ``class`` statement inside a function of another module is built for the page that asked for it, so its action is page-scoped there and answers to the rule of that page.
A module the page imports for the first time keeps its own forms, because it holds each of them under the name of the class.

.. code-block:: python
   :caption: notes/pages/notes/page.py, both actions belong to this page

   from notes.models import Note

   import next.forms
   from next import page
   from next.forms import modelform_factory

   page.login_required()

   NoteForm = modelform_factory(Note, form=next.forms.ModelForm, fields=["title"])

   class NoteDeleteForm(next.forms.Form):
       pass

Outside such a load a class belongs to the module file that declares it, and a class no module file declares serves no action.
It registers nothing and issues one ``RuntimeWarning`` that names the class.
That is a ``modelform_factory`` call outside a page load, a class typed into a shell or a notebook, and a class built inside a function a request calls.
Write a ``class`` statement at the top of a module instead, or build the class while a ``page.py`` or a ``component.py`` loads.
A class with ``Meta.abstract = True`` registers nothing and needs no owner, see :ref:`topics-forms-actions-abstract`.

Anchor files and scope
----------------------

The scope of a form class depends on the file that owns it.

Page scope.
   A class declared in ``page.py`` or ``component.py`` receives ``page`` scope.
   The framework keys it to the path of that file inside its installed app or below ``BASE_DIR``.
   A page-scoped name is local to its directory, the way a name is local to a Python module.
   Two pages may each declare a ``NoteForm`` with no coordination, and a form opts into a project-wide name by moving to a shared file.

Shared scope.
   A class declared in any other file receives ``shared`` scope.
   The framework keys it to the dotted module name.
   The name is reachable project-wide.

Override with ``Meta.scope``.
   Set ``class Meta: scope = "page"`` or ``class Meta: scope = "shared"`` to pin the scope explicitly, regardless of file name.
   Any other value triggers :checkcode:`next.forms.E005` and the class is not registered.

Customise the set of anchor file names through ``NEXT_FRAMEWORK["FORM_ANCHOR_FILES"]``.
The setting defaults to ``None``, which means the built-in set of ``page.py`` and ``component.py``.
A list replaces that set outright rather than extending it, so keep ``page.py`` in it unless page modules really should register shared actions.

Lookup order in templates.
   ``{% form %}`` and ``{% action_url %}`` resolve a name against the nearest anchor first.
   Inside a component's own template the chain has four steps, the component's ``component.py``, then the anchor the enclosing ``{% form %}`` tag resolved for its own action, then the enclosing page's ``page.py``, then the shared registry.
   In a page or layout template the chain is the page's ``page.py``, then the shared registry.
   Slot bodies and free children passed to a component render in the page context, so they resolve against the page anchor.

The file is the one the ``class`` statement is written in, not the file that imports the class.
A class a factory such as ``next.forms.modelform_factory`` builds while a ``page.py`` or a ``component.py`` loads belongs to that file, and the same call anywhere else builds a class that serves no action.

The ``on_valid`` method
-----------------------

``on_valid`` runs after the framework validates the submitted form.
The method signature uses the same dependency-injection rules as any other DI-resolved callable.

.. code-block:: python

   from django.http import HttpRequest, HttpResponse

   def on_valid(self, request: HttpRequest):
       return HttpResponse(status=204)

``self`` is the bound, validated form instance.
``request`` receives the current ``HttpRequest`` by its name, with or without an ``HttpRequest`` annotation.
Any additional parameter is resolved through the DI injector, through ``DUrl[...]`` markers, ``Depends`` providers, and similar mechanisms.
``on_valid``, every other form hook, and an ``@action`` handler are plain ``def`` functions, and an ``async def`` one raises ``AsyncCallableError`` when its class or action registers, see :ref:`topics-pages-sync-callables`.

The default implementation on ``BaseForm`` redirects to ``Meta.success_url`` when declared, otherwise it returns ``redirect_to_origin(request)``.
The default implementation on ``BaseModelForm`` calls ``self.save()`` then follows the same redirect rule.
See `Success feedback`_ for the ``success_url`` contract.

The return value follows the same contract as a handler function, checked in a fixed order.
Any :class:`~django.http.HttpResponseBase` instance passes through unchanged, and that check runs first, so an ``HttpResponse``, a :class:`~django.http.StreamingHttpResponse`, a :class:`~django.http.FileResponse`, and every rich response type the framework ships reach the client untouched.
A streamed or file response stays untouched on a partial request too, where only a redirect and ``None`` turn into a patch envelope.
A string becomes the body of an HTTP 200 response, never a redirect target.
``None`` triggers a re-render of the origin page with HTTP 200.
A model instance with a ``get_absolute_url`` method redirects to that URL, the ``CreateView``-style idiom for a handler that saves and shows the result.
Any other return value raises ``TypeError`` naming the handler, its file, and the accepted types, so a dict or a ``FieldFile`` never passes as an answer.

``get_initial`` pre-populates the form
--------------------------------------

Override ``get_initial`` as a classmethod to provide initial data before the first render.
The classmethod is DI-resolved, so it can receive ``request``, URL parameters, or providers.

.. code-block:: python

   @classmethod
   def get_initial(
       cls, request: HttpRequest, note_id: int | None = None, scope=Depends("scope")
   ):
       if note_id is None:
           return {}
       return get_object_or_404(Note.objects.visible_to(scope), pk=note_id)

``BaseModelForm.get_initial`` may return a model instance.
The framework uses it as the ``instance`` kwarg when constructing the form.
``BaseForm.get_initial`` must return a dict.

You never call ``get_initial`` yourself.
The dispatcher calls it through the dependency injector before the initial render.
``request`` follows the same annotation rule as ``on_valid`` above.
A parameter whose name matches a captured URL segment is filled from the URL, so ``note_id`` above receives the ``note_id`` route kwarg.
Any other parameter resolves through a registered provider, the same as on a handler.
``BaseForm.get_initial(cls)`` takes no parameters, and ``BaseModelForm.get_initial(cls, request=None, **url_kwargs)`` takes the request and the URL kwargs as keywords.
An override that calls the default through ``super()`` passes the request on, see :ref:`topics-forms-modelforms`.
Declare only the parameters an override actually reads.

.. _topics-forms-actions-form-kwargs:

``get_form_kwargs`` builds the constructor arguments
----------------------------------------------------

Override ``get_form_kwargs`` as a classmethod when the form constructor needs more than ``get_initial`` supplies, such as an ``instance`` loaded through ``DObject``, a ``prefix``, or an argument of a custom ``__init__``.
The classmethod is DI-resolved exactly like ``get_initial``, and its result is the keyword arguments of the constructor.

.. code-block:: python
   :caption: notes/pages/notes/[int:note]/edit/page.py

   from django.http import HttpRequest
   from notes.models import Note

   import next.forms
   from next.deps import DObject

   class NoteEditForm(next.forms.ModelForm):
       class Meta:
           model = Note
           fields = ["title", "body"]

       @classmethod
       def get_form_kwargs(cls, request: HttpRequest, note: DObject[Note]) -> dict:
           return {**super().get_form_kwargs(request), "instance": note}

The default returns ``{"instance": ...}`` when ``get_initial`` answers a model instance and ``{"initial": ...}`` otherwise, so an override that starts from ``super().get_form_kwargs(request)`` keeps the ``get_initial`` behaviour and adds its own keys.
A form that does not override the method never calls it and goes straight to ``get_initial``.

``super().get_form_kwargs(request)`` is a plain Python call, and the dependency injector resolves only the parameters of the method the dispatcher calls.
A parent override that asks for dependencies of its own, such as ``scope=Depends("scope")``, receives its defaults through ``super()`` rather than the resolved values.
A subclass therefore declares those parameters and passes them on, or leaves ``get_form_kwargs`` alone and loads its row in ``get_initial``, which the default resolves through the injector.
The second form is the short one, an abstract subclass of the shared form that only names its row.

.. code-block:: python
   :caption: budget/pages/wallets/[int:wallet]/edit/page.py

   from budget.forms import WalletForm
   from budget.models import Wallet
   from django.http import HttpRequest

   from next.deps import DObject
   from next.forms import DForm, action, redirect_to_origin

   class WalletEditForm(WalletForm):
       class Meta(WalletForm.Meta):
           abstract = True

       @classmethod
       def get_initial(cls, wallet: DObject[Wallet]) -> Wallet:
           return wallet

   @action("wallet_form", form_class=WalletEditForm)
   def update_wallet(request: HttpRequest, form: DForm[WalletEditForm]):
       form.save()
       return redirect_to_origin(request)

A ``get_form_kwargs`` that ``WalletForm`` overrides still runs with its own dependencies resolved, and the default it reaches through ``super()`` turns the row into the ``instance`` of the form.

The dispatcher calls the hook on the GET render of the page and on the POST, where it runs after ``check_permissions`` and before ``has_object_permission``.
The dispatcher passes ``data`` and ``files`` itself, so a result that carries either key, or a result that is not a dict, raises ``TypeError``.
The default resolves ``get_initial`` in the dependency cache of the override, on the GET render and on the POST alike, so a dependency both ask for resolves once.
A ``FormWizard`` builds its step forms through its own ``get_form_kwargs`` and never calls this hook on a step form, see :doc:`wizard`.

Form-less actions
-----------------

Use ``@action`` to register a plain callable when no form fields are needed.
Typical use cases include logout buttons, delete confirmations, and any simple POST with no user input.
The name is optional.
A bare ``@action`` or an empty ``@action()`` registers the function under its own name, and ``@action("custom_name")`` overrides it.

.. code-block:: python
   :caption: page.py

   from django.http import HttpRequest

   from next import action
   from next.forms import redirect_to_origin
   from next.urls import DUrl

   @action("delete_note")
   def delete_note(note_id: DUrl["id", int], request: HttpRequest):
       Note.objects.filter(pk=note_id).delete()
       return redirect_to_origin(request)

A form-less handler that returns ``None`` answers with HTTP 204 and never re-renders the origin page, unlike the ``None`` return of a form-bound handler.

The scope of a form-less action follows the same anchor-file rule.
``page.py`` and ``component.py`` produce page-scoped actions.
All other files produce shared actions.
Pass ``scope="page"`` or ``scope="shared"`` to override the file-derived scope, the same override ``Meta.scope`` provides for a form class.
Any other value triggers :checkcode:`next.forms.E019` and the action is not registered.
The ``login_required`` and ``permission_required`` keywords guard the endpoint, see `Access guards`_.

Applying ``@action`` to a class registers no action.
The decorator records the misuse, returns the class unchanged, and ``manage.py check`` reports it as :checkcode:`next.forms.E011`.
Form classes register through ``__init_subclass__`` and must not use ``@action``.

Stacking decorators on ``@action``
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

``@action`` keys the registration on the file where the decorated function is declared, not on the file that runs the decorator.
Decorating an imported function registers it under the module that defines that function.
A shared helper therefore needs a thin wrapper in the page module that uses it, the same wrapper :doc:`/content/topics/context` shows for context functions.

Keep ``@action`` outermost when other decorators apply to the same handler.

.. code-block:: python
   :caption: page.py

   from django.db import transaction
   from django.http import HttpRequest

   from next import action
   from next.forms import redirect_to_origin
   from next.urls import DUrl

   @action("publish_note")
   @transaction.atomic
   def publish_note(request: HttpRequest, note_id: DUrl["id", int]):
       Note.objects.filter(pk=note_id).update(published=True)
       return redirect_to_origin(request)

``transaction.atomic`` sets ``__wrapped__`` through :func:`functools.wraps`, so the action still registers under this ``page.py``.
A hand-written decorator that omits ``functools.wraps`` hides the wrapped function, and the action registers under the decorator's own module instead.

Injecting the form into a handler
---------------------------------

A handler registered with ``@action("name", form_class=...)`` receives the bound, validated form.
A parameter named ``form`` resolves to it, untyped.
Annotate the parameter with ``DForm[FormClass]`` to type the form for editors and type checkers.

``form_class=`` accepts the form class directly when that class does not register an endpoint of its own.
A ``next.forms`` base marked ``Meta.abstract = True`` is the canonical case.
It skips auto-registration yet keeps the ``get_initial`` classmethod the dispatcher calls.
Passing a class that already registered itself raises ``TypeError`` at decoration time.
Mark such a class abstract, or move the handler logic into its ``on_valid``.

.. code-block:: python
   :caption: page.py

   from django.shortcuts import redirect

   import next.forms
   from next import action
   from next.forms import DForm

   class ContactForm(next.forms.ModelForm):
       class Meta:
           model = Contact
           fields = ["name", "email"]
           abstract = True

   @action("create_contact", form_class=ContactForm)
   def create_contact(form: DForm[ContactForm]):
       form.save()
       return redirect("/contacts/")

A handler that returns a bare string sends it as the response body, so a redirect must come back as a response object.
The marker only types the parameter.
The framework still injects the same bound form a parameter named ``form`` would receive.
See :doc:`/content/ref/decorators` for ``DForm`` and :doc:`/content/ref/forms` for ``FormProvider``.

Dynamic form classes
--------------------

A ``form_class=`` argument may be a factory callable instead of a form class.
The factory is dependency-injected, so it can read ``request`` and URL kwargs, and it returns one of two shapes.

A plain form class.
   The dispatcher then calls ``get_form_kwargs`` or ``get_initial`` on it and binds the form as usual.

A ``(FormClass, init_kwargs)`` tuple.
   When ``init_kwargs`` is non-empty, the dispatcher passes ``**init_kwargs`` straight to the form constructor and skips both ``get_form_kwargs`` and ``get_initial``.
   An empty dict behaves like returning the bare class, so a class with no ``get_initial`` needs at least the neutral ``{"initial": {}}``.
   Use the tuple for a class that has no hooks of its own, such as a formset or a third-party form.
   A ``next.forms`` class takes the same arguments from its own ``get_form_kwargs``, see :ref:`topics-forms-actions-form-kwargs`.

.. code-block:: python
   :caption: page.py, a factory returning the tuple form

   from django.shortcuts import get_object_or_404, redirect

   from next import Depends, action
   from next.urls import DUrl

   def edit_form_factory(note_id: DUrl["id", int], scope=Depends("scope")) -> tuple:
       note = get_object_or_404(Note.objects.visible_to(scope), pk=note_id)
       return NoteForm, {"instance": note}

   @action("edit_note", form_class=edit_form_factory)
   def edit_note(form: NoteForm):
       form.save()
       return redirect("/notes/")

The tuple path bypasses ``get_initial`` only while ``init_kwargs`` stays non-empty, so do not rely on the skip when a factory may return an empty dict.
See :doc:`formsets` for the same pattern applied to formset and inline-formset actions.
:doc:`/content/howto/integrate-django-allauth-forms` shows the ``{"initial": {}}`` idiom on a class without ``get_initial``.

.. _topics-forms-actions-abstract:

Preventing registration
-----------------------

A project base class that other forms subclass should not register as an action of its own.
Set ``Meta.abstract = True`` to skip auto-registration.

.. code-block:: python
   :caption: app/forms.py, a shared base that does not register

   from django.http import HttpRequest

   import next.forms
   from next.forms import redirect_to_origin

   class TenantForm(next.forms.Form):
       class Meta:
           abstract = True

       def on_valid(self, request: HttpRequest):
           return redirect_to_origin(request)

   class InviteForm(TenantForm):
       email = next.forms.EmailField()

``TenantForm`` is skipped at the ``__init_subclass__`` hook and never appears in the registry.
``InviteForm`` registers normally as ``invite_form`` and inherits the base behaviour.
The same ``Meta.abstract`` flag works on a ``FormWizard`` base class.
``Meta.abstract`` is the one ``Meta`` key that is never inherited, neither through an absent ``Meta`` nor through ``class Meta(TenantForm.Meta)``, so only the ``Meta`` a class declares itself opts it out.
Every other key follows plain class-attribute lookup.
``next.forms.Form`` and ``next.forms.ModelForm`` are abstract themselves, which is why they register no action.
The heir of an abstract base is therefore a POST endpoint like any other form class, and its ``Meta`` needs a guard of its own or an inherited one, see :ref:`topics-forms-actions-guards`.

.. _topics-forms-actions-guards:

Access guards
-------------

The dispatch endpoint of an action lives at ``/_next/form/<uid>/``, outside the page URL space, so a middleware scoped to a URL prefix does not cover it.
An action declared in a page tree answers to the access of the page in its directory, the ``inherit=True`` declarations of every ``page.py`` above included, checked before anything below, see :doc:`/content/security/actions`.
The page the submission names admits it too, through its access rule and its guard steps, the ``@context(..., guard=True)`` callables and the callables that take a ``DObject`` row, so a page that refuses a visitor by either refuses that visitor's submissions as well, see :doc:`/content/topics/pages`.
A ``render()`` runs only when its own page is visited, so a refusal written there never answers a submission.
Declare the access requirements on the action itself for a check that stands on its own, such as a shared form outside any page tree.
``Meta.login_required`` and ``Meta.permission_required`` guard a class-bound form, and the same names are keyword arguments on ``@action``.
An action declared outside every page tree has no page rule to answer to, so the dispatcher refuses every POST to it with a 403 and sends ``form_access_denied`` until it states its access.
``manage.py check`` reports each such action with :checkcode:`next.forms.W019`, in every project.
A guard on the action states it, and so does ``Meta.public = True``, or ``@action(public=True)`` on a handler, for an action meant for everyone.
The statement means what ``page.public()`` means for a page, so under the default login the dispatcher asks no login on behalf of the owner of the action.
A requirement the page of its directory declares still binds, and the action still answers to the admission of its origin page.

.. code-block:: python
   :caption: page.py

   from django.http import HttpRequest

   import next.forms
   from next import action
   from next.forms import redirect_to_origin
   from next.urls import DUrl

   class NoteDeleteForm(next.forms.Form):
       class Meta:
           login_required = True
           permission_required = "notes.delete_note"

   @action("purge_note", login_required=True)
   def purge_note(note_id: DUrl["id", int], request: HttpRequest):
       Note.objects.filter(pk=note_id).delete()
       return redirect_to_origin(request)

The semantics mirror Django's :class:`~django.contrib.auth.mixins.PermissionRequiredMixin`.
``permission_required`` accepts a single permission string or an iterable of them, the user must hold every listed permission, and declaring a permission implicitly requires authentication.
The static guard runs once the pages have admitted the request and before the form is built, ahead of ``get_initial``, form binding, and the handler, so a request it denies builds no form and runs no handler.
An anonymous user is redirected to ``LOGIN_URL`` with ``next`` set to the posted origin page.
A submission whose ``_next_form_origin`` is missing or does not resolve raises :exc:`~django.core.exceptions.BadRequest` before the guard runs, which the project :data:`~django.conf.urls.handler400` answers with HTTP 400, so a hand-crafted form always carries the field.
A page-scoped action whose ``page.py`` runs a guard step answers HTTP 403 to an origin outside the directory of that page, a route with no page included, see :doc:`/content/security/actions`.
An origin so long that the login URL would exceed the length Django allows in a redirect ``Location`` sends the user to plain ``LOGIN_URL`` with no ``next``.
An authenticated user missing a permission gets :exc:`~django.core.exceptions.PermissionDenied`, which Django renders as HTTP 403.

A permission registered through ``add_perm`` in a ``permissions.py`` is an object permission, and a class-bound form checks it on the row it edits rather than up front.
The static guard leaves it out, and once the form binds the dispatcher asks ``user.has_perm(perm, form.instance)`` for a ``ModelForm`` that edits a saved row, or ``user.has_perm(perm, None)`` for a new record and a plain ``Form``.
A new record is therefore never checked against the row it is created under, and a rule on that parent row goes into ``has_object_permission`` or into the access of the page as ``permission_required(perm, obj=DObject[Model])`` in its ``page.py``, see :ref:`topics-access`.
The check runs once, before ``has_object_permission`` and validation, and a refusal is HTTP 403 with ``form_access_denied`` sent as ``layer="object"`` and ``reason="denied"``.
A ``FormWizard`` and a handler-only ``@action`` bind no form at that point, so their guard checks every listed permission up front with no object, registered ones included.
``Meta.instance_from_url`` loads the row through ``visible_to(scope)``, so a row the scope cannot see answers 404 before the permission runs, see :ref:`topics-di-dobject`.
See :ref:`topics-permissions` for the predicates and the backend that answers them.

The access keys ``login_required``, ``permission_required`` and ``public`` are read along the class hierarchy, so a subclass keeps the access of its base.
A subclass that declares its own ``Meta``, as a concrete ``ModelForm`` must for ``model`` and ``fields``, overrides only the access keys that ``Meta`` states.
Every other ``Meta`` key keeps the Django semantics, where an own ``Meta`` replaces the inherited one.
The same ``Meta`` keys work on a ``FormWizard``, where the guard is enforced on every step submission.

Rendering a guarded form on a public page is not blocked.
The guard protects the mutation, not the markup, exactly as a rendered Django form knows nothing about authorisation.
Hide the form in the template when the page should not show it to anonymous visitors.

The guard is stored as an ``ActionGuard`` on the action's registry metadata, so a custom backend that delegates to the standard pipeline inherits the enforcement.
The :checkcode:`next.forms.W008` check warns when ``permission_required`` is declared while ``django.contrib.auth`` is not installed.
In a project that declares access through a ``page.py`` or ``component.py`` declaration or ``add_perm``, the :checkcode:`next.permissions.W001` check warns about a ``permission_required`` name that no installed model defines and no ``add_perm()`` registers, since such a guard refuses every user but a superuser.
It reads the model permissions off the model classes, so a ``Permission`` row created only by a data migration or through the admin draws it, and declaring that permission in ``Meta.permissions`` or silencing the code quiets it.

.. _topics-forms-actions-dynamic-guards:

Dynamic permission hooks
~~~~~~~~~~~~~~~~~~~~~~~~

The static guard answers a fixed question frozen at import time, whether the user is authenticated and holds a named permission.
A permission that depends on the request, the database, the current tenant, or the target row needs a decision taken per request.
Two opt-in hooks resolve such a decision, layered on top of the static guard rather than replacing it.

``check_permissions`` is a view-level ``@classmethod``.
``has_object_permission`` is an object-level instance method.
Both are dependency-injected exactly like ``get_initial`` and ``on_valid``.
The base signatures take no parameters of their own, and an override declares only what it reads.
The signature is open, so an override pulls ``request``, captured URL kwargs, ``DUrl[...]`` markers, ``Depends(...)`` providers, or nothing at all, following the same rule as the other DI hooks.

Unlike the static guard, the dynamic hooks intentionally run application code.
``check_permissions`` runs after the origin and the dependency cache are set up and after the form class is resolved, before ``get_form_kwargs``, ``get_initial``, and form binding.
``has_object_permission`` runs after the form is bound, so ``self.instance`` is the loaded target on a ``ModelForm``, and before ``is_valid`` and the handler.

.. code-block:: python
   :caption: page.py, view-level gate with no parameters

   from notes.models import Note

   import next.forms

   class TenantNoteForm(next.forms.ModelForm):
       class Meta:
           model = Note
           fields = ["title", "body"]

       @classmethod
       def check_permissions(cls):
           return None

A parameterless override always allows.
Declare ``request`` to read the user, and any further parameter the injector resolves.

.. code-block:: python
   :caption: page.py, view-level gate reading the request, a URL kwarg, and a provider

   from django.http import HttpRequest
   from notes.models import Note

   import next.forms
   from next import Depends
   from next.urls import DUrl

   class WorkspaceNoteForm(next.forms.ModelForm):
       class Meta:
           model = Note
           fields = ["title", "body"]

       @classmethod
       def check_permissions(
           cls,
           request: HttpRequest,
           workspace_id: DUrl["workspace_id", int],
           flags=Depends("feature_flags"),
       ):
           if not flags.notes_enabled:
               return False
           return request.user.memberships.filter(workspace_id=workspace_id).exists()

The object-level hook reads the bound instance.

.. code-block:: python
   :caption: page.py, object-level gate on the loaded row

   from django.http import HttpRequest
   from notes.models import Note

   import next.forms

   class NoteEditForm(next.forms.ModelForm):
       class Meta:
           model = Note
           fields = ["title", "body"]
           instance_from_url = "slug"

       def has_object_permission(self, request: HttpRequest):
           return self.instance.owner_id == request.user.id

``instance_from_url`` loads the note through ``Note.objects.visible_to(scope)`` before the hook runs, see :doc:`modelforms`.

Both hooks share one return contract.

- ``None`` or ``True`` allows and the pipeline continues.
- ``False`` denies with HTTP 403.
- Raising :exc:`~django.core.exceptions.PermissionDenied` denies with HTTP 403.
- Returning an ``HttpResponse``, including a redirect, short-circuits and that response is returned verbatim.
- Any other return type raises ``TypeError``, so a misconfigured gate fails loudly.

The ``HttpResponse`` return is how an anonymous visitor is sent to a login page or a paywall instead of receiving a bare 403, a decision the static ``login_required`` redirect cannot express per request.
The hook return type alias is ``next.forms.PermissionOutcome``, equal to ``bool | HttpResponse | None``, for annotating an override.

The two hooks combine with the static guard in a fixed order.
The static guard runs first and pre-database.
A request it denies never reaches a dynamic hook, so the static guard stays the cheap default for the authentication-and-named-permission case.
``check_permissions`` runs next, then the form binds, then the registered permissions of ``Meta.permission_required`` are checked on the bound row, then ``has_object_permission`` runs on the bound form.

The view hook resolves on the resolved form class, so a factory ``form_class`` is covered as well, see `Dynamic form classes`_.
A handler-only ``@action`` carries no class to host a method, so it has no dynamic hook.
Such a handler runs its own check in the body and raises :exc:`~django.core.exceptions.PermissionDenied` or returns a redirect, the same pattern shown for ``messages.success`` under `Success messages`_.

An object-level denial returns a bare HTTP 403.
It does not re-render the origin page.
The hook runs on the bound form before validation, so the 403 is a deliberate authorization refusal independent of whether the submitted data is valid.
This differs from a validation failure, which re-renders the origin with field errors, see :doc:`validation-rerender`.

The hooks share the per-request dependency cache with ``get_form_kwargs``, ``get_initial``, and ``on_valid``.
A provider resolved inside a hook is not resolved again downstream in the same dispatch, so a tenant or permission lookup runs once across the hook and the rest of the pipeline.

The ``form_access_denied`` signal fires on an origin-page denial, a dynamic-hook denial, and a registered permission refused on the bound form, never on the static guard path, see :ref:`topics-forms-signals-form-access-denied` for its sender, payload, and receiver rules.

On a ``FormWizard`` the ``check_permissions`` classmethod runs per step POST, before the step form binds, so a denied step writes no storage.
The wizard class has no object-level hook of its own.
A step form that declares ``has_object_permission`` has it enforced after the step binds and before ``is_valid``.
A wizard step binds from posted data and the ``get_form_kwargs`` of the wizard and never runs the ``get_form_kwargs`` or ``get_initial`` of the step form or its ``Meta.instance_from_url``, so a ``ModelForm`` step sees a fresh unsaved ``self.instance`` rather than a URL-addressed row, unlike a standalone form.

.. note::

   The dynamic hooks are not statically inspectable, so the :checkcode:`next.forms.W008` check covers only the static ``permission_required`` declaration.
   A hook that calls ``request.user`` without an upstream login requirement is the author's responsibility, the same boundary the static guard draws.

.. _topics-forms-actions-uid:

UID stability
-------------

Each action gets a stable URL at ``/_next/form/<uid>/``.
The UID is 20 hex characters, the first 12 of ``SHA-256("next:form:{scope_key}")`` followed by the first 8 of ``SHA-256("next:form:{scope_key}:{name}")``, where ``name`` is the derived action name and ``scope_key`` depends on the scope.
Every action is declared before the first request, so a UID no file declares is a 404 at once.

Page scope.
   ``scope_key`` is ``<app label>:<path>`` with the path of the declaring ``page.py`` or ``component.py`` inside the deepest installed app that holds it.
   A file in no installed app gives ``:<path>`` with its path below ``BASE_DIR``, and a file outside both keeps its absolute path.
   For a file inside an installed app or ``BASE_DIR``, the UID survives a deploy into another directory, such as a blue/green switch or a new ``releases/<timestamp>`` checkout.
   For a file outside both, moving its checkout can change the UID.
   Moving a file inside the project or changing its derived action name changes the UID.

Shared scope.
   ``scope_key`` is the dotted module name, walked up from the file while an ``__init__.py`` exists.
   The UID is stable as long as the module path stays the same.

The UID addresses an action, it does not authorise one, so a caller who knows a UID still meets the guards described above.
See :doc:`/content/security/overview` for the boundary the dispatch endpoint draws.

.. warning::

   Moving a page-scoped form's file or renaming its class changes the UID, and so changes the POST URL.
   A bookmarked or cached ``/_next/form/<uid>/`` URL from the old location stops resolving.
   The same holds for a shared form when its module moves.
   Treat a file move or a class rename as a URL change and expect old action URLs to 404.

The UID is derived, never stored in a template by hand.
A ``{% form "name" %}`` tag reverses the current UID at render time, so a freshly rendered page always posts to the right URL.
Only out-of-band references to a stale UID break.

.. _topics-forms-actions-transactions:

Transactions
------------

An action runs inside one transaction on each alias of ``TRANSACTIONS["ALIASES"]``, because a ``POST`` follows the method rule of next.dj views with or without ``ATOMIC_REQUESTS``, see ``TRANSACTIONS`` in :doc:`/content/ref/settings`.
The dispatch runs the page rules, the guards, and ``check_permissions`` before it opens the transaction and commits it once the response object exists, so a refused request opens none, an exception rolls the work back, and a returned response commits it whatever its status.
The form binds inside the transaction, so ``get_initial``, a ``form_class`` factory, the permissions checked on the bound row, and ``has_object_permission`` see the row the handler writes, and a ``select_for_update()`` in ``get_initial`` holds its lock until the commit.
A check that must lock its row therefore belongs to ``has_object_permission``, and its refusal sends ``form_access_denied`` after the rollback, so a receiver that writes an audit row keeps it.
A row the page rule loaded from the URL kwargs is read before the transaction and reused through the dependency cache, so a handler that locks it reloads it with ``select_for_update()``.
A form that fails validation re-renders its origin page inside the same transaction.
A :func:`~django.db.transaction.on_commit` hook registered inside the action fires when that transaction commits, after the handler returned, and not at the moment it is registered.

A handler that does slow work outside the database, such as a sleep to a constant response time, an outbound HTTP call, or sending mail, holds a pooled connection inside an open transaction for as long as that work runs.
Such an action opts out with ``Meta.atomic = False`` on a ``Form``, ``ModelForm``, or ``FormWizard``, or with ``atomic=False`` on ``@action``, and runs in autocommit, where an ``on_commit`` hook fires at once.

.. code-block:: python
   :caption: accounts/pages/password-reset/page.py

   from accounts.mail import send_reset_link
   from django.http import HttpRequest, HttpResponseRedirect

   import next.forms

   class PasswordResetForm(next.forms.Form):
       email = next.forms.EmailField()

       class Meta:
           atomic = False

       def on_valid(self, request: HttpRequest):
           send_reset_link(self.cleaned_data["email"])
           return HttpResponseRedirect("/password-reset/sent/")

An action that often writes nothing, a lookup or a validation round trip, takes ``Meta.atomic = "writes"`` or ``atomic="writes"`` and opens its transaction right before its first write, so a request that writes nothing opens no connection and issues no statement.
The writes after that point still commit or roll back as one unit, and a hook registered through ``next.transactions.on_commit`` before the first write opens the transaction and waits for its commit, see :ref:`howto-run-a-page-in-a-transaction`.

.. code-block:: python
   :caption: shop/pages/coupons/page.py

   from django.http import HttpRequest, HttpResponse
   from shop.models import Coupon

   from next import action

   @action("check_coupon", atomic="writes")
   def check_coupon(request: HttpRequest) -> HttpResponse:
       code = request.POST.get("code", "")
       coupon = Coupon.objects.filter(code=code, redeemed=False).first()
       if coupon is None:
           return HttpResponse("unknown code", status=400)
       coupon.redeem()
       return HttpResponse("redeemed")

``Meta.atomic`` takes the values of ``atomic=``, ``True``, ``False``, ``"writes"``, ``None``, or an ``AtomicOverride`` of ``next.transactions`` that names its own ``aliases``, and it is read once when the class registers.
Like the guard keys, it survives subclassing through the inherited ``Meta``.
An ``@action(form_class=F)`` that passes no ``atomic=`` takes ``F.Meta.atomic``, an abstract or mixin form class included, and an ``atomic=`` on the decorator wins over it.
Any other value applies nothing, leaves the action on the method rule, and is reported as :checkcode:`next.transactions.E001`.
``page.transaction()`` decides for the page view of its ``page.py`` alone and never for the actions the page declares, so each action carries its own choice.

.. _topics-forms-actions-requires-runtime:

Forms that post through the runtime alone
-----------------------------------------

A page a CDN caches carries no CSRF token in its HTML, so its forms post only through the client runtime, which fetches a token first, and a browser without JavaScript gets 403, see :doc:`/content/security/csrf-and-forms`.
``Meta.requires_runtime = True`` on a ``Form``, ``ModelForm``, or ``FormWizard``, and ``requires_runtime=True`` on ``@action``, declare that an action is meant to post that way.

.. code-block:: python
   :caption: shop/pages/lp/[slug]/page.py

   from shop.models import Lead

   import next.forms

   class LeadForm(next.forms.ModelForm):
       class Meta:
           model = Lead
           fields = ["email"]
           requires_runtime = True

The flag changes no dispatch behaviour.
It tells :checkcode:`next.forms.W011` that a shared page rendering this form has accepted the JavaScript requirement, so the warning stays for a shared page whose other forms must still work without the runtime.
Like the guard keys, it survives subclassing through the inherited ``Meta``.

.. _topics-forms-actions-transport:

Posting over the WebSocket tunnel
---------------------------------

A page that holds a realtime WebSocket can submit a form through it, see :ref:`topics-realtime`.
An action answers over plain HTTP unless it opts in with ``transport="any"``.
The default is ``"http"``, because a socket cannot set a cookie.
An opted-in action that rotates or flushes the session over the tunnel, such as a login or a logout, raises ``SessionRotationError`` before the store writes.
Over the tunnel ``request.session`` is a delegate over the session store rather than an instance of its class, so an action reads and writes it as a mapping and does not check its type.
Such an action, and one that leaves the request another session key, rolls back its request transaction, drops what it wrote to the session, and answers ``421`` with ``X-Next-Transport: session``, so the client reloads the page, see :ref:`topics-realtime-tunnel`.

.. code-block:: python
   :caption: rooms/pages/rooms/[slug:code]/page.py

   from django.http import HttpRequest, HttpResponse

   import next.forms
   from next import action

   class MessageForm(next.forms.Form):
       body = next.forms.CharField()

       class Meta:
           transport = "any"

   @action("clear_draft", transport="any")
   def clear_draft(request: HttpRequest):
       return HttpResponse(status=204)

``Meta.transport`` on a ``Form``, ``ModelForm``, or ``FormWizard``, and the ``transport`` keyword of ``@action``, take the same two values.
Like the guard keys, ``Meta.transport`` survives subclassing through the inherited ``Meta``.
Any other value registers the action for HTTP alone and is reported as :checkcode:`next.forms.E023`.

The server enforces the flag.
A tunneled request to an action that stays on ``"http"`` is answered with ``421`` and an ``X-Next-Transport: http`` header before the guards run, so nothing executes and the client repeats the request over ``fetch``.
A response of an opted-in action carries ``X-Next-Transport: any``, the server-side mark by which the tunnel tells a reply of the action dispatch from one that middleware or another view produced.
The tunnel refuses an unmarked reply, so the client never relies on the header itself.

Uploads, wizard steps with files, and every action that sets a cookie belong on HTTP.
A message flashed in a cookie turns the tunneled reply into an error after the action ran, so :checkcode:`next.forms.W014` warns when an opted-in action meets a ``MESSAGE_STORAGE`` that writes cookies, Django's default ``FallbackStorage`` included.
``SessionStorage`` clears the warning.

The ``{% form %}`` tag writes ``data-next-transport="any"`` on the ``<form>`` of an opted-in action, and the client runtime reads the marker on submit and on inline validation.
Only a ``<form>`` carries it.
A hand-written form that posts to ``{% action_url %}`` goes out as a native submission, which the runtime never intercepts, so the WebSocket does not see it at all.
``{% action_url %}`` is a value tag with no markup to attach a marker to, and it returns the same URL for every action.
Script that posts through ``Next.partial.fetch`` or ``Next.partial.submit`` opts in per request.

.. code-block:: javascript
   :caption: rooms/static/rooms/clear.js

   Next.partial.fetch({
     url: document.querySelector("#clear").dataset.url,
     method: "POST",
     body: new URLSearchParams({ room: "42" }),
     transport: "any",
   });

``Next.partial.submit`` takes the action URL and its fields, and resolves with an ``Outcome``, see :ref:`ref-client-outcome`.

.. code-block:: javascript
   :caption: rooms/static/rooms/clear.js

   const outcome = await Next.partial.submit({
     action: document.querySelector("#clear").dataset.url,
     data: { room: "42" },
     transport: "any",
   });
   if (outcome.status !== "ok") retryLater();

The runtime sends the request through the socket only when the method is ``POST``, the body is a string, ``URLSearchParams``, or ``FormData`` without files, and a socket is open.
A body with a file, and a request the socket cannot carry, goes over ``fetch`` with no change in the outcome.
The server stays the source of truth, so a wrong marker on an HTTP action costs one ``421`` and a repeat.

.. _topics-forms-actions-success:

Success feedback
----------------

Two ``Meta`` keys describe what a valid submission tells the user, a flash message and a redirect target.

Success messages
~~~~~~~~~~~~~~~~

``Meta.success_message`` flashes a message through :doc:`django.contrib.messages <django:ref/contrib/messages>` after a valid submission.
The template is interpolated with ``%`` formatting over ``cleaned_data``, the exact contract of Django's ``SuccessMessageMixin``.

.. code-block:: python

   class NoteForm(next.forms.ModelForm):
       class Meta:
           model = Note
           fields = ["title", "body"]
           success_message = "Note %(title)s saved."

Override ``get_success_message(cleaned_data)`` for a dynamic message, for example to name attributes of the saved instance on a ``ModelForm``.
An empty return value sends nothing.

The message is sent only when the action outcome shapes into a response with a status below 400, so a failed validation flashes nothing.
On a ``FormWizard`` the message is sent once, after ``done`` succeeds, interpolated over the merged step data.
Under the partial runtime a pending message becomes a toast patch of its own, one per message, see :doc:`/content/topics/partial-rendering/reference`.

The messages framework must be fully installed, with ``django.contrib.messages`` in ``INSTALLED_APPS`` and ``MessageMiddleware`` in ``MIDDLEWARE``.
Without it a valid submission raises ``MessageFailure`` rather than silently dropping the message, and the :checkcode:`next.forms.W009` check reports the gap at ``manage.py check`` time.

A handler-only action has no ``cleaned_data`` to interpolate, so ``@action`` takes no ``success_message`` keyword.
Call ``messages.success`` in the handler body instead.

.. code-block:: python

   from django.contrib import messages
   from django.http import HttpRequest

   from next import action
   from next.forms import redirect_to_origin
   from next.urls import DUrl

   @action("archive_note")
   def archive_note(note_id: DUrl["id", int], request: HttpRequest):
       Note.objects.filter(pk=note_id).update(archived=True)
       messages.success(request, "Note archived.")
       return redirect_to_origin(request)

Success redirects
~~~~~~~~~~~~~~~~~

``Meta.success_url`` names where the default ``on_valid`` redirects after a valid submission.
An explicit ``success_url`` wins over the ``redirect_to_origin`` default.
The value is a path string, a lazy object, or a zero-argument callable returning the path, evaluated when the response is built.
``next.urls.page_reverse_lazy`` is the lazy companion of ``page_reverse`` for exactly this position, because ``Meta`` evaluates at class definition, before the URLconf is ready.

.. code-block:: python

   from next.urls import page_reverse_lazy

   class AttachmentForm(next.forms.ModelForm):
       class Meta:
           model = Attachment
           fields = ("title", "file")
           success_url = page_reverse_lazy("attachments")

On a ``ModelForm`` the default ``on_valid`` saves first, then follows ``success_url``.
A custom ``on_valid`` or handler that saves an instance can lean on the model itself.
Returning the instance redirects to its ``get_absolute_url()``, the ``CreateView`` idiom.

.. code-block:: python

   def on_valid(self, request: HttpRequest):
       return self.save()

The default ``on_valid`` is the only reader of ``Meta.success_url``.
A ``FormWizard``, a handler registered through ``@action(..., form_class=...)``, and any custom ``on_valid`` each return a response of their own, so the key is ignored on those three paths.
``Meta.success_message`` keeps working on the handler path, where the dispatcher flashes it from the bound form once the handler's response comes back.

System checks
-------------

The forms subsystem contributes Django system checks that run through ``python manage.py check``.
The registration and scope checks are listed here, the wizard checks on :doc:`wizard`, the backend-configuration checks on :doc:`backends`, and the component-widget checks on :doc:`field-components`.

:checkcode:`next.forms.E001`
   One scope registered the same action name twice with two different handlers, for example two decorated functions sharing a name in one file.
   Rename one of them, or move one declaration to a different file so the two get distinct scope keys.
   The same name in two different page scopes is legal and raises nothing, and a clash between two shared declarations is reported by :checkcode:`next.forms.E004` instead.

:checkcode:`next.forms.E004`
   Two distinct modules declare a shared form action with the same derived name.
   Bare-name lookups resolve to whichever module imported first.
   Rename one class or set ``Meta.scope = 'page'`` on one of them.

:checkcode:`next.forms.W001` (Warning)
   A form class was declared in a file outside ``BASE_DIR``.
   The class is not registered automatically.

:checkcode:`next.forms.E005`
   A form class ``Meta.scope`` is set to a value other than ``"page"`` or ``"shared"``.
   The class is not registered.

:checkcode:`next.forms.E019`
   An ``@action`` ``scope`` keyword is set to a value other than ``"page"`` or ``"shared"``.
   The action is not registered.

:checkcode:`next.forms.E023`
   An ``@action`` or a form ``Meta`` declares a ``transport`` other than ``"http"`` or ``"any"``.
   The action registers for HTTP alone.

:checkcode:`next.forms.E006`
   ``Meta.instance_from_url`` references a field name that does not exist on the model.

:checkcode:`next.forms.E007`
   ``Meta.instance_from_url`` is set on a class that does not subclass ``next.forms.ModelForm``.

:checkcode:`next.forms.E026`
   A ``Meta.instance_from_url`` lookup has no ``visible_to`` on the default manager of its model or no registered ``scope`` dependency.
   The row loads through ``visible_to(scope)`` as a ``DObject`` does and the lookup refuses without either half, so a form open on purpose defines a ``visible_to(scope)`` that returns every row.

:checkcode:`next.forms.E027`
   A ``{% form %}`` names by a literal an action that no registered action answers.
   A page template outside a component body resolves the name from its page, and any other template passes once some scope registers it.
   A name read from a variable is not judged.

:checkcode:`next.forms.E029`
   ``FORM_ANCHOR_FILES`` is neither ``None``, a list, nor a tuple.
   A set is rejected rather than silently falling back to the defaults.

:checkcode:`next.forms.E020`
   ``FORM_ANCHOR_FILES`` is a list or a tuple holding a value that is not a string.

:checkcode:`next.forms.E011`
   ``@action`` was applied to a class.
   Remove the decorator and let the class register through ``__init_subclass__``.

:checkcode:`next.forms.W008` (Warning)
   An action declares ``permission_required`` while ``django.contrib.auth`` is not in ``INSTALLED_APPS``, so the permission check cannot resolve users or permissions.

:checkcode:`next.permissions.W001` (Warning)
   An action declares a ``permission_required`` name that no installed model defines and no ``add_perm()`` registers, so the guard refuses every user but a superuser.
   It judges a form guard only in a project that declares access, see :doc:`/content/ref/system-checks`.
   The same check reads the names of ``{% has_perm %}`` tags and of access declarations in every project, and the message names the place.

:checkcode:`next.forms.W018` (Warning)
   A file of a page tree declares actions that no declaration of its page, no ``inherit=True`` declaration above it, no ``Meta`` guard, and no default login guard, so anyone may post to them.
   It runs only in a project that declares access and keeps ``LOGIN_REQUIRED`` and ``LoginRequiredMiddleware`` off, see :doc:`/content/security/actions`.

:checkcode:`next.forms.W019` (Warning)
   A file outside every page tree declares actions that state no access, so the dispatcher refuses every POST to them with a 403.
   It runs in every project, the default login included, and a guard or a ``public`` statement on the action clears it.

:checkcode:`next.forms.W009` (Warning)
   An action declares ``Meta.success_message`` while the messages framework is not fully installed.
   A valid submission raises ``MessageFailure`` until ``django.contrib.messages`` and ``MessageMiddleware`` are both configured.

:checkcode:`next.forms.W014` (Warning)
   An action admits ``transport="any"`` while ``MESSAGE_STORAGE`` keeps messages in a cookie, so a message flashed over the tunnel turns the reply into an error after the action ran.

A UID hash collision between two distinct registrations is not reported as a system check.
It raises ``ImproperlyConfigured`` at import time when two different ``(scope_key, name)`` pairs hash to the same UID.
This is distinct from the :checkcode:`next.forms.E001` name collision above, which fires when one name is registered from two different handlers.

See also
--------

.. seealso::

   :doc:`overview` for the mental model.
   :doc:`templates` for the ``{% form %}`` tag.
   :doc:`validation-rerender` for what happens on a failing submission.
   :doc:`/content/ref/forms` for the public API.
   :doc:`/content/ref/system-checks` for every check the framework registers.
