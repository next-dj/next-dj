from typing import override

from django.contrib import admin
from django.db.models import QuerySet
from django.forms import ModelForm
from django.http import HttpRequest

from myapp.models import Item
from myapp.services import save_item


@admin.register(Item)
class ItemAdmin(admin.ModelAdmin):
    fields = ("title",)
    list_display = ("title", "owner", "created_at")

    def get_queryset(self, request: HttpRequest) -> QuerySet[Item]:
        """List only the items the signed-in user may see."""
        return super().get_queryset(request).visible_to(request.user)

    @override
    def save_model(
        self, request: HttpRequest, obj: Item, form: ModelForm, change: bool
    ) -> None:
        """Store the instance the admin form built through the service the site uses.

        The form keeps every field, inline and relation it declares on that instance.
        """
        if not change:
            obj.owner = request.user
        save_item(obj)
