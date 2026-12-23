import json

import pytest
from django import forms
from django.core.exceptions import NON_FIELD_ERRORS
from django.core.validators import MinLengthValidator, RegexValidator
from django.http import HttpResponse, HttpResponseRedirect
from django.middleware.csrf import rotate_token
from django.test import RequestFactory
from django.urls import set_script_prefix

from next.forms.dispatch.responses import ActionOutcome, ActionOutcomeKind
from next.forms.formsets import error_message_count
from next.forms.manager import form_action_manager
from next.partial import Patches, shape_partial
from next.partial.envelope import Envelope
from next.partial.errors import UnsafeHrefError
from next.partial.headers import VARY_HEADERS
from next.partial.manager import partial_backend_manager
from next.partial.shaping import ActionRef
from next.partial.shaping.csrf import csrf_rotated, stamp_csrf
from next.partial.shaping.outcomes import _redirect_as_visit
from next.partial.shaping.scrub import (
    _file_field_names,
    form_meta,
    scrub_errors,
    validate_targets,
)
from next.partial.shaping.targets import (
    form_zone,
    origin_target,
    resolve_step_target,
    should_push_steps,
    zone_overrides,
)
from next.wire import RESPONSE_ACTION, RESPONSE_FORM
from tests.support import partial_request
from tests.support.cases.hrefs import SAFE_HREFS, UNSAFE_HREFS, HrefCase
from tests.support.navigation import ops


class _MemberForm(forms.Form):
    email = forms.EmailField()
    avatar = forms.FileField()


def _bound_formset():
    """Return a bound, invalid two-row formset with a file field per row."""
    factory = forms.formset_factory(_MemberForm, extra=2)
    data = {
        "form-TOTAL_FORMS": "2",
        "form-INITIAL_FORMS": "0",
        "form-0-email": "bad",
        "form-1-email": "",
    }
    formset = factory(data)
    formset.is_valid()
    return formset


def _assert_partial_vary(response: HttpResponse) -> None:
    """Assert the response carries the four partial Vary header names."""
    varied = {part.strip() for part in response.get("Vary", "").split(",")}
    assert set(VARY_HEADERS) <= varied
    assert "X-Next-Request" in varied
    assert "X-Next-Zone" in varied
    assert "X-Next-Merge" in varied
    assert "X-Next-Version" in varied


class _PushWizard:
    class Meta:
        push_steps = True


class _PlainWizard:
    class Meta:
        url_param = "step"


class TestAdvanceWithoutAResolvableTarget:
    """The advance branch degrades to a redirect when it cannot shape a zone."""

    def test_missing_redirect_returns_no_content(self) -> None:
        outcome = ActionOutcome(
            kind=ActionOutcomeKind.WIZARD_ADVANCE, action_name="step_wizard"
        )
        backend = form_action_manager.default_backend
        response = shape_partial(backend, partial_request(origin=None), outcome)
        assert response.status_code == 204
        _assert_partial_vary(response)

    def test_missing_wizard_returns_the_step_redirect(self) -> None:
        outcome = ActionOutcome(
            kind=ActionOutcomeKind.WIZARD_ADVANCE,
            action_name="step_wizard",
            redirect_to="/wizard/scope/",
        )
        backend = form_action_manager.default_backend
        response = shape_partial(backend, partial_request(origin=None), outcome)
        assert isinstance(response, HttpResponseRedirect)
        assert response["Location"] == "/wizard/scope/"
        _assert_partial_vary(response)

    def test_unresolvable_target_returns_the_step_redirect(self) -> None:
        outcome = ActionOutcome(
            kind=ActionOutcomeKind.WIZARD_ADVANCE,
            action_name="step_wizard",
            redirect_to="/no/such/route/",
            wizard=_PlainWizard(),
        )
        backend = form_action_manager.default_backend
        response = shape_partial(backend, partial_request(origin=None), outcome)
        assert isinstance(response, HttpResponseRedirect)
        assert response["Location"] == "/no/such/route/"
        _assert_partial_vary(response)


class TestPushStepsGate:
    """`Meta.push_steps` and the backend default drive the history push gate."""

    def test_meta_push_steps_enables_the_push(self) -> None:
        assert should_push_steps(_PushWizard()) is True

    def test_default_off_without_meta_opt_in(self) -> None:
        assert should_push_steps(_PlainWizard()) is False

    def test_backend_default_enables_the_push(self) -> None:
        backend = partial_backend_manager.get()
        original = backend._options
        backend._options = {"PUSH_WIZARD_STEPS": True}
        try:
            assert should_push_steps(_PlainWizard()) is True
        finally:
            backend._options = original


