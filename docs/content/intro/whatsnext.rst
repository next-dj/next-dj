.. _intro-whatsnext:

What to read next
=================

The tutorial covers the core flow.
After :doc:`tutorial07`, read the topics, then the how-to guides, then the reference, then the internals for depth beyond the Notes walkthrough.

- :doc:`/content/topics/index` explains each subsystem.
- :doc:`/content/howto/index` answers task-shaped questions.
- :doc:`/content/ref/index` lists modules, decorators, settings, and checks.
- :doc:`/content/internals/index` traces pipelines under the hood.
- :doc:`/content/deployment/index` and :doc:`/content/security/index` cover operations.
- :doc:`/content/misc/examples` catalogues the repository ``examples/`` projects with links and doc cross-references.

Learning paths
--------------

First full-stack app
~~~~~~~~~~~~~~~~~~~~

1. :doc:`install`
2. :doc:`tutorial01` through :doc:`tutorial07`
3. :doc:`/content/topics/file-router`
4. :doc:`/content/topics/context` and :doc:`/content/topics/dependency-injection`
5. :doc:`/content/topics/forms/index`
6. :doc:`/content/topics/partial-rendering/index`
7. :doc:`/content/topics/boundaries/index` and :doc:`/content/topics/router/index`
8. :doc:`/content/topics/assets/index`
9. :doc:`/content/topics/access` and :doc:`/content/topics/permissions`
10. :doc:`/content/topics/seo/index`
11. :doc:`/content/topics/realtime`
12. :doc:`/content/topics/caching`
13. :doc:`/content/deployment/checklist`

Customize the pipeline
~~~~~~~~~~~~~~~~~~~~~~

1. :doc:`/content/topics/extending`
2. :doc:`/content/howto/extend-a-default-backend` and :doc:`/content/howto/write-a-page-backend`
3. :doc:`/content/howto/write-a-form-action-backend` and :doc:`/content/howto/add-a-page-declaration`
4. :doc:`/content/howto/declare-your-own-check-codes` and :doc:`/content/howto/write-a-vendor-adapter`
5. :doc:`/content/topics/assets/backends` and :doc:`/content/topics/forms/backends`
6. :doc:`/content/topics/signals` and :doc:`/content/howto/observe-framework-signals`
7. :doc:`/content/internals/overview`
8. :doc:`/content/internals/action-dispatch` and :doc:`/content/internals/component-pipeline`
9. :doc:`/content/howto/add-a-custom-template-loader` and :doc:`/content/howto/write-a-broker-backend`

The *Extend the framework* group of :doc:`/content/howto/index` holds every guide that writes a backend, a provider, an adapter, a declaration, or a check code.

Multi-tenant or multi-project setup
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

1. :doc:`/content/topics/multi-project`
2. :doc:`/content/howto/share-components-across-projects`
3. :doc:`/content/howto/scope-requests-per-tenant`
4. :doc:`/content/topics/dependency-injection`
5. :doc:`/content/deployment/settings`

Community
---------

Source code lives in the `next.dj repository`_.

.. _`next.dj repository`: https://github.com/next-dj/next-dj

File a repository issue when something is unclear, when a bug shows up, or to propose a feature.
A company or a person that wants to sponsor the project opens one as well, see :ref:`misc-project-status-sponsoring`.
Contributions to the code and to the documentation are welcome, and :doc:`/content/contributing/index` describes the workflow and the gates a pull request passes.
A package that extends next.dj from outside builds on the seams of :doc:`/content/topics/extending`, and :doc:`/content/internals/adding-an-area` describes the contract a new subsystem inside the framework meets.
