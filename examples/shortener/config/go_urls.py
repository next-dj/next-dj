from django.urls import include, path
from shortener.views import redirect_slug

from next.urls import pages


urlpatterns = [
    path("", pages("go")),
    path("", include("next.urls")),
    path("<slug:slug>/", redirect_slug, name="slug_redirect"),
]
