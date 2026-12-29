.. _security-di-and-untrusted-input:

DI and untrusted input
======================

The dependency resolver injects values from URL parameters, query strings, form bodies, and named providers.

.. contents::
   :local:
   :depth: 2

Untrusted by default
--------------------

Every value the resolver injects starts as untrusted input.
The rules below apply.

Validate before use.
   Run captured parameters through Django form validation, custom validators, or explicit type checks.

Whitelist not blacklist.
   Decide what a value can be, reject everything else.
   A directory named with the typed segment form such as ``[int:id]`` rejects non integer captures with ``404``.

Never interpolate into queries.
   Use the :doc:`ORM <django:topics/db/queries>` and parameter substitution.
   :doc:`Raw SQL <django:topics/db/sql>` needs ``cursor.execute(sql, params)``.

URL parameters
--------------

``DUrl[T]`` coerces the captured value to ``T`` for ``int``, ``float``, ``bool``, ``UUID``, ``Decimal``, ``date``, ``datetime``, an ``Enum`` by member value, and a ``Literal`` of ``str``, ``int`` or ``bool`` values.
A value the type cannot read, one outside the ``Enum`` or the ``Literal`` included, answers ``400`` before the callable runs, so the callable never receives a ``str`` where the annotation names an ``int``.
Use a directory named with the typed segment form such as ``[int:id]`` or ``[uuid:id]`` to reject a malformed capture with ``404`` before the page module runs.

``DUrl[str]`` accepts any non slash value.
Always validate the string before passing it into ORM lookups or external services.

.. code-block:: python
   :caption: notes/pages/notes/[slug]/page.py

   from django.shortcuts import get_object_or_404
   from notes.models import Note

   from next import context
   from next.urls import DUrl

   @context("note")
   def note(slug: DUrl[str]) -> Note:
       return get_object_or_404(Note, slug=slug, is_public=True)

The ``is_public`` filter prevents an attacker from reading a private note by guessing the slug.

The same scoping rule applies to the ModelForm ``Meta.instance_from_url`` key.
Its default ``get_initial`` reads through ``visible_to(scope)``, so a row the scope cannot see answers 404, see :ref:`topics-di-dobject`.
Without a ``visible_to`` on the default manager or a registered ``scope`` it raises rather than look the row up unscoped, and :checkcode:`next.forms.E026` reports the form.
A row addressed by its primary key also loads scoped through ``DObject`` in ``get_form_kwargs``.
See :doc:`/content/topics/forms/modelforms` for the full pattern.

URL kwargs on a POST
--------------------

A form POST targets the dispatch endpoint, not the page URL, so the page's captured kwargs are not in the request path.
The dispatcher recovers them by resolving the hidden ``_next_form_origin`` field against the URLconf, which runs the real URL converters and feeds the typed kwargs into ``get_initial`` and into DI-resolved ``on_valid`` parameters exactly like a live URL capture.

The origin field is user-controlled.
A client can replace it with the path of any other routed page before posting, so the recovered kwargs carry the same trust level as the path itself, not the higher trust of a server-set value.
They are why ``instance_from_url`` always reads through ``visible_to(scope)``, because the value that selects the row to edit travels in the request body.
The posted origin cannot loosen access, since the rule of the page it names joins the rule of the page tree that declares the action, see :doc:`actions`.

Validate or scope every lookup that reads a URL kwarg, whether the value arrived in the live path or through the posted origin.

Query strings
-------------

``DQuery[T]`` coerces the value to ``T`` for the same scalar set as ``DUrl``, and reads the key that matches the parameter name.
A value the type cannot read answers ``400`` in the same way, so a value that reaches the callable is of the annotated type.
``?page=abc`` and ``?page=1.5`` both answer ``400`` for a ``DQuery[int]`` parameter, and an empty ``?page=`` reads as an absent key.
``DQuery[str]`` returns the raw string, and ``DQuery[list[T]]`` coerces each value on its own, so one unreadable entry refuses the whole request.

The parameter default covers the absent key and the empty value of a type other than ``str``, never a malformed value.
A missing parameter with no default arrives as ``None`` for the scalar forms and as an empty list for ``DQuery[list[T]]``.
Bound the injected value before computing with it, because its type says nothing of its range.

.. code-block:: python
   :caption: notes/pages/page.py

   from next import context
   from next.urls import DQuery

   @context("page")
   def page_number(page: DQuery[int] = 1) -> int:
       return max(1, min(page, 1000))

The clamp keeps the page number in a range that prevents denial of service through huge offsets.

Form bodies
-----------

Form actions validate through Django form ``clean`` methods.
``form.is_valid()`` runs every validator before the handler sees the data.

The rules below apply.

Do not bypass validation.
   Always read ``form.cleaned_data`` inside the handler, never ``request.POST``.

Whitelist fields.
   Use ``Meta.fields`` to declare every editable field.
   Avoid ``Meta.exclude`` because new fields default to editable.

The ``cleaned_data`` rule covers the form fields, not the extra parameters DI injects into ``on_valid``.
A ``DUrl`` parameter or a URL kwarg argument on ``on_valid`` originates from the same untrusted path and posted origin described above, so validate or scope it the same way before using it in a lookup.

Custom validators
-----------------

Add a custom validator when the type alone is not enough.

.. code-block:: python
   :caption: notes/validators.py

   from django.core.exceptions import ValidationError

   def positive_only(value: int) -> None:
       if value <= 0:
           raise ValidationError("Value must be positive.")

Apply the validator on the form field or on a custom DI provider.

Custom providers
----------------

A custom provider that reads from external state (database, cache, HTTP) must validate inputs before the lookup.
The ``url_kwargs`` dict and ``request.GET`` are both untrusted.

