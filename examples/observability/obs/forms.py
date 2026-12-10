from django import forms as django_forms
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect

from next.forms import Form
from next.partial import Patches, zone_requested
from next.realtime import publish
from next.urls import page_reverse, with_query

from .apps import METRIC_PULSE_OP
from .realtime import PULSE_TOPIC, REALTIME_TOTALS_ZONE


WINDOW_CHOICES = (("1m", "Last minute"), ("5m", "Last 5 minutes"), ("1h", "Last hour"))
DEFAULT_WINDOW = "5m"
LIVE_TOTALS_ZONE = "live-totals"
WINDOW_LABEL_ZONE = "stats-window"
STATS_PAGE = "stats"
REALTIME_PAGE = "realtime"


class WindowFilterForm(Form):
    """Pick the time window the dashboard aggregates over."""

    window = django_forms.ChoiceField(
        choices=WINDOW_CHOICES,
        widget=django_forms.Select(
            attrs={
                "class": (
                    "rounded-md border border-slate-300 bg-white px-3 py-2 "
                    "text-sm focus:outline-none focus:ring-2 focus:ring-slate-400"
                )
            }
        ),
    )

    class Meta:
        public = True

    @classmethod
    def get_initial(cls, request: HttpRequest) -> dict[str, str]:
        """Seed the select with the window the dashboard currently shows."""
        return {"window": request.GET.get("window", DEFAULT_WINDOW)}

    def on_valid(self, request: HttpRequest) -> HttpResponse:
        """Re-aggregate the totals under the picked window and pulse the change.

        An apply morphs `live-totals` and `stats-window`, and emits `metric-pulse`.
        """
        # Pick the literal out of WINDOW_CHOICES so the redirect uses trusted constants.
        chosen = next(
            value for value, _ in WINDOW_CHOICES if value == self.cleaned_data["window"]
        )
        if not zone_requested(request, LIVE_TOTALS_ZONE):
            return HttpResponseRedirect(
                with_query(page_reverse(STATS_PAGE), window=chosen)
            )
        return (
            Patches(request)
            .morph(zone=LIVE_TOTALS_ZONE)
            .morph(zone=WINDOW_LABEL_ZONE)
            .op(METRIC_PULSE_OP, window=chosen, selector="[data-metric-pulse-target]")
            .response()
        )


class PulseForm(Form):
    """Publish one refresh on the pulse topic, so every open realtime page re-reads."""

    class Meta:
        public = True

    def on_valid(self, request: HttpRequest) -> HttpResponseRedirect:
        """Publish at once, since the pulse writes nothing a commit would guard."""
        publish(
            PULSE_TOPIC,
            Patches(request).refresh(zone=REALTIME_TOTALS_ZONE),
            on_commit=False,
        )
        return HttpResponseRedirect(page_reverse(REALTIME_PAGE))
