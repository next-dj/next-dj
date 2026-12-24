from django import forms
from django.core.exceptions import PermissionDenied
from django.db.models import QuerySet
from django.forms.models import ModelChoiceIteratorValue
from django.http import HttpRequest, HttpResponseRedirect
from flags import services
from flags.deps import WRITE_GATE_FLAG, FlagService
from flags.models import Flag

from next import Depends, context, page
from next.forms import ComponentCheckboxSelectMultiple, Form
from next.pages import MetadataDict
from next.urls import page_reverse_lazy


metadata: MetadataDict = {"title": "Flag admin", "robots": {"index": False}}

page.public()


class FlagCheckboxes(ComponentCheckboxSelectMultiple):
    """Checkboxes that carry the label and the description of the flag they toggle."""

    def create_option(
        self,
        name: str,
        value: ModelChoiceIteratorValue,
        *args: object,
        **kwargs: object,
    ) -> dict[str, object]:
        """Put the description into `title`, which the component prints as a hint."""
        option = super().create_option(name, value, *args, **kwargs)
        flag = value.instance
        option["label"] = flag.label
        if flag.description:
            option["attrs"]["title"] = flag.description
        return option


class BulkToggleForm(Form):
    enabled_names = forms.ModelMultipleChoiceField(
        queryset=services.all_flags(),
        to_field_name="name",
        required=False,
        widget=FlagCheckboxes("flag_toggles"),
    )

    class Meta:
        success_url = page_reverse_lazy("admin")
        success_message = "Flag toggles saved."

    @classmethod
    def check_permissions(cls, flags: FlagService = Depends("flag_service")) -> None:
        """Deny the toggle action while the `admin_writes` gate flag is off."""
        if not flags.is_enabled(WRITE_GATE_FLAG):
            raise PermissionDenied

    @classmethod
    def get_initial(cls) -> dict[str, list[Flag]]:
        """Tick the flags that are on."""
        return {"enabled_names": services.flags_in_state(enabled=True)}

    def on_valid(self, request: HttpRequest) -> HttpResponseRedirect:
        """Toggle each flag to match the submitted set, then follow the contract."""
        chosen = self.cleaned_data["enabled_names"]
        services.set_enabled_flags(enabled_names=[flag.name for flag in chosen])
        return super().on_valid(request)


@context("flags")
def flags() -> QuerySet[Flag]:
    return services.all_flags()
