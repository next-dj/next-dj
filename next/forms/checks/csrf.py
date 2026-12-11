"""System checks for how a page delivers the CSRF token and how actions enforce it."""

from __future__ import annotations

from typing import TYPE_CHECKING, Final, cast

from django.conf import settings
from django.core.checks import CheckMessage, Tags

from next.checks import NEXT, register
from next.csrf import CsrfDelivery, csrf_delivery
from next.forms.autodiscover import declare_every_action
from next.forms.backends import CSRF_ENFORCED_ATTR
from next.forms.codes import (
    E_FORMS_ACTION_ROUTE_CSRF_EXEMPT,
    W_FORMS_CSRF_EAGER_SHARED_PAGE,
    W_FORMS_CSRF_FIELD_DEFERRED,
)
from next.forms.manager import form_action_manager
from next.forms.nodes import FormNode
from next.pages.checks.composed import iter_composed_pages
from next.pages.checks.responses import renders_runtime, shared_pages, shared_warning
from next.utils import middleware_listed


if TYPE_CHECKING:
    from pathlib import Path

    from django.template.base import Template


def literal_action(node: FormNode) -> str | None:
    """Return the action name a `{% form %}` spells as a quoted literal."""
    expression = node.action_expr
    name = expression.var
    return name if isinstance(name, str) and not expression.filters else None


def _posts_bare(node: FormNode, page_path: Path) -> bool:
    """Whether a `{% form %}` may post without the runtime, so without a token field.

    A form whose action is not a literal, or names no registered action, may.
    """
    name = literal_action(node)
    meta = (
        None
        if name is None
        else form_action_manager.get_action_meta(name, page_path=str(page_path))
    )
    return meta is None or not meta.requires_runtime


def _forms(template: Template) -> list[FormNode]:
    """Return every `{% form %}` node of a composed page template."""
    return cast("list[FormNode]", template.nodelist.get_nodes_by_type(FormNode))


def _eager_csrf(
    page_path: Path, template: Template, forms: list[FormNode]
) -> CheckMessage | None:
    """Return `next.forms.W010` for a shared page whose HTML carries the CSRF token."""
    if csrf_delivery() is not CsrfDelivery.EAGER:
        return None
    if not forms and not renders_runtime(template):
        return None
    return shared_warning(
        page_path,
        "CSRF_DELIVERY is 'eager' and it renders a {% form %} or the runtime, so "
        "every response sets the CSRF cookie and is sent with Cache-Control: "
        "private. Set CSRF_DELIVERY to 'auto'.",
        W_FORMS_CSRF_EAGER_SHARED_PAGE,
    )


_BARE_FORM: Final = (
    "its {% form %} carries no CSRF field, so a browser without JavaScript gets "
    "403 on submit."
)
_REQUIRES_RUNTIME: Final = (
    "declare requires_runtime on the action that posts only through the runtime."
)


def _bare_forms(page_path: Path, forms: list[FormNode]) -> bool:
    """Whether a `{% form %}` of the page may post without the runtime."""
    return any(_posts_bare(node, page_path) for node in forms)


def _deferred_form(page_path: Path, forms: list[FormNode]) -> CheckMessage | None:
    """Return `next.forms.W011` for a shared page with forms lacking a token field."""
    if csrf_delivery() is CsrfDelivery.EAGER or not _bare_forms(page_path, forms):
        return None
    return shared_warning(
        page_path,
        f"{_BARE_FORM} Keep the page private if it must work without the runtime, "
        f"or {_REQUIRES_RUNTIME}",
        W_FORMS_CSRF_FIELD_DEFERRED,
    )


def _lazy_private_forms(shared: set[Path]) -> list[CheckMessage]:
    """Return `next.forms.W011` for every private page `CSRF_DELIVERY="lazy"` strips."""
    if csrf_delivery() is not CsrfDelivery.LAZY:
        return []
    return [
        W_FORMS_CSRF_FIELD_DEFERRED.emit(
            f"{page_path} renders under CSRF_DELIVERY 'lazy', and {_BARE_FORM} Set "
            f"CSRF_DELIVERY to 'auto' to keep the token on private pages, or "
            f"{_REQUIRES_RUNTIME}",
            obj=str(page_path),
        )
        for page_path, template in iter_composed_pages()
        if page_path not in shared and _bare_forms(page_path, _forms(template))
    ]


@register(Tags.templates, NEXT)
def check_shared_page_forms(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Warn about a page whose forms break the CSRF token delivery.

    A page a CDN may store is checked under every mode, a private one under `"lazy"`.
    """
    declare_every_action()
    warnings: list[CheckMessage] = []
    shared: set[Path] = set()
    for page_path, template in shared_pages():
        shared.add(page_path)
        forms = _forms(template)
        found = (
            _eager_csrf(page_path, template, forms),
            _deferred_form(page_path, forms),
        )
        warnings.extend(warning for warning in found if warning is not None)
    warnings.extend(_lazy_private_forms(shared))
    return warnings


_CSRF_MIDDLEWARE: Final = "django.middleware.csrf.CsrfViewMiddleware"


def _unguarded(view: object, *, middleware: bool) -> bool:
    """Whether no CSRF check runs before `view`, exempt or unprotected."""
    if getattr(view, "csrf_exempt", False):
        return True
    return not middleware and not getattr(view, CSRF_ENFORCED_ATTR, False)


@register(Tags.security, NEXT)
def check_action_routes_csrf(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Flag a route of a form action backend that no CSRF check guards."""
    middleware = middleware_listed(settings.MIDDLEWARE or (), _CSRF_MIDDLEWARE)
    return [
        E_FORMS_ACTION_ROUTE_CSRF_EXEMPT.emit(
            f"{type(backend).__name__} serves the form action route "
            f"{str(pattern.pattern)!r} through a view no CSRF check guards, so a "
            "cross-site page may post to its actions for a signed-in visitor.",
            hint=(
                "Wrap the view in next.forms.backends.csrf_enforced, drop its "
                f"csrf_exempt, or list {_CSRF_MIDDLEWARE} in MIDDLEWARE."
            ),
            obj=type(backend),
        )
        for backend in form_action_manager.backends
        for pattern in backend.generate_urls()
        if _unguarded(pattern.callback, middleware=middleware)
    ]


__all__ = ["check_action_routes_csrf", "check_shared_page_forms", "literal_action"]