class TestFormsetScrubbing:
    """Formset validate scrubbing keys off prefixed member field names."""

    def test_file_field_names_are_prefixed(self) -> None:
        formset = _bound_formset()
        assert _file_field_names(formset) == frozenset(
            {"form-0-avatar", "form-1-avatar"}
        )

    def test_validate_targets_drop_file_fields(self) -> None:
        formset = _bound_formset()
        targets = validate_targets(formset, ("form-0-email", "form-0-avatar"))
        assert targets == frozenset({"form-0-email"})

    def test_scrub_keeps_only_requested_member_field(self) -> None:
        formset = _bound_formset()
        scrub_errors(formset, frozenset({"form-0-email"}))
        assert set(formset.forms[0].errors) == {"email"}
        assert dict(formset.forms[1].errors) == {}

    def test_meta_errors_are_prefixed(self) -> None:
        formset = _bound_formset()
        scrub_errors(formset, frozenset({"form-0-email"}))
        errors = form_meta("uid", formset).errors
        assert list(errors) == ["form-0-email"]

    def test_form_meta_deleted_row_errors_are_ignored(self) -> None:
        factory = forms.formset_factory(_MemberForm, extra=0, can_delete=True)
        formset = factory(
            {
                "form-TOTAL_FORMS": "1",
                "form-INITIAL_FORMS": "0",
                "form-0-email": "bad",
                "form-0-DELETE": "on",
            }
        )
        formset.is_valid()
        scrub_errors(formset, frozenset({"form-0-email"}))
        meta = form_meta("uid", formset)
        assert meta.valid is True
        assert meta.errors == {}

    def test_error_count_sums_member_errors(self) -> None:
        formset = _bound_formset()
        scrub_errors(formset, frozenset({"form-0-email"}))
        assert error_message_count(formset) == 1

    def test_error_count_sums_every_message_of_a_member_field(self) -> None:
        class _Coded(forms.Form):
            code = forms.CharField(
                validators=[
                    RegexValidator(r"^[0-9]+$", "digits only"),
                    MinLengthValidator(4, "too short"),
                ]
            )

        factory = forms.formset_factory(_Coded, extra=1)
        formset = factory(
            {"form-TOTAL_FORMS": "1", "form-INITIAL_FORMS": "0", "form-0-code": "ab"}
        )
        formset.is_valid()
        scrub_errors(formset, frozenset({"form-0-code"}))
        assert error_message_count(formset) == 2

    def test_cross_form_errors_leave_the_rendered_formset(self) -> None:
        class _Crossed(forms.BaseFormSet):
            def clean(self) -> None:
                msg = "no cross-form on blur"
                raise forms.ValidationError(msg)

        factory = forms.formset_factory(_MemberForm, formset=_Crossed, extra=1)
        formset = factory(
            {"form-TOTAL_FORMS": "1", "form-INITIAL_FORMS": "0", "form-0-email": "a"}
        )
        formset.is_valid()
        assert formset.non_form_errors()
        scrub_errors(formset, frozenset({"form-0-email"}))
        assert list(formset.non_form_errors()) == []
        assert "no cross-form on blur" not in str(formset.non_form_errors())
        assert NON_FIELD_ERRORS not in form_meta("uid", formset).errors


class TestPlainFormScrubbing:
    """A plain form scrub drops non-field and unrequested errors."""

    def test_non_field_error_is_always_dropped(self) -> None:
        class _Cross(forms.Form):
            name = forms.CharField()

            def clean(self) -> dict:
                super().clean()
                msg = "no cross-field on blur"
                raise forms.ValidationError(msg)

        form = _Cross({"name": "ok"})
        form.is_valid()
        scrub_errors(form, frozenset({"name"}))
        assert "__all__" not in form.errors

    def test_form_meta_marks_valid_when_no_errors_survive(self) -> None:
        class _One(forms.Form):
            name = forms.CharField()

        form = _One({"name": "ok"})
        form.is_valid()
        meta = form_meta("uid", form)
        assert meta.valid is True
        assert meta.errors == {}


class TestCsrfRotation:
    """The CSRF meta is attached only when the token rotated."""

    def test_a_request_that_read_no_token_did_not_rotate(self) -> None:
        assert csrf_rotated(RequestFactory().post("/")) is False

    def test_a_rotated_token_is_told(self) -> None:
        request = RequestFactory().post("/")
        rotate_token(request)
        assert csrf_rotated(request) is True

    def test_rotated_request_stamps_the_csrf_payload(self) -> None:
        request = RequestFactory().post("/")
        patches = Patches.versioned("1")
        stamp_csrf(request, patches, rotated=True)
        envelope = patches.envelope().as_dict()
        assert "csrf" in envelope
        assert "token" in envelope["csrf"]

    def test_unrotated_request_leaves_no_csrf_meta(self) -> None:
        request = RequestFactory().post("/")
        patches = Patches.versioned("1")
        stamp_csrf(request, patches, rotated=False)
        assert "csrf" not in patches.envelope().as_dict()


class TestResultRichResponseFallThrough:
    """A rich non-redirect result still falls through to the full path."""

    def test_plain_response_is_not_an_envelope(self) -> None:
        outcome = ActionOutcome(
            kind=ActionOutcomeKind.RESULT,
            action_name="x",
            raw=HttpResponse("<p>plain</p>"),
        )
        backend = form_action_manager.default_backend
        response = shape_partial(backend, partial_request(origin=None), outcome)
        assert response.content == b"<p>plain</p>"


