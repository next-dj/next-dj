.. _topics-forms-field-components:

Field components
================

``ComponentWidget`` is a form widget that renders a registered component instead of a Django widget template.
Its subclasses do the same for a choice, a boolean, and a file, see `Picking the widget`_.
One field maps to one component, so the markup and styling of an input live in one ``component.djx`` that every form reuses.
A field without a ``ComponentWidget`` renders through the project-wide ``FORM_RENDERER`` setting as in any Django form, see :ref:`topics-forms-overview-renderer`.

.. contents::
   :local:
   :depth: 2

Declaration
-----------

Import the widget and attach it to a field with the component name and any extra props.

.. code-block:: python
   :caption: a plain Form with field-level widgets

   from next.forms import CharField, ComponentWidget, Form

   class ArticleCreateForm(Form):
       slug = CharField(widget=ComponentWidget("input", placeholder="URL slug"))
       title = CharField(widget=ComponentWidget("input", placeholder="Title"))
       body_md = CharField(widget=ComponentWidget("textarea", rows=12))

A ``ModelForm`` declares the same widgets through ``Meta.widgets``, mapping each field name to a ``ComponentWidget`` value.

.. code-block:: python
   :caption: a ModelForm with Meta.widgets

   from wiki.models import Article

   from next.forms import ComponentWidget, ModelForm

   class ArticleEditForm(ModelForm):
       class Meta:
           model = Article
           fields = ["slug", "title", "body_md"]
           instance_from_url = "slug"
           widgets = {
               "slug": ComponentWidget("input", placeholder="URL slug"),
               "title": ComponentWidget("input", placeholder="Title"),
               "body_md": ComponentWidget("textarea", rows=12),
           }

``instance_from_url`` loads the article through ``Article.objects.visible_to(scope)``, so the model carries that manager method and the project registers the ``scope`` dependency, see :doc:`modelforms`.

Both forms render the field exactly like ``{{ form.slug }}`` in a ``{% form %}`` block.
The widget calls the component runtime in place of Django's stock widget template.

The constructor accepts a keyword-only ``attrs`` dict for persistent HTML attributes, alongside the component props.

.. code-block:: python
   :caption: persistent attrs versus component props

   slug = CharField(
       widget=ComponentWidget("input", attrs={"data-role": "slug"}, placeholder="URL slug"),
   )

The ``attrs`` dict is merged Django-style through :meth:`~django.forms.Widget.build_attrs`, the same as on any Django widget, and render-time attributes win on a collision.
Every other keyword argument is a component prop spread to the top level of the component context.

A string in ``attrs`` or in a component prop may carry ``{{ ... }}``, which resolves at render time against ``name``, ``value``, and ``errors`` of the field, and ``options`` of a choice widget.
``ComponentWidget("input", placeholder="Enter {{ name }}")`` hands the component ``Enter slug`` for a field named ``slug``, and a filter such as ``{{ name|upper }}`` applies inside the braces.
A string that holds one expression and nothing else passes the value as it is, so its type survives.

.. _topics-forms-field-components-widgets:

Picking the widget
------------------

The class of the widget decides how the field reads the submitted data and which state the component receives.
Each class below mixes ``ComponentWidget`` with the Django widget it is named after, so the submitted value, the ``required`` attribute, and the target of the ``<label>`` follow that Django widget.

.. list-table::
   :header-rows: 1
   :widths: 42 58

   * - Field
     - Widget
   * - ``CharField`` and any other field with one text-like control
     - ``ComponentWidget``
   * - ``ChoiceField``, ``TypedChoiceField``, ``FilePathField``, ``ModelChoiceField``
     - ``ComponentSelect`` or ``ComponentRadioSelect``, see `Select or radio group`_
   * - ``MultipleChoiceField``, ``TypedMultipleChoiceField``, ``ModelMultipleChoiceField``
     - ``ComponentSelectMultiple`` or ``ComponentCheckboxSelectMultiple``
   * - ``BooleanField``
     - ``ComponentCheckboxInput``, or a single choice widget with ``choices=``, see `A boolean drawn as a choice`_
   * - ``NullBooleanField``
     - ``ComponentRadioSelect`` or ``ComponentSelect`` with ``choices=`` for each state
   * - ``FileField``, ``ImageField``
     - ``ComponentFileInput``, see `File fields`_
   * - ``MultiValueField``
     - None, see `When not to use it`_

