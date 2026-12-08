from django.db.models import F, Q
from django.utils import timezone

from polls.models import Choice, Poll, PollQuerySet


def poll_index() -> PollQuerySet:
    """Return every poll with its totals, the read that needs no visitor."""
    return Poll.objects.with_totals()


def poll_count() -> int:
    """Return how many polls still accept votes."""
    now = timezone.now()
    return (
        Poll.objects.filter(is_open=True)
        .filter(Q(closes_at__isnull=True) | Q(closes_at__gt=now))
        .count()
    )


def cast_vote(choice: Choice) -> None:
    """Add one vote to `choice` in a single statement, so concurrent votes all count."""
    Choice.objects.filter(pk=choice.pk).update(votes=F("votes") + 1)
