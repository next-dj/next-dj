"""The template node `{% form %}` compiles to, rendering one form block.

It lives apart from the `{% form %}` tag so the partial checks import it alone.
"""

from typing import TYPE_CHECKING, Any, Final, cast, override

from django import template
from django.core.exceptions import ImproperlyConfigured
from django.middleware.csrf import get_token
from django.utils.html import format_html

from next.csrf import token_deferred
from next.forms.errors import FormActionNotFoundError
from next.forms.manager import (
    build_form_namespace_from_meta,
    form_action_manager,
    resolve_component_anchor,
    resolve_page_anchor,
)
from next.forms.markers import BoundForm
from next.forms.passes import WIZARD_FIELD_NAME, shown_token
from next.forms.records import (
    RECORD_FIELD_NAME,
    record_field,
    redrawn_record,
    shown_record,
)
from next.forms.runs import NUMBER_FIELD_NAME, shown_number
from next.forms.transport import TRANSPORT_ATTR
from next.forms.uid import (
    KEY_FIELD_NAME,
    ORIGIN_FIELD_NAME,
    current_origin_path,
    posted_origin_path,
)
from next.forms.widgets import bind_component_widgets
from next.reads import Reading, Reads, opaque, own_reads
from next.seeding import (
    ACTION_ANCHOR_KEY,
    COLLECTOR_KEY,
    COMPONENT_MODULE_PATH_KEY,
    DEP_CACHE_KEY,
    PAGE_MODULE_PATH_KEY,
    REQUEST_KEY,
    TEMPLATE_PATH_KEY,
    RenderFrame,
    ambient_frame,
)
from next.wire import ACTION_ATTR, CSRF_FIELD, KEY_ATTR, RECORD_ATTR


_CSRF_INPUT: Final = f'<input type="hidden" name="{CSRF_FIELD}" value="{{}}">'
_HIDDEN_INPUT: Final = '<input type="hidden" name="{}" value="{}">'
_NUMBER_INPUT: Final = f'<input type="hidden" name="{NUMBER_FIELD_NAME}" value="%s">'
"""The number of the form, whose letters, digits and hyphens need no escaping."""

_IN_PLACE: Final = frozenset({"", "_self"})
"""The `target` values that keep the answer in the page, as `inPlace` of the runtime."""

_FORM: Final = "form"
_WIZARD: Final = "wizard"


if TYPE_CHECKING:
    from django import forms as django_forms
    from django.http import HttpRequest
    from django.template.base import FilterExpression

    from next.forms.backends import ActionMeta
    from next.forms.wizard import FormWizard
    from next.interpolation import Interpolation


def _page_path_from_context(context: template.Context) -> str | None:
    """Return the current page module path stored in the render context."""
    raw_page = context.get(PAGE_MODULE_PATH_KEY)
    return str(raw_page) if raw_page else None


def _component_path_from_context(context: template.Context) -> str | None:
    """Return the current component module path stored in the render context."""
    raw_component = context.get(COMPONENT_MODULE_PATH_KEY)
    return str(raw_component) if raw_component else None


def _action_anchor_from_context(context: template.Context) -> str | None:
    """Return the anchor the actions of the enclosing form resolve against."""
    raw_anchor = context.get(ACTION_ANCHOR_KEY)
    return str(raw_anchor) if raw_anchor else None


def _dep_cache(value: object) -> dict[str, Any] | None:
    """Return the dependency cache a page render left in the context, if it did."""
    return cast("dict[str, Any]", value) if isinstance(value, dict) else None


def anchor_lookup_from_context(
    context: template.Context, action_name: str
) -> "tuple[str | None, ActionMeta | None]":
    """Return the lookup anchor, with the meta when a scoped anchor wins.

    A field component sits under the anchor of the form around it as well as its own.
    """
    for anchor in (
        _component_path_from_context(context),
        _action_anchor_from_context(context),
    ):
        if anchor is None:
            continue
        meta = resolve_component_anchor(action_name, anchor)
        if meta is not None:
            return anchor, meta
    page_path = _page_path_from_context(context)
    if page_path is None:
        return None, None
    return resolve_page_anchor(action_name, page_path)


