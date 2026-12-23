from config.hosts import go_url
from django import forms
from django.http import HttpRequest, HttpResponse
from next_dj_examples_shared.slugs import DBySlug
from shortener.cache import CLICK_PREFIX, reset_clicks
from shortener.models import Link

from next import action, context, page
from next.forms import ModelForm
from next.pages import MetadataDict
from next.partial import Patches
from next.urls import page_reverse


page.public()
page.compress(enabled=False)


@page.metadata
def link_meta(link: DBySlug[Link]) -> MetadataDict:
    """Title the detail tab after the slug the provider resolved."""
    return {"title": link.slug}


@context
def link_context(link: DBySlug[Link], request: HttpRequest) -> dict[str, object]:
    return {
        "link": link,
        "cache_key": f"{CLICK_PREFIX}{link.slug}",
        "go_url": go_url(request, link.slug),
    }


class EditLinkForm(ModelForm):
    url = forms.URLField(max_length=2000, assume_scheme="https")

    class Meta:
        model = Link
        fields = ("url",)
        instance_from_url = "slug"
        success_message = "Destination updated."


@action("reset_clicks")
def reset_link_clicks(request: HttpRequest, slug: str) -> HttpResponse:
    """Reset this link's cached clicks and refresh the home badge out of band.

    The detail page morphs the home `links-badge` zone, redirecting without a runtime.
    """
    reset_clicks(slug)
    return (
        Patches(request)
        .morph_foreign_zone("links-badge", page_reverse(namespace="shortener"))
        .response(
            fallback=page_reverse(
                "admin/links/[slug]", namespace="shortener", slug=slug
            )
        )
    )
