.. _topics-seo-sitemap-sections:

Sitemap sections and backends
=============================

``/sitemap.xml`` is one document while the site has one section that fits in a page, and an index of every section otherwise.
The sections come from sitemap backends, the page trees by default and any source a project adds, such as a CMS table.

.. contents::
   :local:
   :depth: 2

Sections
--------

Each page root with a ``sitemap.py`` is one section, served at ``/sitemap-<section>.xml``.
The name is the ``section`` attribute of the file when it declares one, else the label of the innermost installed application whose directory holds the root, else the slugified directory name.
Two trees of one URLconf that would take one name get numbered sections in router order, ``pages`` and ``pages-2``, and :checkcode:`next.seo.W010` warns until each declares a ``section`` of its own, since the number depends on router order.
A tree a URLconf includes twice through ``pages()`` is still one section, which lists the URLs of the include the URLconf names first, see :ref:`topics-file-router-trees`.
A URLconf that includes ``next.urls`` twice lists the trees of ``next.urls`` under the include that keeps the ``next`` namespace, and under the first one while none does.

``@sitemap.items(..., section="products")`` moves the URLs of one route into a section of their own, so a large catalog pages separately from the static pages.

.. code-block:: python
   :caption: shop/pages/sitemap.py

   from shop.models import Product

   from next.seo import sitemap

   section = "shop"

   @sitemap.items("products/[slug]", kwargs=lambda product: {"slug": product.slug}, lastmod="updated_at", section="products")
   def products():
       return Product.objects.live().order_by("pk")

The tree serves ``/sitemap-shop.xml`` for its static pages and ``/sitemap-products.xml`` for the products.
Two sources serving one section name in one URLconf, an ``@sitemap.items`` section and a tree section or a backend section, list only the first, and :checkcode:`next.seo.E007` reports the collision.

One sitemap per URLconf
~~~~~~~~~~~~~~~~~~~~~~~

A project whose middleware sets ``request.urlconf`` serves a sitemap per URLconf, see :ref:`topics-file-router-urlconfs`.
``/sitemap.xml`` lists the page trees that have an address in the URLconf of the request, each URL reversed there.
The section names and their numbers are counted among those trees alone, and so is the ``cache`` the responses carry.
A ``sitemap.py`` that fails to import answers 404 on the hosts that include its tree, and the other hosts keep their sitemap.
A host without a tree to list answers 404 on ``/sitemap.xml``, and its ``/robots.txt`` carries no ``Sitemap:`` line of the framework.

The origin of the URLs comes from ``SITE["URL"]``, so a project with several hosts sets it to a callable that answers the origin of the request, see :doc:`site`.

Route groups and intercepts
~~~~~~~~~~~~~~~~~~~~~~~~~~~

The trail that ``@sitemap.items`` takes names the URL, so it leaves out the route groups, see :ref:`topics-file-router-route-groups`.
The items of ``(shop)/products/[slug]`` register under ``"products/[slug]"``.
An intercept page serves no URL of its own and never appears in the sitemap.

The index
---------

With several sections, or a section whose URLs exceed its ``limit``, ``/sitemap.xml`` answers an index listing every section and every ``?p=N`` page of it.
The index lists the newest ``lastmod`` of each section, and both documents carry a ``Last-Modified`` header when every listed entry carries a ``lastmod``.
Every sitemap response carries ``X-Robots-Tag: noindex, noodp, noarchive``, so the XML itself never ranks.
A section a backend returns reads its template from its ``template_name`` attribute, ``sitemap.xml`` by default, which is the seam for an image, video, or news sitemap template.
A ``sitemap.py`` section always renders ``sitemap.xml``.

Backends
--------

``NEXT_FRAMEWORK["SEO"]["SITEMAP_BACKENDS"]`` lists the sources of sections, and the default is the page trees alone.

.. code-block:: python
   :caption: config/settings.py

   NEXT_FRAMEWORK = {
       "SEO": {
           "SITEMAP_BACKENDS": [
               {"BACKEND": "next.seo.PageTreeSitemapBackend", "OPTIONS": {}},
               {"BACKEND": "cms.seo.CmsSitemapBackend", "OPTIONS": {}},
           ],
       },
   }

A backend subclasses ``SitemapBackend`` and answers fresh Django sitemaps keyed by section name.
``sections(request)`` receives ``None`` when a system check asks, and a section may be any :class:`django.contrib.sitemaps.Sitemap`, :class:`~django.contrib.sitemaps.GenericSitemap` included.

.. code-block:: python
   :caption: cms/seo.py

   from cms.models import CmsPage
   from django.contrib.sitemaps import GenericSitemap, Sitemap
   from django.http import HttpRequest

   from next.seo import SitemapBackend

   class CmsSitemapBackend(SitemapBackend):
       def sections(self, request: HttpRequest | None) -> dict[str, Sitemap]:
           pages = CmsPage.objects.live().order_by("pk")
           if request is not None:
               pages = pages.filter(site__hostname=request.get_host())
           return {"cms": GenericSitemap({"queryset": pages, "date_field": "updated_at"})}