class TestInvalidOutcomeWithoutAForm:
    """A backend of its own may report an invalid submission with no Django form."""

    def test_no_form_meta_travels_and_the_envelope_still_says_invalid(self) -> None:
        outcome = ActionOutcome(kind=ActionOutcomeKind.INVALID, action_name="x")
        backend = form_action_manager.default_backend
        response = shape_partial(backend, partial_request(origin=None), outcome)
        assert response[RESPONSE_FORM] == "invalid"
        assert RESPONSE_ACTION not in response
        assert Envelope.from_dict(json.loads(response.content)).form is None


class TestFormZoneWithoutAResolvedPage:
    """`form_zone` returns None when the origin resolves to no page."""

    def test_none_page_path_yields_no_zone(self) -> None:
        zone = form_zone(partial_request(origin=None), None)
        assert zone is None


class TestOriginTarget:
    """`origin_target` resolves the request origin to a page path and kwargs."""

    def test_unresolvable_origin_yields_none_and_empty_kwargs(self) -> None:
        page_path, url_kwargs = origin_target(partial_request(origin=None))
        assert page_path is None
        assert url_kwargs == {}

    def test_resolvable_origin_yields_its_page_and_kwargs(self) -> None:
        request = partial_request(origin="/items/42/")
        page_path, url_kwargs = origin_target(request)
        assert page_path is not None
        assert url_kwargs == {"id": 42}


class TestZoneOverrides:
    """`zone_overrides` hands the form tag the namespace it accepts."""

    def test_no_form_yields_no_overrides(self) -> None:
        assert zone_overrides(None, None, "step_form") == {}

    def test_the_action_key_carries_a_namespace_not_the_bare_form(self) -> None:
        form = forms.Form()
        overrides = zone_overrides(form, None, "step_form")
        assert overrides["form"] is form
        assert overrides["step_form"].form is form
        assert overrides["step_form"].wizard is None
        assert "wizard" not in overrides


class TestResolveStepTarget:
    """`resolve_step_target` resolves a step URL to its page identity."""

    def test_unrouted_view_yields_no_target(self) -> None:
        request = RequestFactory().post("/")
        assert resolve_step_target(request, "/_next/form/deadbeef/") is None

    def test_script_prefix_is_stripped_before_resolution(self) -> None:
        set_script_prefix("/app/")
        request = RequestFactory().post("/")
        try:
            target = resolve_step_target(request, "/app/wizard/identity/")
            assert target is not None
            _page_path, url_kwargs = target
            assert url_kwargs == {"step": "identity"}
        finally:
            set_script_prefix("/")


class TestActionRefIdentity:
    """`ActionRef` carries the action name and uid the validate pass shapes."""

    def test_fields_are_readable(self) -> None:
        ref = ActionRef(action_name="x", uid="u")
        assert (ref.action_name, ref.uid) == ("x", "u")


class TestBuilderRenderHelpersRequireAResolvablePage:
    """A render helper raises when the request origin resolves to no page."""

    def test_zone_morph_on_an_unresolved_origin_raises(self) -> None:
        builder = Patches(partial_request(origin=None))
        with pytest.raises(RuntimeError, match="does not resolve to a page"):
            builder.morph(zone="alpha")


class TestRedirectAsVisitScheme:
    """A handler redirect to an unsafe href is refused, never packed into a visit."""

    @pytest.mark.parametrize(
        "case",
        [case for case in UNSAFE_HREFS if case.header_safe],
        ids=lambda case: case.id,
    )
    def test_an_unsafe_location_raises(self, case: HrefCase) -> None:
        redirect = HttpResponseRedirect("/ok/")
        redirect["Location"] = case.href
        with pytest.raises(UnsafeHrefError):
            _redirect_as_visit(partial_request(), redirect, rotated=False)

    @pytest.mark.parametrize("case", SAFE_HREFS, ids=lambda case: case.id)
    def test_a_web_location_rides_a_visit(self, case: HrefCase) -> None:
        redirect = HttpResponseRedirect("/ok/")
        redirect["Location"] = case.href
        response = _redirect_as_visit(partial_request(), redirect, rotated=False)
        (op,) = ops(response)
        assert (op["op"], op["href"]) == ("visit", case.href)

    @pytest.mark.parametrize(
        ("vary", "joined"),
        [("Accept,", ["Accept"]), (" , Accept,, Origin", ["Accept", "Origin"])],
    )
    def test_an_empty_vary_name_is_dropped(self, vary: str, joined: list[str]) -> None:
        redirect = HttpResponseRedirect("/ok/")
        redirect["Vary"] = vary
        response = _redirect_as_visit(partial_request(), redirect, rotated=False)
        assert response["Vary"] == ", ".join([*VARY_HEADERS, *joined])
