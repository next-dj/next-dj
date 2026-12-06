"""The `check-codes` directive, which renders the code table of one area from code."""

from collections.abc import Iterator
from contextlib import contextmanager
from types import ModuleType

from docutils import nodes
from docutils.parsers.rst import roles
from docutils.statemachine import StringList
from sphinx.application import Sphinx
from sphinx.errors import PycodeError
from sphinx.pycode import ModuleAnalyzer
from sphinx.roles import XRefRole
from sphinx.util import logging
from sphinx.util.docutils import SphinxDirective, register_role, switch_source_input
from sphinx.util.parsing import nested_parse_to_nodes
from sphinx.util.typing import ExtensionMetadata

from next.apps import areas
from next.checks import CheckCode, declared_codes


logger = logging.getLogger(__name__)

SEVERITY = "CEWID"

OBJECT_TYPE = "checkcode"


class CheckCodes(SphinxDirective):
    """Render the check codes of one area as a table, errors first, then warnings."""

    required_arguments = 1

    def run(self) -> list[nodes.Node]:
        """Build the table of the area the argument names, or warn and build nothing."""
        module = self._module(self.arguments[0])
        if module is None:
            return []
        try:
            analyzer = ModuleAnalyzer.for_module(module.__name__)
            analyzer.analyze()
        except PycodeError as error:
            self._warn(f"the source of {module.__name__} does not parse: {error}")
            return []
        self.env.note_dependency(analyzer.srcname)
        codes = sorted(
            declared_codes(module).items(),
            key=lambda item: (SEVERITY.index(item[1].id[-4]), item[1].id),
        )
        if not codes:
            self._warn(f"{module.__name__} declares no check code")
            return []
        body = nodes.tbody()
        for name, code in codes:
            body += self._row(code, f"{module.__name__}.{name}", analyzer)
        group = nodes.tgroup("", cols=2)
        group += nodes.colspec(colwidth=1)
        group += nodes.colspec(colwidth=1)
        group += nodes.thead("", _header())
        group += body
        table = nodes.table("", group, classes=["colwidths-auto"])
        self.set_source_info(table)
        return [table]

    def _module(self, label: str) -> ModuleType | None:
        name = f"next.{label}.codes"
        for module in areas.CODE_MODULES:
            if module.__name__ == name:
                return module
        if label in {manifest.name for manifest in areas.MANIFESTS}:
            self._warn(
                f"the manifest of the {label} area names no codes module, "
                f"so {name} is not in next.apps.areas.CODE_MODULES"
            )
        else:
            labels = ", ".join(
                sorted(m.__name__.split(".")[1] for m in areas.CODE_MODULES)
            )
            self._warn(
                f"no area is labelled {label!r}, the areas with codes are {labels}"
            )
        return None

    def _row(
        self, code: CheckCode, constant: str, analyzer: ModuleAnalyzer
    ) -> nodes.row:
        row = nodes.row()
        anchor = nodes.make_id(code.id)
        if anchor in self.state.document.ids:
            self._warn(f"the anchor {anchor} of {code.id} is taken by another target")
        else:
            row["ids"].append(anchor)
            self.state.document.set_id(row)
            std = self.env.domains.standard_domain
            std.note_object(OBJECT_TYPE, code.id, anchor, location=self.get_location())
        row += nodes.entry("", nodes.paragraph("", "", nodes.literal(code.id, code.id)))
        row += nodes.entry("", *self._condition(code, constant, analyzer))
        return row

    def _condition(
        self, code: CheckCode, constant: str, analyzer: ModuleAnalyzer
    ) -> list[nodes.Node]:
        lines = analyzer.attr_docs.get(("", constant.rpartition(".")[2]))
        if lines is None:
            self._warn(f"{constant} ({code.id}) has no docstring")
            return []
        if not any(line.strip() for line in lines):
            self._warn(f"{constant} ({code.id}) has an empty docstring")
            return []
        content = StringList(
            list(lines), source=f"{analyzer.srcname}:docstring of {constant}"
        )
        context = self.env.ref_context
        saved: dict[str, object] = {
            key: context.pop(key) for key in ("py:module", "py:class") if key in context
        }
        context["py:module"] = analyzer.modname
        try:
            with switch_source_input(self.state, content), self._literal_default_role():
                return nested_parse_to_nodes(
                    self.state, content, allow_section_headings=False
                )
        finally:
            context.pop("py:module")
            context.update(saved)

    @contextmanager
    def _literal_default_role(self) -> Iterator[None]:
        """Make `literal` the default role as `default-role` does, until the exit."""
        language, reporter = self.state_machine.language, self.state.reporter
        previous, _ = roles.role("", language, self.lineno, reporter)
        literal, _ = roles.role("literal", language, self.lineno, reporter)
        document = self.env.current_document
        previous_name = document.default_role
        register_role("", literal)
        document.default_role = "literal"
        try:
            yield
        finally:
            register_role("", previous)
            document.default_role = previous_name

    def _warn(self, message: str) -> None:
        logger.warning(message, location=self.get_location())


def _header() -> nodes.row:
    row = nodes.row()
    for title in ("Code", "Condition"):
        row += nodes.entry("", nodes.paragraph("", title))
    return row


def setup(app: Sphinx) -> ExtensionMetadata:
    """Register the directive and the `checkcode` role that links to one of its rows."""
    app.add_crossref_type(OBJECT_TYPE, OBJECT_TYPE, objname="system check code")
    role = XRefRole(warn_dangling=True)
    app.add_role_to_domain("std", OBJECT_TYPE, role, override=True)
    app.add_directive("check-codes", CheckCodes)
    return {"version": "1", "parallel_read_safe": True, "parallel_write_safe": True}
