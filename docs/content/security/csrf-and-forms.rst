.. _security-csrf-and-forms:

CSRF and forms
==============

CSRF protection runs through the next.dj dispatch path, and a form that bypasses the standard ``{% form %}`` tag takes the token on its own.

.. contents::
   :local:
   :depth: 2

Standard path
-------------

The ``{% form %}`` tag emits a CSRF token automatically on a page no shared cache holds.
A bound page renders ``<input type="hidden" name="csrfmiddlewaretoken" value="...">`` inside the form element.

The dispatch view at ``/_next/form/<uid>/`` is wrapped in :func:`~django.views.decorators.csrf.csrf_protect`, so the token is checked on every POST even in a project whose ``MIDDLEWARE`` drops :doc:`CsrfViewMiddleware <django:ref/csrf>`.
Behind the middleware the token is checked once.
A missing or stale token returns HTTP 403.
``manage.py check`` reports a form action route that no CSRF check guards, such as one a custom backend serves, as :checkcode:`next.forms.E030`.

The tag also depends on ``request`` existing in the template context so Django can render the CSRF field.
If ``manage.py check`` reports a missing ``request`` context processor, add ``django.template.context_processors.request`` to the ``OPTIONS.context_processors`` list of the Django ``TEMPLATES`` entry.
An equivalent processor that supplies ``request`` works as well, so layouts receive ``request``.

Token delivery
--------------

A token in the HTML sets the CSRF cookie and ``Vary: Cookie``, which keeps a CDN from caching the page, and a token baked into a cached copy goes stale.
``NEXT_FRAMEWORK["CSRF_DELIVERY"]`` decides where a rendered page puts it, and its default ``"auto"`` defers the token on a page whose ``cache`` lets a shared cache keep it, see :doc:`/content/ref/settings` for the modes.
On a private page ``"auto"`` embeds the token only once the render read one, so a page with a ``{% form %}`` carries it in the form and in ``$csrf``, and a page without one hands the runtime the endpoint and sets no cookie.
A streamed page mints the token with its shell, since a form in a deferred boundary renders after the headers leave.
``manage.py check`` warns with :checkcode:`next.forms.W010` when ``CSRF_DELIVERY`` is ``"eager"`` and a page a CDN may hold renders a ``{% form %}`` or the runtime, since every such response sets the cookie and turns private.

A deferred page renders ``{% form %}`` without the hidden field and hands the runtime ``{"header": ..., "url": "/_next/csrf/"}`` in place of the token.
The runtime fetches ``/_next/csrf/`` once, on the first focus or press inside a form and before the first unsafe request at the latest, and sends the token in the CSRF header, which Django reads when the form field is absent.
A fetch that fails keeps the mutation from leaving and raises a ``partial:error`` of kind ``csrf``.
A browser without JavaScript posts no token and gets 403, which :checkcode:`next.forms.W011` reports for a shared page that renders a form, unless its action declares ``requires_runtime``, see :ref:`topics-forms-actions-requires-runtime`.

.. _security-csrf-and-forms-token-endpoint:

The token endpoint
------------------

``/_next/csrf/`` requires ``X-Next-Request: 1``, a custom header no cross-site form can send and a cross-site ``fetch`` cannot send without a CORS preflight the endpoint never grants.
:doc:`/content/ref/csrf` lists its answers and response headers.
A project that loosens CORS for the site keeps the endpoint out of it, since a CORS policy that admits another origin with credentials hands that origin a token.

Origin validation
-----------------

The framework adds a second hidden field named ``_next_form_origin``.
The ``{% form %}`` tag sets it to the URL the form was rendered under with its query string, so the HTML never exposes the server filesystem layout.
The dispatcher resolves the field on every POST, to recover the origin page's URL kwargs for dependency injection and to ask the page it names whether it authorizes the submission.
The checks below therefore run on every POST, and the access rule, the guard steps, and the ``DObject`` rows of a resolved origin page, or of the intercepting page that serves the POST over it, gate every action posted from it, see :doc:`/content/topics/pages`.
A value that is missing or fails the checks yields no origin match, and the dispatcher answers HTTP 400 before any access check, guard, or handler runs.

The value passes the same-site test only when all of the following hold.

- The posted value is a string of at most 16384 characters, counted before the strip, so an oversized value is refused without a scan.
- Its surrounding whitespace is stripped before any other test runs.
- It starts with a single ``/`` followed by neither a second slash nor a backslash, so ``//evil.example`` and ``/\evil.example`` are refused as protocol-relative.
  The rule is path-only and reads no host or scheme, so even an absolute URL naming this host is refused.
- It contains no tab, no line feed, and no carriage return, because a browser drops those three code points before it resolves a URL and a value the check read as same-site would become a jump off site.