Every class takes the arguments of ``ComponentWidget`` and imports from ``next.forms``.
A choice widget also takes ``choices=``, for a field that declares no options of its own.

The context contract
--------------------

When a field renders, the component template receives the values the bound field produced.

``name`` and ``value``.
   The field's HTML name and current value.
   ``value`` of a ``ComponentWidget`` is the formatted display value, the result of the widget's :meth:`~django.forms.Widget.format_value`, and is ``None`` when the field is empty.
   A choice widget passes the chosen value as a string or ``None``, and a multiple choice widget passes a list of strings.
   ``ComponentCheckboxInput`` passes ``True`` or ``False``, and ``ComponentFileInput`` passes the stored file or ``None``.

``options``.
   The options of the field, present on a choice widget only, see `Choice fields`_.

``errors``.
   The bound field's errors as a list, empty on an unbound form.
   A component can render an error state straight from it without branching on whether the form is bound, and the shared ``input`` and ``textarea`` do exactly that.

HTML ``attrs``.
   Django builds the widget's HTML attributes such as ``id``, ``required``, and ``maxlength``.
   The widget spreads these to the top level, so a component reads ``{{ id }}`` or ``{{ required }}`` directly.
   The same dict is also available whole under the ``attrs`` key for a template that prefers to iterate it.

   Hyphenated attributes such as the accessibility hooks Django adds (``aria-invalid``, ``aria-describedby``) and any ``data-*`` cannot be read as template variables, because ``{{ aria-invalid }}`` is invalid template syntax.
   The widget exposes each one under an underscore alias at the top level, so a component reads ``{{ aria_invalid }}`` or ``{{ aria_describedby }}``.
   The raw mapping under ``attrs`` keeps the original hyphenated keys for iteration.

   .. code-block:: jinja
      :caption: reading an aliased attribute

      {% if aria_invalid %}aria-invalid="{{ aria_invalid }}"{% endif %}

Extra keyword arguments.
   Every keyword passed to ``ComponentWidget("input", placeholder=..., rows=...)`` is spread to the top level too.
   A ``placeholder`` argument reaches the template as ``{{ placeholder }}``.

Ambient keys.
   The widget seeds the render frame of the surrounding render, naming the template the lookup ran from, the ``page.py`` of the page, the anchor the actions of the form resolve against, and the asset collector.
   They belong to the reserved render keys rather than to the props of the call, so an unkeyed ``@component.context`` that returns one raises ``ValueError`` while the component body composes from them.
   The request is not seeded with them, the render stamps it instead, so a body reading ``request`` or spelling ``{% csrf_token %}`` needs the request the ``{% form %}`` tag passes to ``bind_component_widgets``.

``name``, ``value``, ``errors``, and ``attrs`` are reserved context keys, and so is ``options`` on a choice widget.
The widget writes them last, so they always win over a same-named entry from ``attrs=`` or an extra keyword argument.

.. warning::

   ``value`` is user-supplied input.
   On a bound form it carries what the visitor posted, so a component template must let Django auto-escape it.
   Rendering it through ``{{ value|safe }}`` or inside ``{% autoescape off %}`` turns the posted value into HTML, and the widget then wraps the whole render in a ``SafeString``, which produces a stored or reflected cross-site scripting vector.
   A text control binds ``value`` plainly, as ``value="{{ value }}"``.

   The ``attrs`` props and the extra keyword arguments are developer-supplied, not request input, so the same caution does not apply to them.

