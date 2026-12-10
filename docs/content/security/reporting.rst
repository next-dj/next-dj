.. _security-reporting:

Reporting a vulnerability
=========================

The disclosure process is private and the maintainers acknowledge every report.
The canonical policy is :repo:`SECURITY.md <blob/main/SECURITY.md>`.

Where to report
---------------

Use the private :repo:`Security advisories <security/advisories>` form on the repository and click *Report a vulnerability*.
The advisory stays private between the reporter and the maintainers, who coordinate a patch there before public disclosure.

Public issues and pull requests are not the right channel.
A public report exposes users before a fix is available.

What to include
---------------

A complete report contains the following.

- Include dependency versions that match your environment, for example a lock file or the output of ``pip freeze``.
- Name the affected subsystem, for example pages, components, forms, urls, partial, permissions, realtime, seo, site, assets, deps, server, or conf.
- Add a reproducible test case or at minimum a step by step description.
- Describe the observed impact, including any account or data exposure.
- Suggest mitigations if you have any.

A reproducible test case shortens the triage time considerably.

Safe harbour
------------

Research conducted in good faith under this policy draws no legal action from the maintainers.
Good faith means that the research avoids privacy violations, that it destroys no data, and that it does not interrupt service for anyone else.
Research that stays inside those conditions and follows the reporting route above is covered, and research that steps outside them is not.

What happens next
-----------------

The maintainers acknowledge receipt as soon as their availability allows and follow up with an initial assessment.
No service level applies to that time, as :ref:`misc-project-status-maintainers` states.
A fix is prepared and released once the assessment confirms the issue.
A coordinated public disclosure happens after the fix is available.
The maintainers may ask follow-up questions or ask the reporter to retest a proposed fix.

Fixes land on the latest release line, and an older line is best effort only.
A deployment that needs the fix of an undisclosed vulnerability on an older line asks for it inside the private advisory, so the request reveals nothing before the fix is public.
After disclosure a backport request goes to a repository issue.

The distribution carries the Alpha development-status classifier, so a deployment pins an exact release and reads the release notes of each upgrade for security fixes, see :doc:`/content/misc/project-status`.

Out of scope
------------

Third-party applications built with next.dj are out of scope unless the flaw is in next.dj itself.

See also
--------

.. seealso::

   :doc:`/content/contributing/index` for the broader contribution process.
   :doc:`overview` for the broader security picture.
