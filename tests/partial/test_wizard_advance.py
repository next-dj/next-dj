import time
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest
import time_machine
from django.contrib import messages
from django.contrib.messages.storage.fallback import FallbackStorage
from django.core.exceptions import BadRequest, PermissionDenied, ValidationError
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect

from next.assets.assets import CollectedAsset
from next.assets.manager import get_asset_manager
from next.forms.runs import FormRefusal
from next.forms.signals import action_refused, wizard_step_submitted
from next.pages.access import PageRefusal
from next.pages.visits import Visit
from next.partial import ZoneRenderResult
from next.partial.headers import CONTENT_TYPE, VALIDATE
from next.partial.render import render_zone
from next.partial.shaping import outcomes as outcomes_module
from next.partial.shaping.morph import messages_watched
from next.testing import NextClient, envelope_of
from tests.support import CountingWizardBackend
from tests.support.answers import ANSWERS
from tests.support.cases.origins import shown
from tests.support.cases.wizards import Tab, pass_token, wizard_site


def _advance_identity(
    next_client: NextClient, *, partial: bool | str = True
) -> HttpResponse:
    return next_client.post_action(
        "step_wizard", {"name": "Ada"}, origin="/wizard/identity/", partial=partial
    )


@pytest.mark.django_db()
class TestWizardAdvanceStepsByEnvelope:
    """A partial step advance morphs the next step's zone, never redirects.

    The first step validates and the master zone of the next step renders unbound.
    """

    def test_partial_advance_is_an_envelope_not_a_redirect(
        self, next_client: NextClient
    ) -> None:
        response = _advance_identity(next_client, partial="wizard-zone")
        assert response.status_code == 200
        assert response["Content-Type"] == CONTENT_TYPE
        assert envelope_of(response).zone_targets() == ["wizard-zone"]

    def test_partial_advance_swaps_the_step_fields(
        self, next_client: NextClient
    ) -> None:
        response = _advance_identity(next_client, partial="wizard-zone")
        html = envelope_of(response).html_for_zone("wizard-zone")
        assert 'name="scope"' in html
        assert 'name="name"' not in html

    def test_advance_stamps_next_step_origin_in_zone_html(
        self, next_client: NextClient
    ) -> None:
        response = _advance_identity(next_client, partial="wizard-zone")
        html = envelope_of(response).html_for_zone("wizard-zone")
        assert 'value="/wizard/scope/"' in html
        assert 'value="/wizard/identity/"' not in html

    def test_draft_lands_in_storage_on_the_partial_advance(
        self, next_client: NextClient
    ) -> None:
        _advance_identity(next_client, partial="wizard-zone")
        follow = next_client.post_action(
            "step_wizard", {"scope": ""}, origin="/wizard/scope/", partial="wizard-zone"
        )
        html = envelope_of(follow).html_for_zone("wizard-zone")
        assert 'name="scope"' in html


@pytest.mark.django_db()
class TestWizardAdvanceWithoutPartialSwitch:
    """A wizard POST without the partial switch keeps its plain 302 step redirect."""

    def test_advance_is_a_redirect_to_the_next_step(
        self, next_client: NextClient
    ) -> None:
        response = next_client.post_action(
            "step_wizard", {"name": "Ada"}, origin="/wizard/identity/"
        )
        assert response.status_code == 302
        assert response["Location"] == "/wizard/scope/"

    def test_no_partial_response_headers_leak(self, next_client: NextClient) -> None:
        response = next_client.post_action(
            "step_wizard", {"name": "Ada"}, origin="/wizard/identity/"
        )
        assert response["Content-Type"] != CONTENT_TYPE
        assert "X-Next-Version" not in response


_STEP = Path("step/page.py")


