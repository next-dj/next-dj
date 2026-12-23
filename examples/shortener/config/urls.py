from django.urls import include, path
from shortener.views import redirect_slug

from next.urls import pages


urlpatterns = [
    path("s/<slug:slug>/", redirect_slug, name="slug_redirect"),
    path("", pages("shortener")),
    path("", include("next.urls")),
]
