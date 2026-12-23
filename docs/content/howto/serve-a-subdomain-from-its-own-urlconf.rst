.. _howto-serve-a-subdomain-from-its-own-urlconf:

Serve a subdomain from its own URLconf
======================================

Problem
-------

One project answers on several hosts, such as ``www.example.com`` for a shop and ``blog.example.com`` for its blog.
Each host has pages, forms, and a sitemap of its own, and a page of one host should not answer on the other.

Solution
--------

Write a URLconf per host, and place the page tree of the host in it through ``pages()``.
A middleware sets ``request.urlconf`` from the request host, which Django reads before it resolves the path.
``NEXT_FRAMEWORK["URLCONFS"]`` names every URLconf the middleware can pick, so the framework finds the trees of all of them.
:ref:`topics-file-router-urlconfs` describes the rules in full.

A project whose hosts share one page tree and differ in their data keeps one URLconf, see :doc:`scope-requests-per-tenant`.

Walkthrough
-----------

Write a URLconf per host
~~~~~~~~~~~~~~~~~~~~~~~~

The root URLconf serves the shop, and a second module serves the blog.

.. code-block:: python
   :caption: config/urls.py

   from django.urls import include, path

   from next.urls import pages

   urlpatterns = [
       path("", pages("shop")),
       path("", include("next.urls")),
   ]

.. code-block:: python
   :caption: config/blog_urls.py

   from django.urls import include, path

   from next.urls import pages

   urlpatterns = [
       path("", pages("blog")),
       path("", include("next.urls")),
   ]

Both URLconfs include ``next.urls``, because the form action, CSRF token, and route table endpoints of a host live there, and :checkcode:`next.urls.W001` reports a URLconf that leaves it out.
A page tree that no ``pages()`` names stays in ``next.urls`` and answers on both hosts.
The shop is therefore placed through ``pages()`` as well, although it sits at the root of its host.

Pick the URLconf by host
~~~~~~~~~~~~~~~~~~~~~~~~

One module holds the hosts, the middleware, and the origin that absolute URLs are built on.

.. code-block:: python
   :caption: config/hosts.py

   from django.http import HttpRequest

   SHOP_ORIGIN = "https://www.example.com"
   BLOG_ORIGIN = "https://blog.example.com"
   BLOG_HOST = "blog.example.com"
   BLOG_URLCONF = "config.blog_urls"

   def on_blog(request: HttpRequest) -> bool:
       return request.get_host().partition(":")[0] == BLOG_HOST

   class HostUrlconfMiddleware:
       def __init__(self, get_response):
           self._get_response = get_response

       def __call__(self, request):
           if on_blog(request):
               request.urlconf = BLOG_URLCONF
           return self._get_response(request)

   def origin(request: HttpRequest | None) -> str:
       if request is not None and on_blog(request):
           return BLOG_ORIGIN
       return SHOP_ORIGIN

:meth:`~django.http.HttpRequest.get_host` checks the host against ``ALLOWED_HOSTS``, so the middleware reads a name the project published.
A request of any other host keeps ``ROOT_URLCONF``.

Declare the URLconfs
~~~~~~~~~~~~~~~~~~~~

Place the middleware above ``LocaleMiddleware`` and ``CommonMiddleware``, which read ``request.urlconf`` for the language prefix and for the trailing slash.

.. code-block:: python
   :caption: config/settings.py

   ALLOWED_HOSTS = ["www.example.com", "blog.example.com"]

   MIDDLEWARE = [
       "django.middleware.security.SecurityMiddleware",
       "config.hosts.HostUrlconfMiddleware",
       "django.contrib.sessions.middleware.SessionMiddleware",
       "django.middleware.common.CommonMiddleware",
       "django.middleware.csrf.CsrfViewMiddleware",
       "django.contrib.auth.middleware.AuthenticationMiddleware",
       "django.contrib.messages.middleware.MessageMiddleware",
       "django.middleware.clickjacking.XFrameOptionsMiddleware",
   ]

   ROOT_URLCONF = "config.urls"

   NEXT_FRAMEWORK = {
       "URLCONFS": ["config.blog_urls"],
       "SITE": {"URL": "config.hosts.origin"},
   }

``ROOT_URLCONF`` needs no entry in ``URLCONFS``.
A literal ``SITE["URL"]`` would name one host in the canonical links and the sitemaps of both, so the callable answers the origin of the request, see :doc:`/content/topics/seo/site`.

.. warning::

   A URLconf left out of ``URLCONFS`` keeps its trees in ``next.urls``.
   The blog pages then answer on ``www.example.com``, and every request to ``blog.example.com`` raises ``UndeclaredUrlconfError``.

