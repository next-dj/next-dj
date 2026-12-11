"""Check codes of the scripts area."""

from typing import Final

from next.checks import CheckCode


E_SCRIPTS_MODULE_INVALID: Final = CheckCode("next.scripts.E001")
"""A `scripts.py` fails to import or its `scripts` holds a non-`Script` value.

A failed import means its tree runs none of its scripts, and a stray value means the
tree runs only the `Script` values it holds. The message names the import error or the
stray type, and the pages keep rendering meanwhile.
"""

E_SCRIPTS_NAME_DUPLICATE: Final = CheckCode("next.scripts.E002")
"""A `scripts.py` declares one script name twice."""

E_SCRIPT_WITHOUT_SOURCE: Final = CheckCode("next.scripts.E003")
"""A script carries neither `src` nor `init`."""

E_SCRIPT_RUNTIME_OFF: Final = CheckCode("next.scripts.E004")
"""A script loads through the runtime while the policy keeps it off every page.

The script loads by a gated category or an `IDLE`, `INTERACTION`, or `MANUAL` strategy,
while `NEXT_JS_OPTIONS["policy"]` keeps the runtime off every page.
"""

E_SCRIPT_CATEGORY_UNLISTED: Final = CheckCode("next.scripts.E005")
"""A script names a category `CONSENT["CATEGORIES"]` does not list.

No visitor can grant it. Silent while `next.consent.E007` reports the list.
"""

E_SCRIPT_SRC_INVALID: Final = CheckCode("next.scripts.E006")
"""A script `src` is neither an http or https URL nor a name a finder answers.

A name a staticfiles finder answers is accepted. The rejected values are another scheme,
a scheme-relative URL, an absolute path, or a name that climbs out of the static root.
"""

E_SCRIPT_INIT_UNSAFE: Final = CheckCode("next.scripts.E007")
"""A script `init` holds markup that the HTML parser reads as a tag.

It holds `</script` or `<script` followed by whitespace, `/`, or `>`, or holds `<!--`,
so the element closes early or hides the rest of the page.
"""

E_SCRIPT_ATTRIBUTE_INVALID: Final = CheckCode("next.scripts.E008")
"""A script carries an attribute outside the allowed set.

The allowed ones are `integrity`, `crossorigin`, `referrerpolicy`, and the lower-case
`data-*` names, except `data-next-script` which the framework writes itself.
"""

E_SCRIPT_STRATEGY_INVALID: Final = CheckCode("next.scripts.E009")
"""A script names a strategy outside `Strategy`."""

W_SCRIPT_CONSENTED_CATEGORY_UNLISTED: Final = CheckCode("next.scripts.W001")
"""A `{% #consented %}` block names a category `CONSENT["CATEGORIES"]` does not list.

The block is on a composed page, a component it reaches, or a template it includes, and
names the category by a literal. No visitor can grant it and the block always renders
its `else` branch. A category named by a variable is not read, and under `DEBUG` a
render logs such a category at most once every ten minutes. Silent while `CONSENT` is
unset, which `next.scripts.W004` reports, or while `next.consent.E007` reports the list.
"""

W_SCRIPT_GATED_BLOCKING: Final = CheckCode("next.scripts.W002")
"""A gated script loads `BLOCKING` while consent may render on the client.

It loads after the page there and blocks nothing.
"""

W_SCRIPT_SRC_PLAIN_HTTP: Final = CheckCode("next.scripts.W003")
"""A script loads its `src` over plain HTTP, which a https page blocks as mixed content.

The check carries `deploy=True`.
"""

W_SCRIPT_CONSENTED_WITHOUT_CONSENT: Final = CheckCode("next.scripts.W004")
"""`{% #consented %}` renders while `NEXT_FRAMEWORK` holds no `CONSENT` entry.

The block renders on a composed page. A partial response carries no consent state, so a
block that a patch brings in stays hidden there.
"""

__all__ = [
    "E_SCRIPTS_MODULE_INVALID",
    "E_SCRIPTS_NAME_DUPLICATE",
    "E_SCRIPT_ATTRIBUTE_INVALID",
    "E_SCRIPT_CATEGORY_UNLISTED",
    "E_SCRIPT_INIT_UNSAFE",
    "E_SCRIPT_RUNTIME_OFF",
    "E_SCRIPT_SRC_INVALID",
    "E_SCRIPT_STRATEGY_INVALID",
    "E_SCRIPT_WITHOUT_SOURCE",
    "W_SCRIPT_CONSENTED_CATEGORY_UNLISTED",
    "W_SCRIPT_CONSENTED_WITHOUT_CONSENT",
    "W_SCRIPT_GATED_BLOCKING",
    "W_SCRIPT_SRC_PLAIN_HTTP",
]
