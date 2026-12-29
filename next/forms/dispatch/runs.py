"""The run one submission takes on the number of its form, and what a repeat is told."""

import logging
from dataclasses import dataclass, replace
from functools import partial
from types import TracebackType
from typing import TYPE_CHECKING, Final, Self

from django.contrib.auth import SESSION_KEY
from django.contrib.sessions.backends.base import SessionBase
from django.http import HttpResponse, HttpResponseBase
from django.template.response import SimpleTemplateResponse

from next.forms.drafts import posted_digest, posted_fields
from next.forms.runs import (
    FormRefusal,
    Outcome,
    RunClaim,
    RunRecord,
    claim_run,
    form_number,
    read_run,
    run_backend_manager,
    run_slot,
    wait_run,
)
from next.forms.uid import note_sent_form
from next.identity import (
    hand_session,
    in_cookie,
    session_key,
    signings,
    subject_digest,
    visitor_proofs,
)
from next.pages.responses import never_store
from next.utils import redirects

from .responses import HTTP_ERROR_FLOOR, ActionOutcome, ActionOutcomeKind


if TYPE_CHECKING:
    from collections.abc import Iterable

    from django.http import HttpRequest

    from next.forms.backends import ActionMeta, FormActionBackend, ResponseShaper
    from next.transactions.hooks import HookedBlock

    from .effects import Effect


logger = logging.getLogger(__name__)

_OWNER_SALT: Final = "next.forms.run.owner"
_CONTENT_SALT: Final = "next.forms.run.content"

_ON_SCREEN: Final = frozenset({204, 205})
"""The statuses that leave the page with the form where it is."""

_BODY: Final = "body"
"""How an outcome that holds the bytes of its answer opens."""

_APART: Final = "apart"
"""How an outcome opens whose answer lies in the slot it names, for a shorter time."""

_BODY_PREFIXES: Final = ("content-", "location", "x-next-")
_BODY_LENGTH: Final = "content-length"
_MAX_BODY: Final = 256 * 1024
"""The longest body kept for a repeat, as a cache may drop a claim with a larger one."""

_TEXT: Final = "utf-8"
_BYTES: Final = "latin-1"
"""The codec of a body that is no text, one character for every byte."""


@dataclass(frozen=True, slots=True)
class RepeatAnswer:
    """The answer a repeat gets as the handler returned it, `None` to show the page."""

    raw: HttpResponseBase | None

    def outcome(self, action_name: str, uid: str | None) -> ActionOutcome:
        """Return the outcome that sends the answer of the first press again."""
        return ActionOutcome(
            kind=ActionOutcomeKind.RESULT,
            action_name=action_name,
            uid=uid,
            raw=self.raw,
            replayed=True,
        )


class _ReplayedRedirect(HttpResponse):
    """The redirect of the first press, with the `url` a redirect of Django has."""

    @property
    def url(self) -> str:
        """Return the address the redirect leads to."""
        return self["Location"]


def _spends(raw: HttpResponseBase | str | None, *, shown: bool) -> bool:
    """Whether the answer `raw` spends the number of its form.

    An error does not, nor does an answer that leaves the form on the screen, whose next
    press is a new one. `shown` tells that a `None` shows the page rather than a 204.
    """
    if raw is None:
        return shown
    if isinstance(raw, str):
        return True
    disposition = str(raw.get("Content-Disposition", "")).lower()
    return not (
        raw.streaming
        or raw.status_code in _ON_SCREEN
        or raw.status_code >= HTTP_ERROR_FLOOR
        or disposition.startswith("attachment")
    )


def _of_body(name: str) -> bool:
    """Whether the header `name` belongs to the body and goes with it to a repeat."""
    lowered = name.lower()
    return lowered != _BODY_LENGTH and lowered.startswith(_BODY_PREFIXES)


def _outcome(raw: HttpResponseBase | str | None, *, is_partial: bool) -> Outcome | None:
    """Return what a repeat of the form is answered with, `None` for no such answer.

    A redirect and a page are made again for the repeat, any other answer is its bytes.
    """
    if raw is None:
        return ["again"]
    response = HttpResponse(raw) if isinstance(raw, str) else raw
    if redirects(response):
        return ["redirect", response.status_code, response["Location"]]
    if not isinstance(response, HttpResponse) or (
        isinstance(response, SimpleTemplateResponse) and not response.is_rendered
    ):
        return None
    content = response.content
    if len(content) > _MAX_BODY:
        return None
    headers = [[name, value] for name, value in response.items() if _of_body(name)]
    codec = _TEXT
    try:
        body = content.decode(codec)
    except UnicodeDecodeError:
        codec = _BYTES
        body = content.decode(codec)
    return [_BODY, is_partial, response.status_code, body, codec, headers]


