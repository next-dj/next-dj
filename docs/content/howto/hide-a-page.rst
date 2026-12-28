.. _howto-hide-a-page:

Hide a page
===========

Problem
-------

A routed page must answer a visitor as an address that no route matches, either every visitor or only some of them.
A login redirect, a 403, or an answer of the next.dj protocol tells the visitor that the page exists.

Solution
--------

A page that always answers 404 declares ``page.protocol(enabled=False)`` and raises :exc:`~django.http.Http404`.
A page hidden from some visitors stays in the protocol and raises :exc:`~django.http.Http404` from a guard step, and a ``ROUTE_VISIBILITY`` class and the ``exclude`` of ``sitemap.py`` keep its address out of the listings.

Walkthrough
-----------

Answer 404 to everyone
~~~~~~~~~~~~~~~~~~~~~~

The page takes itself out of the protocol and raises.

.. code-block:: python
   :caption: notes/pages/internal/page.py

   from django.http import Http404

   from next import page

   page.protocol(enabled=False)

   def render() -> str:
       raise Http404

A page outside the protocol answers every request as a plain view does, whatever ``X-Next-*`` headers and ``_nb`` field it carries.
A URL of it without the trailing slash is not redirected by ``APPEND_SLASH``.
The route table, the speculation rules, and the automatic sitemap entries leave it out.
The declaration binds every page below the directory too, and a ``page.protocol(enabled=True)`` below brings a page back, see :ref:`ref-pages-protocol`.
Such a page renders no ``{% zone %}`` and no ``{% form %}``, owns no action, and takes no part in an intercept, which :checkcode:`next.partial.E024`, :checkcode:`next.forms.E032`, and :checkcode:`next.pages.E062` report.

A project with ``LOGIN_REQUIRED`` or ``LoginRequiredMiddleware`` adds ``page.public()`` to that ``page.py``, because the login redirect comes before the 404.

Hide from some visitors
~~~~~~~~~~~~~~~~~~~~~~~

A guard step raises for the visitor the page is closed to, see :ref:`topics-context-guard`.

.. code-block:: python
   :caption: notes/pages/drafts/page.py

   from django.http import Http404, HttpRequest

   from next import context

   @context("drafts_gate", guard=True, inherit_context=True)
   def drafts_gate(request: HttpRequest) -> bool:
       if not request.user.is_staff:
           raise Http404
       return True

The guard step runs before any answer of the protocol, so a navigation, a zone request, and a boundary reload of the page get the 404 of Django as a plain visit does.
``inherit_context=True`` makes the step guard the pages below ``drafts/`` as well.
The page keeps its zones, forms, and navigation for the visitors the step admits.
The hidden visitor posting a form with this page as ``_next_form_origin`` gets the 400 of a missing address, see :doc:`/content/security/actions`.

A project with ``LOGIN_REQUIRED`` or ``LoginRequiredMiddleware`` adds ``page.public()`` here too, so the guard step is what answers an anonymous visitor.
The shapes below tell the page apart from a missing address.

- ``page.login_required()`` and ``page.permission_required()`` answer a login redirect or a 403.
- A guard step that returns ``HttpResponse(status=404)`` answers it with ``Cache-Control: private, no-store``, which a missing address does not carry.

Keep the route out of the table
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The route table and the speculation rules read the access rule of a page and never its guard steps, so a guarded page stays listed.
A ``RouteVisibility`` subclass gives the rows of the section to staff alone and leaves every other row to the shipped rule.

.. code-block:: python
   :caption: notes/routes.py

   from next.urls import PageRuleVisibility

   STAFF = frozenset({"notes.staff-only"})

   class HiddenDrafts(PageRuleVisibility):
       def gate(self, row):
           if row.files and all("drafts" in file.parts for file in row.files):
               return frozenset({STAFF})
           return super().gate(row)

       def held(self, request, sets):
           others = tuple(names for names in sets if names != STAFF)
           held = super().held(request, others)
           user = getattr(request, "user", None)
           return held | {STAFF} if getattr(user, "is_staff", False) else held

