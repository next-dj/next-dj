import time
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
import time_machine
from django import forms
from django.core.exceptions import ValidationError
from django.http import HttpRequest, HttpResponse

from next.forms import ActionRegistration
from next.forms.manager import form_action_manager
from next.forms.rendering import render_origin_page
from next.partial.headers import CONTENT_TYPE
from next.testing import NextClient, envelope_of
from tests.support import action_uid
from tests.support.cases.formset_errors import CrossRowFormSet, ErrorRow


pytestmark = pytest.mark.django_db


def _cross_row_rows() -> tuple[type[forms.BaseFormSet], dict]:
    formset_class = forms.formset_factory(ErrorRow, formset=CrossRowFormSet, extra=0)
    return formset_class, {"initial": [{}]}


def _save_rows(request: HttpRequest, form: forms.BaseFormSet) -> HttpResponse:
    return HttpResponse(f"saved {form.total_form_count()} on {request.method}")


@pytest.fixture()
def cross_row_action() -> Iterator[str]:
    """Register a formset action whose own clean always fails, rolled back after."""
    backend = form_action_manager.default_backend
    snapshot = backend.snapshot()
    form_action_manager.register_action(
        ActionRegistration(
            name="cross_row_rows",
            file_path=__file__,
            scope="shared",
            handler=_save_rows,
            form_class=_cross_row_rows,
            public=True,
        )
    )
    yield "cross_row_rows"
    backend.restore(snapshot)


class _TitleForm(forms.Form):
    title = forms.CharField()


def _title_form() -> tuple[type[forms.Form], dict]:
    return _TitleForm, {"initial": {}}


def _refuse_title(form: _TitleForm) -> HttpResponse:
    raise ValidationError({"title": "Taken"})


@pytest.fixture()
def refusing_action() -> Iterator[str]:
    backend = form_action_manager.default_backend
    snapshot = backend.snapshot()
    form_action_manager.register_action(
        ActionRegistration(
            name="refusing_title",
            file_path=__file__,
            scope="shared",
            handler=_refuse_title,
            form_class=_title_form,
            public=True,
        )
    )
    yield "refusing_title"
    backend.restore(snapshot)


class TestInvalidEnvelopeAddressesOnlyTheFailedForm:
    """An invalid submit on a three-form page touches only the failed form."""

    def test_only_the_failed_form_is_a_target(self, next_client: NextClient) -> None:
        response = next_client.post_action(
            "rename_board_form", {"title": ""}, origin="/board_forms/", partial=True
        )
        envelope = envelope_of(response)
        assert envelope.op_verbs() == ["morph"]
        assert envelope.form_targets() == [action_uid("rename_board_form")]

    def test_neighbouring_form_uids_appear_in_no_target(
        self, next_client: NextClient
    ) -> None:
        response = next_client.post_action(
            "rename_board_form", {"title": ""}, origin="/board_forms/", partial=True
        )
        targets = envelope_of(response).targets()
        column_uid = action_uid("create_column_form")
        archive_uid = action_uid("archive_board_form")
        assert all(target != {"form": column_uid} for target in targets)
        assert all(target != {"form": archive_uid} for target in targets)

    def test_the_only_op_carries_the_extract_flag(
        self, next_client: NextClient
    ) -> None:
        response = next_client.post_action(
            "rename_board_form", {"title": ""}, origin="/board_forms/", partial=True
        )
        assert envelope_of(response).ops[0].get("extract") is True


class TestInvalidEnvelopeHeaderContract:
    """The invalid-form header contract survives the partial path."""

    def test_status_content_type_and_form_headers(
        self, next_client: NextClient
    ) -> None:
        response = next_client.post_action(
            "rename_board_form", {"title": ""}, origin="/board_forms/", partial=True
        )
        assert response.status_code == 200
        assert response["Content-Type"] == CONTENT_TYPE
        assert response["X-Next-Form"] == "invalid"
        assert response["X-Next-Action"] == action_uid("rename_board_form")


