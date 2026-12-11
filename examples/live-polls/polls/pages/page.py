from django.http import HttpResponseRedirect

from next import context
from next.urls import page_reverse


template = ""


@context("home", guard=True)
def home() -> HttpResponseRedirect:
    """Send the bare site root to the polls index, on every entry of the root."""
    return HttpResponseRedirect(page_reverse("polls"))
