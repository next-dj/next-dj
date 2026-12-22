.. _ref-utils:

Utils reference
===============

Module summary
--------------

``next.utils`` exposes ``resolve_base_dir``, ``classify_dirs_entries``, ``redirect_or_fallback``, and the ``PageRoot`` value object.
Other flat modules sit beside it.
``next.grammar`` holds the directory-name grammars that route groups and intercepting routes use, ``next.html`` a lexical HTML scan, ``next.reads`` the context names a template reads, and ``next.conf.durations`` the reader of a duration setting.

``resolve_base_dir`` returns ``settings.BASE_DIR`` coerced to ``pathlib.Path``, or ``None`` when it is unset, for backends that resolve project-relative paths.
``classify_dirs_entries`` splits a backend ``DIRS`` list into existing directory roots and plain skip-name segments, the same split the file router applies.
A ``DIRS`` that is no sequence of trees raises :class:`~next.errors.InvalidDirsError`, a bare string included, because iterating a string would split it into characters.

``PageRoot`` pairs a page tree with the label a report names it by and the key its co-located static files are named by.
``prefix`` is the route a ``pages()`` include places the tree under, in Django :func:`~django.urls.path` syntax, and ``None`` for a tree ``next.urls`` routes, and ``namespace`` is the URL namespace of its names, ``next`` unless a ``pages()`` include names another.
``route_trail(trail)`` returns the trail a page at the tree-relative ``trail`` routes by, prefix included.
It lives here rather than beside the router because the system checks build one too, and it is re-exported as ``next.urls.PageRoot`` for the router contract that produces it.

Grammar
-------

A directory named ``(name)`` is a route group and adds nothing to the URL, and ``next.grammar`` reads its name.
``ROUTE_GROUP_PATTERN`` is its grammar, a letter or ``_`` first and then letters, digits, ``_``, and ``-`` inside the parentheses.
``is_route_group(name)`` tells whether a directory name is a group, and ``strip_route_groups(raw_trail)`` returns a file-system trail with its group segments left out.

A directory named with a marker and a segment, such as ``(.)photo``, is an intercepting route.
``INTERCEPT_PATTERN`` is its grammar, one marker kind and then the segment it targets, where ``(.)`` names a sibling, ``(..)`` repeated once per level goes up, and ``(...)`` starts at the tree root.
``parse_intercept(name)`` returns the marker and the targeted segment of a directory name, or ``None`` when the name is no intercept.
``resolve_intercept(scope_trail, marker, rest)`` returns the URL trail the intercept targets from the group-free URL trail of the directory that holds it, or ``None`` when ``(..)`` climbs past the tree root.
``InterceptPage`` is the frozen value the walk reports for a page under an intercept directory, with the ``target_trail`` it sits over, its ``file``, the marked ``source`` directory, and the ``marker``.

Durations
---------

``parse_duration(value)`` of ``next.conf.durations`` returns the seconds a number of seconds or a ``"2s"`` or ``"500ms"`` literal names, up to ``MAX_DURATION``, one day, and raises :class:`~next.errors.DurationError` for anything else, a bare numeric string included, since it names no unit.

HTML scan
---------

``next.html`` reads markup the way a browser parser splits it into tags, without building a tree.
``open_elements(text)`` returns the lowercased name and the attributes of each element ``text`` leaves open, and comments, raw-text content, void elements, and a self-closing tag in ``svg`` or ``math`` markup leave none open.
``misrooted(body)`` returns how ``body`` misses a single root element, ``"loose text"`` or a count such as ``"2 root elements"``, and ``None`` when it has one.
``root_ends(body)`` returns where the name of each top-level element ends, the place a wrapper attribute goes, and whether text lies outside every element, and ``root_miss(ends, *, loose)`` turns that pair into the answer ``misrooted`` gives.
``VOID_ELEMENTS`` holds the start tags a parser never leaves open, obsolete ones included, and ``RAW_TEXT_ELEMENTS`` the elements whose content a parser reads as text up to their own end tag.

