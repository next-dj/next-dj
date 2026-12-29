import re
from datetime import UTC, datetime
from pathlib import Path

import pytest
from access import services
from access.backends import _origin_step, _safe_form_payload
from access.forms import POLICY_FIELD, AcknowledgedStep
from access.models import AccessRequest, AuditEntry
from access.signals import _on_form_access_denied
from django.contrib.sessions.backends.db import SessionStore
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.http import HttpRequest, QueryDict

from next.forms.manager import form_action_manager
from next.forms.signals import (
    action_dispatched,
    action_refused,
    form_access_denied,
    form_validation_failed,
)
from next.testing import loaded_module


pytestmark = pytest.mark.django_db


EXAMPLE_ROOT = Path(__file__).resolve().parent.parent
PAGES_ROOT = EXAMPLE_ROOT / "access" / "pages"


_COMPONENTS = PAGES_ROOT / "_components"
_STEP_COMPONENTS = PAGES_ROOT / "request" / "[step]" / "_components"

_progress = loaded_module(_STEP_COMPONENTS / "progress_bar" / "component.py")
_audit_row = loaded_module(_COMPONENTS / "audit_row" / "component.py")
_step_section = loaded_module(_STEP_COMPONENTS / "step_section" / "component.py")
_audit_totals = loaded_module(_COMPONENTS / "audit_totals" / "component.py")

WIZARD_ACTION = "access_request_wizard"
STEP_NAMES = ("identity", "scope", "approval")
_CHECKED = re.compile(r"\schecked(?=[\s>])")
FILING = {
    "full_name": "Ada Lovelace",
    "email": "ada@example.com",
    "team": "Computing",
    "project_slug": "engine",
    "reason": "reads",
    "expires_in_days": 7,
    "approver_email": "grace@example.com",
}


def _wizard_class():
    return form_action_manager.require_action_meta(WIZARD_ACTION).wizard_class


def _step_form(name: str):
    return dict(_wizard_class().Meta.steps)[name]


def _is_ticked(html: str) -> bool:
    return _CHECKED.search(html) is not None


def _wizard(step: str, stored: dict[str, dict[str, object]] | None = None):
    request = HttpRequest()
    request.session = SessionStore()
    wizard = _wizard_class()(
        request=request, url_kwargs={"step": step}, base_path=f"/request/{step}/"
    )
    for name, data in (stored or {}).items():
        wizard.save_step(name, {key: (str(value),) for key, value in data.items()})
    return wizard


@pytest.fixture()
def make_audit_entry():
    def _make(**fields) -> AuditEntry:
        return AuditEntry(
            **{
                "action_name": "x",
                "kind": AuditEntry.KIND_DISPATCHED,
                "source": AuditEntry.SOURCE_BACKEND,
                **fields,
            }
        )

    return _make


@pytest.fixture()
def create_audit_entry(make_audit_entry):
    def _create(**fields) -> AuditEntry:
        entry = make_audit_entry(**fields)
        entry.save()
        return entry

    return _create


@pytest.fixture()
def create_access_request():
    def _create(**fields) -> AccessRequest:
        return AccessRequest.objects.create(
            **{
                "full_name": "Grace Hopper",
                "email": "grace@example.com",
                "team": "Compilers",
                "project_slug": "compilers",
                "reason": "docs",
                "expires_in_days": 3,
                "approver_email": "ada@example.com",
                **fields,
            }
        )

    return _create


class TestSafeFormPayload:
    """`_safe_form_payload` keeps real fields and drops framework-internal keys."""

    def test_strips_framework_keys_and_keeps_fields(self) -> None:
        """The persisted payload omits the csrf token and the origin field."""
        request = HttpRequest()
        request.method = "POST"
        request.POST = QueryDict(
            "csrfmiddlewaretoken=tok"
            "&_next_form_origin=/request/identity/"
            "&email=ada@example.com"
            "&full_name=Ada"
        )
        payload = _safe_form_payload(request)
        assert payload == {"email": ["ada@example.com"], "full_name": ["Ada"]}


