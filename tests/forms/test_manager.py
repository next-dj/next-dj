from collections.abc import Callable, Iterator
from typing import ClassVar
from unittest.mock import MagicMock, patch

import pytest
from django import forms as django_forms
from django.core.exceptions import ImproperlyConfigured
from django.http import HttpRequest, HttpResponse
from django.urls import URLPattern, path

from next.errors import AsyncCallableError
from next.forms import Form, FormWizard
from next.forms.backends import ActionRegistration, RegistryFormActionBackend
from next.forms.decorators import action
from next.forms.manager import FormActionManager, form_action_manager
from next.testing import override_next_settings
from tests.support import isolated_form_registries


class _StepForm(django_forms.Form):
    """Plain step form a wizard below points at."""

    name = django_forms.CharField()


def _bound(func: Callable[..., object]) -> object:
    return func


class TestAsyncActionRefusal:
    """An async handler or hook is refused when its action registers."""

    def test_async_handler_is_refused(self) -> None:
        async def archive(request: HttpRequest) -> HttpResponse:
            return HttpResponse()

        with pytest.raises(AsyncCallableError, match='@action handler "archive"'):
            action("archive_async")(archive)
        assert form_action_manager.default_backend.get_meta("archive_async") is None

    def test_async_bare_handler_is_refused(self) -> None:
        async def publish(request: HttpRequest) -> HttpResponse:
            return HttpResponse()

        with pytest.raises(AsyncCallableError, match='@action handler "publish"'):
            action(publish)

    @pytest.mark.parametrize(
        ("hook", "wrap"),
        [
            ("on_valid", _bound),
            ("on_invalid", _bound),
            ("get_success_message", _bound),
            ("has_object_permission", _bound),
            ("get_initial", classmethod),
            ("get_form_kwargs", classmethod),
            ("check_permissions", classmethod),
        ],
    )
    def test_async_form_hook_is_refused(
        self, hook: str, wrap: Callable[[Callable[..., object]], object]
    ) -> None:
        async def body(*args: object, **kwargs: object) -> None:
            return None

        with pytest.raises(AsyncCallableError, match='Form hook "body"'):
            type(f"Async{hook.title()}Form", (Form,), {hook: wrap(body)})

    def test_async_hook_of_an_unregistered_form_is_refused(self) -> None:
        with pytest.raises(AsyncCallableError, match='DraftForm hook "on_valid"'):

            class DraftForm(Form):
                class Meta:
                    abstract = True

                async def on_valid(self, request: HttpRequest) -> None:
                    return None

    def test_async_hook_of_a_plain_django_form_is_refused(self) -> None:
        class PlainForm(django_forms.Form):
            @classmethod
            async def get_initial(cls) -> dict[str, object]:
                return {}

        def save(request: HttpRequest) -> HttpResponse:
            return HttpResponse()

        with pytest.raises(AsyncCallableError, match='PlainForm hook "get_initial"'):
            action("save_plain", form_class=PlainForm)(save)

    def test_async_form_class_factory_is_refused(self) -> None:
        async def build_form(request: HttpRequest) -> type[Form]:
            return Form

        def save(request: HttpRequest) -> HttpResponse:
            return HttpResponse()

        with pytest.raises(
            AsyncCallableError, match='@action form_class factory "build_form"'
        ):
            action("save_factory", form_class=build_form)(save)

    def test_sync_form_class_factory_registers(self) -> None:
        def build_form(request: HttpRequest) -> type[Form]:
            return Form

        def save(request: HttpRequest) -> HttpResponse:
            return HttpResponse()

        action("save_sync_factory", form_class=build_form)(save)

        meta = form_action_manager.default_backend.get_meta("save_sync_factory")
        assert meta is not None

    def test_async_wizard_done_is_refused(self) -> None:
        with pytest.raises(AsyncCallableError, match='hook "done"'):

            class SignupWizard(FormWizard):
                class Meta:
                    steps: ClassVar = [("identity", _StepForm)]

                async def done(
                    self, request: HttpRequest, cleaned_data: dict[str, object]
                ) -> HttpResponse:
                    return HttpResponse()

    def test_sync_wizard_registers(self) -> None:
        class TourWizard(FormWizard):
            class Meta:
                steps: ClassVar = [("identity", _StepForm)]

            def done(
                self, request: HttpRequest, cleaned_data: dict[str, object]
            ) -> HttpResponse:
                return HttpResponse()

        assert form_action_manager.default_backend.get_meta("tour_wizard") is not None


class TestManagerRepr:
    """The debug representation counts the backends the manager holds."""

    def test_repr_names_the_backend_count(self) -> None:
        manager = FormActionManager([RegistryFormActionBackend()])
        assert repr(manager) == "<FormActionManager backends=1>"


def _view(request: HttpRequest) -> HttpResponse:
    return HttpResponse()


_EXTRA: URLPattern = path("extra/", _view, name="extra")


@pytest.fixture()
def cleared() -> Iterator[MagicMock]:
    with patch("next.forms.manager.clear_url_caches") as clear:
        yield clear


@pytest.fixture()
def served() -> FormActionManager:
    backend = RegistryFormActionBackend()
    manager = FormActionManager([backend])
    with patch.object(
        backend, "generate_urls", return_value=[*backend.generate_urls(), _EXTRA]
    ):
        list(manager)
    return manager


