.. _topics-forms-templates:

Form templates
==============

The ``{% form "name" %}`` block tag renders a ``<form>`` element, injects the CSRF token, and publishes the form instance inside the block body.

.. contents::
   :local:
   :depth: 2

The form tag
------------

.. code-block:: jinja
   :caption: template.djx

   {% form "article_edit_form" %}
     {{ form.title }}
     {{ form.body }}
     <button type="submit">Save</button>
   {% endform %}

The first argument is the action name as a quoted string or a context variable that resolves to a string.
An unquoted argument is looked up as a template variable, so a bare ``{% form contact_form %}`` resolves to an empty name and raises ``FormActionNotFoundError`` at render time.
Quote the action name to pass it as a literal.
``{% action_url %}`` raises the same error for the same mistake.
An opening tag without the action name raises ``TemplateSyntaxError`` at parse time.
Optional ``key="value"`` arguments after the name render as HTML attributes on the ``<form>`` element (see `HTML attributes`_ below), except for the reserved partial param names (see `Partial attributes`_ below).

The tag does the following.

1. Looks up the action name against the nearest anchor, see `Scope resolution`_.
2. Resolves the stable dispatch URL for that action.
3. Emits ``<form action="..." method="post" data-next-action="...">``, then ``data-next-record`` for a ``ModelForm`` bound to a saved instance or an inline formset of a saved parent, then ``data-next-transport`` for an action that opts in to the WebSocket, then the compiled partial ``data-next-*`` attributes, then an automatic ``enctype="multipart/form-data"`` for a multipart form, then the remaining attributes passed to the tag.
4. Emits a hidden ``csrfmiddlewaretoken`` input, except on a page whose CSRF token is deferred, where the client runtime sends the token in a header, see :ref:`security-csrf-and-forms`.
5. Emits a hidden ``_next_form_origin`` input set to the URL the page was rendered under, query string included, resolved through the URLconf on every POST into the form page, which ``redirect_back`` returns to on success unless the form sits inside a layer, see :doc:`/content/ref/forms`.
6. Emits a hidden ``_next_form_key`` input with the value of ``key=`` when the tag has the argument, see `Partial attributes`_ below.
7. Emits a hidden ``_next_form_record`` input for a ``ModelForm`` or a model formset, which holds the action UID and repeats ``data-next-record``, with no record in it when the tag has no such attribute.
   A step of a ``FormWizard`` carries neither.
8. Emits a hidden ``_next_form_number`` input with a random number, which lets the server run the action once for this rendering of the form, unless the action is ``repeatable`` or the ``target`` opens another window, see :ref:`topics-forms-actions-repeats`.
   The input is empty on a page a cache may show again, where the client runtime draws the number, see :ref:`topics-caching-forms`.
   A step of a ``FormWizard`` carries ``_next_form_pass`` in its place, which names the pass and the answers the page shows, see :ref:`topics-forms-wizard-passes`.
9. Publishes ``form`` inside the block body (see `The form variable`_ below).
10. Publishes ``wizard`` alongside ``form`` when the action is a ``FormWizard``.

A render that follows an action runs on a GET visit of the posted origin, so the tag emits that origin again rather than the URL of the dispatch endpoint, see :ref:`topics-forms-validation-rerender-visit`.
A wizard advance in a partial render runs on a visit of the next step URL, so the forms it renders carry that URL.

The ``data-next-action`` attribute carries the action UID, the registry identity that also names the dispatch URL.
The tag emits it when the action meta is available, which makes the form addressable from client-side scripts without parsing the ``action`` URL.
A backend whose meta stores no ``uid`` renders the form without the attribute.
An action that opts in with ``transport="any"`` also gets ``data-next-transport="any"``, which lets the client runtime send the submission through an open WebSocket, see :ref:`topics-forms-actions-transport`.

A multipart form gets ``enctype="multipart/form-data"`` automatically.
The tag asks the form instance through ``is_multipart()``, so a ``FileField`` rendered with a stock widget or with ``ComponentFileInput`` needs no extra argument.

HTML attributes
---------------

Every other ``key="value"`` argument after the action name lands on the ``<form>`` element, after the framework attributes.

.. code-block:: jinja
   :caption: extra attributes

   {% form "attachment_form" class="stack" id="upload" %}
     {{ form.file }}
     <button type="submit">Upload</button>
   {% endform %}

