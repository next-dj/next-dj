.. _topics-boundaries-loading:

Loading UI and delivery modes
=============================

A ``loading.djx`` declares a deferred boundary.
The response renders it first and fills the boundary once its job settles, in the same response for a ``stream`` boundary and on a later request for a client-trip one.

.. contents::
   :local:
   :depth: 1

Page boundaries
---------------

A page looks for ``loading.djx`` and ``error.djx`` in its own directory and in every directory above it inside the page tree, the walk ``layout.djx`` follows.
Past the page tree the files follow the layouts, so the ``loading.djx`` and ``error.djx`` beside a ``layout.djx`` that wraps the page from another tree, such as the root of a ``DIRS`` tree around an app's ``pages/``, guard the page too, nearest first.
A ``loading.djx`` stands in for everything below its directory, the inner layouts and the page body, so the layouts above it render in the shell and the loading UI sits where their content goes.

.. code-block:: text

   shop/pages/orders/
       layout.djx        the orders chrome, in the shell
       loading.djx       shown in its slot while the job runs
       error.djx         shown there when the job fails
       [order_id]/
           page.py
           template.djx

The job of the boundary runs the ``@context`` callables of the directories below it and of the page, then renders what the loading UI stood in for.
The callables of the boundary's directory and above run in the shell, and the ``loading.djx`` renders over their context.

Before the first byte only a callable declared ``@context(..., guard=True)`` runs under the ``loading.djx``.
The admission of the page loads the row of each ``DObject`` parameter before that, without running the body of its callable, so a hidden row answers 404 with its own status while the callable stays deferred.
Everything else under the ``loading.djx`` is deferred, and `Honest status under streaming`_ shows what that means for the status code.

``page.defer()`` at the top of the ``page.py`` tunes the job of the page boundary.

.. code-block:: python
   :caption: shop/pages/orders/[order_id]/page.py

   from next import page

   page.defer(timeout="3s", parallel=False)

``timeout`` is a number of seconds or a ``"3s"`` or ``"500ms"`` literal, at most one day, after which the boundary settles as ``timeout``, and it counts from the start of the jobs, once the shell has rendered.
``parallel=False`` keeps the job on the request thread, and the default ``True`` lets it take the pool when no request-lane rule holds, see :doc:`async`.
A value outside its shape raises :exc:`~django.core.exceptions.ImproperlyConfigured`, and a call inside a function raises ``DeclarationOutsideModuleError`` when the module runs.
``manage.py check`` reports a call outside a ``page.py`` as :checkcode:`next.defer.E002` and a call no ``loading.djx`` defers as :checkcode:`next.defer.W016`.

.. _topics-boundaries-loading-status:

Honest status under streaming
-----------------------------

A streamed response sends its status line and headers with the shell, before any deferred job runs.
A deferred callable runs after that and cannot change the status.
Only the work that runs in the shell decides it.
That is why a check that answers 404, 403, or 400 belongs in a ``guard=True`` callable.

.. code-block:: python
   :caption: shop/pages/orders/[order_id]/page.py

   from shop.models import Order

   from next import context
   from next.deps import DObject

   @context("order")
   def order(order_id: DObject[Order]) -> Order:
       return order_id


   @context("history")
   def history(order: Order) -> list[str]:
       return order.slow_history()


   @context("invoice", guard=True)
   def invoice(order: Order) -> str:
       return order.invoice_or_404()

A guard runs in the shell with every callable before it, so its 404, 403, or 400 keeps the status a plain render gives it.
A response the guard returns answers the request in place of the page.
A deferred callable that raises ``Http404``, ``PermissionDenied``, or ``BadRequest`` renders the error UI of the boundary with the matching kind under the ``200`` the stream already sent, see :doc:`errors`.
For a 404 the page also gets ``noindex``, and the framework logs a ``WARNING`` that names ``guard=True``.
A ``SuspiciousOperation`` renders the same error UI and is logged as an ``ERROR`` on the ``django.security`` logger of its class, where Django logs one.

The status is honest whenever the page does not stream, because an inline assembly runs the jobs before the response.
A bot, a ``POST``, and a buffering server get that assembly.
A boundary reload, an action POST, a zone morph, and a wizard step run the guards before they serve anything, the way the shell does.
A status check without ``guard=True`` therefore does not hold on the reload of a client-trip boundary either.
``manage.py check`` reports a deferred callable whose body can raise a status as :checkcode:`next.pages.W033` and a shell that reads a key only the job provides as :checkcode:`next.pages.W028`.

