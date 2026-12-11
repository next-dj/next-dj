.. _topics-scripts:

Third-party scripts and consent
===============================

A marketing site runs third-party scripts and asks the visitor for consent before the ones that track.
The core ships the mechanism, a ``scripts.py`` that declares every script of a page tree, a consent gate that keeps a script inert until its category is granted, a CSP nonce on every tag the framework writes, and one navigation event per page view.
The framework offers the mechanism and not compliance, and every category but ``necessary`` stays denied until the visitor chooses.

A script is declared once per page tree in Python rather than as a tag in a template.
``manage.py check`` then validates every name, source, and category without rendering a page, and the server knows the whole set when it splits the scripts between the head and the manifest by consent.
A page that needs a script the rest of the tree skips names it with ``{% script %}``, see :ref:`topics-scripts-declaring`.

The design turns down a tag manager and hand-written tags in a template.
A tag manager decides in the browser what loads, so neither the checks nor the server's consent split see its tags.
A tag in a template surfaces only when its page renders, and every template repeats the consent condition by hand.
A project that keeps a tag manager declares its container as one ``Script`` in the strictest category its tags need.

The framework ships no vendor integration.
A vendor adapter is a ``Script`` declaration plus a static file that sends a page view on every navigation.
:doc:`/content/howto/write-a-vendor-adapter` builds one for Plausible and for GA4, and :ref:`howto-vendor-adapter-package` ships one as a reusable package.
The :repo:`search-catalog <tree/main/examples/search-catalog>` example carries working GA4 and Meta Pixel adapters under ``catalog/static/catalog/tags/`` to start from.

:doc:`declaring`
   ``scripts.py``, the ``Script`` value, the loading strategies, the head slot, and the CSP nonce.

:doc:`consent`
   The switch that turns consent on, the categories, the consent backend, server and client rendering, ``{% #consented %}``, and ``Next.consent``.

:doc:`page-views`
   ``next:navigated``, the one event a partial navigation announces, and how a vendor counts page views from it.

.. toctree::
   :hidden:
   :maxdepth: 1

   declaring
   consent
   page-views

.. seealso::

   :doc:`/content/howto/write-a-vendor-adapter` for Plausible and GA4 under consent.
   :doc:`/content/ref/scripts` for the ``next.scripts`` and ``next.consent`` API.
   :doc:`/content/ref/client-extras` for ``Next.ready("scripts")``, ``Next.consent``, ``Next.scripts``, and ``Next.navigation``.
   :doc:`/content/security/csp-and-nonce` for the nonce under a Content Security Policy.
