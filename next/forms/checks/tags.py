"""System checks for the action names `{% form %}` tags spell in templates."""

from collections.abc import Iterator
from pathlib import Path

from django.core.checks import CheckMessage, Tags
from django.template import Template
from django.template.base import NodeList

from next.checks import NEXT, register
from next.components.nodes import ComponentTagNode
from next.forms.codes import E_FORMS_ACTION_UNKNOWN
from next.forms.errors import FormActionNotFoundError
from next.forms.manager import form_action_manager, resolve_page_anchor
from next.forms.nodes import FormNode
from next.pages.checks.composed import component_templates, iter_composed_pages
from next.utils import child_nodelists

from .csrf import literal_action
from .sources import iter_registered_actions


def _forms(nodelist: NodeList, *, slotted: bool) -> Iterator[tuple[FormNode, bool]]:
    """Yield every `{% form %}` with whether a component call holds it in its body."""
    for node in nodelist:
        if isinstance(node, FormNode):
            yield node, slotted
        inner = slotted or isinstance(node, ComponentTagNode)
        for child in child_nodelists(node):
            yield from _forms(child, slotted=inner)


def _missing(name: str, page_path: str | None) -> FormActionNotFoundError | None:
    """Return the error a render raises for `name` under `page_path`, else None."""
    try:
        form_action_manager.require_action_meta(name, page_path=page_path)
    except FormActionNotFoundError as exc:
        return exc
    return None


def _reached(name: str, anchor: Path) -> bool:
    """Return whether the page or the target it serves over declares `name`."""
    return resolve_page_anchor(name, str(anchor))[1] is not None


def _unknown(
    anchor: Path, template: Template, registered: set[str], *, page: bool
) -> Iterator[CheckMessage]:
    """Yield `next.forms.E027` per literal action name a render of `template` misses.

    A tag slotted or outside a page template passes once any scope registers the name.
    """
    for node, slotted in _forms(template.nodelist, slotted=False):
        name = literal_action(node)
        if name is None:
            continue
        scope = str(anchor) if page and not slotted else None
        if scope is None and name in registered:
            continue
        missing = _missing(name, scope)
        if missing is None or (page and _reached(name, anchor)):
            continue
        yield E_FORMS_ACTION_UNKNOWN.emit(
            f"{anchor} renders {{% form {name!r} %}}, which fails at render time. "
            f"{missing}",
            obj=str(anchor),
        )


@register(Tags.templates, NEXT)
def check_unknown_form_actions(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Refuse a `{% form %}` whose literal action name no registered action answers.

    An intercept page also reaches the actions of its target, as its render does.
    """
    components = component_templates()
    registered = {meta.name for meta in iter_registered_actions()}
    messages = [
        message
        for anchor, template in iter_composed_pages()
        for message in _unknown(anchor, template, registered, page=True)
    ]
    messages.extend(
        message
        for anchor, template in components.items()
        for message in _unknown(anchor, template, registered, page=False)
    )
    return messages


__all__ = ["check_unknown_form_actions"]