class TestStepFromOrigin:
    """`_origin_step` reads the wizard step off the resolved origin page."""

    @staticmethod
    def _request(origin: str | None) -> HttpRequest:
        request = HttpRequest()
        request.method = "POST"
        query = f"_next_form_origin={origin}" if origin is not None else ""
        request.POST = QueryDict(query)
        return request

    @pytest.mark.parametrize(
        ("origin", "expected"),
        [
            ("/request/scope/", "scope"),
            ("/request/identity/?just=1", "identity"),
            (None, ""),
            ("request/identity/", ""),
            ("/no/such/page/", ""),
            ("/", ""),
        ],
        ids=[
            "step_kwarg_from_path",
            "query_string_ignored",
            "missing_origin",
            "relative_origin",
            "unroutable_origin",
            "origin_without_step_kwarg",
        ],
    )
    def test_step_from_origin(self, origin, expected) -> None:
        assert _origin_step(self._request(origin)) == expected


class TestModelStr:
    """`__str__` carries the friendly identifiers used in admin and shell."""

    def test_access_request_str_lists_identity_and_status(self) -> None:
        req = AccessRequest(
            full_name="Ada Lovelace",
            email="ada@example.com",
            team="Computing",
            project_slug="engine",
            reason="reads",
            expires_in_days=7,
            status="pending",
        )
        rendered = str(req)
        assert "Ada Lovelace" in rendered
        assert "ada@example.com" in rendered
        assert "engine" in rendered
        assert "pending" in rendered

    def test_audit_entry_str_carries_source_and_kind(self, make_audit_entry) -> None:
        entry = make_audit_entry(action_name="access_request_wizard")
        entry.created_at = datetime(2026, 4, 25, 12, 30, 0, tzinfo=UTC)
        rendered = str(entry)
        assert "backend/dispatched" in rendered
        assert "access_request_wizard" in rendered
        assert "2026-04-25 12:30:00" in rendered


class TestWizardSteps:
    """The three wizard steps map onto disjoint slices of the model fields."""

    @pytest.mark.parametrize(
        ("step", "expected_fields"),
        [
            ("identity", ["full_name", "email", "team"]),
            ("scope", ["project_slug", "reason", "expires_in_days"]),
            ("approval", ["approver_email"]),
        ],
    )
    def test_step_owns_its_own_fields(self, step, expected_fields) -> None:
        base_fields = _step_form(step).base_fields
        data_fields = [name for name in base_fields if name != POLICY_FIELD]
        assert data_fields == expected_fields

    @pytest.mark.parametrize("step", STEP_NAMES)
    def test_every_step_carries_the_acknowledgement_field(self, step) -> None:
        base_fields = _step_form(step).base_fields
        assert POLICY_FIELD in base_fields
        assert base_fields[POLICY_FIELD].required is False
        assert base_fields[POLICY_FIELD].initial is True

    @pytest.mark.parametrize(
        ("posted", "expected"),
        [({}, False), ({POLICY_FIELD: "on"}, True)],
        ids=["unchecked", "checked"],
    )
    def test_the_acknowledgement_renders_from_the_posted_data(
        self, posted, expected
    ) -> None:
        form = _step_form("identity")(data=posted)
        assert _is_ticked(str(form[POLICY_FIELD])) is expected

    def test_an_unbound_step_renders_the_acknowledgement_ticked(self) -> None:
        assert _is_ticked(str(_step_form("identity")()[POLICY_FIELD])) is True

    def test_the_acknowledgement_is_not_owned_by_any_section(self) -> None:
        wizard = _wizard("identity")
        owned = _step_section._fields_by_step(wizard)
        assert all(POLICY_FIELD not in fields for fields in owned.values())
        assert owned["approval"] == ["approver_email"]

    def test_wizard_declares_three_ordered_steps(self) -> None:
        names = [name for name, _ in _wizard_class().Meta.steps]
        assert names == list(STEP_NAMES)


class TestWizardPermissionHook:
    """`check_permissions` gates each step POST on the acknowledgement field."""

    @staticmethod
    def _request(*, acknowledged: bool, validation_probe: bool = False) -> HttpRequest:
        request = HttpRequest()
        request.method = "POST"
        query = "policy_acknowledged=on" if acknowledged else ""
        request.POST = QueryDict(query)
        if validation_probe:
            request.META["HTTP_X_NEXT_REQUEST"] = "1"
            request.META["HTTP_X_NEXT_VALIDATE"] = "name"
        return request

    @pytest.mark.parametrize(
        ("acknowledged", "validation_probe", "expected"),
        [(False, False, False), (True, False, True), (False, True, True)],
        ids=["unacknowledged", "acknowledged", "validation_probe"],
    )
    def test_check_permissions(self, acknowledged, validation_probe, expected) -> None:
        request = self._request(
            acknowledged=acknowledged, validation_probe=validation_probe
        )
        assert _wizard_class().check_permissions(request) is expected

    @pytest.mark.parametrize(
        ("posted", "expected"),
        [("on", True), ("true", True), ("1", True), ("false", False), ("", False)],
    )
    def test_the_widget_decides_which_spellings_count(self, posted, expected) -> None:
        request = HttpRequest()
        request.method = "POST"
        request.POST = QueryDict(f"policy_acknowledged={posted}")
        assert AcknowledgedStep.is_acknowledged(request) is expected


