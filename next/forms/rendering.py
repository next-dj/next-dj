"""HTML rendering for validation-error responses."""

from dataclasses import dataclass
from typing import TYPE_CHECKING

from next.deps.cache import render_dep_cache
from next.diagnostics import status_kept
from next.pages import page
from next.pages.boundaries import Caught, boundary_scope
from next.pages.grants import admitted_visit, forget_result

from .formsets import edited_records
from .markers import BoundForm
from .origin import form_origin, visit_of
from .uid import sent_form


if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from django.forms import BaseForm, BaseFormSet
    from django.http import HttpRequest

    from .backends import ActionMeta, FormActionBackend
    from .wizard import FormWizard


def _form_fallback_html(form: "BaseForm | BaseFormSet[BaseForm] | None") -> str:
    """Render a bare form in its paragraph layout through its own renderer."""
    if form is None:
        return ""
    return str(form.render(form.template_name_p))


@dataclass(frozen=True, slots=True)
class ErrorRenderParams:
    """Bundle of failed-submission params for the validation-error re-render."""

    action_name: str
    form: "BaseForm | BaseFormSet[BaseForm] | None"
    url_kwargs: dict[str, object]
    overrides: dict[str, object] | None = None


def render_form_page_with_errors(
    meta: "ActionMeta | None",
    request: "HttpRequest",
    params: ErrorRenderParams,
    page_file_path: "Path",
) -> str:
    """Render the page template for `page_file_path` with a bound form in context.

    Dispatch authorized the page first, so the re-render never decides who may see what.
    A failure a page boundary contains renders its error UI, at the form flow's status.
    """
    file_path = page_file_path
    form = params.form
    if not meta:
        return _form_fallback_html(form)

    template = page.composed_template_for(file_path)
    if not template.source:
        return _form_fallback_html(form)

    chain = page.composed_chain(file_path)
    with status_kept(), boundary_scope(chain):
        built = page.guarded_context(file_path, request, params.url_kwargs, chain=chain)
        if isinstance(built, Caught):
            return page.render_caught(
                file_path,
                built,
                request,
                params.url_kwargs,
                dep_cache=render_dep_cache(request),
                chain=chain,
            )
        _bind_form(built, request, params, meta.wizard_class)
        rendered, _collector = page.render_with_assets(
            file_path, template, built, request=request
        )
    return rendered


def _bind_form(
    context_data: dict[str, object],
    request: "HttpRequest",
    params: ErrorRenderParams,
    wizard_class: "type[FormWizard] | None",
) -> None:
    """Put the bound form, its wizard and the overrides into `context_data`."""
    form = params.form
    overrides = params.overrides or {}
    wizard = None
    if form is not None and wizard_class is not None and "wizard" not in overrides:
        wizard = wizard_class(request=request, url_kwargs=params.url_kwargs)
    bound = bound_overrides(request, params.action_name, form, wizard)
    lay_overrides(context_data, {**bound, **overrides})


def bound_overrides(
    request: "HttpRequest",
    action_name: str,
    form: "BaseForm | BaseFormSet[BaseForm] | None",
    wizard: "FormWizard | None",
) -> dict[str, object]:
    """Return what binds `form` into a render of its page or zone, nothing for none.

    `{% form %}` reads the action name, and a template may read `form` and `wizard`.
    """
    if form is None:
        return {}
    sent = sent_form(request)
    key = None if sent is None else sent.key
    overrides: dict[str, object] = {
        "form": form,
        action_name: BoundForm(form, wizard, key),
    }
    if wizard is not None:
        overrides["wizard"] = wizard
    return overrides


def lay_overrides(
    context_data: dict[str, object], overrides: "Mapping[str, object]"
) -> None:
    """Put `overrides` over a page context, a bound form keeping what it covers."""
    for name, value in overrides.items():
        held = value
        if isinstance(value, BoundForm):
            held = value.over(context_data.get(name))
        context_data[name] = held


def replaced_names(overrides: "Mapping[str, object]") -> frozenset[str]:
    """Return the names of `overrides` nothing reads the value of the page under."""
    return frozenset(
        name
        for name, value in overrides.items()
        if not isinstance(value, BoundForm) or value.key is None
    )


def forget_edited(
    request: "HttpRequest", form: "BaseForm | BaseFormSet[BaseForm]"
) -> None:
    """Drop the guard results validation of `form` wrote posted values into."""
    for record in edited_records(form):
        forget_result(request, record)


def render_origin_page(
    backend: "FormActionBackend",
    request: "HttpRequest",
    action_name: str,
    form: "BaseForm | BaseFormSet[BaseForm] | None",
    page_path: "Path | None",
    url_kwargs: dict[str, object] | None,
    *,
    uid: str | None,
) -> str:
    """Return the origin page `backend` re-renders after an action, on a GET visit.

    Every shaper renders through here, so no page reads the POST in place of its URL.
    """
    with admitted_visit(request, visit_of(form_origin(request))) as visit:
        return backend.render_invalid_page(
            visit, action_name, form, page_path, url_kwargs, uid=uid
        )


__all__ = [
    "ErrorRenderParams",
    "bound_overrides",
    "forget_edited",
    "lay_overrides",
    "render_form_page_with_errors",
    "render_origin_page",
    "replaced_names",
]