``serves()`` tells the route whether the backend has anything, ``True`` by default, and ``serves_in(urlconf)`` whether it has anything under one URLconf, by default the answer of ``serves()``.
A backend whose sections belong to one host overrides ``serves_in()``, so the ``/robots.txt`` of the other hosts names no sitemap.
``serves_in()`` only narrows ``serves()``, so a backend that answers false there is asked for no URLconf.
A subclass of ``PageTreeSitemapBackend`` that adds sections of its own overrides both, because the inherited ``serves_in()`` looks for a ``sitemap.py`` in the trees of the URLconf once any tree has one.
``cache_control()`` names the cache its responses ask for as a ``next.pages.CacheControl``, ``None`` by default.
The sections of every backend merge in list order, the first holder of a name winning.
Each backend built sends ``sitemap_backend_loaded``.

``manage.py check`` calls ``sections(None)`` on every backend but the page trees, to compare its section names with the others, so the method runs without a request and may reach the database there.
One that raises triggers :checkcode:`next.seo.W002` and takes no part in the comparison.

A backend that raises never takes the site down.
``sections()`` raising, or a section raising while it lists its URLs, answers 503 with ``Retry-After``, see :ref:`topics-failure-containment`.
``serves()`` runs while every URL of the site resolves, outside any view, so one that raises, ``Http404`` included, counts as serving, and ``/sitemap.xml`` answers 503 rather than every route failing with it.

The origin of every URL
-----------------------

A sitemap lists absolute URLs, so every location needs a scheme and a host.
The sitemap reads ``site_origin(request)`` of :doc:`site`, the one origin the canonical links and the robots file read as well.
``SITE["URL"]`` supplies both parts first, and :doc:`site` gives the fallbacks.
The scheme is ``protocol`` when the file declares one, then the scheme of the site URL, then the scheme of the request, and a build with neither a request nor a site URL raises ``SiteOriginError`` from ``next.site``.

.. warning::

   Set ``SITE["URL"]`` on every deployment that installs ``django.contrib.sites``.
   The ``Site`` row ships as ``example.com`` and no check reads the table, so a sitemap of ``example.com`` URLs is caught by nothing before a crawler reads it.

Caching
-------

``cache`` in ``sitemap.py`` takes the forms ``cache`` takes in a ``page.py``, an int, ``False``, or a ``CacheDict``, and the sitemap responses carry that ``Cache-Control``.
An age that names no visibility is sent ``public``, since a sitemap answers no visitor, and ``"public": False`` keeps it ``private``.
When the cache lets a copy be kept for a number of seconds, the views are also wrapped in :func:`~django.views.decorators.cache.cache_page` on the default cache for that long.
The cache key holds a fingerprint of the source files, so an edited ``sitemap.py`` never serves a stale copy, and whether the request is open to search, so a host a callable ``INDEXABLE`` closes never reads the copy of an open one.
The fingerprint covers the files of the page trees and the backend list, not the data a backend reads, so a backend whose rows change keeps serving the cached copy for the declared age.
The index and every section share the wrapper, and with several trees the shortest declared ``cache`` wins, one that forbids storing beating every age.
Only a 200 carries the declared ``Cache-Control`` and is stored, so no shared cache holds a 404 or a 503 for its age, and ``cache`` in the robots module works the same way for ``/robots.txt``.

.. _topics-seo-host-root:

Mounting at the host root
-------------------------

Crawlers read ``/robots.txt`` and ``/sitemap.xml`` at the root of the host, and ``include("next.urls")`` serves both on its own, so a router at the root of the URLconf needs nothing more.
A router under a prefix, or inside :func:`~django.conf.urls.i18n.i18n_patterns`, takes the routes with it, and ``manage.py check`` reports the addresses the host root no longer resolves.
``next.seo.urls`` then serves the same routes at the root, under the ``next_seo`` namespace.

.. code-block:: python
   :caption: config/urls.py

   from django.conf.urls.i18n import i18n_patterns
   from django.urls import include, path

   urlpatterns = [
       path("", include("next.seo.urls")),
       *i18n_patterns(path("", include("next.urls")), prefix_default_language=False),
   ]

Both includes list only the routes whose source exists, so a project view mounted below keeps answering the addresses the framework does not serve.
The copies ``include("next.urls")`` serves under a prefix answer 404 once ``next.seo.urls`` serves the host root, so each document has one address.
The views behind the routes are no public API, and ``next.seo.urls`` is the one way to serve them anywhere else.
Every SEO route answers ``GET`` and ``HEAD`` alone, and a miss answers a plain-text 404 rather than the project's 404 page, its body ``Not found`` unless ``DEBUG`` is on, which names the reason, a broken source file among them.
A page directory named after a served address, or a urlpattern ahead of the include on it, shadows the route, and the checks report it.

See also
--------

.. seealso::

   :doc:`sitemaps` for the file and the items.
   :doc:`/content/ref/seo` for ``SitemapBackend`` and the routes.
   :doc:`/content/internals/seo-pipeline` for the discovery, the manager, and the resets.
