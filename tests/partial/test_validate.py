from pathlib import Path

import pytest
from django.contrib.auth import get_user_model
from django.test import override_settings

from next.partial.headers import CONTENT_TYPE, VALIDATE
from next.partial.signals import field_validated
from next.testing import NextClient, envelope_of
from tests.support import CountingWizardBackend, action_uid, routed
from tests.support.errors import fail_call
from tests.support.pages import loaded_page


User = get_user_model()

_VALIDATE_HEADER = f"HTTP_{VALIDATE.upper().replace('-', '_')}"

pytestmark = pytest.mark.django_db


_FLAG_PAGE = """
from django import forms

from next.forms import Form
from next.pages import context, page

page.public()


@context("flag", serialize=True)
def flag():
    return 1


class FlagForm(Form):
    title = forms.CharField(max_length=5)

    def on_valid(self):
        return None
"""


class _ForeignSender:
    """A sender no validate pass ever sends under."""


@pytest.mark.parametrize(
    ("headers", "carried"),
    [({}, [{"flag": 1}]), ({VALIDATE: "title"}, [])],
    ids=["send", "blur"],
)
def test_only_a_send_carries_the_client_context(
    tmp_path: Path, headers: dict[str, str], carried: list[object]
) -> None:
    body = '{% zone "box" %}{{ flag }}{% form "flag_form" %}{{ form }}{% endform %}'
    with override_settings(BASE_DIR=tmp_path):
        loaded_page(tmp_path, _FLAG_PAGE)
        (tmp_path / "template.djx").write_text(f"{body}{{% endzone %}}")
    with routed(tmp_path):
        answer = NextClient().post_action(
            "flag_form", {"title": ""}, origin="/", partial="box", headers=headers
        )
    ops = answer.json()["ops"]
    assert ops[0]["op"] == "morph"
    assert [op["data"] for op in ops if op["op"] == "context"] == carried


@pytest.fixture()
def email_blur(next_client):
    """Blur-validate the email field of the sample form once for the class."""
    return next_client.post_action(
        "validate_form",
        {"email": "bad"},
        origin="/",
        partial=True,
        **{_VALIDATE_HEADER: "email"},
    )


class TestValidateOnlyEnvelope:
    """A validate request returns a 200 form morph without running the handler."""

    def test_status_and_content_type(self, email_blur) -> None:
        assert email_blur.status_code == 200
        assert email_blur["Content-Type"] == CONTENT_TYPE

    def test_envelope_morphs_the_form_by_uid(self, email_blur) -> None:
        envelope = envelope_of(email_blur)
        assert envelope.op_verbs() == ["morph"]
        assert envelope.form_targets() == [action_uid("validate_form")]

    def test_no_invalid_form_header(self, email_blur) -> None:
        assert "X-Next-Form" not in email_blur


class TestValidateErrorFiltering:
    """The validate pass surfaces only the requested fields' errors."""

    def test_requested_field_keeps_its_error(self, next_client: NextClient) -> None:
        response = next_client.post_action(
            "validate_form",
            {"email": "bad"},
            origin="/",
            partial=True,
            **{_VALIDATE_HEADER: "email"},
        )
        meta = envelope_of(response).form_meta()
        assert meta is not None
        assert "email" in meta["errors"]

    def test_unfilled_field_gets_no_required_error(
        self, next_client: NextClient
    ) -> None:
        response = next_client.post_action(
            "validate_form",
            {"email": "bad"},
            origin="/",
            partial=True,
            **{_VALIDATE_HEADER: "email"},
        )
        meta = envelope_of(response).form_meta()
        assert meta is not None
        assert "name" not in meta["errors"]

    def test_non_field_errors_are_always_dropped(self, next_client: NextClient) -> None:
        response = next_client.post_action(
            "validate_form",
            {"email": "bad"},
            origin="/",
            partial=True,
            **{_VALIDATE_HEADER: "email"},
        )
        meta = envelope_of(response).form_meta()
        assert meta is not None
        assert "__all__" not in meta["errors"]

    def test_file_field_is_dropped_from_targets(self, next_client: NextClient) -> None:
        response = next_client.post_action(
            "validate_form",
            {"email": "ok@example.com"},
            origin="/",
            partial=True,
            **{_VALIDATE_HEADER: "email,avatar"},
        )
        meta = envelope_of(response).form_meta()
        assert meta is not None
        assert "avatar" not in meta["errors"]


