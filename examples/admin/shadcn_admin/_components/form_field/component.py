from django.forms.utils import flatatt
from django.utils.safestring import SafeString

from next import component
from next.forms import FieldSpec


# The template writes these itself, so echoing the widget's copy would duplicate them.
TEMPLATE_OWNED = frozenset(
    {
        "checked",
        "class",
        "cols",
        "id",
        "multiple",
        "name",
        "required",
        "rows",
        "selected",
        "size",
        "type",
        "value",
    }
)
GROUP_KINDS = frozenset({"radio", "checkbox_multi"})


@component.context("is_group")
def is_group(info: FieldSpec) -> bool:
    """Tell a field drawn as several inputs, which a legend names, not a label."""
    return info.kind in GROUP_KINDS


@component.context("is_blank")
def is_blank(info: FieldSpec) -> bool:
    """Tell a field of an extra row nobody posted, which shows no initial value."""
    return info.is_extra and not info.bound.form.is_bound


@component.context("widget_attrs")
def widget_attrs(info: FieldSpec) -> SafeString:
    """Flatten the widget attributes Django derived, such as a decimal's `step`."""
    attrs = {
        name: value
        for name, value in info.bound.field.widget.attrs.items()
        if name not in TEMPLATE_OWNED
    }
    return flatatt(attrs)