The value must then resolve against the URLconf through :func:`django.urls.resolve`, its path decoded the way Django builds ``request.path`` and refused again when decoding turns it protocol-relative.
A re-render further needs the resolved view to carry the ``next_page_path`` attribute the file router sets on every routed page, and answers HTTP 400 without it.
The client therefore never names a file, and a re-render can target only pages that are already reachable through the routing table.

On the success path the same field feeds ``redirect_back``, unless the POST carries ``X-Next-Origin``, which the client runtime sends from inside a layer to name its host and the server reads on any POST.
The header passes the same path rules as the field and decides only the redirect target, never the access of the origin, so a forged header sends the user only to a path of the site whose GET is admitted on its own terms.
``redirect_back`` redirects to its ``fallback``, ``/`` by default, for a path longer than Django allows in a redirect ``Location``.
Handlers can call ``redirect_back`` from ``next.forms`` to redirect back to the page the user stands on, see :doc:`/content/ref/forms`.

Manual forms
------------

The ``{% form %}`` tag is the supported way to render a form.
It builds the dispatch URL, injects the CSRF token, and emits the hidden ``_next_form_origin`` field.
A hand crafted ``<form>`` element bypasses these guarantees, so prefer the tag.

When a hand crafted form is unavoidable, render the tag once and copy the generated markup, or keep the form inside a ``{% form %}`` block and add only the extra fields the form needs.

A fully manual form sets ``_next_form_origin`` to the URL the page was rendered under with its query string, which ``{{ request.get_full_path }}`` produces, the same value the tag emits.
A form rendered by a hand-written view outside the file router additionally needs the ``next_page_path`` attribute on that view before the error re-render works, see :ref:`topics-forms-templates-handwritten-views`.

GET forms
---------

GET forms do not need CSRF protection.
Use a plain ``<form method="get">`` for search inputs and filtering panels.

.. code-block:: jinja
   :caption: search form

   <form method="get" action="{% url 'next:page_search' %}">
     <input type="text" name="q" value="{{ query }}">
     <button type="submit">Search</button>
   </form>

Use ``DQuery[str]`` in the page context to read the value.

.. note::

   The dispatch endpoint accepts only POST.
   A GET to ``/_next/form/<uid>/`` returns HTTP 405 for a registered action and HTTP 404 for an unknown one, with no CSRF check on the GET.
   The two status codes let the action surface be probed without a token.
   This is intended.
   The 405 reveals only that a uid is registered, no handler runs on a GET, and an action uid carries no secret.

AJAX submissions
----------------

JavaScript that posts to the dispatch URL must supply the CSRF token, in the ``X-CSRFToken`` header or the ``csrfmiddlewaretoken`` body field, and the ``_next_form_origin`` value in the request body.
A request without the origin answers HTTP 400 whatever the action declares.
Hand-written code takes the standard Django approach and reads the token from the cookie or from a meta tag.
The bundled client runtime needs neither, because it takes its token from the ``$csrf`` init payload the page emits, or fetches it from the endpoint the payload names, and never touches the cookie.

The simplest way to obtain the origin is to read the hidden ``_next_form_origin`` field that the rendered ``{% form %}`` tag already emits.

.. code-block:: javascript
   :caption: fetch wrapper

   const cookie = document.cookie
     .split("; ")
     .find((row) => row.startsWith("csrftoken="));
   const token = cookie ? cookie.split("=")[1] : "";

   const formElement = document.querySelector("form");
   const origin = formElement.elements._next_form_origin.value;

   fetch(formElement.action, {
     method: "POST",
     headers: {"X-CSRFToken": token},
     body: new URLSearchParams({
       _next_form_origin: origin,
       title: "From JS",
     }),
   });

This works because every ``{% form %}`` block emits the ``_next_form_origin`` hidden field.
The wrapper names its fields one by one and leaves ``_next_form_number`` out, so each call runs the action.
A script that posts all the fields of a form, as with ``new FormData(formElement)``, sends the number too, and the action then runs once until the form is rendered again, see :ref:`topics-forms-actions-repeats`.

To post without a rendered form, use ``window.location.pathname + window.location.search``.
The origin is the path of the current page, so no server-published value is needed.
The query string rides along with it, so a redirect back to the origin returns to the same filters and the same page of a listing rather than to its unfiltered first page.

Wizard steps
------------

A wizard step POST needs the origin field like every other action POST.
The current step and the next-step redirect both derive from the origin path, so a wizard relies on it beyond the error re-render.

The ``{% form %}`` tag emits the field on every render, so a tag-rendered wizard needs nothing extra.
A hand-crafted wizard POST or an AJAX wizard submission must include the ``_next_form_origin`` field with the current page path.