Attribute values are escaped, and an unquoted value resolves as a context variable.
A quoted value with ``{{ ... }}`` inside resolves each expression against the context, filters included.
The framework parameters ``validate``, ``debounce``, ``zone``, and ``key`` read the same way.

.. code-block:: jinja
   :caption: interpolated attributes

   {% form "note_form" class="card {{ variant }}" data-id="{{ note.pk }}" zone="note-{{ note.pk }}" %}
     {{ form.as_div }}
   {% endform %}

A value that mixes text and expressions is a plain string, and the tag escapes it once when it writes the attribute.
The action name stays a literal or a plain variable.
An explicit ``enctype="..."`` argument suppresses the automatic multipart value, for the rare form that needs a different encoding.
The ``action`` and ``method`` attributes belong to the tag, as does every attribute starting with ``data-next-``, and passing any of them raises ``TemplateSyntaxError`` at parse time.
``data-next-*`` is the single framework namespace in rendered markup, so user attributes never collide with framework ones.

.. _topics-forms-templates-target:

An answer in another window
~~~~~~~~~~~~~~~~~~~~~~~~~~~

``target`` decides whether the form carries a number.
A form whose answer opens elsewhere, as with ``target="_blank"``, stays on the screen for the next press, so the tag writes no ``_next_form_number`` and each press runs the action.
``target="_top"`` and ``target="_parent"`` count as such a target too, outside a frame included.
``target="_self"`` and a form without ``target`` keep the number.

A button with ``formtarget`` opens the answer of a form that carries a number.
The client runtime leaves the number out of such a submit, and without JavaScript the browser sends it.
A second press then shows the first answer again, and the main button of the form gets that answer too.
A button that names the field with an empty value opts out.

.. code-block:: jinja
   :caption: a preview beside the save

   {% form "note_form" %}
     {{ form.as_div }}
     <button type="submit">Save</button>
     <button type="submit" formtarget="_blank" name="_next_form_number" value="">Preview</button>
   {% endform %}

The empty value follows the number in the request and wins over it, so the button stands inside the form.
Every button of the form that opens another window carries the pair.

Partial attributes
------------------

The argument names in the table below are reserved for partial rendering and never land as raw HTML attributes.
The tag compiles each one to a ``data-next-*`` attribute the client runtime reads.

.. list-table::
   :header-rows: 1
   :widths: 25 35 40

   * - Tag argument
     - Rendered attribute
     - Carries
   * - ``validate``
     - ``data-next-validate``
     - The switch that turns on client-side validation on blur.
       The value is not read, so omitting the argument is the only way to keep validation off.
       A repeated form needs ``key=`` beside it, see :doc:`/content/topics/partial-rendering/scenarios`.
   * - ``debounce``
     - ``data-next-debounce``
     - The wait in milliseconds before an inline validation is sent.
   * - ``zone``
     - ``data-next-target``
     - The zone the partial response replaces.
   * - ``key``
     - ``data-next-key``
     - The match key that names the form instance among repeated forms, so the answer to a submission or an inline validation lands on the copy that sent it.
       The form carries it in the hidden field ``_next_form_key`` as well, so without JavaScript too only that copy comes back with the typed values and the errors.
       The value stays the same from one render of a form to the next, across the steps of a wizard too, because the client matches an answer to a form by it.
       Without ``zone=`` an answer that renders the form under another key changes nothing and fires ``partial:error``.
       A form with one key never takes the fields of a form with another, so a typed text or a chosen file stays with its record.
       A ``ModelForm`` bound to a saved instance needs no key for that, as its tag names the record in ``data-next-record``.
       A form whose hooks choose the record by a posted field alone names none on its page, so it takes the key of its record as a plain form does.
       A key may name a place that shows a record or none, such as a day of a timesheet, and the answer lands in that place whatever record it brings.
       A plain form or a wizard that shows one record takes the key of that record even when the page shows it once, or two records share its fields.

See :doc:`/content/ref/partial-protocol` for the attribute semantics and :doc:`/content/topics/partial-rendering/index` for the topic.

Pass each as a ``key="value"`` argument like any other, and the value resolves as a string literal or a context variable the same way an HTML attribute value does.

``trigger=`` is not a parameter of the tag, and passing it raises ``TemplateSyntaxError`` at parse time.
The tag posts an action, while a trigger sends a ``GET`` filter.
A filter is a plain ``GET`` form that names the zone it updates.

