.. _topics-router-active-links:

Active links
============

The framework marks the navigation links that point at the current page and at its ancestors, so a menu highlights the right entry with CSS alone and no template computes an active state.
The server writes the marks into every page it renders, with the client router on or off, and the router keeps them current after each navigation.

.. contents::
   :local:
   :depth: 1

The marks
---------

A link to the current page gains ``aria-current="page" data-next-current="page"``.
A link to an ancestor of the current page gains ``data-next-current="ancestor"``.
Every other link inside a navigation container loses both attributes, so the pass owns them there and a stale hand-written value never survives.

.. code-block:: html

   <!-- on /docs/topics/router/ -->
   <nav>
     <a href="/">Home</a>
     <a href="/docs/" data-next-current="ancestor">Docs</a>
     <a href="/docs/topics/router/" aria-current="page" data-next-current="page">Router</a>
     <a href="/blog/">Blog</a>
   </nav>

``aria-current="page"`` is what a screen reader announces, and ``data-next-current`` is the styling hook for both states.

Which links are marked
----------------------

Only an ``<a href>`` inside a navigation container is marked.
``ROUTER["ACTIVE_LINKS"]["CONTAINERS"]`` lists the containers, ``("nav", "[role=navigation]", "[data-next-nav]")`` by default, and a link outside every container is left exactly as written.
The link is compared within its innermost container.

Each entry of ``CONTAINERS`` is one simple selector in one of the shapes below.

``tag``
   A tag name, such as ``nav`` or ``header``, matched without regard to case.

``[attr]``
   An element that carries the attribute, such as ``[data-next-nav]``.

``[attr=value]``
   An element whose attribute holds exactly the value, written bare as an identifier or in single or double quotes, such as ``[role=navigation]`` or ``[aria-label="Primary"]``.

A descendant, a class, an id, or a list in one entry is no simple selector, so :checkcode:`next.conf.E005` reports it and the first read of ``ROUTER`` raises :exc:`~django.core.exceptions.ImproperlyConfigured` naming it.
Markup inside ``<script>``, ``<style>``, ``<template>``, ``<textarea>``, ``<title>``, and the other raw text elements is never scanned.

The rule
--------

The link target is resolved against the current URL and normalised before it is compared.
A relative link resolves against the directory of the current path, an absolute or protocol-relative link counts only when its scheme and host are those of the request, and a link that is only a ``#fragment`` is never marked.
Normalisation resolves ``.`` and ``..`` segments, normalises percent-encoding, and cuts one trailing slash, so ``/docs``, ``/docs/``, and ``/docs/./`` are the same path.
The query and the fragment take no part by default.

The current URL depends on the response.

- A document or a navigation is marked for the path and query of its request.
- A zone response is marked for the page the browser shows beneath it, which the ``X-Next-Origin`` header names, and for the URL of the zone request when the header is absent.
- The zones an action response re-renders are marked for the return page of the POST, the host ``X-Next-Origin`` names for a form inside a layer, or else the origin the form posted.
  An action whose request names neither leaves its zones unmarked on the server.
- The zones ``Patches.morph_url`` renders are marked for the URL it names, the address the same envelope moves the browser to, not for the page the form lives on.
- A server push, which no request path stands behind, is not marked on the server.
  While the router is on, the client pass of `After a navigation`_ marks it once it applies.

An ``X-Next-Origin`` that is no same-site path is ignored, so a forged header cannot pick the page the marks follow.

Exact
   A link whose path equals the current path is the page.

Ancestor
   A link whose path is a segment prefix of the current path is an ancestor, so ``/docs`` is an ancestor of ``/docs/topics`` while ``/doc`` is not.

Home paths
   A home path is never an ancestor, only the page when it is the current path, so a Home link does not light up on every page.
   The home paths are ``/``, the script prefix from :func:`django.urls.get_script_prefix` when the site is served under a ``FORCE_SCRIPT_NAME`` or a ``SCRIPT_NAME``, and each language root :func:`django.conf.urls.i18n.i18n_patterns` serves below that prefix, such as ``/en/`` and ``/de/``, the default language left out when ``prefix_default_language`` is ``False``.
   They follow the script prefix and the URLconf of the request, and the ``$router`` payload entry hands them to the browser.

The marks follow the URL hierarchy only, and no page or link declares that it belongs to a tab whose URL is not a segment prefix of its own.
A page that should light up a section link therefore lives below the URL of that link, such as ``/operations/`` and ``/operations/42/`` under an Operations link to ``/operations/``.
A Home link to ``/`` marks only the home page, so a list that belongs under Home in the menu gets a section of its own in the URL and a link to it.

Changing the rule per container or link
---------------------------------------

``data-next-match`` changes the comparison for a link or for every link in a container, a nested container inheriting the value of its parent.
Its value is a list of tokens separated by spaces, and a value on a link replaces the one it inherits.

``exact``
   No ancestor marks, so only the link to the current page is marked, a fit for tabs where a parent tab should stay dim.

``query``
   Every parameter the link names in its query must hold the same values in the current URL, in any order, so ``?tab=activity`` is the page only on that tab.
   A link whose target is a query string alone, such as the ``?page=2`` of a pager, is compared this way in every mode, since its path is always the current one.

