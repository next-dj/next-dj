from itertools import chain

from django import forms as django_forms
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect

from next.forms import Form
from next.partial import Patches, is_partial_request
from next.urls import page_reverse
from polls.models import Choice, Poll
from polls.services import cast_vote
from polls.snapshots import build_snapshot


class VoteForm(Form):
    """Cast a single vote on a choice that belongs to a known poll.

    Narrowing `choice` to the submitted poll makes a forged choice PK fail validation.
    """

    poll = django_forms.ModelChoiceField(
        queryset=Poll.objects.all(), widget=django_forms.HiddenInput
    )
    choice = django_forms.ModelChoiceField(
        queryset=Choice.objects.none(), widget=django_forms.HiddenInput
    )

    class Meta:
        public = True

    def __init__(self, *args: object, **kwargs: object) -> None:
        """Narrow the choice queryset to the submitted poll on binding."""
        super().__init__(*args, **kwargs)
        poll_pk = self.data.get(self.add_prefix("poll"))
        if poll_pk:
            self.fields["choice"].queryset = Choice.objects.filter(poll_id=poll_pk)

    def clean(self) -> dict[str, object]:
        """Reject votes against a poll that has closed or reached its deadline."""
        cleaned_data = super().clean()
        poll = cleaned_data.get("poll")
        if poll is not None and not poll.accepts_votes():
            self.add_error(None, "This poll is closed.")
        return cleaned_data

    def on_invalid(self, request: HttpRequest) -> HttpResponse:
        """Toast why the vote was refused, since the buttons carry no error slot.

        The runtime also gets the fresh results, a plain post a redirect with a flash.
        """
        reason = next(chain.from_iterable(self.errors.values()))
        patches = Patches(request)
        if is_partial_request(request):
            patches.morph(zone="poll-results")
        return patches.toast(reason, variant="error").response()

    def on_valid(self, request: HttpRequest) -> HttpResponse:
        """Cast the vote through the service, then morph the results zone."""
        selected: Poll = self.cleaned_data["poll"]
        choice: Choice = self.cleaned_data["choice"]
        cast_vote(choice)
        if not is_partial_request(request):
            return HttpResponseRedirect(page_reverse("polls/[int:id]", id=selected.pk))
        snapshot = build_snapshot(selected).to_payload()
        return (
            Patches(request)
            .morph(zone="poll-results")
            .context(live_results=snapshot)
            .response()
        )