.. code-block:: jinja
   :caption: a filter form

   <form method="get" data-next-target="results" data-next-trigger="input" data-next-debounce="200">
     <input type="search" name="q" value="{{ request.GET.q }}">
     <button type="submit">Search</button>
   </form>

   {% zone "results" %}
     <ul>
       {% for row in rows %}<li>{{ row }}</li>{% endfor %}
     </ul>
   {% endzone %}

:ref:`topics-partial-rendering-filter` states what Enter and the button of such a form do.

.. _topics-forms-templates-submission-state:

Submission state
----------------

While the client runtime posts a ``{% form %}`` submission, the ``<form>`` carries ``data-next-pending`` and ``aria-busy="true"``, and the button that submitted it carries ``data-next-pending`` as well.
The runtime removes the marks once the request settles, whether the answer applied, the form came back invalid, or the request failed, timed out, or was aborted.
``partial:submit-start`` fires as the marks go on and ``partial:submit-end`` as they come off, the second one with the whole ``Outcome``, see :doc:`/content/ref/client`.
A submit that ``form.requestSubmit(button)`` fires takes the same path with ``button`` as the submitter, and ``Next.partial.submit(form)`` marks the form with no submitter.
Submits of one form that overlap keep the form marked until the last of them settles, and a request that still holds the form as a zone keeps its ``aria-busy``.

A second submit of a form whose request is still in flight is dropped before it leaves, so a double click or a second Enter sends one request and the marks stay those of the first.
The lock is held per page on screen, action, and ``data-next-key``, with ``data-next-record`` in place of a key the form does not carry, so the repeated forms of a list that carry different keys or records, and one form on the page and in a layer over it, post side by side, each with its own marks and events.
Two buttons of one form share its lock, whatever their ``formaction``.
Forms of one page that share the action and the key, or that carry no key and share the record or name none, share one lock, and a submit of one while another is in flight is dropped the same way as a second press, with no marks and no events.
``Next.partial.submit({ action, key, from })`` locks on the page of ``from``, the action, and the key.
The runtime leaves the button enabled, since disabling the focused button moves the focus away and a keyboard user loses the place.

No framework CSS is applied, so a stylesheet turns the marks into feedback.
The recipe below fades the pressed button, draws a spinner inside it, and ignores pointer input on the whole form while it is busy.
A pseudo-element renders inside a ``<button>`` and not inside an ``<input type="submit">``, so the spinner needs a ``<button>``.

.. code-block:: css
   :caption: static/forms.css

   button[data-next-pending] {
     opacity: 0.65;
   }
   button[data-next-pending]::after {
     content: "";
     display: inline-block;
     width: 1em;
     height: 1em;
     margin-inline-start: 0.5em;
     vertical-align: -0.125em;
     border: 0.15em solid currentColor;
     border-inline-end-color: transparent;
     border-radius: 50%;
     animation: form-spin 0.75s linear infinite;
   }
   form[aria-busy="true"] {
     pointer-events: none;
   }
   @keyframes form-spin {
     to {
       transform: rotate(360deg);
     }
   }
   @media (prefers-reduced-motion: reduce) {
     button[data-next-pending]::after {
       animation-duration: 2s;
     }
   }

``pointer-events: none`` stops clicks only, and the runtime drops a second submit from the keyboard on its own.

A project that wants a disabled button sets it from the submit events.
The runtime has read the fields and the name of the button by then, so disabling it changes nothing in the request.

.. code-block:: javascript
   :caption: notes/pages/layout.js, beside the root layout

   Next.on("partial:submit-start", ({ submitter }) => {
     if (submitter) submitter.disabled = true;
   });
   Next.on("partial:submit-end", ({ submitter }) => {
     if (!submitter) return;
     submitter.disabled = false;
     if (document.activeElement === document.body) submitter.focus();
   });

Both the marks and the events belong to the runtime, so a form posted without JavaScript shows neither.
The number of the form guards that case on the server, see :ref:`topics-forms-actions-repeats`.

.. _topics-forms-templates-failed-submission:

A submission that failed
------------------------

A submission whose ``Outcome`` has the status ``error`` leaves ``data-next-state="error"`` and ``data-next-error`` on the ``<form>``.
``data-next-error`` is ``network`` when no answer came, ``timeout`` when the request outlived its deadline, and ``error`` for every other failure, a crash, a 403, and patches answered with a status of 400 or above included.
The next submission that succeeds or comes back invalid takes both attributes off, and one that is dropped leaves them as they are.
An invalid form is no failure of this kind, since the answer draws its errors in the form, see `Rendering field errors`_.
A later patch that redraws the form from the server takes the attributes off as well.