class TestValidateBehindGuard:
    """A guarded validate request tells an anonymous caller nothing about the form."""

    def test_anonymous_validate_runs_no_validator(
        self, next_client: NextClient
    ) -> None:
        received: list[dict] = []

        def _record(**kwargs) -> None:
            received.append(kwargs)

        field_validated.connect(_record)
        try:
            response = next_client.post_action(
                "guarded_validate_form",
                {"email": "bad"},
                origin="/",
                partial=True,
                **{_VALIDATE_HEADER: "email"},
            )
        finally:
            field_validated.disconnect(_record)
        envelope = envelope_of(response)
        assert (envelope.ops, envelope.form_meta()) == ([], None)
        assert received == []

    def test_authenticated_validate_returns_an_envelope(
        self, next_client: NextClient
    ) -> None:
        user = User.objects.create_user(username="ada", password="secret")
        next_client.force_login(user)
        response = next_client.post_action(
            "guarded_validate_form",
            {"email": "bad"},
            origin="/",
            partial=True,
            **{_VALIDATE_HEADER: "email"},
        )
        assert response.status_code == 200
        assert response["Content-Type"] == CONTENT_TYPE


class TestValidateBehindViewPermissions:
    """A validate request denied by the view-permission layer runs no validator.

    The hook runs before the form binds, so a blur is no brute-force oracle.
    """

    def test_anonymous_validate_is_denied_not_an_envelope(
        self, next_client: NextClient
    ) -> None:
        received: list[dict] = []

        def _record(**kwargs) -> None:
            received.append(kwargs)

        field_validated.connect(_record)
        try:
            response = next_client.post_action(
                "view_guard_validate_form",
                {"email": "taken@example.com"},
                origin="/",
                partial=True,
                **{_VALIDATE_HEADER: "email"},
            )
        finally:
            field_validated.disconnect(_record)
        assert response["Content-Type"] != CONTENT_TYPE
        assert received == []

    def test_authenticated_validate_runs_the_validator_behind_the_hook(
        self, next_client: NextClient
    ) -> None:
        user = User.objects.create_user(username="ida", password="secret")
        next_client.force_login(user)
        response = next_client.post_action(
            "view_guard_validate_form",
            {"email": "taken@example.com"},
            origin="/",
            partial=True,
            **{_VALIDATE_HEADER: "email"},
        )
        assert response.status_code == 200
        assert response["Content-Type"] == CONTENT_TYPE
        meta = envelope_of(response).form_meta()
        assert meta is not None
        assert meta["errors"]["email"] == ["address already registered"]


class TestValidateCsrfMeta:
    """The validate envelope carries the CSRF meta only on a token rotation."""

    def test_rotation_stamps_the_csrf_payload(self, next_client: NextClient) -> None:
        response = next_client.post_action(
            "rotating_validate_form",
            {"email": "bad"},
            origin="/",
            partial=True,
            **{_VALIDATE_HEADER: "email"},
        )
        envelope = envelope_of(response).data
        assert "csrf" in envelope
        assert envelope["csrf"]["token"]

    def test_no_rotation_leaves_no_csrf_meta(self, next_client: NextClient) -> None:
        response = next_client.post_action(
            "validate_form",
            {"email": "bad"},
            origin="/",
            partial=True,
            **{_VALIDATE_HEADER: "email"},
        )
        assert "csrf" not in envelope_of(response).data


