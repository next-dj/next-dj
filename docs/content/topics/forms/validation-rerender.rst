.. _topics-forms-validation-rerender:

Validation and re-render
========================

A failing POST renders the origin page on a GET visit of its URL, with the bound form and a fresh CSRF token, so the visitor gets back the entered values with the field errors in place.

.. contents::
   :local:
   :depth: 2

.. _topics-forms-validation-rerender-origin:

The origin page
---------------

Every rendered ``{% form %}`` tag emits a hidden ``_next_form_origin`` field that carries the URL the page was rendered under with its query string, such as ``/notes/42/?tab=history``.
On the re-render branch the dispatcher resolves that path against the URLconf with :func:`django.urls.resolve`.
The file router stamps every routed view with a ``next_page_path`` attribute, so the match yields the origin page module, and the URL kwargs come through the real URL converters.
An ``[int:id]`` capture therefore arrives as ``int`` on the re-render exactly as on the canonical GET, and a ``uuid`` capture arrives as ``UUID``.

The dispatcher raises :exc:`~django.core.exceptions.BadRequest` with ``Missing or invalid _next_form_origin`` when any of the following holds.
The project :data:`~django.conf.urls.handler400` answers it with HTTP 400.

- The field is missing or blank.
- The value is not a same-site path, one that starts with a single ``/``.
- The path does not resolve against the URLconf, or resolves to a page outside the protocol, see :ref:`ref-pages-protocol`.
- The admission of the origin page raises ``Http404``.

The first three answer before any origin or owner admission and before the handler runs.
Only the login of the ``Meta`` guard is asked earlier, so an anonymous POST to such an action meets the login redirect whatever origin it names.

A resolved view that carries no ``next_page_path`` attribute, such as a hand-written view that has not opted in, names no page (see :ref:`topics-forms-templates-handwritten-views`).
A page-scoped action whose page runs a guard step or loads a ``DObject`` row refuses such an origin with HTTP 403, as it refuses any POST whose serving page lies outside the directory of that page.
Any other action runs, and on a validation failure it raises ``BadRequest`` with ``The _next_form_origin names no page to re-render``, which answers HTTP 400.

The resolution respects the deployment context.
A script prefix is stripped through :func:`django.urls.get_script_prefix` before the lookup, and a per-request URLconf set on ``request.urlconf`` is passed to ``resolve``, so projects mounted under a prefix and multi-tenant URLconfs both work.

Virtual routes are fully supported as origin pages.
A directory that has only a ``template.djx`` and no ``page.py`` is a virtual route (see :doc:`/content/topics/file-router` for the routing rules).
The router stamps the synthesised ``page.py`` location on the virtual route's view as well, so its origin resolves like any other page.
On validation failure the re-render composes the body from the template loader exactly as the initial render did, with no page module involved.

That holds for an ordinary routed page too, and it carries an authorization consequence.
The dispatcher never runs the ``render()`` of the origin page, and the re-render composes the body from the page template and the ``@context`` callables.
A check that lives in ``render()`` therefore does not fire on this path, so the access of a page with a form belongs in its declared rule or in a guard step, a ``@context(..., guard=True)`` callable that raises the refusal or returns the response, which the dispatcher runs before the handler.
A page with an open rule and no guard step admits every submission, exactly as its own view serves every visitor.

The render pipeline
-------------------

A request to ``/_next/form/<uid>/`` follows a fixed pipeline.

1. The dispatcher checks the transport the action admits and claims the number of the form.
   A repeat of a kept answer gets it here, before any access check, unless that answer is the page rendered anew, see :ref:`topics-forms-actions-repeats`.
2. The login of the static guard is asked, so an anonymous POST meets the login redirect whatever origin it names.
3. The posted origin resolves to its page module and typed URL kwargs, and a missing origin answers HTTP 400.
4. The page that owns the action and the origin page admit the request, and then the permissions of the static guard run, see :ref:`topics-forms-actions-guards`.
   A permission registered in a ``permissions.py`` waits for the bound form on a class-bound form.
5. The dependency cache of the dispatch is installed on the request.
6. The form class resolves through the dependency resolver and ``check_permissions`` runs on it, see :ref:`topics-forms-actions-dynamic-guards`.
   A wizard claims its pass here on the last step, and a repeat of a kept answer gets it, see :ref:`topics-forms-wizard-once`.