class TestServedRoutes:
    """The URL caches drop only once the routes a resolver holds really moved."""

    def test_nothing_served_drops_nothing(self, cleared) -> None:
        manager = FormActionManager([RegistryFormActionBackend()])
        manager.clear_registries()
        cleared.assert_not_called()

    def test_a_registration_that_moves_no_route_drops_nothing(self, cleared) -> None:
        manager = FormActionManager([RegistryFormActionBackend()])
        list(manager)
        manager.clear_registries()
        cleared.assert_not_called()

    def test_a_moved_route_drops_the_caches_once(self, served, cleared) -> None:
        served.clear_registries()
        served.clear_registries()
        cleared.assert_called_once_with()

    def test_a_populate_defers_the_check_to_its_outermost_end(
        self, served, cleared
    ) -> None:
        with served.holding_routes():
            with served.holding_routes():
                served.clear_registries()
            cleared.assert_not_called()
        cleared.assert_called_once_with()

    def test_a_reload_inside_a_populate_waits_for_its_end(
        self, served, cleared
    ) -> None:
        with served.holding_routes():
            served.reload()
            cleared.assert_not_called()
        cleared.assert_called_once_with()

    def test_a_reload_that_moves_a_route_drops_the_caches(
        self, served, cleared
    ) -> None:
        served.reload()
        cleared.assert_called_once_with()


class _ProjectBackend(RegistryFormActionBackend):
    """A project backend a settings override names in place of the default."""


_PROJECT_BACKENDS = [{"BACKEND": f"{__name__}._ProjectBackend"}]


def _declare(name: str) -> ActionRegistration:
    registration = ActionRegistration(
        name=name, file_path=__file__, scope="shared", handler=lambda: None
    )
    form_action_manager.register_action(registration)
    return registration


@pytest.fixture()
def declared() -> Iterator[None]:
    with isolated_form_registries():
        yield


@pytest.mark.usefixtures("declared")
class TestSettingsChange:
    """The process-wide manager follows `NEXT_FRAMEWORK` and keeps every action."""

    def test_an_override_after_the_first_load_takes_effect(self) -> None:
        earlier = [type(backend) for backend in form_action_manager.backends]
        with override_next_settings(FORM_ACTION_BACKENDS=_PROJECT_BACKENDS):
            assert [type(b) for b in form_action_manager.backends] == [_ProjectBackend]
        assert [type(backend) for backend in form_action_manager.backends] == earlier

    def test_an_action_declared_before_the_override_is_served_inside(self) -> None:
        _declare("before_override")
        with override_next_settings(FORM_ACTION_BACKENDS=_PROJECT_BACKENDS):
            assert form_action_manager.default_backend.get_meta("before_override")

    def test_an_action_declared_inside_the_override_outlives_it(self) -> None:
        with override_next_settings(FORM_ACTION_BACKENDS=_PROJECT_BACKENDS):
            _declare("inside_override")
        assert form_action_manager.default_backend.get_meta("inside_override")

    def test_a_cleared_record_replays_nothing(self) -> None:
        _declare("cleared_action")
        form_action_manager.clear_registries()
        with override_next_settings(FORM_ACTION_BACKENDS=_PROJECT_BACKENDS):
            assert (
                form_action_manager.default_backend.get_meta("cleared_action") is None
            )

    @pytest.mark.parametrize(
        ("overrides", "drops"),
        [
            pytest.param({}, 0, id="same-entries"),
            pytest.param(
                {"FORM_ACTION_BACKENDS": _PROJECT_BACKENDS}, 1, id="new-entries"
            ),
        ],
    )
    def test_a_settings_change_drops_the_backends_only_for_new_entries(
        self, cleared, overrides: dict[str, object], drops: int
    ) -> None:
        held = form_action_manager.backends
        list(form_action_manager)
        with override_next_settings(**overrides):
            kept = form_action_manager.backends == held
        assert kept is (drops == 0)
        assert cleared.call_count == drops

    def test_unreadable_entries_drop_the_backends(self, cleared) -> None:
        held = form_action_manager.backends
        list(form_action_manager)
        with patch(
            "next.forms.manager.backend_entries", side_effect=ImproperlyConfigured
        ):
            form_action_manager.reset()
        assert form_action_manager.backends != held
        cleared.assert_called_once_with()

    def test_a_restore_across_a_rebuild_replays_the_snapshot(self) -> None:
        saved = form_action_manager.snapshot_actions()
        with override_next_settings(FORM_ACTION_BACKENDS=_PROJECT_BACKENDS):
            _declare("after_snapshot")
            form_action_manager.restore_actions(saved)
            assert isinstance(form_action_manager.default_backend, _ProjectBackend)
            assert (
                form_action_manager.default_backend.get_meta("after_snapshot") is None
            )

    def test_a_restore_onto_other_backends_of_one_count_rebuilds(self) -> None:
        manager = FormActionManager([RegistryFormActionBackend()])
        saved = manager.snapshot_actions()
        manager.reset()
        manager.register_action(
            ActionRegistration(
                name="late", file_path=__file__, scope="shared", handler=lambda: None
            )
        )
        manager.restore_actions(saved)
        assert manager.default_backend.get_meta("late") is None
