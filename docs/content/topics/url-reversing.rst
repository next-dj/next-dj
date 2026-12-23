.. _topics-url-reversing:

URL reversing
=============

next.dj generates a URL name for every file-routed page.

.. contents::
   :local:
   :depth: 2

Overview
--------

File-routed pages register Django URL names of the form ``next:page_<segments>``.
Those names work with the standard ``django.urls.reverse`` function.
``page_reverse`` accepts the directory template instead of the computed name, and reads ``URL_NAME_TEMPLATE`` itself so it keeps working when the prefix changes.
See :doc:`file-router` for the segment-naming rules and the ``URL_NAME_TEMPLATE`` setting.
``page_reverse_lazy`` defers the resolution to the first coercion to ``str``, for values built at class-definition time.

``with_query`` composes the query string of a URL that already exists.
Pass keyword arguments to add or replace query parameters, pass ``None`` to remove a key, pass a list or tuple to repeat a key.

page_reverse
------------

The helper takes a path template that mirrors the directory tree.
A bracket segment is written exactly as the directory spells it, converter prefix included, because the URL name is computed from the raw segment text.
The keyword argument that carries the captured value is named after the parameter alone, so ``[int:post_id]`` in the template pairs with ``post_id=7`` in the call.

.. code-block:: python
   :caption: examples

   from next.urls import page_reverse

   # pages/page.py
   page_reverse()                              # "/"

   # pages/blog/page.py
   page_reverse("blog")                        # "/blog/"

   # pages/posts/[slug]/page.py
   page_reverse("posts/[slug]", slug="hello")  # "/posts/hello/"

   # pages/posts/[int:post_id]/page.py
   page_reverse("posts/[int:post_id]", post_id=7)  # "/posts/7/"

The template is normalised through the same parser the router uses for URL name generation, which collapses the slashes, brackets, colons, and hyphens into underscores and leaves everything between them alone.
A template that drops the converter prefix therefore computes a different name and raises ``NoReverseMatch``.

The resulting segment string is fed into ``URL_NAME_TEMPLATE`` before the lookup.
The default ``page_{name}`` yields ``next:page_posts_slug``.
Changing ``URL_NAME_TEMPLATE`` changes the name ``page_reverse`` resolves against without any call-site edits.
See :doc:`file-router` for the setting and the segment-naming rules.

Route groups
~~~~~~~~~~~~

A route group is a directory name that leaves the URL and the URL name, see :ref:`topics-file-router-route-groups`.
The template names the directory without the group.

.. code-block:: python
   :caption: route groups

   # pages/(auth)/login/page.py
   page_reverse("login")           # "/login/"

The spelling that includes the group computes a name no page has and raises ``NoReverseMatch``.

.. code-block:: python
   :caption: the group spelling

   page_reverse("(auth)/login")    # raises NoReverseMatch

Namespace override
~~~~~~~~~~~~~~~~~~

The default namespace is ``next``, the ``app_name`` that ``next.urls`` declares for Django's namespacing.
It is a fixed constant rather than a setting, so a call that targets another namespace passes the ``namespace`` keyword.
``page_reverse`` joins ``namespace`` to the computed URL name with a colon and hands the single view name to ``django.urls.reverse``, so the value must name a Django URL namespace that already exists.
The ``next`` namespace exists because ``next.urls`` sets ``app_name = "next"``.
A second namespace exists when a ``pages()`` include places one application tree, as `Names of placed trees`_ below describes, or when ``next.urls`` is included again under an explicit ``namespace`` argument.

.. code-block:: python
   :caption: config/urls.py

   from django.urls import include, path

   urlpatterns = [
       path("", include("next.urls")),
       path("staff/", include("next.urls", namespace="staff")),
   ]

The second ``include`` republishes the whole page tree, the form action and CSRF endpoints, and the SEO routes under the new prefix.
``next.urls`` exposes one pattern list that holds every routed page beside the framework endpoints, and both includes read that same list.
Every page therefore answers on ``/<route>/`` and on ``/staff/<route>/``, and requests to ``/staff/_next/form/`` and ``/staff/_next/csrf/`` reach the framework views as well.

.. warning::

   Duplicating the public surface is rarely wanted, because every page then answers at two addresses and an access rule written against one path leaves the other reachable.
   To place a page under a second prefix, add the directory to the page tree so the route becomes ``staff/dashboard`` under a single include, or redirect the second path to the existing route with a plain Django view.