class TestInvalidFormMetaIsMachineReadable:
    """The form meta carries machine-readable errors from the field specs."""

    def test_meta_reports_invalid_with_field_errors(
        self, next_client: NextClient
    ) -> None:
        response = next_client.post_action(
            "rename_board_form", {"title": ""}, origin="/board_forms/", partial=True
        )
        meta = envelope_of(response).form_meta()
        assert meta == {
            "uid": action_uid("rename_board_form"),
            "valid": False,
            "errors": {"title": ["This field is required."]},
        }


def test_a_refused_handler_answers_with_the_invalid_envelope(
    next_client: NextClient, refusing_action: str
) -> None:
    response = next_client.post_action(
        refusing_action, {"title": "Ada"}, origin="/board_forms/", partial=True
    )
    assert response.status_code == 200
    assert response["X-Next-Form"] == "invalid"
    assert envelope_of(response).form_meta() == {
        "uid": action_uid(refusing_action),
        "valid": False,
        "errors": {"title": ["Taken"]},
    }


class TestInvalidFormsetMetaCarriesNonFormErrors:
    """A formset rejected only across rows still reports invalid form meta."""

    def test_formset_non_form_failure_meta_is_invalid_with_all_key(
        self, next_client: NextClient, cross_row_action: str
    ) -> None:
        response = next_client.post_action(
            cross_row_action,
            {"form-TOTAL_FORMS": "1", "form-INITIAL_FORMS": "0", "form-0-title": "ok"},
            origin="/board_forms/",
            partial=True,
        )
        assert response["X-Next-Form"] == "invalid"
        meta = envelope_of(response).form_meta()
        assert meta == {
            "uid": action_uid(cross_row_action),
            "valid": False,
            "errors": {"__all__": ["Cross-row failure."]},
        }


class TestInvalidWithZoneMorphsTheZone:
    """A form inside a zone re-renders only that zone with the bound form."""

    def test_zone_morph_replaces_extract(self, next_client: NextClient) -> None:
        response = next_client.post_action(
            "zoned_rename_form",
            {"title": ""},
            origin="/board_settings/",
            partial="rename-board",
        )
        envelope = envelope_of(response)
        assert envelope.op_verbs() == ["morph"]
        assert envelope.zone_targets() == ["rename-board"]
        assert envelope.form_targets() == []

    def test_bound_form_errors_reach_the_zone_body(
        self, next_client: NextClient
    ) -> None:
        response = next_client.post_action(
            "zoned_rename_form",
            {"title": ""},
            origin="/board_settings/",
            partial="rename-board",
        )
        html = envelope_of(response).html_for_zone("rename-board")
        assert "required" in html.lower()

    def test_zone_morph_still_carries_form_meta(self, next_client: NextClient) -> None:
        response = next_client.post_action(
            "zoned_rename_form",
            {"title": ""},
            origin="/board_settings/",
            partial="rename-board",
        )
        meta = envelope_of(response).form_meta()
        assert meta is not None
        assert meta["valid"] is False


class TestResultRedirectBecomesVisit:
    """A handler redirect packs into a visit, validating the host."""

    def test_internal_redirect_travels_as_internal_visit(
        self, next_client: NextClient
    ) -> None:
        response = next_client.post_action(
            "internal_redirect_form", {"name": "ok"}, origin="/", partial=True
        )
        ops = envelope_of(response).ops
        assert ops == [{"op": "visit", "href": "/done/"}]

    def test_returned_row_travels_as_a_visit_to_its_canonical_url(
        self, next_client: NextClient
    ) -> None:
        response = next_client.post_action(
            "instance_redirect_form", {"name": "ok"}, origin="/", partial="form"
        )
        assert response.status_code == 200
        assert envelope_of(response).ops == [{"op": "visit", "href": "/groups/ok/"}]

    def test_external_redirect_carries_full_navigation_marker(
        self, next_client: NextClient
    ) -> None:
        response = next_client.post_action(
            "external_redirect_form", {"name": "ok"}, origin="/", partial=True
        )
        ops = envelope_of(response).ops
        assert ops == [
            {
                "op": "visit",
                "href": "https://oauth.example.com/authorize",
                "external": True,
            }
        ]