.. code-block:: jinja
   :caption: a minimal input component

   <input
     name="{{ name }}"
     {% if id %}id="{{ id }}"{% endif %}
     {% if value is not None %}value="{{ value }}"{% endif %}
     {% if placeholder %}placeholder="{{ placeholder }}"{% endif %}
     {% if required %}required{% endif %}
     class="flex h-10 w-full rounded-md border px-3 py-2 text-sm"
   />

.. _topics-forms-field-components-choices:

Choice fields
-------------

A choice widget hands the component the options of the field as ``options``.
The options come from the form instance that renders, so ``choices`` or a ``queryset`` narrowed in ``__init__`` reaches the component, see :doc:`plain-forms`.

.. code-block:: python
   :caption: billing/forms.py, a radio group and a checkbox group

   from next.forms import (
       ChoiceField,
       ComponentCheckboxSelectMultiple,
       ComponentRadioSelect,
       Form,
       MultipleChoiceField,
   )

   class SubscribeForm(Form):
       plan = ChoiceField(
           choices=[("free", "Free"), ("pro", "Pro")],
           widget=ComponentRadioSelect("segmented"),
       )
       channels = MultipleChoiceField(
           choices=[("email", "Email"), ("sms", "SMS")],
           widget=ComponentCheckboxSelectMultiple("segmented"),
           required=False,
       )

.. code-block:: jinja
   :caption: segmented/component.djx, one component for both groups

   <div class="inline-flex rounded-md border">
     {% for option in options %}
       <label>
         <input class="peer sr-only" type="{{ option.type }}" name="{{ name }}" value="{{ option.value }}"{{ option.attrs_html }}>
         <span class="px-3 py-1 peer-checked:bg-primary">{{ option.label }}</span>
       </label>
     {% endfor %}
   </div>

Iterating ``options`` yields every option in order, whatever group holds it, and ``options|length`` counts them.
An index such as ``options.0``, the ``first`` and ``slice`` filters, and a ``reversed`` loop work as on a list.
Each option carries the attributes below.

.. list-table::
   :header-rows: 1
   :widths: 20 80

   * - Attribute
     - Content
   * - ``value``
     - The submitted value as a string, so a template never localizes a number in it.
   * - ``label``
     - The label the field declares, with its type kept.
   * - ``selected``
     - Whether the option is chosen.
       A single choice marks at most one option.
   * - ``disabled``
     - Whether the attributes of the option disable it.
   * - ``id``
     - The ``id`` of the option in a radio or checkbox group, such as ``id_plan_0``, and an empty string in a ``<select>``.
   * - ``type``
     - ``"radio"``, ``"checkbox"``, or ``"select"``.
   * - ``attrs``
     - The HTML attributes of the option as a dict, the ``checked`` or ``selected`` one included.
   * - ``attrs_html``
     - The same attributes as escaped HTML with a leading space.

``options.groups`` holds the same options in the groups the field declares, each group with a ``label`` and its own ``options``.
An option outside any group sits alone in a group whose ``label`` is ``None``.

.. code-block:: jinja
   :caption: select/component.djx, a select with groups

   <select
     name="{{ name }}"
     {% if id %}id="{{ id }}"{% endif %}
     {% if multiple %}multiple{% endif %}
     {% if required %}required{% endif %}
     {% if disabled %}disabled{% endif %}
     {% if aria_invalid %}aria-invalid="{{ aria_invalid }}"{% endif %}
     {% if aria_describedby %}aria-describedby="{{ aria_describedby }}"{% endif %}
   >
     {% for group in options.groups %}
       {% if group.label %}<optgroup label="{{ group.label }}">{% endif %}
       {% for option in group.options %}
         <option value="{{ option.value }}"{{ option.attrs_html }}>{{ option.label }}</option>
       {% endfor %}
       {% if group.label %}</optgroup>{% endif %}
     {% endfor %}
   </select>

``ComponentSelectMultiple`` adds ``multiple`` to the attributes, so the same component draws both kinds of ``<select>``.

A submitted value outside the options stays in ``value``, no option is selected, and the message of the field arrives in ``errors``.

