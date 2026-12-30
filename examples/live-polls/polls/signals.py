from django import forms as django_forms
from django.dispatch import receiver
from django.http import HttpRequest
from next_dj_examples_shared.vite import dev_origin, prepend_dev_client

from next.assets import AssetCollector
from next.assets.signals import collector_finalized
from next.forms.signals import action_dispatched
from next.partial import Patches
from next.realtime import publish
from polls.snapshots import build_snapshot


VOTE_ACTION_NAME = "vote_form"


@receiver(action_dispatched)
def broadcast_vote(
    *,
    action_name: str,
    form: django_forms.BaseForm | None,
    request: HttpRequest,
    **_: object,
) -> None:
    """Publish a results-zone refresh after the vote transaction commits."""
    if action_name != VOTE_ACTION_NAME or form is None:
        return
    poll = form.cleaned_data["poll"]
    snapshot = build_snapshot(poll)
    topic = f"poll:{poll.pk}"
    publish(topic, Patches(request).refresh(zone="poll-results", within="1s"))
    publish(
        topic,
        Patches(request).event("poll:votes", {"total_votes": snapshot.total_votes}),
    )


@receiver(collector_finalized)
def inject_vite_dev_client(*, collector: AssetCollector, **_: object) -> None:
    """Put the Vite HMR client before the Vue modules while a dev origin is set."""
    prepend_dev_client(collector, dev_origin(), "vue")