7. The form is constructed with POST data, uploaded files, and the kwargs that ``get_form_kwargs`` returns, or the initial data of ``get_initial`` when the class does not override that hook.
8. The registered permissions of ``Meta.permission_required`` are checked on the bound row as ``user.has_perm(perm, obj)``, see :ref:`topics-permissions`.
9. ``has_object_permission`` runs on the bound form.
10. A request that names validate fields short circuits here.
    The form validates, the response carries only the errors of the named fields, and the handler never runs.
11. A repeat that is turned away stops here and goes back to its page with the typed values and the reason.
    The ``on_invalid`` hook is asked for it, unless the first press is still under way.
12. ``form.is_valid()`` runs.
    On a valid form the handler is called with the dependency-resolved parameters and its return value goes to the client.
    On an invalid form the dispatcher loads the origin page and renders its template on a visit of the posted origin, with ``form`` set to the bound failing form.
13. A handler, an ``on_valid``, or a wizard ``done`` that raises :class:`~django.core.exceptions.ValidationError` from its body refuses the valid form.
    The transaction rolls back, the errors land on the bound form, and the origin page re-renders exactly as for an invalid form.
14. The ``on_invalid`` hook of an invalid or refused form runs once the transaction has closed, and a value it returns answers the request in place of the re-render.

.. _topics-forms-validation-rerender-refusal:

Failed validation and refusal
-----------------------------

A form reaches the re-render when its fields fail validation and when the code that runs on the valid form refuses it.
The refusal is a :class:`~django.core.exceptions.ValidationError` raised from the body of a handler, an ``on_valid``, or a wizard ``done``, typically by a service that checks what the form cannot see.
A key of the error dict that names a field of the form lands on that field, and any other key and a message without a key land among the non-field errors, so ``{{ form.non_field_errors }}`` belongs in a template whose action can refuse.
A repeat that is turned away reports there as well, so every form template that prints its errors by hand prints them too.
The re-render that follows a refusal is the one this page describes, with the same status, the same headers, and the user's input in the fields.
See :ref:`topics-forms-actions-refusal` for the rollback and the signals.

One response funnel
-------------------

Every outcome of the pipeline leaves through one funnel.
The active backend's ``shape_response`` turns the dispatch outcome, a handler return value or a wizard advance or an invalid form, into the response sent to the client.
An invalid form whose ``on_invalid`` hook returns a value answers with that value, see :ref:`topics-forms-actions-on-invalid`.
A redirect of the hook goes through the funnel like the redirect of a handler, and any other value skips it.
For an invalid form the default envelope asks the backend's ``render_invalid_page`` to produce the re-rendered page HTML.
A custom backend overrides that one method to change how validation errors render, without touching the rest of the pipeline.
The keyword ``uid`` names the dispatched action, so an action a ``component.py`` declares re-renders the whole page that rendered the component, with the bound form inside it.

The default backend answers an invalid submission with HTTP 200, the full origin page, and the headers ``X-Next-Form: invalid`` and ``X-Next-Action: <uid>``.
A success re-render of a handler that returned ``None`` carries no such headers, so a client can branch on the headers without scraping the HTML.
The status and the headers are behaviour of the default backend, not a guarantee of the endpoint, and the ``X-Next-*`` header namespace is reserved for the framework.
A request carrying the partial-runtime headers receives the same outcome as a patch envelope instead of the full page, see :doc:`/content/topics/partial-rendering/how-it-works`.
See :doc:`backends` for the override signature and the bundled implementation.

.. _topics-forms-validation-rerender-visit:

What the render reads
---------------------

Every render of the origin page that follows an action runs on a GET visit of the posted origin.
That covers the renders below.

- The re-render of an invalid or refused form.
- The re-render after a handler that returns ``None``.
- A zone or form morph, a wizard step advance, and a field validation.
- The context build behind ``Patches.meta`` and ``Patches.context``.

A wizard step advance visits the URL of the next step, and a call that names another URL, such as ``Patches.morph_url``, visits that one.
Context callables, components, context processors, and template tags read the request of the visit.

- ``request.method`` is ``GET`` and ``request.POST`` is empty.
- ``request.path``, ``request.GET``, ``request.resolver_match``, and a ``DQuery`` parameter describe the visited page.
- ``next.forms.return_path(request)`` answers ``None``.
- The user, the session, and everything else a middleware attached come through from the live request.

The handler, the form construction, and the form hooks run on the live POST.
A template reads the submitted data of a failed form through ``form.data`` and ``form.files``.

What survives re-render
-----------------------

The bound form carries over with its data and its errors.
The re-render is a document, so ``request.next.purpose`` is ``Purpose.DOCUMENT`` and ``request.next.depth`` is ``None`` there, see :ref:`ref-request-next`.