Component boundaries
--------------------

A ``loading.djx`` beside a component makes each call of it a ``stream`` boundary.
``component.defer()`` at the top of the ``component.py`` names another mode and the options of the boundary.

.. code-block:: python
   :caption: shop/components/recommendations/component.py

   from next import component

   component.defer("visible", props=("product_id",), timeout="2s")

.. code-block:: jinja
   :caption: shop/components/recommendations/loading.djx

   <p class="placeholder">Finding related products...</p>

A call site overrides the mode and the timeout with literal options, so one call of a streamed component may load on sight.

.. code-block:: jinja

   {% component "recommendations" product_id=product.pk defer="visible" timeout="2s" %}

The mode comes from the call site first, then from ``component.defer()``, then from the presence of a ``loading.djx``, which means ``stream``.
``defer=`` and ``timeout=`` take literals only.
``reload=`` and ``delay=`` are options of ``{% zone %}``, so a component call that writes either raises ``TemplateSyntaxError`` at parse time.
A component never receives a prop under any of these names.
A ``@component.context`` callable that takes a parameter of one of those names is :checkcode:`next.components.W002`.

``component.defer(mode, *, timeout, props, tag, parallel, tokens, snapshot)`` declares the boundary.
``props`` names the props a reload or a retry renders the component from, and ``component.props(*names)`` declares the same list on its own.
It is the one list of what the token carries to the browser, so nothing reaches the client by a parameter name alone, and ``manage.py check`` holds the call sites and the ``@component.context`` callables to it.
``tag`` names the wrapper element, ``parallel=False`` keeps the job on the request thread the way ``page.defer`` does, and ``tokens`` overrides ``max_age``, ``binding``, or ``max_bytes`` of the token settings for this component.
``snapshot=False`` asks the client router to fetch a settled client-trip boundary again when Back restores the page from its snapshot, so a widget a script drew in it, such as a chart, comes back with its listeners.
It takes effect on a ``load``, ``visible``, or ``manual`` boundary only, since only those hold a token to fetch with, see :checkcode:`next.defer.W017`.
A deferred component without a ``loading.djx`` renders the template ``BOUNDARIES["LOADING_TEMPLATE"]`` names, or nothing, which :checkcode:`next.components.W001` reports.

A ``loading.djx`` renders over the context of the call site, and the props of the call sit at its top level, so it reads a prop by the same name as ``component.djx``, ``{{ title }}`` for ``title="..."``.
A component that declares its props shows the declared ones alone.
A component whose access rule refuses the visitor renders nothing at all, its loading UI included, and a rule with ``obj=`` is checked in the job, where the object is known, so until then its loading UI reads the call-site context without the props.

The modes
---------

.. list-table::
   :header-rows: 1
   :widths: 14 86

   * - Mode
     - Delivery
   * - ``stream``
     - The shell carries the loading UI and the job runs during the same response.
       A streamed response writes the settled HTML as a chunk, and a response assembled inline splices it in before the first byte, see :doc:`streaming`.
   * - ``load``
     - The shell carries the loading UI and a token, and the browser fetches the component once the document is ready.
   * - ``visible``
     - The same, fetched once the wrapper scrolls into view.
       A fetch that gets no answer, such as one that met a ``503``, goes out again for as long as the wrapper is in view, after the ``Retry-After`` of the answer and a growing random pause.
   * - ``manual``
     - The same, fetched when a ``data-next-fetch`` control inside the loading UI is clicked.
       `When the zone around a component reloads`_ covers a component the visitor has opened.
   * - ``inline``
     - The component renders in place on the first paint, inside the wrapper and the error boundary of a deferred one, so a zone reload can show its loading UI.
       The rendered content stays in the document, hidden beside the loading UI, and returns to its place before the answer morphs it.

A call inside a tag that stores rendered output, such as ``{% cache %}``, and a call inside a loading UI render in place, since a stored loading UI would outlive its job.
A ``load`` or ``visible`` boundary the visitor left before its content arrived fetches it again when the client router brings the page back on Back or Forward, and a ``manual`` one waits for its control again, see :doc:`/content/topics/router/browser`.
A deferred call inside a job queues a nested job, up to ``DEFER["MAX_DEPTH"]`` levels, and a deeper one renders in place.
The first ``MAX_PER_SITE`` calls of one call site run as jobs of their own while the response holds fewer than ``MAX_BOUNDARIES``, later ones run in groups, and every call past ``MAX_INSTANCES`` settles as ``timeout`` without running.