Shared machinery
----------------

``redirect_or_fallback(target, fallback, *, status=302)`` of ``next.utils`` redirects to ``target``, or to ``fallback`` when Django refuses it as a ``Location``.

The rest of ``next.utils`` is shared framework machinery and is excluded from the listing below.
It holds the page-tree walk described next, the listing and shape probes the router and the system checks share, and ``TreeSource`` with ``load_tree_source``, the one loader of a Python file at the top of a page tree.
``load_tree_source`` keeps any failure of that user code on the returned ``TreeSource`` for the checks to report, and ``TreeSource.stale()`` tells a watched process to read the file again.

Other flat modules at the root of the package, among them ``next.caches``, ``next.introspect``, ``next.discovery``, ``next.diagnostics``, ``next.stamps``, and ``next.seeding``, are framework-internal.
:doc:`/content/internals/overview` maps each one, :ref:`topics-failure-containment` states the policy ``FailureLog`` applies, and :ref:`internals-failure-log` covers its ``guard`` boundary.
``next.seeding`` holds the ``RenderFrame`` that seeds a render context, ``ambient_frame(frame)`` publishes one for the widgets a binder had no instance to reach, and ``current_ambient_frame()`` reads it.

.. _ref-utils-reads:

Template reads
--------------

``next.reads`` derives the context names a compiled template reads from the reads each node class declares, the analysis that decides which context callables a zone render runs, see :ref:`topics-context-zone-render`.
``register_node_reads(key, reader)`` declares the reads of a node class or of the function a simple, simple block, or inclusion tag compiles from, and a declaration for a class answers for its subclasses as well.
A reader takes the node and the running ``Reading`` and returns a ``Reads``, whose ``names`` hold the names the node reads and whose ``opaque`` holds the label of each node that may read any name.

``own_reads(node)`` returns the read of the arguments a node holds, and ``opaque(node)`` the read of a node that may read any name.
``Reading.template(template)`` and ``Reading.nodelist(nodelist)`` return the read of a template or a node list the node renders, and one read walks each template once.
The built-in Django tags carry their reads in the module, each matched by its exact class, so a subclass that reads the context in its own ``render`` declares its reads itself.
:ref:`topics-partial-rendering-extending-reads` walks a declaration for a third-party tag.

The page-tree walk
------------------

``walk_page_tree(tree_root, skip_dir_names=(), *, on_skipped_dir=None, on_intercept=None)`` yields ``(url_trail, page_file)`` pairs.
The ``url_trail`` is the group-free URL trail of the page relative to ``tree_root``, so ``pages/(auth)/login/page.py`` yields ``login``.
A group joins the level that holds it, and the children of that level are ranked together, see :doc:`/content/internals/url-router`.

``on_skipped_dir(child, tree_root, scope_trail)`` runs for each directory the walk refuses, such as a ``_components`` folder.
Its ``scope_trail`` is the raw file-system trail of the holding directory with the groups kept, which is what scopes a components folder to the subtree below the group that holds it.
The raw trail of a yielded page is ``page_file.parent.relative_to(tree_root)``.
``on_intercept(intercept_page)`` receives an ``InterceptPage`` for each page under an intercept directory, and the walk never yields such a page as a route.
A group inside an intercept directory flattens, and an intercept inside an intercept is not read.

Public API
----------

.. automodule:: next.utils
   :members: resolve_base_dir, classify_dirs_entries, redirect_or_fallback, PageRoot

.. automodule:: next.grammar
   :members: ROUTE_GROUP_PATTERN, INTERCEPT_PATTERN, is_route_group, strip_route_groups, parse_intercept, resolve_intercept, InterceptPage

.. automodule:: next.html
   :members:

.. automodule:: next.reads
   :members: register_node_reads, Reads, Reading, own_reads, opaque

.. automodule:: next.conf.durations
   :members:

See also
--------

.. seealso::

   :doc:`/content/topics/file-router` documents the ``DIRS`` semantics that ``classify_dirs_entries`` supports.