@pytest.mark.django_db()
class TestAccessDeniedReceiver:
    """`_on_form_access_denied` records the denial layer and reason."""

    def test_receiver_stores_layer_and_reason(
        self, django_capture_on_commit_callbacks
    ) -> None:
        with django_capture_on_commit_callbacks(execute=True):
            _on_form_access_denied(
                action_name="access_request_wizard", layer="view", reason="denied"
            )
        row = AuditEntry.objects.get(kind=AuditEntry.KIND_ACCESS_DENIED)
        assert row.source == AuditEntry.SOURCE_SIGNAL
        assert row.access_layer == "view"
        assert row.access_reason == "denied"
        assert row.action_name == "access_request_wizard"

    def test_access_denied_str_carries_source_and_kind(self, make_audit_entry) -> None:
        entry = make_audit_entry(
            action_name="access_request_wizard",
            kind=AuditEntry.KIND_ACCESS_DENIED,
            source=AuditEntry.SOURCE_SIGNAL,
        )
        entry.created_at = datetime(2026, 4, 25, 12, 30, 0, tzinfo=UTC)
        assert "signal/access_denied" in str(entry)


SIGNAL_SENDS = [
    pytest.param(
        action_dispatched,
        {"duration_ms": 1.5, "response_status": 303},
        AuditEntry.KIND_DISPATCHED,
        id="dispatched",
    ),
    pytest.param(
        form_validation_failed,
        {"error_count": 1, "field_names": ("email",)},
        AuditEntry.KIND_VALIDATION_FAILED,
        id="validation_failed",
    ),
    pytest.param(
        form_access_denied,
        {"layer": "view", "reason": "denied"},
        AuditEntry.KIND_ACCESS_DENIED,
        id="access_denied",
    ),
    pytest.param(
        action_refused,
        {"error": ValidationError("Outdated.", code="changed"), "step": None},
        AuditEntry.KIND_REFUSED,
        id="refused",
    ),
]


class RollbackError(Exception):
    pass


def _send_then_roll_back(signal, payload: dict[str, object]) -> None:
    with transaction.atomic():
        queued = len(connection.run_on_commit)
        signal.send(sender=AuditEntry, action_name="access_request_wizard", **payload)
        assert not AuditEntry.objects.exists()
        assert len(connection.run_on_commit) == queued + 1
        raise RollbackError


class TestSignalChannelWaitsForTheCommit:
    """Signal rows land once the sender's transaction commits, never on rollback."""

    @pytest.mark.parametrize(("signal", "payload", "kind"), SIGNAL_SENDS)
    def test_the_row_lands_once_the_transaction_commits(
        self, django_capture_on_commit_callbacks, signal, payload, kind
    ) -> None:
        with django_capture_on_commit_callbacks(execute=True) as callbacks:
            signal.send(
                sender=AuditEntry, action_name="access_request_wizard", **payload
            )
            assert not AuditEntry.objects.filter(kind=kind).exists()
        assert len(callbacks) == 1
        row = AuditEntry.objects.get(kind=kind)
        assert row.source == AuditEntry.SOURCE_SIGNAL

    @pytest.mark.parametrize(("signal", "payload", "kind"), SIGNAL_SENDS)
    def test_a_rolled_back_transaction_records_nothing(
        self, django_capture_on_commit_callbacks, signal, payload, kind
    ) -> None:
        with (
            django_capture_on_commit_callbacks(execute=True) as callbacks,
            pytest.raises(RollbackError),
        ):
            _send_then_roll_back(signal, payload)
        assert callbacks == []
        assert not AuditEntry.objects.exists()