With that second include in place, ``page_reverse`` can target it.

.. code-block:: python
   :caption: secondary namespace

   page_reverse("dashboard", namespace="staff")  # "/staff/dashboard/"

The ``/staff/`` prefix comes from the ``path("staff/", ...)`` include, not from the ``namespace`` argument.
The ``namespace`` argument selects which copy of the tree ``reverse`` resolves against.
It does not narrow the set of routes an include publishes, because both includes publish the same set.

Passing a ``namespace`` that no Django include registers raises ``NoReverseMatch``.

Use ``page_reverse_in(namespace, path_template, kwargs)`` when the captured parameters arrive as a mapping.
The keyword form cannot carry a parameter named ``namespace``, and the mapping form can.

.. code-block:: python
   :caption: mapping form

   from next.urls import page_reverse_in

   page_reverse_in("staff", "log/[int:entry]", {"entry": 3})  # "/staff/log/3/"

Names of placed trees
~~~~~~~~~~~~~~~~~~~~~

A tree a URLconf places through ``pages()`` registers in a namespace named after the application label, or the ``namespace`` the call passes, and its names leave the prefix out.
A converter in the route above the include is a keyword argument all the same.

.. code-block:: python
   :caption: placed trees

   from next.urls import page_reverse

   # path("wallets/<int:wallet>/operations/", pages("wallets", "operations")) in config/urls.py
   page_reverse("", namespace="wallets", wallet=1)  # "/wallets/1/operations/"

   # path("staff/", pages("audit")) in config/urls.py
   page_reverse("", namespace="audit")     # "/staff/"
   page_reverse("log", namespace="audit")  # "/staff/log/"

See :ref:`topics-file-router-trees` for where each tree routes.

.. _topics-url-reversing-urlconf:

Names of another URLconf
~~~~~~~~~~~~~~~~~~~~~~~~

``page_reverse`` reads the active URLconf, as :func:`~django.urls.reverse` and ``{% url %}`` do.
That is the ``request.urlconf`` a middleware sets, or ``ROOT_URLCONF``, so a page that only another URLconf mounts raises ``NoReverseMatch``.
``page_reverse_in`` takes that URLconf as its ``urlconf`` argument.

.. code-block:: python
   :caption: a page of another host

   from next.urls import page_reverse_in

   # path("", pages("blog")) in config/blog_urls.py, served on blog.example.com
   page_reverse_in("blog", "posts/[slug]", {"slug": "launch-day"}, urlconf="config.blog_urls")
   # "/posts/launch-day/"

The answer is a path without a host, so a link to another host puts the origin in front of it, see :doc:`/content/howto/serve-a-subdomain-from-its-own-urlconf`.

When to use page_reverse instead of reverse
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

``django.urls.reverse("next:page_posts_slug", kwargs={"slug": "hello"})`` and ``page_reverse("posts/[slug]", slug="hello")`` are equivalent.
Use ``page_reverse`` when the call site references the directory tree, ``reverse`` when the call site already has the URL name in a variable.

The lazy variant
~~~~~~~~~~~~~~~~

``page_reverse_lazy`` takes the same arguments and defers the resolution until the value is first coerced to ``str``.
Use it in positions evaluated at class-definition time, before the URLconf is ready, such as ``Meta.success_url`` on a form class.
It pairs with ``page_reverse`` the way Django pairs :func:`~django.urls.reverse` with :func:`~django.urls.reverse_lazy`.

.. code-block:: python
   :caption: class-level URL

   from attachments.models import Attachment

   from next.forms import ModelForm
   from next.urls import page_reverse_lazy

   class AttachmentForm(ModelForm):
       class Meta:
           model = Attachment
           fields = ("title", "file")
           success_url = page_reverse_lazy("attachments")

with_query
----------

The helper takes a URL string and adds, replaces, or removes query parameters.

.. code-block:: python
   :caption: query manipulation

   from next.urls import with_query

   with_query("/search/", query="next.dj")
   # "/search/?query=next.dj"

   with_query("/search/?query=django", query="next.dj")
   # "/search/?query=next.dj"

   with_query("/search/?query=django&page=2", page=None)
   # "/search/?query=django"

   with_query("/filter/", tag=["python", "django"])
   # "/filter/?tag=python&tag=django"

   # An empty-valued parameter is preserved unless you pass that key.
   with_query("/search/?flag=", query="next.dj")
   # "/search/?flag=&query=next.dj"