@pytest.mark.django_db()
class TestWizardAdvanceHonoursTheStepAdmission:
    """A next step whose page refuses the visit falls back to the redirect."""

    @pytest.mark.parametrize(
        "refusal",
        [
            PageRefusal(_STEP, 403, "permission", PermissionDenied()),
            PageRefusal(_STEP, 404, "not_found", Http404()),
            PageRefusal(_STEP, 400, "bad_request", BadRequest()),
            PageRefusal(_STEP, 302, "login", HttpResponseRedirect("/login/")),
        ],
        ids=["forbidden", "hidden", "malformed", "login"],
    )
    def test_a_refused_step_is_a_redirect_not_its_zone(
        self, next_client: NextClient, monkeypatch: pytest.MonkeyPatch, refusal
    ) -> None:
        asked = outcomes_module.page_manager.admits

        def admits(page_path, request, url_kwargs, dep_cache, **narrowed):
            if narrowed.get("visit") == Visit("/wizard/scope/"):
                return refusal
            return asked(page_path, request, url_kwargs, dep_cache, **narrowed)

        monkeypatch.setattr(outcomes_module.page_manager, "admits", admits)
        response = _advance_identity(next_client, partial="wizard-zone")
        assert response.status_code == 302
        assert response["Location"] == "/wizard/scope/"

    def test_a_step_url_on_another_page_is_a_redirect_not_its_zone(
        self, next_client: NextClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        resolve = outcomes_module.resolve_url_to_match

        def elsewhere(url, request, **options):
            step = resolve(url, request, **options)
            return replace(step, page_path=Path("/elsewhere/page.py"))

        monkeypatch.setattr(outcomes_module, "resolve_url_to_match", elsewhere)
        response = _advance_identity(next_client, partial="wizard-zone")
        assert response.status_code == 302
        assert response["Location"] == "/wizard/scope/"


@pytest.mark.django_db()
class TestWizardAdvanceRendersZoneNotPageView:
    """The advance renders only the next step zone, never the step page view."""

    def test_advance_renders_one_zone_and_no_page_view(
        self, next_client: NextClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls: list[tuple] = []
        original = outcomes_module.render_zone

        def _spy(page_path, zones, request, **kwargs):
            calls.append((page_path, zones))
            return original(page_path, zones, request, **kwargs)

        monkeypatch.setattr(outcomes_module, "render_zone", _spy)
        _advance_identity(next_client, partial="wizard-zone")
        assert len(calls) == 1
        _page_path, zones = calls[0]
        assert zones == ("wizard-zone",)


@pytest.mark.django_db()
class TestWizardAdvanceCsrfMeta:
    """A token rotation on a step advance stamps the CSRF meta on the morph.

    The advance reads the rotation flag before minting the next step's token.
    """

    def test_rotation_on_advance_stamps_csrf(
        self, next_client: NextClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The submit rotated its token, modelled by forcing the flag the shaper reads.
        monkeypatch.setattr(outcomes_module, "csrf_rotated", lambda _request: True)
        response = _advance_identity(next_client, partial="wizard-zone")
        envelope = envelope_of(response).data
        assert "csrf" in envelope
        assert envelope["csrf"]["token"]

    def test_no_rotation_leaves_no_csrf_on_advance(
        self, next_client: NextClient
    ) -> None:
        response = _advance_identity(next_client, partial="wizard-zone")
        assert "csrf" not in envelope_of(response).data


@pytest.mark.django_db()
class TestWizardInvalidStepZoneMorph:
    """An invalid wizard step morphs the bound form with errors into the zone.

    The bound form carries the submitted value, so the error state renders.
    """

    def test_invalid_step_zone_carries_bound_submitted_value(
        self, next_client: NextClient
    ) -> None:
        _advance_identity(next_client, partial="wizard-zone")
        too_long = "x" * 101
        response = next_client.post_action(
            "step_wizard",
            {"scope": too_long},
            origin="/wizard/scope/",
            partial="wizard-zone",
        )
        assert response["X-Next-Form"] == "invalid"
        html = envelope_of(response).html_for_zone("wizard-zone")
        assert too_long in html


@pytest.mark.django_db()
class TestWizardAdvanceShipsZoneAssetsAndContext:
    """A step whose zone body introduces assets ships the manifest and delta."""

    def test_advance_forwards_assets_and_context_delta(
        self, next_client: NextClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        collector = get_asset_manager().create_collector()
        collector.add(CollectedAsset(url="/static/next/wizard.css", kind="css"))
        collector.add_js_context("progress", 42)
        crafted = ZoneRenderResult(
            html={"wizard-zone": '<div data-next-zone="wizard-zone">step</div>'},
            bodies={"wizard-zone": "step"},
            collector=collector,
        )
        monkeypatch.setattr(
            outcomes_module, "render_zone", lambda *args, **kwargs: crafted
        )
        response = _advance_identity(next_client, partial="wizard-zone")
        envelope = envelope_of(response)
        assert {
            "kind": "css",
            "url": "/static/next/wizard.css",
            "load": "link",
        } in envelope.assets
        context_ops = [op for op in envelope.ops if op["op"] == "context"]
        assert context_ops == [{"op": "context", "data": {"progress": 42}}]

    def test_the_reply_counts_from_the_start_of_its_render(
        self, next_client: NextClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        with time_machine.travel(datetime.now(UTC), tick=False) as clock:
            began = time.time_ns() // 1_000_000

            def render(*args: object, **kwargs: object) -> ZoneRenderResult:
                clock.shift(5)
                return render_zone(*args, **kwargs)

            monkeypatch.setattr(outcomes_module, "render_zone", render)
            response = _advance_identity(next_client, partial="wizard-zone")
        assert response.json()["rendered"] == began


@pytest.mark.django_db()
class TestWizardAdvanceWholePage:
    """A wizard advance with no zone extract-morphs the next step form.

    Without a named zone the whole next step page is re-rendered, never an empty 204.
    """

    @pytest.fixture()
    def morph_html(self, next_client: NextClient) -> str:
        response = _advance_identity(next_client)
        return next(
            op["html"] for op in envelope_of(response).ops if op["op"] == "morph"
        )

    def test_advance_without_zone_extract_morphs_the_next_step(
        self, next_client: NextClient
    ) -> None:
        response = _advance_identity(next_client)
        assert response.status_code == 200
        envelope = envelope_of(response)
        assert envelope.op_verbs() == ["morph"]
        assert envelope.form_targets()

    def test_advance_without_zone_carries_the_next_step_field(
        self, morph_html: str
    ) -> None:
        assert 'name="scope"' in morph_html

    def test_advance_without_zone_stamps_the_next_step_origin(
        self, morph_html: str
    ) -> None:
        assert 'value="/wizard/scope/"' in morph_html
        assert 'value="/wizard/identity/"' not in morph_html


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("partial", ["steps", True], ids=["zone", "whole-page"])
def test_a_visitor_sent_back_reads_why_in_a_toast(tmp_path: Path, partial) -> None:
    with wizard_site(tmp_path):
        tab = Tab("order_wizard")
        last = tab.open("/order/name/").send(name="a").send(size="b")
        assert last.send(note="n").address == "/"
        answer = last.post(note="other", partial=partial)
        toasts = [op for op in envelope_of(answer).ops if op["op"] == "toast"]
        assert toasts == [
            {
                "op": "toast",
                "text": FormRefusal.FINISHED.error().message,
                "variant": "warning",
            }
        ]
        html = shown(answer)
        assert 'value="/order/name/"' in html
        assert 'name="name"' in html
        assert tab.open("/order/name/").messages == []


@pytest.mark.django_db(transaction=True)
def test_the_zone_of_the_next_step_brings_its_links(tmp_path: Path) -> None:
    with wizard_site(tmp_path):
        body = tmp_path / "order" / "[step]" / "template.djx"
        link = '{% more zone="steps" next=2 %}More{% endmore %}'
        body.write_text(body.read_text() + link)
        first = Tab("order_wizard").open("/order/name/")
        answer = first.post(name="a", partial="steps")
    envelope = envelope_of(answer)
    assert envelope.zone_targets() == ["steps", "steps-more"]
    assert 'name="size"' in envelope.html_for_zone("steps")


@pytest.mark.django_db(transaction=True)
class TestPendingMessages:
    """A partial advance shows what waits in `django.contrib.messages` once."""

    @staticmethod
    def _saying(request: HttpRequest, **_kwargs: object) -> None:
        messages.info(request, "Step saved.")

    @pytest.fixture(autouse=True)
    def _receiver(self) -> Iterator[None]:
        wizard_step_submitted.connect(self._saying)
        yield
        wizard_step_submitted.disconnect(self._saying)

    @pytest.mark.parametrize(
        ("action", "address", "data", "partial"),
        [
            ("order_wizard", "/order/name/", {"name": "a"}, "steps"),
            ("order_wizard", "/order/name/", {"name": "a"}, True),
            ("kind_wizard", "/kind/kind/", {"kind": "full"}, True),
        ],
        ids=["zone", "whole-page", "printed-around-the-form"],
    )
    def test_they_turn_into_toasts(
        self, tmp_path: Path, action: str, address: str, data: dict, partial
    ) -> None:
        with wizard_site(tmp_path):
            tab = Tab(action)
            answer = tab.open(address).post(partial=partial, **data)
            ops = envelope_of(answer).ops
            assert [op["text"] for op in ops if op["op"] == "toast"] == ["Step saved."]
            assert tab.open(address).messages == []

    def test_a_zone_that_prints_them_gets_no_toast(self, tmp_path: Path) -> None:
        with wizard_site(tmp_path):
            page = Tab("kind_wizard").open("/kind/kind/")
            answer = page.post(kind="full", partial="steps")
        assert '<p class="message">Step saved.</p>' in shown(answer)
        assert _toasts(answer) == []

    def test_a_validate_pass_that_prints_them_leaves_them_waiting(
        self, tmp_path: Path
    ) -> None:
        with wizard_site(tmp_path):
            page = Tab("kind_wizard").open("/kind/kind/")
            assert page.post(kind="full").status_code == 302
            blur = page.tab.client.post_action(
                "kind_wizard",
                {"kind": "full"},
                origin=page.address,
                partial="steps",
                headers={VALIDATE: "kind"},
            )
            answers = [blur, page.post(kind="", partial="steps")]
        assert ["Step saved." in shown(answer) for answer in answers] == [True, True]


def _toasts(answer: HttpResponse) -> list[str]:
    return [op["text"] for op in envelope_of(answer).ops if op["op"] == "toast"]


@pytest.mark.django_db(transaction=True)
class TestMessagesReadBefore:
    """A message queued after the pending ones were read is told all the same."""

    @staticmethod
    def _renewing(request: HttpRequest, **_kwargs: object) -> None:
        assert list(messages.get_messages(request)) == []
        messages.info(request, "fresh")

    @pytest.fixture(autouse=True)
    def _receivers(self) -> Iterator[None]:
        for signal in (wizard_step_submitted, action_refused):
            signal.connect(self._renewing)
        yield
        for signal in (wizard_step_submitted, action_refused):
            signal.disconnect(self._renewing)

    @pytest.mark.parametrize(
        ("action", "address", "data", "answered"),
        [
            pytest.param("order_wizard", "/order/name/", {"name": "a"}, [], id="step"),
            pytest.param(
                "solo_wizard", "/solo/only/", {"name": "a"}, [None], id="none"
            ),
            pytest.param(
                "solo_wizard",
                "/solo/only/",
                {"name": "a"},
                [ValidationError("no")],
                id="refusal",
            ),
        ],
    )
    def test_it_is_toasted_and_never_shown_later(
        self, tmp_path: Path, action: str, address: str, data: dict, answered: list
    ) -> None:
        with wizard_site(tmp_path):
            ANSWERS.extend(answered)
            page = Tab(action).open(address)
            assert _toasts(page.post(partial="steps", **data)) == ["fresh"]
            assert page.tab.open("/order/name/").messages == []


@pytest.mark.parametrize(
    ("read", "printed", "left", "mark"),
    [
        pytest.param(True, False, False, True, id="read"),
        pytest.param(False, False, False, False, id="waiting"),
        pytest.param(False, True, False, True, id="printed"),
        pytest.param(False, True, True, False, id="printed-and-left"),
    ],
)
def test_a_render_that_raises_leaves_the_mark_of_the_messages(
    rf, *, read: bool, printed: bool, left: bool, mark: bool
) -> None:
    request = rf.get("/")
    request.session = {}
    request._messages = storage = FallbackStorage(request)
    storage.used = read
    seen = []

    def render() -> None:
        seen.append(storage.used)
        storage.used = printed
        raise LookupError

    with pytest.raises(LookupError), messages_watched(request, left=left):
        render()
    assert storage.used is mark
    assert seen == [False]


@pytest.mark.django_db(transaction=True)
def test_a_step_reached_on_a_shared_page_names_its_run(tmp_path: Path) -> None:
    entry = {"BACKEND": "next.forms.CacheFormWizardBackend", "OPTIONS": {}}
    with wizard_site(tmp_path, FORM_WIZARD_BACKEND=entry):
        answer = Tab("open_wizard").open("/open/city/").post(city="Riga", partial=True)
        html = shown(answer)
    assert 'name="seat"' in html
    assert pass_token(html) is not None


@pytest.mark.django_db()
class TestWizardAdvanceStorageBudget:
    """One round trip to wizard storage per advanced step.

    A failure means the advance grew a round trip beyond one save and one load.
    """

    def test_partial_advance_pays_one_save_and_one_load(
        self, next_client: NextClient, counting_wizard_backend: CountingWizardBackend
    ) -> None:
        response = _advance_identity(next_client, partial="wizard-zone")
        assert response.status_code == 200
        assert counting_wizard_backend.saves == 1
        assert counting_wizard_backend.loads == 1
        assert counting_wizard_backend.clears == 0