class FormNode(template.Node):
    """Render `<form>` with action URL, method=post, csrf_token."""

    def __init__(
        self,
        action_expr: "FilterExpression",
        nodelist: template.NodeList,
        attrs: "tuple[tuple[str, FilterExpression | Interpolation], ...]" = (),
        partial_attrs: "dict[str, FilterExpression | Interpolation] | None" = None,
    ) -> None:
        """Initialize with the action, nodelist, HTML attrs, and partial attrs."""
        self.action_expr = action_expr
        self.nodelist = nodelist
        self.attrs = attrs
        self.partial_attrs = partial_attrs or {}
        self._target = dict(attrs).get("target")

    def has_partial_attr(self, attr: str) -> bool:
        """Return True when the tag compiled the given `data-next-*` attribute."""
        return attr in self.partial_attrs

    def _get_request(self, context: template.Context) -> "HttpRequest":
        """Extract request from context or raise ImproperlyConfigured."""
        request = context.get(REQUEST_KEY)
        if request is None:
            msg = (
                "{% form %} requires 'request' in template context. "
                "Add 'django.template.context_processors.request' to "
                "TEMPLATES[*].OPTIONS.context_processors."
            )
            raise ImproperlyConfigured(msg)
        return cast("HttpRequest", request)

    def _key(self, context: template.Context) -> str | None:
        """Return the `key` of this form among repeated ones, `None` for none."""
        expression = self.partial_attrs.get(KEY_ATTR)
        return None if expression is None else str(expression.resolve(context))

    def _build_hidden_inputs(
        self,
        context: template.Context,
        request: "HttpRequest",
        meta: "ActionMeta | None",
        wizard: "FormWizard | None",
        key: str | None,
        record: str | None,
    ) -> str:
        """Build the CSRF input, unless its token is deferred, and those of next.dj.

        Without the field Django reads the token from the header the runtime sends.
        """
        inputs: list[str] = []
        if not token_deferred(request):
            inputs.append(format_html(_CSRF_INPUT, get_token(request)))
        origin = posted_origin_path(request) or current_origin_path(request)
        inputs.append(format_html(_HIDDEN_INPUT, ORIGIN_FIELD_NAME, origin))
        if key is not None:
            inputs.append(format_html(_HIDDEN_INPUT, KEY_FIELD_NAME, key))
        if record is not None:
            sent = record_field(None if meta is None else meta.uid, record)
            inputs.append(format_html(_HIDDEN_INPUT, RECORD_FIELD_NAME, sent))
        shown = None if wizard is None else shown_token(wizard)
        if shown is not None:
            inputs.append(format_html(_HIDDEN_INPUT, WIZARD_FIELD_NAME, shown))
        elif self._runs_once(context, meta):
            uid = None if meta is None else meta.uid
            inputs.append(_NUMBER_INPUT % shown_number(request, uid, key))
        return "\n".join(inputs)

    def _runs_once(self, context: template.Context, meta: "ActionMeta | None") -> bool:
        """Whether the form carries a number, so a second press repeats the first.

        A form that answers into another window stays on the screen for a new press.
        """
        if meta is not None and meta.repeatable:
            return False
        target = self._target
        return target is None or str(target.resolve(context)).lower() in _IN_PLACE

    def _opening_tag(
        self,
        context: template.Context,
        action_url: str,
        meta: "ActionMeta | None",
        form_instance: "django_forms.Form | None",
        record: str | None,
    ) -> str:
        """Build the opening form element with framework and extra attributes."""
        bits: list[str] = [format_html('<form action="{}" method="post"', action_url)]
        uid = meta.uid if meta is not None else None
        if uid:
            bits.append(format_html('{}="{}"', ACTION_ATTR, uid))
        if record:
            bits.append(f'{RECORD_ATTR}="{record}"')
        transport = "http" if meta is None else meta.transport
        if transport != "http":
            bits.append(format_html('{}="{}"', TRANSPORT_ATTR, transport))
        bits.extend(
            format_html('{}="{}"', name, str(expr.resolve(context)))
            for name, expr in self.partial_attrs.items()
        )
        if (
            form_instance is not None
            and form_instance.is_multipart()
            and all(name != "enctype" for name, _expr in self.attrs)
        ):
            bits.append('enctype="multipart/form-data"')
        bits.extend(
            format_html('{}="{}"', name, str(expr.resolve(context)))
            for name, expr in self.attrs
        )
        return " ".join(bits) + ">"

    @override
    def render(self, context: template.Context) -> str:
        """Render form tag with action URL, method=post, CSRF, and content."""
        request = self._get_request(context)

        action_name = str(self.action_expr.resolve(context))
        if not action_name:
            token = self.action_expr.token
            msg = (
                f"{{% form {token} %}} resolved to an empty action name. "
                f"An unquoted name is looked up as a template variable, "
                f'write {{% form "{token}" %}} to pass the action name as '
                "a literal."
            )
            raise FormActionNotFoundError(msg, name=token)

        anchor_path, meta = anchor_lookup_from_context(context, action_name)

        resolved_action_url = form_action_manager.get_action_url(
            action_name, page_path=anchor_path
        )
        if meta is None:
            meta = form_action_manager.get_action_meta(
                action_name, page_path=anchor_path
            )

        key = self._key(context)
        form_obj = context.get(action_name)
        if isinstance(form_obj, BoundForm):
            form_obj = form_obj.shown_under(key)
        if form_obj and hasattr(form_obj, "form"):
            form_instance = form_obj.form
            wizard_instance = getattr(form_obj, "wizard", None)
            record = shown_record(form_instance)
        else:
            built = (
                build_form_namespace_from_meta(
                    meta, request, _dep_cache(context.get(DEP_CACHE_KEY))
                )
                if meta is not None
                else None
            )
            form_instance = built.form if built is not None else None
            wizard_instance = getattr(built, "wizard", None) if built else None
            uid = None if meta is None else meta.uid
            record = redrawn_record(request, uid, form_instance)

        frame: RenderFrame | None = None
        if form_instance is not None:
            frame = bind_component_widgets(
                form_instance,
                template_path=context.get(TEMPLATE_PATH_KEY),
                request=request,
                collector=context.get(COLLECTOR_KEY),
                page_module_path=_page_path_from_context(context),
                action_anchor=anchor_path,
                with_errors=form_instance.is_bound,
            )

        if wizard_instance is not None:
            record = None
        opening_tag = self._opening_tag(
            context, resolved_action_url, meta, form_instance, record
        )
        hidden_inputs = self._build_hidden_inputs(
            context, request, meta, wizard_instance, key, record
        )

        push_kwargs: dict[str, object] = {_FORM: form_instance}
        if wizard_instance is not None:
            push_kwargs[_WIZARD] = wizard_instance
        with context.push(**push_kwargs):
            content = self._render_body(context, frame)

        return f"{opening_tag}\n{hidden_inputs}\n{content}\n</form>"

    def _render_body(
        self, context: template.Context, frame: "RenderFrame | None"
    ) -> str:
        """Render the tag body, publishing `frame` for a widget born mid-render.

        A formset builds `empty_form` on access, so no bind reaches its widgets.
        """
        if frame is None:
            return self.nodelist.render(context)
        with ambient_frame(frame):
            return self.nodelist.render(context)


def form_reads(node: template.Node, reading: Reading) -> Reads:
    """Return what `{% form %}` reads, the form its action names in the context too.

    An action named by a variable reads a key only a render knows, so any name. The
    body reads the `form` the tag always pushes as bound, a `wizard` only sometimes.
    """
    found = own_reads(node, reading) | Reads(inner=frozenset({_FORM}))
    expression = cast("FormNode", node).action_expr
    name = expression.var
    if expression.filters or not isinstance(name, str):
        return found | opaque(node)
    return found | Reads(frozenset({name}))


__all__ = ["FormNode", "anchor_lookup_from_context", "form_reads"]