.. code-block:: jinja

   <nav data-next-match="exact query">
     <a href="?tab=overview">Overview</a>
     <a href="?tab=activity">Activity</a>
   </nav>

Tabs with nested pages
~~~~~~~~~~~~~~~~~~~~~~

The attribute is read from the link itself first and from its nearest ancestor that carries one otherwise.
Without any, no token applies, so the default is the ancestor rule of `The rule`_ with the query ignored.
A tab whose page has nested pages keeps that default, so it stays active below its own URL.
Only the root tab needs ``exact``, since its path is a prefix of every other tab and would otherwise stay active on all of them.
Put the attribute on that one link and leave the container without one.

.. code-block:: jinja

   <nav>
     <a href="/account/" data-next-match="exact">Overview</a>
     <a href="/account/orders/">Orders</a>
     <a href="/account/settings/">Settings</a>
   </nav>

On ``/account/orders/42/`` the Orders tab carries ``data-next-current="ancestor"`` and the Overview tab carries no mark.
``data-next-match="exact"`` on the ``<nav>`` would apply to every tab, and Orders would lose its mark on the nested page.

``data-next-current="off"`` on a link or a container leaves its links exactly as written, marks included, for a menu that sets its own state.

.. code-block:: jinja

   <nav data-next-current="off">
     <a href="{{ step_url }}" aria-current="step">Step 2</a>
   </nav>

Breadcrumbs
-----------

``{% breadcrumbs %}`` writes the same marks by the same rule, ``aria-current="page" data-next-current="page"`` on the current crumb and ``data-next-current="ancestor"`` on each ancestor link but a home path.
The trail renders inside ``<nav aria-label="Breadcrumb">``, so the pass finds its marks already settled and leaves them alone, see :doc:`/content/topics/seo/breadcrumbs`.

Styling
-------

The marks are plain attributes, so a stylesheet styles them directly.

.. code-block:: css

   nav a[aria-current="page"] {
     font-weight: 600;
   }

   nav a[data-next-current="ancestor"] {
     text-decoration: underline;
   }

Tailwind reaches them through its attribute variants, ``aria-[current=page]:`` and ``data-[next-current=ancestor]:``, which is how the shared UI kit of the examples styles its ``nav_link`` component, see :doc:`/content/misc/examples`.

Where the pass runs
-------------------

A page template marks its links where it writes them.
When a page is first served, each navigation container its source spells, from the start tag to the matching end tag, becomes one node that marks the links of its own output, so the pass costs the size of the navigation and nothing for the rest of the document.
A component call marks the links of its own output the same way.

A container the source cannot show keeps the pass over the whole document.
That is a page with an ``{% include %}``, an ``{% extends %}``, a ``{% form %}``, or another tag of unknown output, a block whose branches leave a container or a tag half open, and a container written inside ``{% verbatim %}`` or as the wrapper of a zone.
A container a variable writes as safe markup, such as ``{{ menu }}`` holding ready HTML, is invisible to the source and left unmarked on the server.
On a routed document the client marks it on the first load, see `After a navigation`_.
``ROUTER["ACTIVE_LINKS"]["PASS"] = "document"`` brings back the pass over every rendered document for a site that writes its menus that way.

After a navigation
------------------

The ``$router`` payload hands the containers and the home paths to the browser.
The ``intent`` bundle marks the links of every container again by the same rule after each envelope applies, a navigation, a zone update, an action response, a server push, or a restored snapshot alike, so a menu in a kept layout follows the page.
Inside an open layer it marks the links for the page beneath the layer.

On the first load it marks the containers that hold no marked link, the ones a render could not mark, and leaves the rest as the server wrote them.
The router fetches the bundle at once when the document holds such a container and once the page is idle otherwise, so a container written by a variable shows its marks shortly after the page appears.
The client pass runs only on a routed document, so with the router off the marks of a server push hold as the push wrote them.
The chrome digest of :doc:`layouts` is taken before the server writes the marks, so a link that changes its state never stops a layout from being kept.

With the router off
-------------------

The marks do not depend on the router.
``ROUTER["ENABLED"] = False`` keeps the server pass on every document, zone, and action response.

``ROUTER["ACTIVE_LINKS"]`` takes ``True``, ``False``, or a dict.
``True`` keeps the defaults, ``False`` turns the server pass and the client pass off, and a dict sets the keys it names, ``{"ENABLED": False}`` being the same as ``False``.

.. code-block:: python
   :caption: settings.py

   NEXT_FRAMEWORK = {
       "ROUTER": {
           "ENABLED": False,
           "ACTIVE_LINKS": {"CONTAINERS": ("nav", "[data-menu]")},
       },
   }

Choosing the pass
-----------------

``ROUTER["ACTIVE_LINKS"]["PASS"]`` takes ``"template"``, the default, or ``"document"``.
``"template"`` marks each container where a template writes it and falls back to the pass over the whole document for a page whose containers the source cannot show, as `Where the pass runs`_ describes.
``"document"`` runs the pass over every rendered document, for a site whose menus come from variables.
The rule that decides a current link is the same in both, and the browser applies it again after every update, so the choice moves only the cost of the pass on the server.

.. seealso::

   :doc:`/content/ref/router` for the server pass.
   :doc:`/content/ref/settings` for the ``ROUTER["ACTIVE_LINKS"]`` keys.