.. warning::

   A template prints either ``option.attrs_html`` or the ``id``, ``checked``, and other attributes by hand.
   Both together write the same attribute twice on one element.

Select or radio group
~~~~~~~~~~~~~~~~~~~~~

The widget never reads the markup of the component, so its class names the element the component draws.
A component with one control, a combobox included, takes ``ComponentSelect``.
A component with one ``<input>`` per option takes ``ComponentRadioSelect``.

.. list-table::
   :header-rows: 1
   :widths: 24 38 38

   * - Aspect
     - ``ComponentSelect``
     - ``ComponentRadioSelect``
   * - Label
     - A ``<label>`` whose ``for`` names the ``id`` of the control.
     - A ``<fieldset>`` with a ``<legend>``, since ``use_fieldset`` is true and the label has no ``for``.
   * - ``required`` on a required field
     - Set only when the first option is empty, because HTML asks for such an option there.
     - Set on every option.
   * - ``disabled`` and ``aria-invalid``
     - Read from the top level and printed on the ``<select>``.
     - Part of ``attrs`` of every option.
   * - Empty option of a ``ModelChoiceField``
     - Present, unless ``empty_label`` is ``None`` or a required field has an ``initial``.
     - Absent, unless the field sets ``blank=True``, which brings the rule of ``ComponentSelect`` back.

``ComponentSelectMultiple`` and ``ComponentCheckboxSelectMultiple`` differ the same way in the label and in the place of the attributes.
A checkbox group never gets ``required``, because the browser would then demand every box.

A model field with ``choices`` adds an empty option for either widget when the field is ``blank`` or has no default.

The page draws the label, so a radio or checkbox group needs a ``<fieldset>`` around the field.

.. code-block:: jinja
   :caption: billing/pages/subscribe/template.djx, a group with an accessible name

   {% form "subscribe_form" %}
     <fieldset>
       {{ form.plan.legend_tag }}
       {{ form.plan }}
     </fieldset>
     <button type="submit">Subscribe</button>
   {% endform %}

Django leaves ``aria-describedby`` off the options of such a group, so a page that draws a help text names it on the ``<fieldset>``.

Attributes of one option
~~~~~~~~~~~~~~~~~~~~~~~~

A subclass adds attributes to an option through ``create_option``, the hook a Django choice widget calls for each option.
Its ``value`` is the value before the conversion to a string.
For a ``ModelChoiceField`` it is a ``ModelChoiceIteratorValue``, whose ``instance`` is the row behind the option.

.. code-block:: python
   :caption: billing/forms.py, a price on every plan

   from billing.models import Plan

   from next.forms import ComponentRadioSelect, Form, ModelChoiceField

   class PlanRadioSelect(ComponentRadioSelect):
       def create_option(self, name, value, label, selected, index, subindex=None, attrs=None):
           option = super().create_option(name, value, label, selected, index, subindex, attrs)
           if value:
               option["attrs"]["data-price"] = value.instance.price
               if value.instance.sold_out:
                   option["attrs"]["disabled"] = True
           return option

   class UpgradeForm(Form):
       plan = ModelChoiceField(Plan.objects.all(), widget=PlanRadioSelect("segmented"))

An empty option has no row, which is what the ``if value`` test covers.
``option.attrs_html`` prints the added attributes escaped, and a template that writes its own markup reads them from ``option.attrs``.
``disabled`` binds the browser alone, so a value the server must refuse leaves the ``queryset`` or fails in a ``clean`` method.
The label and the attributes of an option are data, so a ``{{ ... }}`` in them prints as written.

When a queryset is read
~~~~~~~~~~~~~~~~~~~~~~~

The options of a ``ModelChoiceField`` or a ``ModelMultipleChoiceField`` come from a lazy iterator over the queryset.
The widget builds ``options`` when the template first reads them and keeps the result for that render.