The wrapper element
-------------------

Each boundary renders inside a wrapper that carries its id, ``data-next-boundary``, and its state in ``data-next-state``.
The wrapper is a ``div`` unless ``component.defer(tag=...)`` names another element.
Inside a table, a list, a ``<select>``, or an ``<svg>``, where no ``div`` may stand, the boundary adopts the root element of its loading UI and of its content instead, and ``tag=None`` asks for that everywhere.

An adopted body must render exactly one root element.
A component body with several roots or loose text settles as an error, a loading or error UI with them leaves an empty ``<template>`` in its place, and each logs a warning.
A ``tag`` naming a void or raw-text element, such as ``img`` or ``script``, raises :exc:`~django.core.exceptions.ImproperlyConfigured` when the ``component.py`` runs.

Client-trip boundaries
----------------------

A ``load``, ``visible``, or ``manual`` component renders on its own request, from its declared props alone.
The call-site context, the children, and the slots never reach it, so the tag raises ``TemplateSyntaxError`` on an undeclared prop, a child, or a slot, and ``manage.py check`` reports the call as :checkcode:`next.defer.E004`.
Its ``@component.context`` callables and the context processors still run.
A template variable that neither they nor the props provide reads empty on a reload, see :checkcode:`next.defer.W003`.

The wrapper carries a token that names the component, its props, the URL, and the permissions the call site rendered it under.
The default seal signs the token without hiding it, so the browser can read the props, and ``EncryptedSeal`` hides them, see ``DEFER["TOKENS"]`` in :doc:`/content/ref/settings`.
A token lives ``MAX_AGE`` seconds, ten minutes by default, and the server refuses an expired one with a 409 and ``X-Next-Reload: token_expired``, which reloads the page once.

The fetch is a GET of the page URL that carries the token in the ``X-Next-Boundary`` header by default.
The access rule of the page and its guard steps run before the token is read, and the access rule of the component and the literal permissions of the ``{% has_perm %}`` tags around the call run before the component renders.
A guard counts wherever it opens, in a parent template the template of the call extends, in a template that includes it, or in the template of a component around the call.
A client-trip call under a ``{% has_perm %}`` whose permission is a variable or that names an object raises ``TemplateSyntaxError`` when it renders, since the token cannot carry that guard for the reload to check.

A refusal answers 403, after which a ``load`` or ``visible`` boundary reloads the page once and a ``manual`` one, or one refused again, settles as ``forbidden``.
An asset version the page no longer serves answers 409, which reloads the page.
A component whose access rule takes ``obj=`` must name a declared prop there, :checkcode:`next.defer.E005`, since the props are all the reload has to check it on.
A call shown under a template condition that the component does not repeat as an access rule of its own is :checkcode:`next.defer.W004`.

A reload never renders the page template, so a condition around the call, such as ``{% if user.is_staff %}`` or a ``{% for %}`` over the visitor's own rows, holds only when the token is minted.
A visitor who loses that access keeps loading the component with the token already in the page until it expires after ``MAX_AGE``.
The access a client-trip boundary needs is therefore written where a reload checks it, as an access rule of the component, as an access rule of the page, or as a page callable declared ``@context(..., guard=True)``, and each of them refuses the reload of a visitor who no longer passes it.
A reload asks the page rule and runs the guard steps against a GET visit of the page URL, before it opens the token, and it never runs the ``render()`` of the page.
A login redirect of the rule and a response a guard step returns reach the client as they are.
The client follows no redirect of a boundary request and loads the page again instead, so the token stays with the page and the visitor meets the redirect there.
Any 403 carries ``X-Next-Reload: refused``, and a 404 or a 400 a guard step raises answers the reload as the page answers a visit.
The component itself renders against that visit too, so its request is a ``GET`` whose query and body carry no token.

.. _topics-boundaries-loading-zone-reload:

When the zone around a component reloads
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Each reload of a zone, a poll tick and a ``refresh`` included, renders its client-trip components anew, so their content is fetched anew as well.

- A ``load`` component is fetched after every reload.
- A ``visible`` one is fetched when it is in view.
- A ``manual`` one the visitor has opened is fetched by itself while it asks the same question, and one never opened stays a button.
  A 403 to that fetch shows the kind ``forbidden`` and loads no page.