def _replay(outcome: Outcome | None, *, is_partial: bool) -> RepeatAnswer | None:
    """Return the answer `outcome` keeps, `None` for one made for the other mode."""
    match outcome:
        case ["again"]:
            return RepeatAnswer(None)
        case ["redirect", int(status), str(url)]:
            return RepeatAnswer(
                _ReplayedRedirect(status=status, headers={"Location": url})
            )
        case [
            "body",
            bool(mode),
            int(status),
            str(body),
            str(codec),
            list(headers),
        ] if mode is is_partial:
            response = HttpResponse(body.encode(codec), status=status)
            for name, value in headers:
                response[name] = value
            never_store(response)
            return RepeatAnswer(response)
        case ["apart", str(slot)]:
            held = read_run(slot) or RunRecord()
            return _replay(held.outcome, is_partial=is_partial)
        case _:
            return None


def _content(request: "HttpRequest", place: tuple[str, ...]) -> str:
    """Return the digest of what the form holds, a file by its name and its size.

    An empty row parts the fields from the files, as a field always has a name.
    """
    fields = [(name, *held) for name, held in sorted(posted_fields(request).items())]
    files = [
        (name, str(held.name), str(held.size))
        for name in sorted(request.FILES)
        for held in request.FILES.getlist(name)
    ]
    return posted_digest(_CONTENT_SALT, (place, *fields, (), *files))


@dataclass(frozen=True, slots=True)
class Submission:
    """One send of a form as it was before its action ran.

    `is_partial` tells that its answer patches the page rather than replaces it.
    """

    request: "HttpRequest"
    is_partial: bool
    session: str | None
    signings: int
    owners: tuple[str, ...]
    content: str

    @classmethod
    def of(cls, shaper: "ResponseShaper", request: "HttpRequest", *place: str) -> Self:
        """Read who sends the form and what, before the action can change either.

        `place` names what the fields alone do not tell apart, as the step of a wizard.
        """
        return cls(
            request,
            shaper.partial(request),
            session_key(request),
            signings(request),
            tuple(
                subject_digest(proof, _OWNER_SALT) for proof in visitor_proofs(request)
            ),
            _content(request, place),
        )

    @property
    def signed(self) -> bool:
        """Whether the action signed the visitor in or out since this send was read."""
        return signings(self.request) != self.signings

    def end(
        self, claim: RunClaim, raw: HttpResponseBase | str | None, at_least: int = 0
    ) -> "Effect":
        """Return the effect that keeps the answer `raw` as the end of `claim`."""
        if isinstance(raw, SimpleTemplateResponse) and not raw.is_rendered:
            return partial(self._keep_template, claim, raw, at_least)
        return self._kept(claim, raw, at_least)

    def _keep_template(
        self, claim: RunClaim, raw: SimpleTemplateResponse, at_least: int
    ) -> None:
        """End the run, and once more with the body Django renders after the view."""
        self._kept(claim, raw, at_least)()
        if not raw.is_rendered:
            raw.add_post_render_callback(
                lambda rendered: self._kept(claim, rendered, at_least)()
            )

    def _kept(
        self, claim: RunClaim, raw: HttpResponseBase | str | None, at_least: int
    ) -> "Effect":
        """Return the effect that writes the end of the run, read as the answer is now.

        An answer that went with a login or a logout is not kept, as its cookie is not.
        A visitor whose session is another one now is told by the last proof he has.
        """
        signed, mode = self.signed, self.is_partial
        proof = 0 if session_key(self.request) == self.session else -1
        record = RunRecord(
            finished=True,
            owner=self.owners[proof] if self.owners else "",
            content=self.content,
            outcome=None if signed else _outcome(raw, is_partial=mode),
        )
        return partial(self._finish, claim, record, at_least)

    def _finish(self, claim: RunClaim, record: RunRecord, at_least: int) -> None:
        """Write the end of the run with the key of a session the action started.

        Only the end is kept `at_least` that long, so a body goes apart for less.
        """
        outcome = record.outcome
        if at_least and outcome is not None and outcome[0] == _BODY:
            apart = replace(claim, slot=run_slot(claim.slot, _APART))
            apart.finish(RunRecord(finished=True, outcome=outcome))
            outcome = [_APART, apart.slot]
        ended = replace(record, outcome=outcome, session=self._started())
        claim.finish(ended, at_least)

    def _started(self) -> str:
        """Return the key of the session the action started, empty for none.

        It is stored ahead of the response, whose cookie the visitor may never get. A
        session behind a view belongs to a reply that sets no cookie, and one that lives
        in its cookie could come back after it ended.
        """
        session = getattr(self.request, "session", None)
        if (
            not isinstance(session, SessionBase)
            or in_cookie(session)
            or not session.modified
            or session.is_empty()
            or SESSION_KEY in session
        ):
            return ""
        if session.session_key is None:
            try:
                session.save()
            except Exception:
                logger.exception(
                    "The session an action started was not kept for a repeat"
                )
        key = session.session_key
        return "" if key is None or key == self.session else key

    def met(self, record: RunRecord) -> RepeatAnswer | FormRefusal:
        """Return what this send gets from the `record` of an earlier one.

        Another visitor with the same number is told of the run, never of its answer.
        The one who posted first gets the session that press started too, and none is
        named while it runs.
        """
        outcome, mine = record.outcome, record.owner in self.owners
        hand_session(self.request, record.session if mine else "")
        if not mine or outcome is None:
            return record.refusal
        same = record.content == self.content
        if not run_backend_manager.get().replays(self.request, same=same):
            return record.refusal
        return _replay(outcome, is_partial=self.is_partial) or record.refusal