- A template that reads ``options``, ``options.groups``, or both runs one query.
- A template that reads neither runs no query, so a combobox that searches on the server takes ``ComponentSelect`` over a large table.
- A ``{{ ... }}`` string in ``attrs`` that reads ``options`` runs a query of its own.
- Every further render of the field runs a query of its own.

A test such as ``{% if options %}`` reads the options as well.
A callable in ``choices=`` of a ``ChoiceField`` runs at the same moment, and ``ComponentSelect`` also calls it to decide on ``required``.

.. _topics-forms-field-components-booleans:

Boolean fields
--------------

``ComponentCheckboxInput`` passes the state of the box as a boolean ``value``.

.. code-block:: python
   :caption: account/forms.py, a boolean field drawn as a switch

   from next.forms import BooleanField, ComponentCheckboxInput, Form

   class NotificationsForm(Form):
       notify = BooleanField(required=False, widget=ComponentCheckboxInput("switch"))

.. code-block:: jinja
   :caption: switch/component.djx

   <input
     type="checkbox"
     role="switch"
     name="{{ name }}"
     {% if id %}id="{{ id }}"{% endif %}
     {% if value %}checked{% endif %}
     {% if required %}required{% endif %}
     {% if disabled %}disabled{% endif %}
     {% if aria_invalid %}aria-invalid="{{ aria_invalid }}"{% endif %}
     {% if aria_describedby %}aria-describedby="{{ aria_describedby }}"{% endif %}
   >

.. warning::

   A switch template never prints ``value`` as an attribute.
   A ticked box with ``value="False"`` submits the string ``False``, which the widget reads as an unticked box.

A browser leaves an unticked box out of the submission, and the widget reads the missing name as ``False``.
A ``ModelForm`` therefore stores ``False`` for an unticked box even when the model field defaults to ``True``.

A boolean drawn as a choice
~~~~~~~~~~~~~~~~~~~~~~~~~~~

A boolean field declares no options, so a choice widget takes them through ``choices=``.

.. code-block:: python
   :caption: catalog/forms.py, boolean fields drawn as radio groups

   from next.forms import BooleanField, ComponentRadioSelect, Form, NullBooleanField

   class ProductFilterForm(Form):
       in_stock = NullBooleanField(
           widget=ComponentRadioSelect(
               "segmented",
               choices=[("", "Any"), (True, "Yes"), (False, "No")],
           ),
       )
       compact = BooleanField(
           required=False,
           initial=False,
           widget=ComponentRadioSelect(
               "segmented",
               choices=[(True, "Compact"), (False, "Full")],
           ),
       )

The ``BooleanField`` needs ``required=False``, because a required one rejects ``False``.
``value`` is then the string of the chosen option, as on any choice widget, so the template reads ``option.selected`` instead of testing ``value``.
``ComponentCheckboxInput`` does not fit a ``NullBooleanField``, since the first save would turn an unknown value into ``False``.

A field that has options of its own, such as a ``ChoiceField``, replaces the ``choices=`` of its widget.
On a plain ``ComponentWidget`` the ``choices`` keyword is a component prop like any other.

Scope and registration
----------------------

A ``ComponentWidget`` resolves its component the same way the ``{% component %}`` tag does, walking outward from the page's location.
The named component must be visible at the page's scope or at a level above it, such as a shared root.
See :ref:`topics-components` for the scope rules and :ref:`components-folder-discovery` for how the backend finds a component.
The anchor of that walk is the template of the page that rendered the form, and a nested tag inside the component resolves from the same anchor.

The recommended home for a reusable field component is a shared components root, the directory configured under ``DIRS`` in ``NEXT_FRAMEWORK["COMPONENT_BACKENDS"]``.
Components in a ``DIRS`` root are visible from every template, so one ``input`` component serves every form in the project.
The directory name is up to the project, conventionally something like ``_shared/_components``.
A page-local component placed in the page's own component folder also works when the field is only used on that one page.

