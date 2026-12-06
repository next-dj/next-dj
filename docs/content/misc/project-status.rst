.. _misc-project-status:

Project status
==============

This page states what a project can rely on when it depends on next.dj.
It covers the public API surface, the ``NEXT_FRAMEWORK`` settings contract, the supported Python and Django releases, who maintains and sponsors it, the licence, and where a change reaches the reader.

.. contents::
   :local:
   :depth: 1

Maturity
--------

The framework is under active development, and the distribution carries the Alpha development-status classifier to say so.
A deployment therefore pins an exact release and re-reads this page before it upgrades.
Run ``uv run python manage.py check`` after an upgrade, because the framework reports a configuration mistake with a code and a hint, as :doc:`/content/ref/system-checks` describes.

What that classifier does not describe is how the code is held, which is the part a reader evaluating the project can verify.
Every merge passes the coverage, typing, benchmark, and bundle budget gates, and :doc:`/content/contributing/quality-gates` states what each gate measures and which command reproduces it.

Who maintains next.dj
---------------------

The project is maintained through the repository by its contributors and sponsored by `Evrone <https://evrone.com>`_, and it carries no funded support contract.
Issues, pull requests, and security advisories are read, and the time to a first response depends on maintainer availability rather than on a service level the project promises, which :repo:`CONTRIBUTING.md <blob/main/CONTRIBUTING.md>` states in the same terms.
A report that carries a reproducible case is answered soonest, because triage is the step availability constrains most.
A deployment that needs a guaranteed response time plans for reading the code itself, which the MIT licence permits without restriction.

Sponsoring next.dj
------------------

Sponsorship is welcome.
It funds maintainer time, the resource that triage, review, and the response time above depend on.
A company or a person that wants to sponsor the project reaches the maintainers through a repository issue.

What counts as public API
-------------------------

Top-level ``next.*`` exports and the modules documented under :doc:`/content/ref/index` are public, and a name with a leading underscore is internal, as :ref:`faq-safe-symbols` states.

How NEXT_FRAMEWORK keys change
------------------------------

:doc:`/content/ref/settings` lists every key, its default, and its accepted shape, and that page is the contract.
The framework merges those defaults under the project dict, so a key a project never sets keeps the documented default and an upgrade that adds a key leaves an existing configuration working.
``manage.py check`` validates the shape of ``NEXT_FRAMEWORK`` itself under four codes, and per-key checks add their own, see :doc:`/content/ref/system-checks`.

.. list-table:: Settings check codes
   :header-rows: 1
   :widths: 30 70

   * - Code
     - Reported for
   * - :checkcode:`next.conf.E001`
     - An unknown key, at the top level or inside a scope.
   * - :checkcode:`next.conf.E002`
     - A value whose type the settings merge would discard.
   * - :checkcode:`next.conf.E003`
     - A ``NEXT_FRAMEWORK`` that is no dict at all.
   * - :checkcode:`next.conf.W001`
     - A non-bool value for a bool flag.

A misspelled or unknown key therefore fails a check run instead of degrading a deployment silently.
See :doc:`/content/deployment/settings` for the values a production deployment sets explicitly.

Supported Python and Django
---------------------------

The *Requirements* list in :doc:`/content/intro/install` names the supported Python and Django releases in one place.
Continuous integration installs the built wheel and runs the full test suite against every combination that list names.
:doc:`/content/contributing/quality-gates` describes how that matrix runs.

Where a change is announced
---------------------------

The repository ships no changelog file.
A change in behaviour lands with the pull request that makes it, and the pull request checklist requires the documentation to change in the same pull request.
A release is published to the Python Package Index from a version tag, so the distribution history there records what shipped.
A project that tracks changes closely follows the repository pull requests and re-reads the manual page for the subsystem it depends on.

The manual is built from the development branch, so it can describe work that no published release carries yet.
Every page names the version it was built from in the site header.
A reader who needs the manual for an installed distribution compares that stamp with the installed version and follows the repository pull requests for whatever the two do not share.

Security fixes
--------------

Security fixes are applied to the latest release line when practical, and the repository security policy asks a project to run the latest stable release.
A vulnerability is reported through the repository security advisories rather than through a public issue or pull request comment.
See :doc:`/content/security/reporting` for the process, the response expectations, and what falls outside the program.

Licence
-------

next.dj is released under the MIT licence, and :repo:`LICENSE <blob/main/LICENSE>` in the repository carries the full text.
The licence permits use, modification, and redistribution, including inside commercial work, and it ships the software without warranty.

See also
--------

.. seealso::

   :doc:`/content/topics/partial-rendering/limitations` for the boundaries the current model states about itself.
   :doc:`/content/faq/general` for the rules that define the safe import surface.
   :doc:`/content/contributing/quality-gates` for what every change passes before it merges.