The runtime shows no text of its own.
The template writes the text in the language of the page, and a stylesheet shows it, so the message needs no script and appears without a connection.

.. code-block:: jinja
   :caption: template.djx

   {% load i18n %}

   {% form "note_form" %}
     {{ form.as_div }}
     <p class="send-error" role="alert">
       {% translate "No confirmation came back. Check your changes before you send them again." %}
     </p>
     <button type="submit">Save</button>
   {% endform %}

.. code-block:: css
   :caption: static/forms.css

   .send-error {
     display: none;
   }
   form[data-next-error]:not([data-next-pending]) .send-error {
     display: block;
   }

A stylesheet alone announces nothing to a screen reader, so the text carries ``role="alert"``.
``display: none`` keeps the hidden text away from a screen reader, and an alert that becomes visible is announced.
The second selector hides the text while the form is sent again, so a second failure is announced too.
The text does not say that nothing was saved, because the server may have run an action whose answer never arrived.
A selector on one value, such as ``form[data-next-error="network"]``, shows a text of its own for that cause.

``data-next-state`` and ``data-next-error`` also mark zones and component boundaries, so a selector that names no element, such as ``[data-next-state="error"]``, matches a failed form as well.
A submission writes no ``data-next-busy`` on the form, and a success leaves no ``data-next-state`` there unless the form is the root element of a component boundary, which goes back to ``ready``.

Scope resolution
----------------

The tag resolves a name against the nearest anchor first, in the order :ref:`topics-forms-actions-owner` lists.
An anchor match only counts when the registration carries page scope, so a page-local ``NoteForm`` takes precedence over a shared ``NoteForm`` with the same derived name.

The ``form`` variable
---------------------

Inside the block body the variable ``form`` holds the form instance.

Initial render (GET).
   The framework calls ``get_form_kwargs`` through the dependency resolver when the class overrides it and ``get_initial`` otherwise, constructs an unbound form from the result, and publishes it as ``form``.

Re-rendered page after a failing POST.
   The variable is the bound form with validation errors attached.
   The template renders the user input plus any error messages without branching.

Form-less action.
   When the action is a plain function registered with ``@action`` (no form class), ``form`` resolves to ``None``.
   The block body should not attempt to render field widgets in this case.

Published by a context function.
   When the render context already holds a variable named after the action and that object exposes a ``form`` attribute, the tag uses it verbatim instead of building the form itself.
   Declare it with ``@context("<action_name>")`` returning ``SimpleNamespace(form=...)`` to control construction, as :doc:`formsets` shows.

Wizard action.
   ``form`` is the current step's form and ``wizard`` is the live ``FormWizard`` instance, see :doc:`wizard`.

Captured URL parameters
-----------------------

The tag does not need any extra argument to forward URL parameters.
The captured kwargs travel inside the origin path itself.
The dispatcher resolves the posted ``_next_form_origin`` against the URLconf and recovers every kwarg through the real URL converters, skipping names reserved by the dependency resolver.

.. code-block:: jinja
   :caption: page for /notes/<int:note_id>/

   {% form "note_form" %}
     {{ form.title }}
     <button type="submit">Save</button>
   {% endform %}

A form rendered under ``/notes/42/`` posts ``_next_form_origin`` set to that path, and resolving it yields ``note_id=42`` as an ``int``.
The handler receives the value through ``DUrl["note_id", int]``, typed identically on the canonical GET and on the re-render.

Multiple forms on one page
--------------------------

Each ``{% form %}`` call references a different action name.
The dispatcher routes submissions by URL alone, so the forms do not interfere.

.. code-block:: jinja
   :caption: page with two forms

   {% form "note_form" %}
     {{ form.title }}
     {{ form.body }}
     <button type="submit">Save</button>
   {% endform %}

   {% form "delete_note" %}
     <button type="submit" class="danger">Delete</button>
   {% endform %}

``delete_note`` is a form-less action.
The second block has no ``{{ form }}`` usage because ``form`` is ``None``.

Rendering field errors
----------------------

Errors live on the bound form.
Render them inline or as a summary at the top.

