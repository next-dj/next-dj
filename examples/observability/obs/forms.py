from typing import cast

from django import forms as django_forms
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect, QueryDict

from next.forms import ComponentSelect, Form, OriginMatch, form_origin
from next.partial import Patches, zone_requested
from next.realtime import publish
from next.urls import page_reverse, with_query

from .apps import METRIC_PULSE_OP
from .realtime import PULSE_TOPIC, REALTIME_TOTALS_WINDOW, REALTIME_TOTALS_ZONE


WINDOW_CHOICES = (("1m", "Last minute"), ("5m", "Last 5 minutes"), ("1h", "Last hour"))
DEFAULT_WINDOW = "5m"
LIVE_TOTALS_ZONE = "live-totals"
WINDOW_LABEL_ZONE = "stats-window"
STATS_PAGE = "stats"
REALTIME_PAGE = "realtime"
REFRESH_OFF = "off"
REFRESH_CHOICES = ((REFRESH_OFF, "Off"), ("5s", "5s"), ("30s", "30s"))
REFRESH_VALUES = frozenset(value for value, _ in REFRESH_CHOICES)
DEFAULT_REFRESH = "5s"
OVERVIEW_TOTALS_ZONE = "overview-totals"
OVERVIEW_REFRESH_ZONE = "overview-refresh"


def refresh_from_query(query: QueryDict) -> str:
    """Return the choice `?refresh=` names, five seconds for none or an unknown one."""
    value = query.get("refresh", DEFAULT_REFRESH)
    return value if value in REFRESH_VALUES else DEFAULT_REFRESH


def poll_for(refresh: str) -> str | None:
    """Return the zone poll interval of an auto-refresh choice, `None` for off."""
    return None if refresh == REFRESH_OFF else refresh


class WindowFilterForm(Form):
    """Pick the time window the dashboard aggregates over."""

    window = django_forms.ChoiceField(
        choices=WINDOW_CHOICES, widget=ComponentSelect("select")
    )

    class Meta:
        public = True
        repeatable = True

    @classmethod
    def get_initial(cls, request: HttpRequest) -> dict[str, str]:
        """Seed the select with the window the dashboard currently shows."""
        return {"window": request.GET.get("window", DEFAULT_WINDOW)}

    def on_valid(self, request: HttpRequest) -> HttpResponse:
        """Take the live page to the address of the picked window and pulse the change.

        An apply morphs its totals and its label in place, any other post redirects.
        """
        # Pick the literal out of WINDOW_CHOICES so the redirect uses trusted constants.
        chosen = next(
            value for value, _ in WINDOW_CHOICES if value == self.cleaned_data["window"]
        )
        href = with_query(page_reverse(STATS_PAGE), window=chosen)
        if not zone_requested(request, LIVE_TOTALS_ZONE):
            return HttpResponseRedirect(href)
        return (
            Patches(request)
            .morph_url(href, LIVE_TOTALS_ZONE, WINDOW_LABEL_ZONE)
            .op(METRIC_PULSE_OP, window=chosen, selector="[data-metric-pulse-target]")
            .response()
        )


class AutoRefreshForm(Form):
    """Pick how often the overview totals poll, or turn the polling off."""

    refresh = django_forms.ChoiceField(choices=REFRESH_CHOICES)

    class Meta:
        public = True
        repeatable = True

    def on_valid(self, request: HttpRequest) -> HttpResponse:
        """Put the choice in the address and morph the totals and the picker for it."""
        chosen = self.cleaned_data["refresh"]
        origin = cast("OriginMatch", form_origin(request))
        href = with_query(origin.origin, refresh=chosen)
        return (
            Patches(request)
            .morph_url(
                href, OVERVIEW_TOTALS_ZONE, OVERVIEW_REFRESH_ZONE, history="replace"
            )
            .response(fallback=href)
        )


class PulseForm(Form):
    """Publish one refresh on the pulse topic, so every open realtime page re-reads."""

    class Meta:
        public = True
        repeatable = True

    def on_valid(self, request: HttpRequest) -> HttpResponseRedirect:
        """Publish at once, since the pulse writes nothing a commit would guard."""
        publish(
            PULSE_TOPIC,
            Patches(request).refresh(
                zone=REALTIME_TOTALS_ZONE, within=REALTIME_TOTALS_WINDOW
            ),
            on_commit=False,
        )
        return HttpResponseRedirect(page_reverse(REALTIME_PAGE))