class TestProgressBarSteps:
    """`progress_bar` synthesises step status from the wizard state."""

    def test_active_step_is_current(self) -> None:
        steps = _progress.steps(_wizard("scope"))
        statuses = {entry["key"]: entry["status"] for entry in steps}
        assert statuses["identity"] == "pending"
        assert statuses["scope"] == "current"
        assert statuses["approval"] == "pending"

    def test_stored_step_is_marked_saved(self) -> None:
        wizard = _wizard("scope", {"identity": {"team": "Computing"}})
        steps = _progress.steps(wizard)
        statuses = {entry["key"]: entry["status"] for entry in steps}
        assert statuses["identity"] == "saved"

    def test_label_helpers_return_canonical_values(self) -> None:
        assert _progress.step_label(_wizard("scope")) == "Scope"
        assert _progress.step_index(_wizard("approval")) == 3
        assert _progress.step_total(_wizard("identity")) == 3


class TestAuditRowHelpers:
    """`payload_keys` and `summary` derive admin row fields from `AuditEntry`."""

    @pytest.mark.parametrize(
        ("payload", "expected"),
        [
            ({"redirect": "/", "team": "Computing", "email": "a@b"}, ["email", "team"]),
            (None, []),
        ],
        ids=["dict_payload_drops_redirect", "non_dict_payload"],
    )
    def test_payload_keys(self, make_audit_entry, payload, expected) -> None:
        entry = make_audit_entry(kind=AuditEntry.KIND_REQUEST_STARTED, payload=payload)
        assert sorted(_audit_row.payload_keys(entry)) == expected

    @pytest.mark.parametrize(
        ("fields", "expected"),
        [
            ({"payload": {}}, "—"),
            (
                {
                    "kind": AuditEntry.KIND_ACCESS_DENIED,
                    "source": AuditEntry.SOURCE_SIGNAL,
                    "access_layer": "view",
                    "access_reason": "denied",
                },
                "view/denied",
            ),
            (
                {"kind": AuditEntry.KIND_REFUSED, "payload": {"code": "changed"}},
                "code=changed",
            ),
            (
                {
                    "kind": AuditEntry.KIND_DISPATCHED,
                    "payload": {"redirect": "/", "pass": "0123456789abcdef"},
                },
                "pass=01234567 · → /",
            ),
        ],
        ids=[
            "no_metrics",
            "access_denial_layer_and_reason",
            "refusal_code",
            "filing_pass",
        ],
    )
    def test_summary(self, make_audit_entry, fields, expected) -> None:
        assert _audit_row.summary(make_audit_entry(**fields)) == expected

    def test_summary_pluralisation_matches_error_count(self, make_audit_entry) -> None:
        entry = make_audit_entry(
            kind=AuditEntry.KIND_VALIDATION_FAILED,
            source=AuditEntry.SOURCE_SIGNAL,
            error_count=1,
            field_names=["email"],
        )
        rendered = _audit_row.summary(entry)
        assert "1 error" in rendered
        assert "errors" not in rendered
        assert "email" in rendered

    def test_kind_class_marks_access_denied_as_rose(self, make_audit_entry) -> None:
        entry = make_audit_entry(
            kind=AuditEntry.KIND_ACCESS_DENIED, source=AuditEntry.SOURCE_SIGNAL
        )
        assert _audit_row.kind_class(entry) == "bg-rose-100 text-rose-800"


class TestStepFormValidation:
    """The model-backed steps validate only their own fields."""

    def test_identity_step_requires_email(self) -> None:
        form = _step_form("identity")(
            data={"full_name": "Ada", "email": "", "team": "Computing"}
        )
        assert not form.is_valid()
        assert "email" in form.errors

    def test_scope_step_accepts_valid_payload(self) -> None:
        form = _step_form("scope")(
            data={"project_slug": "engine", "reason": "reads", "expires_in_days": "7"}
        )
        assert form.is_valid()
        assert form.cleaned_data["project_slug"] == "engine"
        assert form.cleaned_data["expires_in_days"] == 7

    @pytest.mark.parametrize(
        ("days", "valid"),
        [("30", True), ("45", False), ("-1", False), ("soon", False), ("", False)],
        ids=["offered", "not-offered", "negative", "text", "empty"],
    )
    def test_the_scope_step_takes_an_offered_expiry_alone(self, days, valid) -> None:
        form = _step_form("scope")(
            data={"project_slug": "engine", "reason": "reads", "expires_in_days": days}
        )
        assert form.is_valid() is valid
        assert ("expires_in_days" in form.errors) is not valid

    @pytest.mark.parametrize(
        ("data", "valid"),
        [({}, False), ({"approver_email": "grace@example.com"}, True)],
        ids=["no-approver", "approver"],
    )
    def test_approval_step_requires_an_approver(self, data, valid) -> None:
        form = _step_form("approval")(data=data)
        assert form.is_valid() is valid