Dependency cache.
   Each render has a dependency cache of its own, which ``next.deps.render_dep_cache(request)`` answers for the request of that render.
   A value that ``Depends`` resolved in the handler or in ``get_initial`` does not reach it, so the page shows what the handler wrote.
   Two morphs in one handler each read the state at their own moment.
   A custom DI provider must therefore be idempotent across the dispatch and the render.

Guard steps.
   The dispatcher asks them once before the handler, and the re-render of a failed validation takes those answers.
   A render that follows a handler asks them again on its visit.

Rows the dispatch holds.
   A failed form or a rolled back handler writes into the model rows the dispatch cache holds.
   An ``on_invalid`` hook and a later access check therefore load model rows and querysets again.

.. note::

   Register an expensive lookup such as a tenant query as a named dependency, so the POST and each render resolve it once apiece.

The frozen ``FormSpec`` descriptors in :doc:`serializers` are a separate user-facing tool.
The dispatcher does not attach a ``FormSpec`` to the request on its own.

What restarts on re-render
--------------------------

Other parts of the render restart from scratch.

Page module body source.
   The ``render`` function or the ``template.djx`` body runs again.
   The bound form is in scope this time.

Layout chain.
   Every ancestor ``layout.djx`` renders again.
   The inherited context functions of ancestor ``page.py`` files still run, over the cache of this render.

Asset collector.
   The collector restarts so the rendered HTML contains the right set of asset links.

The bound form variable
-----------------------

On the re-rendered page the variable ``form`` is the bound form with errors.
The template can render error messages inline with each field.

On re-render the dispatcher supplies the bound failing form under the action-named context key whenever the origin page resolves to registered action meta and a composed template.
When either is missing the bundled backend falls back to rendering the bare form, see :doc:`backends`.
``get_initial`` still runs on the POST bind to seed the form's ``initial``, but the submitted values win in the rendered fields.

Multiple forms on the same page
-------------------------------

A page that hosts several actions only re-renders the failing form.
Other forms render as unbound, with their original ``@context("...")`` values intact.

This works because every action has its own UID and only one URL fires the re-render.
The dispatcher does not rerun the validation of any other form.

Influencing the re-render
-------------------------

The hooks below let a page customise the form before it reaches the template.

The ``get_initial`` hook.
   Override ``get_initial`` on the form class to shape the initial data or the bound model instance.
   The hook runs on the initial GET render and again on every POST bind, where its return value seeds the bound form's ``initial`` and, for a ModelForm, its ``instance``.
   On the re-render the submitted POST values win over the seeded initial, so the user sees what they typed.
   A ``form_class`` factory that returns a ``(FormClass, init_kwargs)`` tuple and a ``get_form_kwargs`` override that does not call ``super()`` skip ``get_initial`` on POST, see :doc:`actions`.

The ``get_form_kwargs`` hook.
   Override ``get_form_kwargs`` to hand the constructor further arguments, such as a prefix or an instance loaded through ``DObject``.
   It runs on the same occasions, and the bound form on the re-render is the one built from its result, see :ref:`topics-forms-actions-form-kwargs`.

The ``on_invalid`` hook.
   Override ``on_invalid`` on a ``next.forms`` form class to answer an invalid or refused submission of that one action with a response of its own.
   ``None`` leaves the request to the re-render, see :ref:`topics-forms-actions-on-invalid`.

Redirecting back
----------------

A handler that succeeds usually returns an ``HttpResponseRedirect``.
When the action can be submitted from more than one page, hardcoding that target sends every caller to the same place.
The ``redirect_back`` helper sends the user back to the page they stand on, the page that rendered the form or the host of the layer the form sits in.

.. code-block:: python
   :caption: notes/pages/page.py

   from django.http import HttpRequest
   from notes.models import Note

   from next import action
   from next.forms import redirect_back
   from next.urls import DUrl

   @action("toggle_favourite")
   def toggle_favourite(note_id: DUrl["id", int], request: HttpRequest):
       Note.objects.filter(pk=note_id).update(favourite=True)
       return redirect_back(request, fallback="/notes/")

``redirect_back(request, fallback="/")`` redirects to the return page, query string included, and to ``fallback`` when no valid page is named or the path is longer than a redirect ``Location`` may be, see :doc:`/content/security/csrf-and-forms`.