The tag also writes ``_next_form_pass`` on a wizard step, which lets the server turn away a page whose earlier answers changed since, see :ref:`topics-forms-wizard-passes`.
The field guards the visitor against their own tabs and grants nothing, since the draft is found by the session and never by the field.
A hand-crafted submission copies it from the rendered form, and one without it is accepted and not compared.

Every other form carries ``_next_form_number``, the number that runs its action once, unless its action is ``repeatable`` or its ``target`` opens another window, see :ref:`topics-forms-actions-repeats`.
It replaces neither the CSRF token nor an access check, and a submission without it, or with the empty field of a page a cache may show again, is accepted.

A form whose tag has ``key=`` also carries ``_next_form_key``, which names the copy of a repeated form that shows the typed values and the errors again.
It grants nothing, and a submission without it is accepted.

The opening tag of a ``ModelForm`` bound to a saved instance, or of an inline formset of a saved parent, carries ``data-next-record``, a digest of the model and the primary key keyed with ``SECRET_KEY``.
It shows that two forms edit one record, does not give the primary key away, and grants nothing.
The hidden field ``_next_form_record`` repeats it after the UID of the action, and the answer to that action writes a digest of that shape back into the tag and the field of the form.
The server never picks a record by it.

Cross origin requests
---------------------

Add the public origin to ``CSRF_TRUSTED_ORIGINS`` for cross subdomain or cross origin submissions.

.. code-block:: python
   :caption: config/settings.py, the added keys

   CSRF_TRUSTED_ORIGINS = [
       "https://app.example.com",
       "https://admin.example.com",
   ]

The framework does not relax CSRF policy.
The trusted origins list comes directly from Django.

Cookie settings
---------------

Use these cookie flags in production.

.. code-block:: python
   :caption: config/settings.py, the added keys

   CSRF_COOKIE_SECURE = True
   CSRF_COOKIE_HTTPONLY = True
   CSRF_COOKIE_SAMESITE = "Lax"

``CSRF_COOKIE_HTTPONLY`` keeps the cookie itself out of reach of page scripts, which narrows the ways a token is stolen from the browser, and it does not put the token out of reach of a script on the page.
An eager page renders the token into every ``{% form %}`` and its inline ``Next._init`` payload, and a deferred page lets any same-origin script fetch it from ``/_next/csrf/``, so a script running on the page reaches it whatever the flag says.
The value of the flag is that an attacker who can read cookies through another channel still does not get this one.

A project that leaves unsafe requests to the bundled runtime keeps the flag on with nothing to change, since the runtime never reads the cookie.
The endpoint reads the token through Django, so ``CSRF_USE_SESSIONS`` works as well.
It reads the session on every request, though, which makes every page a CDN may hold private, and ``manage.py check`` warns about it while such pages exist.

.. code-block:: python
   :caption: config/settings.py, when project JavaScript reads the cookie directly

   CSRF_COOKIE_HTTPONLY = False

Set ``CSRF_COOKIE_HTTPONLY`` to false only when project JavaScript reads the token out of the cookie itself, as the fetch wrapper above does.
Reading the hidden input or the init payload instead keeps the flag on, see :doc:`sessions-and-auth`.

Common pitfalls
---------------

Form post without ``_next_form_origin``.
   The dispatcher answers HTTP 400 before any origin or owner admission and before the handler, for every action.
   An anonymous POST to an action whose ``Meta`` guard asks a login meets the login redirect first.
   Always use ``{% form %}`` or include the field manually.

Action endpoint outside the language prefix.
   Under :func:`django.conf.urls.i18n.i18n_patterns` the origin resolves under the language active on the POST, which the prefix of the action URL carries.
   With ``include("next.urls")`` outside ``i18n_patterns`` the action URL has no prefix, so a visitor whose own language differs from the one of the page gets HTTP 400.

Stale token in a cached page.
   A page served from a cache with the token in its HTML posts a token that may no longer match the visitor's cookie.
   Declare the page's ``cache`` so ``CSRF_DELIVERY="auto"`` defers its token, see :doc:`/content/howto/cache-pages-on-a-cdn`.

Token rotation on a partial response.
   A login inside a partial flow rotates the CSRF token, and Django marks the rotation on the request.
   The response shaper reads the mark through ``next.csrf.token_minted`` and places the fresh token in the patch envelope.
   The client runtime then rewrites ``csrfmiddlewaretoken`` in every form on the document, so forms outside the morphed region do not keep a stale token.
   No project code is needed, see :doc:`/content/topics/partial-rendering/how-it-works` for the envelope.

Different origin without ``CSRF_TRUSTED_ORIGINS``.
   The middleware returns 403.
   Add every origin that posts to the project.

See also
--------

.. seealso::

   :doc:`/content/topics/forms/templates` for the form tag.
   :doc:`/content/topics/forms/validation-rerender` for the re-render flow.
   :doc:`overview` for the broader security picture.
