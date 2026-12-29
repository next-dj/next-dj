from config.hosts import app_url
from django import forms
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from shortener.services import has_link

from next import context, page
from next.forms import ComponentWidget, Form
from next.pages import MetadataDict
from next.urls import page_reverse


metadata: MetadataDict = {"title": "Short links", "canonical": True}

page.public()


@context("app_url")
def shortener_url(request: HttpRequest) -> str:
    """Return the address of the shortener, which lives on the other host."""
    return app_url(request)


class PreviewLinkForm(Form):
    slug = forms.SlugField(
        max_length=32, widget=ComponentWidget("input", placeholder="abc123")
    )

    class Meta:
        repeatable = True

    def clean_slug(self) -> str:
        """Refuse a slug no link has."""
        slug = self.cleaned_data["slug"]
        if not has_link(slug=slug):
            msg = "No short link has this slug."
            raise forms.ValidationError(msg)
        return slug

    def on_valid(self) -> HttpResponse:
        """Open the preview of the link on this host."""
        slug = self.cleaned_data["slug"]
        return HttpResponseRedirect(
            page_reverse("preview/[slug]", namespace="go", slug=slug)
        )