.. code-block:: python
   :caption: config/settings.py, the added key

   NEXT_FRAMEWORK = {
       "ROUTE_VISIBILITY": "notes.routes.HiddenDrafts",
   }

See :ref:`topics-router-visibility` for the contract of both methods.

Keep the route out of the sitemap
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A sitemap lists a static route whose access rule admits an anonymous visitor, so a guarded page is named in ``exclude``.

.. code-block:: python
   :caption: notes/pages/sitemap.py

   exclude = ["drafts", "drafts/*"]

An ``@sitemap.items`` callable lists what it returns, so it returns no row of a hidden page.

Know what still differs
~~~~~~~~~~~~~~~~~~~~~~~

The cases below stay visible after the steps above.

- A ``render()`` that returns ``HttpResponse(status=404)`` matches the 404 of the project only when the project repeats the body and the headers of its own 404.
  It also carries the ``headers`` its ``page.py`` chain declares, and ``Cache-Control: private`` unless it names its own.
  A raised ``Http404`` goes through the ``handler404`` of the project, as a missing address does.
- A ``handler404`` or a ``404.html`` that reads ``request.next`` finds it on a routed page alone, since the page view creates it.
- A guard step that reads ``request.user`` adds ``Vary: Cookie``, and so does the login or the permission rule of an intercept over the page when its zone is asked.
  A missing address carries it only when the ``handler404`` or its ``404.html`` reads the user too.
- A 404 without ``Cache-Control`` is cacheable by heuristic, so a CDN that ignores ``Vary: Cookie`` may hand it to a visitor the page is open to.
- ``CsrfViewMiddleware`` answers 403 to a ``POST`` without a CSRF token on any routed URL, and a missing address answers 404.
- Under :func:`~django.conf.urls.i18n.i18n_patterns` that prefixes the default language too, ``LocaleMiddleware`` redirects a URL without the language prefix once the prefixed one resolves, a page outside the protocol included.
  A page mounted outside ``i18n_patterns()`` meets no such redirect.
- The uid of a form action is a digest of its scope and its name, see :ref:`topics-forms-actions-uid`, so a client that guesses both finds that the action exists.
  The endpoint of an unknown uid answers 404, and that of an action answers 405 to a ``GET``.
  An action declared outside the directory of the hidden page gives no such hint about the page.
- A page hidden by a guard step stays in the protocol, so ``APPEND_SLASH`` still answers its URL without the slash with 301.
  ``APPEND_SLASH = False`` removes that redirect for every view of the project.
- A page in the protocol that answers 404 from ``render()`` alone still answers the refusals of the protocol ahead of it.
  The check belongs in a guard step, or the page leaves the protocol.
- Beside a catch-all page the route table lists each plain Django view of the URLconf as a row that is no page, so the client router never fetches one, and every visitor can read those paths.
  A view an ``AdminSite`` wraps and a page outside the protocol get no row, while a plain view mounted under the admin prefix does.

Verification
------------

Run the site with ``DEBUG`` off, then compare the hidden address with an address no route matches.
Each command prints nothing when the two answers differ in the date alone.

.. code-block:: bash
   :caption: shell

   diff <(curl -si http://127.0.0.1:8000/internal/ | grep -iv '^date:') \
        <(curl -si http://127.0.0.1:8000/missing/ | grep -iv '^date:')

   diff <(curl -si -H 'X-Next-Request: 1' -H 'X-Next-Navigate: 1' 'http://127.0.0.1:8000/internal/?_nb=1' | grep -iv '^date:') \
        <(curl -si -H 'X-Next-Request: 1' -H 'X-Next-Navigate: 1' 'http://127.0.0.1:8000/missing/?_nb=1' | grep -iv '^date:')

A ``404.html`` that prints the path of the request differs in that path too.
``/drafts/`` compares the same way as an anonymous visitor.

See also
--------

.. seealso::

   :ref:`deployment-checklist-fingerprint` for the answers that reveal the framework.
   :doc:`/content/howto/require-login-on-pages` for a page that sends visitors to the login page instead.
   :doc:`/content/howto/customize-error-pages` for the 404 page of the project.