.. code-block:: python
   :caption: config/settings.py, the added keys

   NEXT_FRAMEWORK = {
       "COMPONENT_BACKENDS": [
           {
               "BACKEND": "next.components.FileComponentsBackend",
               "DIRS": [str(BASE_DIR / "_shared" / "_components")],
               "COMPONENTS_DIR": "_components",
           }
       ]
   }

A reference that fails to resolve at render time raises ``next.forms.UnregisteredComponentError``, a ``LookupError`` subclass whose message names the search anchor and the closest visible component names.
The :checkcode:`next.forms.W002` system check reports such a reference before that, see `What the system checks read`_.

.. _topics-forms-field-components-composition:

Composition inside a field component
------------------------------------

The template of a field component calls ``{% component %}`` like any other component template.
The nested reference resolves from the page anchor the widget searched from, so a component the page can see is a component the field component can see.
See :ref:`topics-components` for the scope rules and :ref:`components-folder-discovery` for how the backend finds the nested name.

The co-located assets of a nested component land in the document of the page that rendered the form, because the widget hands the component runtime the collector of that page.
A file the page already carries is registered once, see :doc:`/content/topics/assets/deduplication` for the dedup rules.

A ``@component.context(serialize=True)`` value inside a nested component reaches the js context of the page, the same payload a nested component publishes under a plain page render.
The value is serialised as it is collected, so it has to be JSON-serialisable or carry a serializer of its own, and one collector serves the page, so two fields rendering the same component publish one entry under the merge policy of the collector rather than one entry each.
See :ref:`topics-assets-js-context` for how that payload reaches the browser.

A page-scoped ``{% form %}`` or ``{% action_url %}`` inside a field component finds its page, because the frame carries the path of the page module beside the template path.
It carries a second anchor as well, the one the ``{% form %}`` tag resolved for its own action, so an action registered on the ``component.py`` that holds the form is reachable from inside the field component too.
A lookup tries the ``component.py`` of the component being rendered, then that form anchor, and then the page.
See :doc:`templates` for the tags that read those anchors.

The body of a field component inherits the widget scope the way a component nested in a page inherits the page scope, so ``name``, ``value``, ``errors``, ``options`` of a choice widget, and every extra keyword of the widget are ambient names inside a component it nests.
A ``@component.context`` parameter of that nested component sharing one of those names is filled from the field state unless the call site passes a prop under the same name.

Before and after
----------------

Without ``ComponentWidget``, a form file carries a per-file ``INPUT_CLASS`` string and wraps it in Django widgets.
Every form that wants the same look copies the constant.

.. code-block:: python
   :caption: wiki/forms.py, before, the class string lives in the form file

   from django import forms as django_forms

   from next.forms import Form

   INPUT_CLASS = (
       "w-full rounded-md border border-slate-300 bg-white px-3 py-2 text-sm "
       "focus:outline-none focus:ring-2 focus:ring-indigo-400"
   )

   class ArticleCreateForm(Form):
       slug = django_forms.SlugField(
           widget=django_forms.TextInput(attrs={"class": INPUT_CLASS}),
       )
       title = django_forms.CharField(
           widget=django_forms.TextInput(attrs={"class": INPUT_CLASS}),
       )

.. code-block:: python
   :caption: wiki/forms.py, after, the field names the shared component

   from next.forms import CharField, ComponentWidget, Form

   class ArticleCreateForm(Form):
       slug = CharField(widget=ComponentWidget("input", placeholder="wiki-slug"))
       title = CharField(widget=ComponentWidget("input", placeholder="Title"))

.. _topics-forms-field-components-files:

File fields
-----------

A :class:`~django.forms.FileField` or :class:`~django.forms.ImageField` takes ``ComponentFileInput``, a ``ComponentWidget`` that mixes in Django's :class:`~django.forms.FileInput`.
The widget therefore binds like the stock file control, reading its value from the uploaded files instead of the posted data and reporting the field as omitted only when no upload arrived under its name.
An :class:`~django.forms.ImageField` adds its ``accept="image/*"`` attribute as usual, and a subclass that sets ``allow_multiple_selected`` collects every upload under the name.
It sets ``needs_multipart_form``, so the ``{% form %}`` tag emits ``enctype="multipart/form-data"`` on its own.