class TestResultAuthoredPatchPassesThrough:
    """A handler that returns a PatchResponse passes through unchanged."""

    def test_authored_envelope_is_served_verbatim(
        self, next_client: NextClient
    ) -> None:
        response = next_client.post_action(
            "authored_patch_form", {"name": "ok"}, origin="/", partial=True
        )
        assert envelope_of(response).op_verbs() == ["toast"]
        assert envelope_of(response).toasts()[0]["text"] == "authored"


class TestResultMetaSyncsTheOriginHead:
    """A handler's `meta` resolves against the page the form was posted from."""

    @pytest.mark.parametrize("name", ["Wallets", "Set {title} {0}"])
    def test_the_title_is_templated_by_the_origin_chain(
        self, next_client: NextClient, name: str
    ) -> None:
        response = next_client.post_action(
            "meta_sync_form", {"name": name}, origin="/titled/leaf/", partial=True
        )
        assert response.status_code == 200
        assert response["Content-Type"] == CONTENT_TYPE
        envelope = envelope_of(response)
        assert envelope.op_verbs() == ["meta"]
        assert envelope.ops[0] == {
            "op": "meta",
            "title": f"{name} · Site",
            "description": "Synced",
            "canonical": None,
            "robots": None,
        }


class TestResultRichResponseFallsThrough:
    """A non-redirect rich response falls through to the full path."""

    def test_plain_html_response_is_not_an_envelope(
        self, next_client: NextClient
    ) -> None:
        response = next_client.post_action(
            "rich_response_form", {"name": "ok"}, origin="/", partial=True
        )
        assert response["Content-Type"] != CONTENT_TYPE
        assert response.content == b"<p>plain</p>"


@pytest.mark.django_db(transaction=True)
class TestSuccessFunnelMorphsAndDrainsMessages:
    """A None result morphs the form zone and drains messages to toasts.

    The zoned rename form flashes a success message and an info note on a valid submit.
    """

    def test_zone_morph_and_message_toasts(self, next_client: NextClient) -> None:
        response = next_client.post_action(
            "zoned_rename_form",
            {"title": "Renamed"},
            origin="/board_settings/",
            partial="rename-board",
        )
        envelope = envelope_of(response)
        assert envelope.zone_targets() == ["rename-board"]
        toast_texts = {toast["text"] for toast in envelope.toasts()}
        assert toast_texts == {"Board renamed", "secondary note"}

    def test_success_omits_the_invalid_headers(self, next_client: NextClient) -> None:
        response = next_client.post_action(
            "zoned_rename_form",
            {"title": "Renamed"},
            origin="/board_settings/",
            partial="rename-board",
        )
        assert "X-Next-Form" not in response

    def test_a_repeat_request_does_not_replay_the_drained_messages(
        self, next_client: NextClient
    ) -> None:
        first = next_client.post_action(
            "zoned_rename_form",
            {"title": "Renamed"},
            origin="/board_settings/",
            partial="rename-board",
        )
        assert len(envelope_of(first).toasts()) == 2
        second = next_client.post_action(
            "zoned_rename_form",
            {"title": "Again"},
            origin="/board_settings/",
            partial="rename-board",
        )
        # the first request's messages are drained, so the second flashes its own two
        assert len(envelope_of(second).toasts()) == 2


class TestSuccessFunnelExtractMorphWithoutZone:
    """Without a named zone the success funnel extract-morphs the form."""

    def test_extract_morph_of_the_form_by_uid(self, next_client: NextClient) -> None:
        response = next_client.post_action(
            "regression_form", {"name": "ok"}, origin="/", partial=True
        )
        envelope = envelope_of(response)
        assert envelope.op_verbs() == ["morph"]
        assert envelope.form_targets() == [action_uid("regression_form")]
        assert envelope.ops[0].get("extract") is True

    def test_the_reply_counts_from_the_start_of_its_render(
        self, next_client: NextClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        with time_machine.travel(datetime.now(UTC), tick=False) as clock:
            began = time.time_ns() // 1_000_000

            def render(*args: object, **kwargs: object) -> str:
                clock.shift(5)
                return render_origin_page(*args, **kwargs)

            monkeypatch.setattr("next.partial.shaping.morph.render_origin_page", render)
            response = next_client.post_action(
                "regression_form", {"name": "ok"}, origin="/", partial=True
            )
        assert response.json()["rendered"] == began