class TestValidateInsideAZone:
    """A validate request from a form inside a zone morphs that zone."""

    def test_zone_morph_replaces_extract(self, next_client: NextClient) -> None:
        response = next_client.post_action(
            "zoned_rename_form",
            {"title": ""},
            origin="/board_settings/",
            partial="rename-board",
            **{_VALIDATE_HEADER: "title"},
        )
        envelope = envelope_of(response)
        assert envelope.op_verbs() == ["morph"]
        assert envelope.zone_targets() == ["rename-board"]
        assert "This field is required." in envelope.html_for_zone("rename-board")


class TestValidateOnAWizardStep:
    """A validate request on a wizard step shapes a morph without saving.

    Wizard storage stays empty, because a blur runs neither the handler nor `save_step`.
    """

    def test_wizard_validate_returns_an_envelope(self, next_client: NextClient) -> None:
        response = next_client.post_action(
            "step_wizard",
            {"name": ""},
            origin="/wizard/identity/",
            partial="wizard-zone",
            **{_VALIDATE_HEADER: "name"},
        )
        assert response.status_code == 200
        assert response["Content-Type"] == CONTENT_TYPE
        assert envelope_of(response).op_verbs() == ["morph"]

    def test_wizard_validate_does_not_advance(self, next_client: NextClient) -> None:
        response = next_client.post_action(
            "step_wizard",
            {"name": "Ada"},
            origin="/wizard/identity/",
            partial="wizard-zone",
            **{_VALIDATE_HEADER: "name"},
        )
        html = envelope_of(response).html_for_zone("wizard-zone")
        assert 'name="name"' in html
        assert 'name="scope"' not in html

    def test_wizard_validate_writes_no_storage(
        self, next_client: NextClient, counting_wizard_backend: CountingWizardBackend
    ) -> None:
        next_client.post_action(
            "step_wizard",
            {"name": "Ada"},
            origin="/wizard/identity/",
            partial="wizard-zone",
            **{_VALIDATE_HEADER: "name"},
        )
        assert counting_wizard_backend.saves == 0
        assert counting_wizard_backend.clears == 0


class TestValidateSignalAndFieldNames:
    """The validate signal fires behind the guard with the scrubbed fields."""

    def test_signal_reports_the_requested_field_names(
        self, next_client: NextClient
    ) -> None:
        received: list[dict] = []

        def _record(**kwargs) -> None:
            received.append(kwargs)

        field_validated.connect(_record)
        try:
            next_client.post_action(
                "validate_form",
                {"email": "bad"},
                origin="/",
                partial=True,
                **{_VALIDATE_HEADER: "email,avatar"},
            )
        finally:
            field_validated.disconnect(_record)
        assert len(received) == 1
        assert received[0]["field_names"] == ("email",)
        assert received[0]["error_count"] == 1

    def test_a_receiver_that_raises_changes_no_answer(
        self, next_client: NextClient, caplog
    ) -> None:
        field_validated.connect(fail_call)
        try:
            answer = next_client.post_action(
                "validate_form",
                {"email": "bad"},
                origin="/",
                partial=True,
                **{_VALIDATE_HEADER: "email"},
            )
        finally:
            field_validated.disconnect(fail_call)
        assert answer.status_code == 200
        logged = [r for r in caplog.records if r.name == "django.dispatch"]
        assert [record.exc_info[0] for record in logged] == [ConnectionError]

    def test_a_receiver_bound_to_another_sender_hears_nothing(
        self, next_client: NextClient
    ) -> None:
        """The guard reads the protocol backend class, so another sender stays quiet."""
        received: list[dict] = []

        def _record(**kwargs) -> None:
            received.append(kwargs)

        field_validated.connect(_record, sender=_ForeignSender)
        try:
            next_client.post_action(
                "validate_form",
                {"email": "bad"},
                origin="/",
                partial=True,
                **{_VALIDATE_HEADER: "email"},
            )
        finally:
            field_validated.disconnect(_record, sender=_ForeignSender)
        assert received == []