What each host answers
~~~~~~~~~~~~~~~~~~~~~~

.. list-table::
   :header-rows: 1
   :widths: 32 34 34

   * - Path
     - ``www.example.com``
     - ``blog.example.com``
   * - ``/``
     - ``shop/pages/page.py``
     - ``blog/pages/page.py``
   * - ``/cart/``
     - ``shop/pages/cart/page.py``
     - 404
   * - ``/posts/launch-day/``
     - 404
     - ``blog/pages/posts/[slug]/page.py``
   * - ``/_next/form/<uid>/``
     - The actions of the shop pages and the shared ones, 403 for an action of a blog page.
     - The actions of the blog pages and the shared ones, 403 for an action of a shop page.
   * - ``/sitemap.xml``
     - The pages of the shop, with ``shop/pages/sitemap.py`` present.
     - The pages of the blog, with ``blog/pages/sitemap.py`` present.
   * - ``/robots.txt``
     - The robots module of ``SEO["ROBOTS"]``, with the sitemap of the shop.
     - The robots module of ``SEO["ROBOTS"]``, with the sitemap of the blog.

A form posts to the host its page was rendered on, so neither host needs a rule for the other.
The sitemaps need ``django.contrib.sitemaps`` in ``INSTALLED_APPS``, see :doc:`/content/topics/seo/quickstart`.
``SEO["ROBOTS"]`` names one module for the project, and ``/robots.txt`` answers 404 without it.
A ``rules`` callable there reads the request to answer per host, see :doc:`/content/topics/seo/robots`.
Django reads ``handler404`` and the other error handlers from the URLconf of the request, so a host with a handler of its own defines it in its own module, see :doc:`customize-error-pages`.

Link to the other host
~~~~~~~~~~~~~~~~~~~~~~

:func:`~django.urls.reverse`, ``{% url %}``, and ``page_reverse`` read the URLconf of the request alone, so a blog page name raises ``NoReverseMatch`` on the shop host.
``page_reverse_in`` takes the URLconf to reverse in, and the origin of that host goes in front of the path.

.. code-block:: python
   :caption: shop/pages/page.py

   from config.hosts import BLOG_ORIGIN, BLOG_URLCONF

   from next import context
   from next.urls import page_reverse_in

   @context("launch_post_url")
   def launch_post_url() -> str:
       path = page_reverse_in(
           "blog", "posts/[slug]", {"slug": "launch-day"}, urlconf=BLOG_URLCONF
       )
       return f"{BLOG_ORIGIN}{path}"

The value is ``https://blog.example.com/posts/launch-day/``.
The client router leaves a link to another origin to the browser, which loads it as a document.

Verification
------------

List the routes of both URLconfs.

.. code-block:: bash
   :caption: shell

   uv run python manage.py routes

The ``URLconf`` column names the URLconf of each address.

.. code-block:: text
   :caption: manage.py routes

   URLconf           URL                 Name                  File                             Access
   config.urls       /                   shop:page_            shop/pages/page.py               -
   config.urls       /cart/              shop:page_cart        shop/pages/cart/page.py          -
   config.blog_urls  /                   blog:page_            blog/pages/page.py               -
   config.blog_urls  /posts/<str:slug>/  blog:page_posts_slug  blog/pages/posts/[slug]/page.py  -

A page listed under a URLconf it does not belong to is a tree that ``next.urls`` still routes, and a ``pages()`` include in its own URLconf moves it out.
Run ``uv run python manage.py check``, which judges the trees of every URLconf, and ``uv run python manage.py permissions /posts/launch-day/ --urlconf config.blog_urls`` for the access rule of one blog page.

Request one path under both hosts of the running server.

.. code-block:: bash
   :caption: shell

   curl -i -H 'Host: www.example.com' http://127.0.0.1:8000/posts/launch-day/
   curl -i -H 'Host: blog.example.com' http://127.0.0.1:8000/posts/launch-day/

The shop host answers 404 and the blog host answers the post.
A test sends the same header through its client, see :ref:`topics-testing-hosts`.

See also
--------

.. seealso::

   :doc:`serve-an-application-under-a-prefix` for ``pages()`` under a prefix of one host.
   :ref:`ref-urls-served` for the contract of ``pages()`` and ``request.urlconf``.
   :ref:`ref-settings-urlconfs` for the setting.
   :doc:`/content/topics/seo/sitemap-sections` for the sitemap of each URLconf.
   :doc:`/content/ref/management` for the columns of the commands.
   :repo:`shortener <tree/main/examples/shortener>` for a project that serves its short links from a second host.