The origin field on both paths
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The single hidden ``_next_form_origin`` field serves both directions of the round trip.
The query string rides along in that one value, so the success redirect returns the visitor to the same filters, search terms, and page they submitted from.
A live filter, a pager, or a ``url`` operation may change the query string after the form rendered, so the client runtime writes the new address into the field of every form of that page that rendered at the old one.
A form in a layer follows the address of its layer the same way, and a layer that opens, filters, or closes changes no form of the page beneath it.
An address with another path changes no field, since the form rendered on the page of the old one.
A form that arrived with a later batch of a list rendered at the address of that batch and keeps it.

Re-render path.
   The dispatcher resolves the field through the URLconf to recover the origin page module and the typed URL kwargs, as :ref:`topics-forms-validation-rerender-origin` describes.

Success-redirect path.
   ``redirect_back`` reads the same field as the redirect target, without resolving it, unless a POST fired inside a layer names its host in ``X-Next-Origin``, see :doc:`/content/ref/forms`.

Server side effects before validation
-------------------------------------

Side effects belong inside the handler, after ``form.is_valid()`` returns true.
The dispatcher does not call any side effect when validation fails.
This guarantee makes it safe to put database writes and external calls inside the handler.
A handler that refuses after it wrote loses those writes with the rolled back transaction unless the action runs with ``atomic=False``.
An external call it made before the refusal stays done in every mode.

.. warning::

   A page level context function runs again on every re-render, so any write or external call it makes happens a second time on every validation failure.
   Keep context functions read only.
   Put writes inside the action handler, where they run once on success.

Signals
-------

The signals below fire during the validation pipeline.

``form_validation_failed``.
   Fires when ``form.is_valid()`` returns false, and never for a refusal.
   Payload carries ``action_name``, ``uid``, ``request``, ``error_count``, and ``field_names``.

``action_refused``.
   Fires once after the rollback of a refusal.
   Payload carries ``action_name``, ``uid``, ``request``, ``form``, ``url_kwargs``, ``error``, and ``step``.

``action_dispatched``.
   Fires after the handler returns successfully, and never for a refusal.
   Payload carries ``action_name``, ``uid``, ``request``, ``form``, ``url_kwargs``, ``duration_ms``, ``response_status``, and ``dep_cache``.

See :doc:`signals` for the full list and payload shapes.

Edge cases
----------

- A missing or unresolvable ``_next_form_origin`` field raises ``BadRequest``, an HTTP 400 through the project ``handler400``, before the form is bound.
  A plain HTML form must set the field to the URL path of its page, the value the tag emits.
- A route removed in a deploy between the render and the POST no longer resolves, so the POST returns HTTP 400.
- Under :func:`django.conf.urls.i18n.i18n_patterns` the origin resolves under the active language of the POST, which ``LocaleMiddleware`` reads off the prefix of the action URL, the language of the page that rendered the form.
  With the page tree inside ``i18n_patterns`` and ``include("next.urls")`` outside it, the action URL carries no prefix, and a visitor whose cookie or browser names another language than the page posts an origin that does not resolve, so the POST returns HTTP 400.
- A handler that returns ``HttpResponseRedirect`` skips the re-render path entirely.
  Use this on success only.
- The re-render emits a fresh ``csrfmiddlewaretoken`` through ``get_token`` on a page that embeds the token, and a deferred page keeps relying on the header the runtime sends.
- File inputs reset on re-render because a browser never lets a server re-populate them.
  The tag already emits the multipart ``enctype``, so the form only re-prompts for the upload.
- Text, select, checkbox, and textarea widgets keep their raw submitted values because the dispatcher binds the failing form to ``request.POST``.
  Password widgets clear unless ``render_value=True``.

Common patterns
---------------

Inline errors
~~~~~~~~~~~~~

Render ``{{ form.field.errors }}`` next to each input.
The re-render shows the previous value and the error in one place.

Cross field validation
~~~~~~~~~~~~~~~~~~~~~~

Use Django ``clean`` and ``clean_<field>`` methods on the form class.
The dispatcher treats these failures the same as field validation failures.

Audit trail
~~~~~~~~~~~

Subscribe to ``form_validation_failed`` to log invalid input and to ``action_refused`` to log each refusal, see :doc:`signals`.

See also
--------

.. seealso::

   :doc:`actions` for handler patterns.
   :doc:`templates` for the ``{% form %}`` tag and ``_next_form_origin``.
   :doc:`backends` for swapping the dispatch backend.
   :doc:`/content/internals/action-dispatch` for the full pipeline.
   :ref:`topics-forms-actions-dynamic-guards` for the object-level hook, whose denial returns a bare 403 instead of re-rendering.