class FormRun:
    """What one submission holds, the number of its form or the pass of its wizard.

    As a context manager it frees each claim unless the action answered for good and
    `block`, which its dispatch sets, kept the work.
    """

    __slots__ = ("_claims", "_ends", "_sent", "block", "met")

    def __init__(
        self, sent: Submission | None = None, claim: RunClaim | None = None
    ) -> None:
        """Hold the claim of `sent`, a repeat holding what it met in place of one."""
        self._sent = sent
        self._claims = [] if claim is None else [claim]
        self._ends = False
        self.block: HookedBlock | None = None
        self.met: RepeatAnswer | FormRefusal | None = None

    @classmethod
    def of(
        cls, backend: "FormActionBackend", request: "HttpRequest", meta: "ActionMeta"
    ) -> Self:
        """Claim the number `request` posts, or learn what its first press came to.

        A wizard takes its pass on the last step instead, and a validate pass nothing.
        The wait comes first, so the session is read as the press waited for left it.
        """
        note_sent_form(request, meta.uid)
        if meta.repeatable or meta.wizard_class is not None:
            return cls()
        number = form_number(request)
        if number is None or backend.shaper.validating(request):
            return cls()
        slot = run_slot(meta.uid, number)
        wait_run(slot)
        sent = Submission.of(backend.shaper, request)
        claim = claim_run(slot)
        if not isinstance(claim, RunRecord):
            return cls(sent, claim)
        held = cls(sent)
        if held.meet(sent, claim) is FormRefusal.RUNNING:
            # A new number would let the next press run what the first one still runs.
            note_sent_form(request, meta.uid, number)
        return held

    @property
    def taken(self) -> bool:
        """Whether a submission asked for its claims, a failed store giving none."""
        return self._sent is not None

    def take(
        self, sent: Submission, slots: "Iterable[str]"
    ) -> tuple[str, RunRecord] | None:
        """Claim every slot for `sent`, or return the one held with its record."""
        for slot in slots:
            held = claim_run(slot)
            if isinstance(held, RunRecord):
                self._free()
                return slot, held
            if held is not None:
                self._claims.append(held)
        self._sent = sent
        return None

    def meet(self, sent: Submission, record: RunRecord) -> RepeatAnswer | FormRefusal:
        """Take what `sent` gets from the `record` of an earlier press and return it."""
        self.met = sent.met(record)
        return self.met

    @property
    def refusal(self) -> FormRefusal | None:
        """Return why the form is turned away, `None` when it is not."""
        return self.met if isinstance(self.met, FormRefusal) else None

    @property
    def shows_again(self) -> bool:
        """Whether the repeat is answered by its page, which is asked for anew."""
        return isinstance(self.met, RepeatAnswer) and self.met.raw is None

    def end(
        self, raw: HttpResponseBase | str | None, *, has_form: bool
    ) -> "list[Effect]":
        """Return the effects that keep the answer `raw`, none to free the number.

        The number is freed for an answer that does not spend it, and for a login or a
        logout, whose cookie no repeat would get.
        """
        sent = self._sent
        if sent is None or sent.signed:
            return []
        if not _spends(raw, shown=has_form or sent.is_partial):
            return []
        return self.finish(raw)

    def finish(
        self, raw: HttpResponseBase | str | None, at_least: int = 0
    ) -> "list[Effect]":
        """Return the effects that end every claim, whatever the answer `raw` is."""
        sent = self._sent
        if sent is None:
            return []
        self._ends = True
        return [sent.end(claim, raw, at_least) for claim in self._claims]

    def _free(self) -> None:
        """Give every claim back, so the next press may take it."""
        while self._claims:
            self._claims.pop().release()

    def __enter__(self) -> Self:
        """Enter the dispatch of the submission."""
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        """Free every claim the action did not end."""
        block = self.block
        if not self._ends or block is None or block.undone:
            self._free()


__all__ = ["FormRun", "RepeatAnswer", "Submission"]