The question of a component is its call in the template, its name and props, the path of the page with its URL kwargs and the whole query, and the permissions around the call.
The wrapper carries a fingerprint of it in ``data-next-asks``.
A poll, a ``refresh``, and the reply of an action keep the question while the address keeps its query, so what the visitor opened opens again.
A filter changes the query, and so does a batch of ``{% more %}`` with ``url=``, so an opened component comes back as its button at the next render of its zone.
Components of one zone that ask the same question are told apart by their order in it.

A request still on its way as its zone is rendered anew is aborted, and the new wrapper fetches the component anew.
A component that takes longer than the pause between two renders of its zone therefore stays on its loading UI until the renders pause.
Give such a ``refresh`` a ``within`` longer than the slowest component, see :ref:`topics-realtime-window`, or poll the zone less often.

``data-next-keep`` on an element around a component keeps the component out of the reload.
Its content stays, a fetch the visitor started inside it lands, and nothing is fetched again.

.. code-block:: jinja
   :caption: help/pages/questions/template.djx

   <div id="hint" data-next-keep>{% component "hint" %}</div>

What reaches the client
~~~~~~~~~~~~~~~~~~~~~~~

The props in the token are a snapshot of the call, taken when the page rendered, and anyone who holds the token holds them too.
The fingerprint in ``data-next-asks`` is keyed with ``SECRET_KEY``, so it shows that two renders ask the same question and not what they ask, under ``EncryptedSeal`` as well.
The rules below keep the props safe.

- No secret goes into a prop under the default ``SignedSeal``, which signs the props but leaves them readable in the page, while ``EncryptedSeal`` or ``CacheStorage`` keeps them out of sight.
- A prop that names an object of an anonymous session, such as a cart or a draft, needs ``tokens={"binding": "session"}``, since under ``"auto"`` every anonymous visitor proves the same subject and one such token opens the boundary for whoever holds it.
- The right to see an object is an access rule of the component with ``obj=`` naming the prop, which a reload checks on the row fetched again, and never the fact that the page passed the prop.

Prop types
~~~~~~~~~~

A reload renders the component with the same values, of the same types, that an inline render of the call receives.
A prop whose name a ``@component.context`` parameter takes travels as the annotation of that parameter, and any other prop travels as the JSON type of its own value.

.. list-table::
   :header-rows: 1
   :widths: 30 20 50

   * - Value
     - Unannotated
     - Annotated
   * - ``str``, ``int``, ``float``, ``bool``, ``None``
     - Round-trips with its type
     - Round-trips under the annotation of the same type, and ``float`` also takes an ``int``, which arrives as a ``float``
   * - ``list`` of those
     - Round-trips with each element's type
     - Round-trips under ``list[T]``, a ``tuple`` arriving as a ``list``
   * - ``Decimal``, ``date``, ``datetime``, ``UUID``
     - Refused
     - Round-trips through its canonical text
   * - A saved model instance
     - Refused
     - Travels as its primary key under the model class and is fetched again through its default manager, ``404`` once the row is gone
   * - ``dict``, ``tuple``, a nested list, an enum, any other object
     - Refused
     - Refused

``list[T]`` takes any scalar type of the table as ``T``, ``Decimal``, ``date``, ``datetime``, and ``UUID`` included, and never a model or an optional element.
``T | None`` accepts ``None`` as well, while an ``int`` outside 64 bits, a ``float`` that is not finite, and text over ``MAX_BYTES`` are not refused but delivered another way, as described below.
An optional prop is written ``T | None`` and a list ``list[T]``, while ``typing.List[T]`` is refused, and so are ``Optional[T]`` and ``Union[T, None]`` on Python 3.12 and 3.13, where they are not the ``T | None`` object they are from Python 3.14.

A string marked safe travels as plain text, so the deferred render autoescapes it.
An unannotated value that needs its annotation to come back typed, such as a ``date``, is refused rather than sent as its text.
Every refusal raises ``BoundaryPropsError`` when the token is minted, naming the prop and the type of its value.

Props of one request that outgrow ``MAX_BYTES``, such as a long search query, or an ``int`` outside 64 bits, such as ``int(request.GET["page"])`` for a forty-digit number, raise ``BoundarySizeError`` instead, and the page renders that boundary as a ``stream`` boundary in the same response and logs a warning to ``next.defer``.
A ``float`` or ``Decimal`` that is NaN or infinite, such as ``float(request.GET["ratio"])`` for ``?ratio=inf``, raises ``BoundaryValueError`` and is delivered the same way, with a warning that names the value.
Under ``DEBUG`` the ``X-Next-Boundaries`` header lists such a boundary as ``stream``.
``manage.py check`` reports an annotation no token carries, and a constant a call site passes that its annotation refuses, as :checkcode:`next.defer.E011`.