.. code-block:: python
   :caption: a file field rendered through a component

   from next.forms import CharField, ComponentFileInput, ComponentWidget, FileField, Form

   class AttachmentForm(Form):
       title = CharField(widget=ComponentWidget("input", placeholder="Title"))
       file = FileField(widget=ComponentFileInput("file-input"))

The component receives the same context as with ``ComponentWidget``.
``value`` is the stored file when there is one, an object with a ``url`` such as the :class:`~django.db.models.fields.files.FieldFile` of a model instance, and ``None`` otherwise.
An in-flight upload never reaches the component, because a browser never lets a server re-populate a file control, so a re-render after a failed submit still shows the stored file.
The ``required`` attribute is dropped once a file is stored, so editing an instance does not force a fresh upload.

.. code-block:: jinja
   :caption: a minimal file input component

   <input
     type="file"
     name="{{ name }}"
     {% if id %}id="{{ id }}"{% endif %}
     {% if required %}required{% endif %}
   />
   {% if value %}
     <a href="{{ value.url }}">{{ value.name }}</a>
   {% endif %}

Clearing a stored file is out of scope.
The checkbox that :class:`~django.forms.ClearableFileInput` adds has no counterpart here, so a field that needs it keeps the stock widget.

.. _topics-forms-field-components-checks:

What the system checks read
---------------------------

:checkcode:`next.forms.W002` warns about a widget that names a component nothing registered.
:checkcode:`next.forms.W003` warns about a widget that does not bind the kind of value its field takes, by the pairs under `Picking the widget`_.
Both name the form and the field.

Both checks read the same forms.

- The form class of every registered action.
- Every step a registered wizard lists in ``Meta.steps``.
- Every form with ``Meta.abstract = True``.

:checkcode:`next.forms.W002` searches from the page for an action of a ``page.py`` and for the steps of its wizard.
A shared action, a form of a ``component.py``, and an abstract form may render on any page, so for them the check warns only when no component of that name is registered anywhere.
It is a warning rather than an error because the component may come from an app imported later in the boot sequence.

A plain ``ComponentWidget`` binds the one value of a choice field and hands the component no ``options``, so :checkcode:`next.forms.W003` accepts it there.
A widget that defines its own ``value_from_datadict`` decides how the value binds, so the check leaves it alone.
Neither check reads the options of a field, so neither runs a query of a ``queryset`` nor calls a function in ``choices=``.

The checks cannot see the cases below, and a mismatch there surfaces when the form renders or validates.

- A step that only an overridden ``get_steps`` returns.
- A form that a ``form_class`` factory builds.
- The member form of a formset class, unless that form is an action or abstract itself.
- A field or a widget replaced in ``__init__``.
- A plain Django form that only a view of the project uses.
- A form in a module nothing imports.

When not to use it
------------------

Reach for a plain Django widget when it is simpler.
A hidden field, a checkbox, or a select with no custom styling needs no component, and a stock widget keeps the form shorter.

A component widget renders one component and does not support :class:`~django.forms.MultiWidget` composition.
A :class:`~django.forms.MultiValueField` such as a split date and time splits its value over several controls, so it stays on a Django ``MultiWidget``.

The widget renders through next.dj's component runtime and bypasses Django's form renderer, so the project's ``FORM_RENDERER`` theming does not apply, and widget introspection through ``subwidgets`` or a ``BoundWidget`` does not reflect the rendered output.
This is the intended contract, since the component is itself the rendering and theming layer.

See also
--------

.. seealso::

   :ref:`topics-components` for component scope and visibility.
   :doc:`templates` for the ``{% form %}`` tag that renders the field.
   :doc:`modelforms` for the ``Meta.widgets`` mapping on a ModelForm.
   :doc:`/content/ref/forms` for the public forms API.
   :doc:`Django widgets <django:ref/forms/widgets>` for the underlying widget contract.
