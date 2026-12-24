"""Where the form checks read their registrations from.

An action appears only as its `page.py` or `component.py` runs, so readers run both.
"""

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from next.forms.autodiscover import declare_every_action
from next.forms.base import outside_base_dir
from next.forms.dispatch.permissions import COMPONENT_MODULE
from next.forms.manager import form_action_manager
from next.forms.registration import RegistrationDiagnostics, registration_diagnostics
from next.pages.loaders import PAGE_MODULE


if TYPE_CHECKING:
    from collections.abc import Iterator

    from next.forms.backends import ActionMeta


def iter_registered_actions() -> "Iterator[ActionMeta]":
    """Yield every action meta from every configured form-action backend."""
    declare_every_action()
    for backend in form_action_manager.backends:
        yield from backend.iter_actions()


@dataclass(frozen=True, slots=True)
class FormSource:
    """A form class and the file its components resolve from.

    `anchor` is `None` for a form that any page may render.
    """

    form_class: type
    anchor: Path | None


def _render_anchor(meta: "ActionMeta") -> Path | None:
    """Return the file of the one page that renders the action, else None."""
    if meta.scope != "page" or not meta.file_path:
        return None
    path = Path(meta.file_path)
    return None if path.name == COMPONENT_MODULE else path


def iter_form_sources() -> "Iterator[FormSource]":
    """Yield every form class a check can read, the abstract ones first.

    A `form_class` factory and a `get_steps` override need a request, so they are out,
    and so is the abstract form of a package, which the project cannot edit.
    """
    for (file, _, _), form_class in tuple(diagnostics().abstract_forms.items()):
        if file is None or not outside_base_dir(file):
            yield FormSource(form_class, None)
    for meta in iter_registered_actions():
        anchor = _render_anchor(meta)
        if isinstance(meta.form_class, type):
            yield FormSource(meta.form_class, anchor)
        if meta.wizard_class is not None:
            for _step, step_class in meta.wizard_class.static_steps():
                yield FormSource(step_class, anchor)


def action_owners() -> set[Path]:
    """Return the `page.py` paths whose rule an action of their directory answers to."""
    return {
        Path(meta.file_path).parent / PAGE_MODULE for meta in iter_registered_actions()
    }


def diagnostics() -> RegistrationDiagnostics:
    """Return the registration diagnostics with every action declared first."""
    declare_every_action()
    return registration_diagnostics


__all__ = [
    "FormSource",
    "action_owners",
    "diagnostics",
    "iter_form_sources",
    "iter_registered_actions",
]
