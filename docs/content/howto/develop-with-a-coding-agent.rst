.. _howto-develop-with-a-coding-agent:

Develop with a coding agent
===========================

Problem
-------

A coding agent works in a next.dj project and writes code from memory.
It confuses next.dj with Next.js, invents tag and function names, or falls back to hand-written Django views.

Solution
--------

The ``next.dj`` package ships an official skill in the open `Agent Skills <https://agentskills.io>`__ format, a set of Markdown files an agent loads on demand.
Link the skill into the project once.
The link points into the installed package, so an upgrade of next.dj upgrades the skill with it.

Walkthrough
-----------

Install next.dj into the project environment first, see :doc:`/content/intro/install`.

Link the skill
~~~~~~~~~~~~~~

Run the command in the folder that holds ``pyproject.toml``.
`library-skills <https://library-skills.io>`__ finds the skills inside the installed dependencies and links the chosen one.

.. code-block:: bash
   :caption: shell

   uvx library-skills install --skill next-dj-development --yes

The skill appears as ``.agents/skills/next-dj-development``, the folder most agents read.
An agent that reads only ``.claude/skills`` needs one more flag, and the command then links the skill in both places.

.. code-block:: bash
   :caption: shell

   uvx library-skills install --skill next-dj-development --claude --yes

Restart the agent if it does not list the skill.

The link is relative and points into ``.venv``, so it can be committed.
It resolves for a colleague once ``uv sync`` has created the environment with the same Python version, because its path holds that version, for example ``python3.14``.
Pin the version in ``.python-version``, and run ``uvx library-skills --yes`` after a change to repair the link.

.. note::

   Add ``--copy`` on a system without symbolic links.
   A copy does not follow the package, and the command does not replace an existing one.
   After an upgrade of next.dj, delete the copied folder and run the command again.

Point the agent at the skill
~~~~~~~~~~~~~~~~~~~~~~~~~~~~

An agent chooses a skill by its name and description, and it may skip one it needs.
A short instruction in the ``AGENTS.md`` of the repository makes the choice reliable, because most agents read that file when they start.

.. code-block:: markdown
   :caption: AGENTS.md

   ## next.dj

   This project uses next.dj, a full-stack framework on top of Django. It is not Next.js.

   Before you change a page, layout, component, form or `.djx` template, load the `next-dj-development` skill from `.agents/skills/next-dj-development/SKILL.md` and read the reference it names for the task.

   After a change run `uv run python manage.py check --fail-level WARNING` and `uv run pytest`.

Keep the conventions of the project itself in the same file, such as its applications, its scope dependency, and its shared components.
An agent that reads ``CLAUDE.md`` may skip ``AGENTS.md`` when the repository has both.
A line that reads ``@AGENTS.md`` in ``CLAUDE.md`` imports it there.

Give the agent a task
~~~~~~~~~~~~~~~~~~~~~

Describe the result and the access rule, and leave the choice of the mechanism to the skill.

.. code-block:: text
   :caption: a request

   Add a page where a signed-in user searches their own notes.
   The list filters while they type and works without JavaScript.
   Write the tests.

Verification
------------

- The file ``.agents/skills/next-dj-development/SKILL.md`` opens.
  When the command answered ``No skills selected.``, next.dj is missing from the environment of the project or predates the skill, so install or upgrade it first.
- The agent names ``next-dj-development`` when asked which skills it has.
- ``uv run python manage.py check`` stays clean after the first change the agent makes.
- ``uv run python manage.py permissions`` shows the intended access for every page and action the agent added.

See also
--------

.. seealso::

   :doc:`/content/intro/install` for the environment the skill is read from.
   :doc:`adopt-in-an-existing-project` for moving a Django project over one section at a time.
   :doc:`/content/ref/system-checks` for the codes the agent meets while it verifies a change.
