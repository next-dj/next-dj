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
from next.forms.passes import posted_token
from next.forms.runs import (
    FormRefusal,
    RunClaim,
    RunRecord,
    claim_run,
    form_number,
    read_run,
    run_backend_manager,
    run_slot,
    wait_run,
)
from next.forms.transport import tunneled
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
from next.utils import request_header
from next.wire import FORM_REPEAT

from .answers import (
    KeptAnswer,
    KeptApart,
    KeptBody,
    KeptPage,
    KeptRedirect,
    decode_answer,
    encode_answer,
    kept_answer,
    spends,
)
from .responses import ActionOutcome, ActionOutcomeKind


if TYPE_CHECKING:
    from collections.abc import Iterable

    from django.http import HttpRequest

    from next.forms.backends import ActionMeta, FormActionBackend, ResponseShaper
    from next.transactions.hooks import HookedBlock

    from .effects import Effect


logger = logging.getLogger(__name__)

_OWNER_SALT: Final = "next.forms.run.owner"
_CONTENT_SALT: Final = "next.forms.run.content"

_APART: Final = "apart"
"""What names the slot of a body beside the slot of the run it ended."""


class UnguardedRepeatError(Exception):
    """A repeat the runtime sent by itself met nothing that tells of its first copy."""


class UnguardedSendError(Exception):
    """A form over a socket that promised to repeat a lost one met no claim to do so."""


def _marked(request: "HttpRequest") -> bool:
    """Whether the runtime sends this form once more by itself."""
    return request_header(request, FORM_REPEAT) == "1"


def _repeated(request: "HttpRequest") -> bool:
    """Whether the runtime sends this form once more if the answer is lost."""
    return tunneled(request) and run_backend_manager.get().shared


def _unnamed(request: "HttpRequest", meta: "ActionMeta") -> bool:
    """Whether a marked repeat names no earlier send, by a number or a wizard pass."""
    return (
        _marked(request)
        and form_number(request) is None
        and (meta.wizard_class is None or posted_token(request) is None)
    )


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


def _replay(answer: KeptAnswer | None, *, is_partial: bool) -> RepeatAnswer | None:
    """Return the kept `answer` anew, `None` for a body made for the other mode."""
    match answer:
        case KeptPage():
            return RepeatAnswer(None)
        case KeptRedirect(status, url):
            return RepeatAnswer(
                _ReplayedRedirect(status=status, headers={"Location": url})
            )
        case KeptBody() if answer.is_partial is is_partial:
            response = HttpResponse(answer.content, status=answer.status)
            for name, value in answer.headers:
                response[name] = value
            never_store(response)
            return RepeatAnswer(response)
        case KeptApart(slot):
            held = read_run(slot) or RunRecord()
            return _replay(decode_answer(held.outcome), is_partial=is_partial)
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

    def claim(self, slot: str) -> RunClaim | RunRecord | None:
        """Claim `slot`, or return the record that holds it, `None` to run unguarded.

        A repeat the runtime sent is refused then, as its first copy may have run. So is
        a send over a socket, whose repeat would run it again once the store is back.
        """
        held = claim_run(slot)
        if held is None and _marked(self.request):
            raise UnguardedRepeatError
        if held is None and _repeated(self.request):
            raise UnguardedSendError
        return held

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
        answer = None if self.signed else kept_answer(raw, is_partial=self.is_partial)
        proof = 0 if session_key(self.request) == self.session else -1
        owner = self.owners[proof] if self.owners else ""
        return partial(self._finish, claim, owner, answer, at_least)

    def _finish(
        self, claim: RunClaim, owner: str, answer: KeptAnswer | None, at_least: int
    ) -> None:
        """Write the end of the run with the key of a session the action started.

        Only the end is kept `at_least` that long, so a body goes apart for less.
        """
        if at_least and isinstance(answer, KeptBody):
            apart = replace(claim, slot=run_slot(claim.slot, _APART))
            apart.finish(RunRecord(finished=True, outcome=encode_answer(answer)))
            answer = KeptApart(apart.slot)
        ended = RunRecord(
            finished=True,
            owner=owner,
            content=self.content,
            outcome=None if answer is None else encode_answer(answer),
            session=self._started(),
        )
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
        again = _replay(decode_answer(outcome), is_partial=self.is_partial)
        return again or record.refusal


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
        if meta.repeatable:
            return cls()
        if _unnamed(request, meta) and not backend.shaper.validating(request):
            raise UnguardedRepeatError
        if meta.wizard_class is not None:
            return cls()
        number = form_number(request)
        if number is None or backend.shaper.validating(request):
            return cls()
        slot = run_slot(meta.uid, number)
        wait_run(slot)
        sent = Submission.of(backend.shaper, request)
        claim = sent.claim(slot)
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
            held = sent.claim(slot)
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
        if not spends(raw, shown=has_form or sent.is_partial):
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


__all__ = [
    "FormRun",
    "RepeatAnswer",
    "Submission",
    "UnguardedRepeatError",
    "UnguardedSendError",
]