class TestStepSectionStates:
    """`step_section.sections` describes every step from wizard storage alone."""

    @staticmethod
    def _by_key(built: list[dict]) -> dict[str, dict]:
        return {section["key"]: section for section in built}

    def test_review_step_lists_every_stored_value(self) -> None:
        wizard = _wizard(
            "approval",
            {
                "identity": {
                    "full_name": "Ada",
                    "email": "ada@example.com",
                    "team": "Computing",
                },
                "scope": {
                    "project_slug": "engine",
                    "reason": "ok",
                    "expires_in_days": 7,
                },
            },
        )
        built = self._by_key(_step_section.sections(wizard.current_form(), wizard))
        approval = built["approval"]
        assert approval["review"] is True
        assert [field.name for field in approval["fields"]] == ["approver_email"]
        labels = [entry["label"] for entry in approval["entries"]]
        assert "Approver email" not in labels
        assert ("Team", "Computing") in [
            (entry["label"], entry["value"]) for entry in approval["entries"]
        ]

    def test_invalid_active_step_reports_errors_state(self) -> None:
        wizard = _wizard("identity")
        form = _step_form("identity")(data={"full_name": "", "email": "", "team": ""})
        form.is_valid()
        built = self._by_key(_step_section.sections(form, wizard))
        identity = built["identity"]
        assert identity["state"] == "errors"
        assert "border-rose-300" in identity["border"]
        assert [field.name for field in identity["fields"]] == [
            "full_name",
            "email",
            "team",
        ]

    def test_saved_step_summarises_its_own_fields_only(self) -> None:
        wizard = _wizard(
            "identity",
            {"scope": {"project_slug": "engine", "reason": "ok", "expires_in_days": 7}},
        )
        built = self._by_key(_step_section.sections(wizard.current_form(), wizard))
        assert built["scope"]["state"] == "saved"
        assert built["scope"]["badge"]["variant"] == "success"
        assert [entry["value"] for entry in built["scope"]["entries"]] == [
            "engine",
            "ok",
            7,
        ]
        assert built["approval"]["state"] == "pending"
        assert built["approval"]["entries"] == []

    def test_labels_come_from_the_step_form_classes(self) -> None:
        wizard = _wizard("identity")
        assert _step_section._field_labels(wizard)["expires_in_days"] == (
            "Expires in days"
        )


class TestLandingPage:
    """The landing page exposes the most recent requests and audit rows."""

    def test_landing_lists_recent_request_and_audit_summaries(
        self, next_client, create_access_request, create_audit_entry
    ) -> None:
        create_access_request()
        create_audit_entry(action_name="access_request_wizard")
        response = next_client.get("/")
        body = response.content.decode()
        assert response.status_code == 200
        assert "Grace Hopper" in body
        assert "compilers" in body
        assert "access_request_wizard" in body

    def test_landing_lists_newest_requests_first(
        self, next_client, create_access_request
    ) -> None:
        for index in range(6):
            create_access_request(
                full_name=f"Requester {index}",
                email=f"person{index}@example.com",
                project_slug=f"proj-{index}",
            )
        body = next_client.get("/").content.decode()
        assert "Requester 5" in body
        assert "Requester 0" not in body


@pytest.mark.django_db()
class TestAuditEntriesOfKind:
    """`of_kind` narrows the log to one kind and ignores a value that names none."""

    def test_an_empty_kind_keeps_every_row(self, create_audit_entry) -> None:
        create_audit_entry()
        assert AuditEntry.objects.of_kind("").count() == 1

    def test_a_kind_narrows_the_rows(self, create_audit_entry) -> None:
        create_audit_entry()
        create_audit_entry(
            action_name="y",
            kind=AuditEntry.KIND_VALIDATION_FAILED,
            source=AuditEntry.SOURCE_SIGNAL,
        )
        rows = AuditEntry.objects.of_kind(AuditEntry.KIND_VALIDATION_FAILED)
        assert [r.kind for r in rows] == [AuditEntry.KIND_VALIDATION_FAILED]

    def test_an_unknown_kind_is_ignored(self, create_audit_entry) -> None:
        create_audit_entry()
        assert AuditEntry.objects.of_kind("bogus").count() == 1

    def test_the_log_ordering_reads_through_its_index(self) -> None:
        newest = AuditEntry.objects.order_by("-created_at", "-pk")[:21]
        assert "USING INDEX audit_newest_idx" in newest.explain()