Retrying a boundary
~~~~~~~~~~~~~~~~~~~

A ``stream`` or ``inline`` component retries its own boundary when its ``error.djx`` offers a retry and it declares its props.
Otherwise the retry fetches the nearest zone or outer boundary with a token around it, and without one the page loads.
A streamed page and a page assembled inline retry the same way.
``component.props()`` with no names declares an empty list, so a component that renders from its context functions alone retries on its own as well.
A component that reads ambient context from the call site, such as a loop variable, declares nothing, since a reload of it would render without that context.
A prop that cannot mint drops the retry and logs a warning on the ``next.defer`` logger.

Binding the token
~~~~~~~~~~~~~~~~~

A token is bound to the visitor's user by default, ``"auto"``, wherever ``AuthenticationMiddleware`` sets ``request.user``, and to nobody on a request without one.
Every anonymous visitor proves one subject, so a shell minted for anonymous visitors stays shareable and one token serves all of them, while a token minted for a signed-in user opens the boundary for that user alone.
The access rule of the page, its guard steps, the access rule of the component, and the recorded ``{% has_perm %}`` permissions run again on every reload, so a client that obtains a token sees only what its own account may see.
Within ``MAX_AGE`` the token still opens the boundary for any client that holds it, so the props and the URL it carries reach whoever replays it, see `What reaches the client`_.

``"auto"`` and ``"user"`` bind the token to the primary key and the session auth hash of a signed-in user, so a logout or a password change revokes it, and ``"session"`` binds it to the session key.
A token bound to one visitor makes the response ``Cache-Control: private`` unless ``render()`` names its own, and every binding but ``"none"`` reads the user or the session on every mint and every reload, which marks the session read, so the response varies on ``Cookie``.
``"none"`` binds nobody, so a token minted for one signed-in user opens the boundary for whoever holds it, and ``manage.py check`` reports it in a project running ``AuthenticationMiddleware`` as :checkcode:`next.defer.W014`.

Without JavaScript
------------------

A reader without scripts never sends the fetch, so each idle wrapper carries a ``<noscript>`` link to the same page with ``_nojs=1`` added to its query string.

.. code-block:: html
   :caption: an idle wrapper on ``/shop/?q=lamp``

   <div id="b-…" data-next-boundary="b-…" data-next-boundary-key="…" data-next-defer="visible"
     data-next-token="…" data-next-asks="…" data-next-state="idle"><i>Loading…</i><noscript><a href="?q=lamp&amp;_nojs=1"
     rel="nofollow" data-next-noscript>Show this content</a></noscript></div>

The page answers that request with every client-trip call of the render in place, as an ``inline`` call renders, under the same page guards and access rules.
The render is marked personal, so a page whose cache is shared sends it with ``Cache-Control: private``, since a client-trip component often holds the part of a shared shell that follows the visitor.
A wrapper that adopts the root of its loading UI is followed by the link instead of holding it, and a partial response carries no link, since only a script sends one.
The label goes through ``gettext``, and the ``data-next-noscript`` attribute is there for project CSS.

The link never carries the token.
The reload accepts a token only together with the ``X-Next-Request`` header, which a plain navigation cannot send and a cross-site fetch cannot send without a CORS preflight, so a token in a link would either be refused or open the reload path to any site.
The same request assembles every ``stream`` boundary of the page in place too, and :doc:`streaming` covers how ``DEFER["NOSCRIPT"]`` sends a reader without scripts there from a streamed page.

.. seealso::

   :doc:`/content/topics/partial-rendering/zones` for ``loading.<zone>.djx``, the skeleton a ``reload="loading"`` zone shows while it reloads.
   :doc:`/content/ref/template-tags` for the options of the component tag.
   :doc:`/content/howto/show-a-loading-state` for the task from the first file to the test.
   :repo:`audit-forms <tree/main/examples/audit-forms>` for a component that loads when it scrolls into view with a prop, :repo:`observability <tree/main/examples/observability>` for a ``load`` component, a ``manual`` one behind a button, and a page boundary, and :repo:`search-catalog <tree/main/examples/search-catalog>` for streamed components with a timeout.