.. code-block:: python
   :caption: notes/slugs.py

   import inspect
   import re
   from typing import get_args, get_origin

   from django.http import Http404

   from next.deps import (
       DDependencyBase,
       RegisteredParameterProvider,
       ResolutionContext,
       current_resolver,
   )

   class DBySlug[T](DDependencyBase[T]):
       __slots__ = ()

   class SlugRowProvider(RegisteredParameterProvider):
       def can_handle(self, param: inspect.Parameter, _context: ResolutionContext) -> bool:
           return get_origin(param.annotation) is DBySlug

       def resolve(self, param: inspect.Parameter, context: ResolutionContext) -> object:
           slug = context.url_kwargs.get("slug")
           if slug is None or not re.fullmatch(r"[a-zA-Z0-9-]{1,50}", str(slug)):
               raise Http404
           scope = current_resolver().resolve_callable_dependency(
               "scope", context, param=param
           )
           (model_cls,) = get_args(param.annotation)
           try:
               return model_cls._default_manager.visible_to(scope).get(slug=slug)
           except model_cls.DoesNotExist:
               raise Http404 from None

A parameter annotated ``DBySlug[Link]`` receives the ``Link`` row the URL names, read through ``visible_to`` with the project ``scope`` the way ``DObject`` reads it, so a row of another user or tenant answers the same 404 as a missing one.
A provider that loads rows without the scope hands any visitor every row whose slug they guess, see :ref:`topics-di-dobject`.
A URL that captures no ``slug`` answers 404 as well, because the URL a form action names as its origin is client input.

The explicit length and character check make the validation visible to readers and to security audits.
The resolver does not wrap or swallow provider exceptions, so ``Http404`` raised here propagates unchanged through to Django's view layer.

Redirects
---------

Validate destination URLs before passing them to ``HttpResponseRedirect``.
A routing check answers the wrong question.
:func:`django.urls.resolve` reports whether a string matches a route in the URLconf, not whether the destination stays on this site.
A project with a wildcard page at the root, where a directory named ``[[args]]`` expands to ``<path:args>``, routes almost any string, including ``//evil.com``, so the routing check passes and the redirect still leaves the site.
Browsers read a leading double slash as a protocol relative URL and treat ``//evil.com`` as ``https://evil.com``, which makes that form the one most likely to slip through a path oriented check.

Django ships ``url_has_allowed_host_and_scheme`` in ``django.utils.http`` for this task.

A ``DQuery`` marker reads ``request.GET``, which is empty on the POST that ``{% form %}`` sends to the dispatch endpoint rather than to the page URL, the same rule :doc:`/content/faq/usage` states for reconstructing a redirect's query string from ``cleaned_data``.
The access rule and the guard steps of the origin page, and every render of that page after the action, read the origin's query string, because each runs on a GET visit of the origin URL, see :doc:`/content/topics/pages`.
That query string is client input like the rest of the posted origin.
The handler and the form hooks run on the live POST, so they see an empty ``request.GET``.
A login page needs the destination to survive that hop, so forward it as a hidden form field populated from the page's own query string, or read it from the origin page's query string through the already-resolved origin ``next.forms.form_origin`` returns, instead of relying on ``DQuery`` directly.
The field below is the hidden-field form, rendered by the login page as ``{{ form.next_url }}`` with its initial value read from ``request.GET.get("next", "/")``.

.. code-block:: python
   :caption: notes/actions.py

   from django.http import HttpRequest, HttpResponseRedirect
   from django.utils.http import url_has_allowed_host_and_scheme

   from next.forms import CharField, Form, HiddenInput

   class LoginForm(Form):
       username = CharField()
       password = CharField()
       next_url = CharField(required=False, widget=HiddenInput)

       def on_valid(self, request: HttpRequest) -> HttpResponseRedirect:
           next_url = self.cleaned_data.get("next_url") or "/"
           if not url_has_allowed_host_and_scheme(
               url=next_url,
               allowed_hosts={request.get_host()},
               require_https=request.is_secure(),
           ):
               next_url = "/"
           return HttpResponseRedirect(next_url)

The helper inspects the host and the scheme of the destination rather than the existence of a route.
It rejects an absolute URL on another host, the protocol relative form ``//evil.com``, the triple slash form, and an empty value.
It also normalises backslashes the way browsers do, so ``\\evil.com`` fails the same check.

The ``allowed_hosts`` argument carries the current host from ``request.get_host()``, which limits an absolute destination to the site that served the form.
The ``require_https`` argument follows ``request.is_secure()``, so a page served over HTTPS refuses to redirect down to plain HTTP.
Django applies the same pair of arguments to the ``next`` parameter of its own login view, see :doc:`django:topics/auth/default` and :doc:`django:ref/utils`.

Logging
-------

Log every dispatched action through ``action_dispatched``.
Log every failed validation through ``form_validation_failed`` and every refusal of the action itself through ``action_refused``.
Log every refused form action through ``form_access_denied`` and every refused boundary token through ``boundary_token_rejected``, see :doc:`/content/ref/signals` for their arguments.
Logs make it possible to spot mass scraping, credential stuffing, and other automated abuse.
A repeat of a form that gets the first answer sends no signal, so ``action_dispatched`` records each run of an action once.
A repeat that is turned away sends ``action_refused`` with the code ``finished`` or ``running``, see :ref:`topics-forms-actions-repeats`.

The number ``form_number(request)`` returns is posted by the client like any other field.
A key built from it for an outside service names the user and the purchase as well, see :ref:`topics-forms-actions-outside-key`.

See also
--------

.. seealso::

   :doc:`/content/topics/dependency-injection` for the markers and providers.
   :doc:`/content/topics/forms/validation-rerender` for the validation flow.
   :doc:`overview` for the broader security picture.