@pytest.mark.django_db()
class TestAuditTotals:
    """The `totals` of the deferred component count each channel of the kind given."""

    def test_every_kind_is_counted_per_channel(self, create_audit_entry) -> None:
        create_audit_entry()
        create_audit_entry(source=AuditEntry.SOURCE_SIGNAL)
        create_audit_entry(source=AuditEntry.SOURCE_SIGNAL)
        assert _audit_totals.totals("") == {"backend": 1, "signal": 2}

    def test_both_channels_are_counted_in_one_query(
        self, create_audit_entry, django_assert_num_queries
    ) -> None:
        create_audit_entry()
        with django_assert_num_queries(1):
            _audit_totals.totals("")

    def test_a_kind_narrows_the_counts(self, create_audit_entry) -> None:
        create_audit_entry()
        create_audit_entry(
            kind=AuditEntry.KIND_ACCESS_DENIED, source=AuditEntry.SOURCE_SIGNAL
        )
        counts = _audit_totals.totals(AuditEntry.KIND_ACCESS_DENIED)
        assert counts == {"backend": 0, "signal": 1}


class TestReceipt:
    """The receipt reads one set of lines in both formats, gated on the receipt row."""

    def test_receipts_keep_only_the_receipt_rows(
        self, create_access_request, create_audit_entry
    ) -> None:
        linked = create_access_request()
        receipt = create_audit_entry(
            request=linked,
            kind=AuditEntry.KIND_RECEIPT_ISSUED,
            source=AuditEntry.SOURCE_SERVICE,
        )
        create_audit_entry(request=linked)
        create_audit_entry(request=linked, kind=AuditEntry.KIND_REQUEST_STARTED)
        assert list(AuditEntry.objects.receipts()) == [receipt]

    def test_a_request_is_filed_once_its_receipt_exists(
        self, create_access_request, create_audit_entry
    ) -> None:
        access_request = create_access_request()
        assert access_request.is_filed() is False
        create_audit_entry(request=access_request)
        assert access_request.is_filed() is False
        create_audit_entry(
            request=access_request,
            kind=AuditEntry.KIND_RECEIPT_ISSUED,
            source=AuditEntry.SOURCE_SERVICE,
        )
        assert access_request.is_filed() is True

    def test_the_service_files_the_request_and_its_receipt_together(self) -> None:
        filed = services.create_access_request(**FILING)
        receipt = AuditEntry.objects.get(request=filed)
        assert receipt.kind == AuditEntry.KIND_RECEIPT_ISSUED
        assert receipt.source == AuditEntry.SOURCE_SERVICE
        assert filed.is_filed() is True

    def test_a_failed_receipt_leaves_no_request_behind(self, monkeypatch) -> None:
        def refuse(**fields):
            raise IntegrityError

        monkeypatch.setattr(AuditEntry.objects, "create", refuse)
        with pytest.raises(IntegrityError):
            services.create_access_request(**FILING)
        assert not AccessRequest.objects.exists()

    def test_the_text_receipt_aligns_every_value(self, create_access_request) -> None:
        access_request = create_access_request(expires_in_days=1)
        access_request.created_at = datetime(2026, 10, 22, 9, 30, tzinfo=UTC)
        assert access_request.receipt_text().splitlines() == [
            "ACCESS REQUEST RECEIPT",
            "",
            f"Receipt     AR-{access_request.pk:05d}",
            "Requester   Grace Hopper <grace@example.com>",
            "Approver    ada@example.com",
            "Team        Compilers",
            "Project     compilers",
            "Access for  1 day",
            "Status      pending",
            "Filed       2026-10-22 09:30 UTC",
            "Reason      docs",
        ]

    def test_the_access_period_pluralises(self, create_access_request) -> None:
        lines = dict(create_access_request(expires_in_days=3).receipt_lines())
        assert lines["Access for"] == "3 days"