``with_query`` preserves blank-valued keys such as ``flag=`` because it parses the existing query with blank values kept.
Pass the key explicitly to change or drop it.

Multi value keys
~~~~~~~~~~~~~~~~

Passing a list or tuple repeats the key in the output.
A scalar value replaces every existing entry for that key.

.. code-block:: python
   :caption: replace vs repeat

   with_query("/filter/?tag=python&tag=django", tag="rust")
   # "/filter/?tag=rust"

   with_query("/filter/?tag=python", tag=["python", "django"])
   # "/filter/?tag=python&tag=django"

   with_query("/filter/?tag=python&tag=django", tag=[])
   # "/filter/"

An empty list or tuple removes every entry for the key, equivalent to ``tag=None``.

Combining page_reverse and with_query
-------------------------------------

Compose both helpers when the base URL needs both reversal and query parameters.

.. code-block:: python
   :caption: filtered listing

   from next.urls import page_reverse, with_query

   def filtered_notes_url(*, tag: str | None = None, page: int = 1) -> str:
       base = page_reverse("notes")
       return with_query(base, tag=tag, page=page)

   filtered_notes_url(tag="python", page=2)
   # "/notes/?tag=python&page=2"

   filtered_notes_url(tag=None, page=1)
   # "/notes/?page=1"

The ``None`` value drops the key entirely.
This is convenient for building pagination links where the current filter may or may not be set.

Common patterns
---------------

Redirect after action
~~~~~~~~~~~~~~~~~~~~~

An action handler can return an ``HttpResponseRedirect`` to a reversed page URL.

.. code-block:: python
   :caption: notes/pages/page.py

   from django.http import HttpRequest, HttpResponseRedirect
   from notes.models import Note

   from next.forms import ModelForm
   from next.urls import page_reverse

   class CreateNoteForm(ModelForm):
       class Meta:
           model = Note
           fields = ("title", "body")

       def on_valid(self, request: HttpRequest) -> HttpResponseRedirect:
           self.save()
           return HttpResponseRedirect(page_reverse())

Building links in components
~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A component can compute a URL through ``@component.context``.

.. code-block:: python
   :caption: _components/note_link/component.py

   from notes.models import Note

   from next import component
   from next.urls import page_reverse

   @component.context("href")
   def href(note: Note) -> str:
       return page_reverse("notes/[int:id]", id=note.id)

Pagination
~~~~~~~~~~

``with_query`` is the natural home for pagination links because each page changes one parameter.

.. code-block:: python
   :caption: pagination helper

   from next.urls import with_query

   def page_link(request, page: int) -> str:
       return with_query(request.get_full_path(), page=page)

Testing
-------

``with_query`` is a pure stdlib helper.
It accepts a URL string and keyword arguments and returns a string, so a unit test can call it without configuring Django.

.. code-block:: python
   :caption: with_query test

   from next.urls import with_query

   def test_with_query_drops_none() -> None:
       assert with_query("/?a=1", a=None) == "/"

``page_reverse`` calls into the Django URL resolver, so the test process needs configured Django settings and a loaded URL configuration before the helper resolves anything.
Use ``pytest-django`` or call ``django.setup()`` once, then assert against the produced path.

.. code-block:: python
   :caption: page_reverse test

   from next.urls import page_reverse

   def test_page_reverse_empty() -> None:
       assert page_reverse() == "/"

Reading the query string back
-----------------------------

The helpers on this page write query strings.
To read them in a page or component, annotate a parameter with the ``DQuery[T]`` marker.
``with_query`` writes the query string that ``DQuery`` reads back, so the two helpers share one set of wire formats.

``DQuery[list[T]]`` accepts several wire formats for a repeated parameter, and ``with_query`` emits the repeated-key form when you pass a list.
To read a repeated parameter outside the resolver, call ``get_multi_values(request, name)`` from ``next.urls``, which returns every value for that key as a list.
Captured path segments are separate.
They flow through ``DUrl`` or plain URL kwargs as described in :doc:`dependency-injection`.

See :doc:`/content/howto/read-query-parameters` for the full typed-query walkthrough.

See also
--------

.. seealso::

   :doc:`file-router` for the URL name format and route shape.
   :doc:`/content/howto/reverse-urls` for a recipe-shaped walkthrough.
   :doc:`/content/ref/urls` for the full API.