.. code-block:: jinja
   :caption: inline errors

   {% form "note_form" %}
     <div>
       {{ form.title }}
       {% if form.title.errors %}
         <p class="error">{{ form.title.errors|first }}</p>
       {% endif %}
     </div>
     <button type="submit">Save</button>
   {% endform %}

.. code-block:: jinja
   :caption: error summary

   {% form "note_form" %}
     {% if form.errors %}
       <ul>
         {% for field, messages in form.errors.items %}
           {% for message in messages %}<li>{{ field }} — {{ message }}</li>{% endfor %}
         {% endfor %}
       </ul>
     {% endif %}
     {{ form.title }}
     {{ form.body }}
     <button type="submit">Save</button>
   {% endform %}

Manual CSRF
-----------

The tag emits ``csrfmiddlewaretoken`` automatically on a page that renders its token eagerly, and leaves it out on a page that defers the token.
Add Django's ``{% csrf_token %}`` manually only to a ``<form>`` element built by hand without the tag.
It works in a page, a layout, a zone, and a component without the ``csrf`` context processor.
A page that defers its token keeps ``{% csrf_token %}`` out of a hand-written form, because the token would then sit in HTML a shared cache keeps.
A hand-crafted form must also include the ``_next_form_origin`` hidden field, because the dispatcher answers HTTP 400 to an action POST without it.
Set it to the URL the page was rendered under with its query string, which ``{{ request.get_full_path }}`` produces, the same value the tag emits.
Such a form carries no ``_next_form_number``, so every press of it runs the action.
Build the form with ``{% form %}`` when a second press must not run it again.

The ``{% action_url %}`` tag resolves the dispatch URL by action name with the same page scoping as ``{% form %}``, so a hand-crafted form never hard-codes a UID.
It also supports ``as`` assignment for reuse, see :doc:`/content/ref/template-tags`.

.. code-block:: jinja
   :caption: hand-crafted form

   <form action="{% action_url 'contact_form' %}" method="post">
     {% csrf_token %}
     <input type="hidden" name="_next_form_origin" value="{{ request.get_full_path }}">
     <button type="submit">Send</button>
   </form>

An unknown action name raises ``FormActionNotFoundError`` at render time, the same error the ``{% form %}`` tag raises.
The tag returns the same URL for every action and attaches no ``data-next-transport`` marker, see :ref:`topics-forms-actions-transport`.

.. _topics-forms-templates-handwritten-views:

Forms in hand-written views
---------------------------

A ``{% form %}`` tag also works inside a template rendered by an ordinary Django view, outside the file router.
The success path needs nothing extra, because the handler runs and its response is sent.
The error re-render is different.
The dispatcher resolves the posted origin to a view and reads the page source location from its ``next_page_path`` attribute, which the file router sets on every routed view and a hand-written view lacks.
Without it an invalid submission returns HTTP 400 instead of re-rendering.

Opt in by setting the attribute on the view function yourself, as a ``Path`` or a string naming the ``page.py`` location whose body the dispatcher should compose on the error re-render.
The file may be a real page module or a synthesised location next to a ``template.djx``, exactly as for virtual routes.

.. code-block:: python
   :caption: notes/views.py

   from pathlib import Path

   from django.shortcuts import render

   def feedback(request):
       return render(request, "feedback.html")

   feedback.next_page_path = Path(__file__).parent / "feedback" / "page.py"

Common patterns
---------------

Form in a component
~~~~~~~~~~~~~~~~~~~

A component template hosts ``{% form %}`` exactly like a page template.
A form declared in the component's own ``component.py`` resolves against that component first, and any other name falls through to the enclosing page's ``page.py`` and then the shared registry, see :doc:`actions`.

Form in a layout
~~~~~~~~~~~~~~~~

Layouts receive ``current_page_module_path`` from the page they wrap.
A login form placed in the root layout posts the wrapped page's path as its origin, so a validation failure re-renders the original page.

Render-time failures
--------------------

The tag raises ``ImproperlyConfigured`` when ``request`` is absent from the template context.
Add ``django.template.context_processors.request`` to ``TEMPLATES[*].OPTIONS.context_processors`` to make the request available.

The :checkcode:`next.pages.E009` system check, listed in :doc:`/content/ref/system-checks`, catches the missing context processor before a request reaches the tag.

See also
--------

.. seealso::

   :doc:`actions` for auto-registration and the handler side of the contract.
   :doc:`validation-rerender` for what runs after a failing submission.
   :doc:`/content/ref/template-tags` for every template tag the framework registers.
