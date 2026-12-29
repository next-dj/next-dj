import copy
import logging
import sys
from collections.abc import Callable
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from asgiref.sync import async_to_sync
from django import forms as django_forms
from django.apps import apps
from django.core.exceptions import AppRegistryNotReady, ImproperlyConfigured
from django.http import Http404, HttpRequest, HttpResponse
from django.test import AsyncClient, Client, override_settings
from django.urls import (
    NoReverseMatch,
    URLPattern,
    clear_script_prefix,
    set_script_prefix,
)
from django.utils.module_loading import import_string

from next.caches import DEFAULT_CACHE_SIZE
from next.forms import (
    ActionOutcome,
    ActionOutcomeKind,
    ActionRegistration,
    FormActionBackend,
    FormActionNotFoundError,
    RegistryFormActionBackend,
)
from next.forms.backends import RegistryBackendSnapshot
from next.forms.manager import (
    FormActionManager,
    form_action_manager,
    resolve_component_anchor,
)
from next.forms.registration import registration_diagnostics
from next.forms.uid import (
    URL_NAME_FORM_ACTION,
    file_to_dotted_module,
    make_action_uid,
    scope_key_for,
)
from next.pages.loaders import load_page_module
from next.partial import FormShaper
from next.partial.headers import partial_intent
from next.partial.shaping import shaper as partial_shaper
from tests.support import isolated_form_registries, routed
from tests.support.access import COMPONENTS
from tests.support.apps import fake_app_configs
from tests.support.forms import DECLINING_SHAPER, DecliningShaper
from tests.support.pages import write_page


_FAKE_FILE = "/fake/myapp/forms.py"
_REGISTRY_BACKEND = {"BACKEND": "next.forms.RegistryFormActionBackend"}
_FAKE_FILE_PAGE = "/fake/myapp/page.py"


def _register_action(
    backend: RegistryFormActionBackend,
    name: str,
    file_path: str = _FAKE_FILE,
    scope: str = "shared",
) -> None:
    backend.register_action(
        ActionRegistration(
            name=name, file_path=file_path, scope=scope, handler=lambda: None
        )
    )


class TestFormActionNotFoundError:
    """FormActionNotFoundError carries the failing name and lookup context."""

    def test_is_a_lookup_error(self) -> None:
        """The exception subclasses LookupError, not KeyError."""
        exc = FormActionNotFoundError("Unknown form action 'x'.", name="x")
        assert isinstance(exc, LookupError)
        assert not isinstance(exc, KeyError)

    def test_explicit_message_is_kept_verbatim(self) -> None:
        """str() returns an explicitly passed message unchanged."""
        exc = FormActionNotFoundError("Unknown form action 'x'.", name="x")
        assert str(exc) == "Unknown form action 'x'."

    def test_default_context_fields(self) -> None:
        """page_path defaults to None and suggestions to an empty tuple."""
        exc = FormActionNotFoundError(name="missing_action")
        assert exc.name == "missing_action"
        assert exc.page_path is None
        assert exc.suggestions == ()
        assert exc.registry_empty is False

    def test_context_fields_are_stored(self) -> None:
        """name, page_path, and close matches are exposed as attributes."""
        exc = FormActionNotFoundError(
            name="missing_action",
            page_path="/app/pages/page.py",
            candidates=["missing_actions"],
        )
        assert exc.name == "missing_action"
        assert exc.page_path == "/app/pages/page.py"
        assert exc.suggestions == ("missing_actions",)

    def test_candidates_callable_is_deferred(self) -> None:
        """The candidates source runs on first render, never at raise time."""
        calls: list[int] = []

        def provider() -> list[str]:
            calls.append(1)
            return ["vote"]

        exc = FormActionNotFoundError(name="vot", candidates=provider)
        assert calls == []
        assert "Closest matches: 'vote'." in str(exc)
        assert exc.suggestions == ("vote",)
        assert calls == [1]

    def test_candidates_materialize_from_callable(self) -> None:
        """The candidates property snapshots the callable source."""
        exc = FormActionNotFoundError(name="vot", candidates=lambda: iter(["vote"]))
        assert exc.candidates == ("vote",)

    def test_catchable_by_type(self) -> None:
        """The exception can be caught by its own type."""
        with pytest.raises(FormActionNotFoundError):
            raise FormActionNotFoundError(name="missing_action")

    def test_reduce_round_trip_keeps_message(self) -> None:
        """Pickle and deepcopy carry the rendered message and drop the source."""
        exc = FormActionNotFoundError(
            name="vote", page_path="/app/page.py", candidates=lambda: ["votes"]
        )
        revived = copy.deepcopy(exc)
        assert isinstance(revived, FormActionNotFoundError)
        assert str(revived) == str(exc)
        assert revived.suggestions == ("votes",)
        assert revived.candidates == ()
        assert revived.args == (str(exc),)
        assert revived.name == "vote"
        assert revived.page_path == "/app/page.py"

    def test_reduce_rebuilds_the_refusal_from_its_state(self) -> None:
        """The protocol tuple pickle follows rebuilds message, context, and matches."""
        exc = FormActionNotFoundError(
            name="vote", page_path="/app/page.py", candidates=("votes",)
        )
        klass, args, state = exc.__reduce__()
        revived = klass(*args)
        revived.__dict__.update(state)
        assert str(revived) == str(exc)
        assert revived.name == "vote"
        assert revived.suggestions == ("votes",)

    def test_rendering_leaves_the_raised_args_alone(self) -> None:
        """Composing the message never writes it back into `args`."""
        exc = FormActionNotFoundError(name="vote")
        assert exc.args == ()
        assert "Unknown form action 'vote'." in str(exc)
        assert exc.args == ()

    @pytest.mark.parametrize(
        ("kwargs", "expected"),
        [
            pytest.param(
                {"name": "vote", "page_path": "/app/page.py"},
                (
                    "Unknown form action 'vote'. Searched page scope for "
                    "/app/page.py and the shared registry."
                ),
                id="page-path-without-suggestions",
            ),
            pytest.param(
                {"name": "vote"},
                (
                    "Unknown form action 'vote'. "
                    "Searched the shared registry (no page scope)."
                ),
                id="no-page-path",
            ),
            pytest.param(
                {"name": "vot", "candidates": ("vote", "voted")},
                (
                    "Unknown form action 'vot'. "
                    "Searched the shared registry (no page scope). "
                    "Closest matches: 'vote', 'voted'."
                ),
                id="suggestions-appended",
            ),
            pytest.param(
                {"name": "vote", "registry_empty": True},
                (
                    "Unknown form action 'vote'. "
                    "Searched the shared registry (no page scope). "
                    "No form actions are registered. Check that the "
                    "declaring module is imported. Autodiscover imports "
                    "each app's forms.py when FORM_AUTODISCOVER is enabled."
                ),
                id="empty-registry-diagnosis",
            ),
        ],
    )
    def test_composed_message(self, kwargs: dict[str, object], expected: str) -> None:
        """The message renders the lookup context, hints, and registry state."""
        assert str(FormActionNotFoundError(**kwargs)) == expected


class TestFormActionManager:
    """``FormActionManager`` reverse URLs, its default backend, and iteration."""

    def test_get_action_url_returns_url(self) -> None:
        """Return URL for known action."""
        url = form_action_manager.get_action_url("simple_form")
        assert url != ""
        assert "_next/form/" in url

    def test_get_action_url_returns_url_for_form_less(self) -> None:
        """A handler-only action reverses to a dispatch URL like any other."""
        url = form_action_manager.get_action_url("test_no_form")
        assert "_next/form/" in url

    def test_get_action_url_raises_for_unknown_action(self) -> None:
        """Raise FormActionNotFoundError for unknown action name."""
        with pytest.raises(
            FormActionNotFoundError, match="Unknown form action"
        ) as excinfo:
            form_action_manager.get_action_url("nonexistent_action_xyz")
        assert excinfo.value.name == "nonexistent_action_xyz"
        assert excinfo.value.page_path is None
        assert excinfo.value.suggestions == ()

    def test_get_action_meta_returns_meta_with_uid(self) -> None:
        """Return the registry meta whose uid also keys the action URL."""
        meta = form_action_manager.get_action_meta("simple_form")
        assert meta is not None
        assert meta.uid
        assert meta.uid in form_action_manager.get_action_url("simple_form")

    def test_get_action_meta_returns_none_for_unknown(self) -> None:
        """Return None when no backend knows the action name."""
        assert form_action_manager.get_action_meta("nonexistent_action_xyz") is None

    def test_get_action_meta_skips_backend_without_meta(self) -> None:
        """Skip backends whose get_meta yields None and ask the next one."""

        class NoMetaBackend(FormActionBackend):
            def register_action(self, *args, **kwargs) -> None:
                pass

            def get_action_url(self, action_name: str, **kwargs) -> str:
                return ""

            def generate_urls(self) -> list:
                return []

            def dispatch(self, request: HttpRequest, uid: str) -> HttpResponse:
                return HttpResponse()

        registry = RegistryFormActionBackend()
        registry.register_action(
            ActionRegistration(
                name="meta_proxy_action",
                file_path=_FAKE_FILE,
                scope="shared",
                handler=lambda: None,
            )
        )
        manager = FormActionManager(backends=[NoMetaBackend(), registry])
        meta = manager.get_action_meta("meta_proxy_action")
        assert meta is not None
        assert meta.uid

    def test_require_action_meta_returns_meta(self) -> None:
        """Return the same meta as get_action_meta for a known name."""
        meta = form_action_manager.require_action_meta("simple_form")
        assert meta.name == "simple_form"
        assert meta.uid

    def test_require_action_meta_raises_with_suggestions(self) -> None:
        """Raise FormActionNotFoundError carrying close matches for a near miss."""
        with pytest.raises(FormActionNotFoundError, match="Closest matches") as excinfo:
            form_action_manager.require_action_meta("simple_frm")
        assert "simple_form" in excinfo.value.suggestions
        assert excinfo.value.registry_empty is False

    def test_require_action_meta_reports_empty_registry(self) -> None:
        """An empty backend list surfaces the registry-empty diagnosis."""
        manager = FormActionManager(backends=[RegistryFormActionBackend()])
        with pytest.raises(FormActionNotFoundError, match="No form actions") as excinfo:
            manager.require_action_meta("anything")
        assert excinfo.value.registry_empty is True
        assert excinfo.value.suggestions == ()

    def test_default_backend_is_first_backend(self) -> None:
        """Default backend is the first in the list."""
        assert form_action_manager.default_backend is form_action_manager._backends[0]

    def test_iter_yields_url_patterns(self) -> None:
        """Iteration yields URL patterns from backends."""
        patterns = list(form_action_manager)
        assert isinstance(patterns, list)
        assert len(patterns) >= 1
        assert any("_next/form" in str(p.pattern) for p in patterns)

    def test_no_backends_configured_raises_improperly_configured(
        self, settings
    ) -> None:
        """Empty FORM_ACTION_BACKENDS raises ImproperlyConfigured."""
        settings.NEXT_FRAMEWORK = {"FORM_ACTION_BACKENDS": []}
        manager = FormActionManager()
        with pytest.raises(ImproperlyConfigured, match="No form action backends"):
            manager.register_action(
                ActionRegistration(
                    name="orphan_action",
                    file_path=_FAKE_FILE,
                    scope="shared",
                    handler=lambda: None,
                )
            )
        with pytest.raises(ImproperlyConfigured, match="No form action backends"):
            _ = manager.default_backend


class TestRegistryFormActionBackend:
    """RegistryFormActionBackend registers, looks up, and routes actions."""

    def test_get_action_url_raises_for_unknown(self) -> None:
        """Backend raises FormActionNotFoundError for unknown action."""
        backend = form_action_manager.default_backend
        assert isinstance(backend, RegistryFormActionBackend)
        with pytest.raises(FormActionNotFoundError, match="Unknown form action"):
            backend.get_action_url("nonexistent_xyz")

    def test_action_name_reads_the_uid_of_a_registered_action(self) -> None:
        """`action_name` answers the name behind a uid, `None` for an unknown one."""
        backend = RegistryFormActionBackend()
        backend.register_action(
            ActionRegistration(
                name="named", file_path=_FAKE_FILE, scope="shared", handler=print
            )
        )
        meta = backend.get_meta("named")
        assert meta is not None
        assert (backend.action_name(meta.uid), backend.action_name("x")) == (
            "named",
            None,
        )

    def test_generate_urls_mounts_the_route_before_any_action(self) -> None:
        """An empty backend still routes, since a miss may load the declaring page."""
        [pattern] = RegistryFormActionBackend().generate_urls()
        assert pattern.name == URL_NAME_FORM_ACTION

    def test_generate_urls_hands_out_one_view(self) -> None:
        """Every URL build routes to one view object, which next.urls.E020 compares."""
        backend = form_action_manager.default_backend
        assert isinstance(backend, RegistryFormActionBackend)
        [first] = backend.generate_urls()
        [second] = backend.generate_urls()
        assert first.callback is second.callback

    def test_register_action_stores_handler(self) -> None:
        """Handler is stored under (scope_key, name) key."""
        backend = RegistryFormActionBackend()

        def my_handler() -> None:
            pass

        backend.register_action(
            ActionRegistration(
                name="my_action",
                file_path=_FAKE_FILE,
                scope="shared",
                handler=my_handler,
            )
        )
        meta = backend.get_meta("my_action")
        assert meta is not None
        assert meta.handler is my_handler
        assert meta.form_class is None

    def test_register_action_stores_form_class(self) -> None:
        """form_class is stored and handler is None when only form_class given."""
        backend = RegistryFormActionBackend()

        class MyForm(django_forms.Form):
            name = django_forms.CharField()

        backend.register_action(
            ActionRegistration(
                name="my_form_action",
                file_path=_FAKE_FILE,
                scope="shared",
                form_class=MyForm,
            )
        )
        meta = backend.get_meta("my_form_action")
        assert meta is not None
        assert meta.form_class is MyForm
        assert meta.handler is None

    def test_register_action_stores_both_form_class_and_handler(self) -> None:
        """When both form_class and handler are given, both are stored in meta."""
        backend = RegistryFormActionBackend()

        class DualForm(django_forms.Form):
            name = django_forms.CharField()

        def dual_handler(request):
            pass

        backend.register_action(
            ActionRegistration(
                name="dual_action",
                file_path=_FAKE_FILE,
                scope="shared",
                form_class=DualForm,
                handler=dual_handler,
            )
        )
        meta = backend.get_meta("dual_action")
        assert meta is not None
        assert meta.form_class is DualForm
        assert meta.handler is dual_handler

    def test_register_action_page_scope_uses_file_path_as_scope_key(
        self, tmp_path
    ) -> None:
        """Page-scope action stores absolute file path as scope_key."""
        backend = RegistryFormActionBackend()
        page_file = str(tmp_path / "page.py")

        def handler() -> None:
            pass

        backend.register_action(
            ActionRegistration(
                name="page_action", file_path=page_file, scope="page", handler=handler
            )
        )
        meta = backend.get_meta("page_action", page_file)
        assert meta is not None
        assert meta.scope == "page"

    def test_register_action_raises_on_uid_collision(self) -> None:
        """Raise ImproperlyConfigured when two distinct names share a UID."""
        backend = RegistryFormActionBackend()
        backend.register_action(
            ActionRegistration(
                name="alpha", file_path=_FAKE_FILE, scope="shared", handler=lambda: None
            )
        )
        first_uid = next(iter(backend._uid_to_name))
        with (
            patch("next.forms.backends.make_action_uid", return_value=first_uid),
            pytest.raises(ImproperlyConfigured, match="UID collision"),
        ):
            backend.register_action(
                ActionRegistration(
                    name="beta",
                    file_path=_FAKE_FILE,
                    scope="shared",
                    handler=lambda: None,
                )
            )

    def test_register_action_reregistration_same_name_ok(self) -> None:
        """Re-registering the same name (e.g. reload) does not raise."""
        backend = RegistryFormActionBackend()
        backend.register_action(
            ActionRegistration(
                name="alpha", file_path=_FAKE_FILE, scope="shared", handler=lambda: None
            )
        )
        backend.register_action(
            ActionRegistration(
                name="alpha", file_path=_FAKE_FILE, scope="shared", handler=lambda: None
            )
        )
        assert backend.get_meta("alpha") is not None

    def test_reregistration_over_a_targetless_action_reports_no_collision(self) -> None:
        """A stored action with nothing to dispatch to is no handler to collide with."""
        backend = RegistryFormActionBackend()

        def handler() -> None:
            pass

        backend.register_action(
            ActionRegistration(name="empty", file_path=_FAKE_FILE, scope="shared")
        )
        backend.register_action(
            ActionRegistration(
                name="empty", file_path=_FAKE_FILE, scope="shared", handler=handler
            )
        )
        scope_key = scope_key_for(_FAKE_FILE, "shared")
        assert f"{scope_key}:empty" not in registration_diagnostics.action_collisions
        meta = backend.get_meta("empty")
        assert meta is not None
        assert meta.handler is handler

    def test_registry_keys_are_scope_name_tuples(self) -> None:
        """Internal registry uses (scope_key, name) tuples as keys."""
        backend = RegistryFormActionBackend()

        def h() -> None:
            pass

        backend.register_action(
            ActionRegistration(
                name="tuple_test", file_path=_FAKE_FILE, scope="shared", handler=h
            )
        )
        keys = list(backend._registry.keys())
        assert all(isinstance(k, tuple) and len(k) == 2 for k in keys)

    def test_uid_to_name_values_are_scope_name_tuples(self) -> None:
        """_uid_to_name values are (scope_key, name) tuples."""
        backend = RegistryFormActionBackend()

        def h() -> None:
            pass

        backend.register_action(
            ActionRegistration(
                name="uid_tuple_test", file_path=_FAKE_FILE, scope="shared", handler=h
            )
        )
        values = list(backend._uid_to_name.values())
        assert all(isinstance(v, tuple) and len(v) == 2 for v in values)

    def test_get_meta_with_page_path_returns_page_scoped_action(self, tmp_path) -> None:
        """get_meta with page_path finds page-scoped actions."""
        backend = RegistryFormActionBackend()
        page_path = str(tmp_path / "page.py")

        def h() -> None:
            pass

        backend.register_action(
            ActionRegistration(
                name="page_meta_test", file_path=page_path, scope="page", handler=h
            )
        )
        meta = backend.get_meta("page_meta_test", page_path)
        assert meta is not None
        assert meta.scope == "page"

    def test_get_meta_without_page_path_finds_any_scope(self) -> None:
        """get_meta without page_path scans all registrations."""
        backend = RegistryFormActionBackend()

        def h() -> None:
            pass

        backend.register_action(
            ActionRegistration(
                name="any_scope_test", file_path=_FAKE_FILE, scope="shared", handler=h
            )
        )
        meta = backend.get_meta("any_scope_test")
        assert meta is not None

    def test_get_meta_tolerates_dangling_name_index_entry(self) -> None:
        """A name index entry without a registry record returns None."""
        backend = RegistryFormActionBackend()
        backend._name_index["ghost"] = ("ghost_scope", "ghost")
        assert backend.get_meta("ghost") is None

    def test_get_action_url_tolerates_dangling_name_index_entry(self) -> None:
        """A name index entry without a registry record raises FormActionNotFoundError."""
        backend = RegistryFormActionBackend()
        backend._name_index["ghost"] = ("ghost_scope", "ghost")
        with pytest.raises(FormActionNotFoundError, match="Unknown form action"):
            backend.get_action_url("ghost")

    def test_dispatch_unknown_uid_raises_http404(self) -> None:
        """Dispatch with an unknown UID raises a diagnosable Http404."""
        backend = RegistryFormActionBackend()
        req = HttpRequest()
        req.method = "POST"
        with pytest.raises(
            Http404, match="renamed or removed, or the uid was never issued"
        ) as excinfo:
            backend.dispatch(req, "nonexistent_uid_xyz")
        assert "nonexistent_uid_xyz" in str(excinfo.value)

    def test_a_miss_is_a_404_that_imports_nothing(self) -> None:
        """A uid missing from the registry is a 404, the walk ran before the request."""
        req = HttpRequest()
        req.method = "POST"
        with (
            patch("next.forms.autodiscover.discover_page_registrations") as walk,
            pytest.raises(Http404),
        ):
            RegistryFormActionBackend().dispatch(req, "0" * 20)
        walk.assert_not_called()

    def test_clear_registry_empties_all_state(self) -> None:
        """clear_registry drops all registrations and UID mapping."""
        backend = RegistryFormActionBackend()
        backend.register_action(
            ActionRegistration(
                name="to_clear",
                file_path=_FAKE_FILE,
                scope="shared",
                handler=lambda: None,
            )
        )
        backend.clear_registry()
        assert backend._registry == {}
        assert backend._uid_to_name == {}


class TestNameIndexScopeFilter:
    """The name-index fallback honours registration scope for page lookups."""

    def test_page_scoped_action_invisible_from_another_page(self, tmp_path) -> None:
        """A page-scoped name never resolves through another page's lookup."""
        backend = RegistryFormActionBackend()
        page_a = str(tmp_path / "a" / "page.py")
        page_b = str(tmp_path / "b" / "page.py")
        _register_action(backend, "note_form", page_a, "page")
        assert backend.get_meta("note_form", page_b) is None
        with pytest.raises(
            FormActionNotFoundError, match="Unknown form action"
        ) as excinfo:
            backend.get_action_url("note_form", page_path=page_b)
        assert excinfo.value.name == "note_form"
        assert excinfo.value.page_path == page_b

    def test_shared_action_resolves_from_any_page(self, tmp_path) -> None:
        """A shared-scope name resolves through any page's lookup."""
        backend = RegistryFormActionBackend()
        page_b = str(tmp_path / "b" / "page.py")
        _register_action(backend, "shared_form")
        meta = backend.get_meta("shared_form", page_b)
        assert meta is not None
        assert meta.scope == "shared"
        url = backend.get_action_url("shared_form", page_path=page_b)
        assert "_next/form/" in url

    def test_bare_name_still_resolves_page_scoped_action(self, tmp_path) -> None:
        """A lookup without page_path keeps the unfiltered name-index fallback."""
        backend = RegistryFormActionBackend()
        page_a = str(tmp_path / "a" / "page.py")
        _register_action(backend, "note_form", page_a, "page")
        meta = backend.get_meta("note_form")
        assert meta is not None
        assert meta.scope == "page"
        assert "_next/form/" in backend.get_action_url("note_form")

    def test_declaring_page_resolves_its_own_action(self, tmp_path) -> None:
        """The declaring page hits the exact registry key, no fallback needed."""
        backend = RegistryFormActionBackend()
        page_a = str(tmp_path / "a" / "page.py")
        _register_action(backend, "note_form", page_a, "page")
        meta = backend.get_meta("note_form", page_a)
        assert meta is not None
        assert meta.scope == "page"
        url = backend.get_action_url("note_form", page_path=page_a)
        assert "_next/form/" in url


class TestResolveComponentAnchor:
    """resolve_component_anchor accepts only an exact page-scoped anchor hit."""

    def test_exact_component_hit_returns_the_meta(self, tmp_path) -> None:
        """A page-scoped registration under component.py is an anchor hit."""
        comp = str(tmp_path / "widget" / "component.py")
        _register_action(
            form_action_manager.default_backend, "anchor_component_action", comp, "page"
        )
        meta = resolve_component_anchor("anchor_component_action", comp)
        assert meta is not None
        assert meta.scope == "page"
        assert meta is form_action_manager.get_action_meta(
            "anchor_component_action", page_path=comp
        )

    def test_shared_fallback_is_not_an_anchor_hit(self, tmp_path) -> None:
        """A shared registration reachable by fallback still returns None."""
        comp = str(tmp_path / "widget" / "component.py")
        _register_action(form_action_manager.default_backend, "anchor_shared_action")
        assert (
            form_action_manager.get_action_meta("anchor_shared_action", page_path=comp)
            is not None
        )
        assert resolve_component_anchor("anchor_shared_action", comp) is None

    def test_unknown_name_returns_none(self, tmp_path) -> None:
        """A name without any registration yields no anchor meta."""
        comp = str(tmp_path / "widget" / "component.py")
        assert resolve_component_anchor("anchor_missing_action", comp) is None


class TestUnknownActionSuggestions:
    """Lookup failures carry close-match suggestions from the registry."""

    @pytest.mark.parametrize(
        ("lookup_name", "expected_suggestions", "message_tail"),
        [
            pytest.param(
                "delete_not",
                ("delete_note",),
                "Closest matches: 'delete_note'.",
                id="near-miss-suggests-neighbour",
            ),
            pytest.param(
                "zzzzzz",
                (),
                "the shared registry (no page scope).",
                id="unrelated-name-stays-bare",
            ),
        ],
    )
    def test_backend_suggestions(
        self, lookup_name: str, expected_suggestions: tuple[str, ...], message_tail: str
    ) -> None:
        """The lookup error carries close matches and renders them last."""
        backend = RegistryFormActionBackend()
        _register_action(backend, "delete_note")
        with pytest.raises(FormActionNotFoundError) as excinfo:
            backend.get_action_url(lookup_name)
        assert excinfo.value.suggestions == expected_suggestions
        assert str(excinfo.value).endswith(message_tail)

    def test_manager_aggregates_and_dedupes_across_backends(self) -> None:
        """The manager merges backend suggestions without duplicates."""
        first = RegistryFormActionBackend()
        second = RegistryFormActionBackend()
        _register_action(first, "delete_note")
        _register_action(second, "delete_note")
        _register_action(second, "delete_card")
        manager = FormActionManager(backends=[first, second])
        with pytest.raises(FormActionNotFoundError) as excinfo:
            manager.get_action_url("delete_not")
        assert excinfo.value.suggestions == ("delete_note", "delete_card")
        assert "Closest matches: 'delete_note', 'delete_card'." in str(excinfo.value)

    def test_one_backend_refuses_the_way_several_do(self) -> None:
        """The refusal never follows the length of the configured backend list."""
        single = RegistryFormActionBackend()
        first = RegistryFormActionBackend()
        _register_action(single, "delete_note")
        _register_action(first, "delete_note")

        with pytest.raises(FormActionNotFoundError) as one:
            FormActionManager(backends=[single]).get_action_url("delete_not")
        with pytest.raises(FormActionNotFoundError) as several:
            FormActionManager(
                backends=[first, RegistryFormActionBackend()]
            ).get_action_url("delete_not")

        assert str(one.value) == str(several.value)
        assert one.value.candidates == several.value.candidates == ("delete_note",)


class TestNameDeclaredElsewhere:
    """A name another page declares points at that page, not at itself."""

    def test_error_drops_the_own_name_and_lists_the_files(self) -> None:
        """The searched name never comes back as its own close match."""
        exc = FormActionNotFoundError(
            name="twin",
            page_path="/app/page.py",
            candidates=("twin", "twins"),
            declared_in=lambda: ["/b/page.py", "/a/page.py", "/a/page.py"],
        )
        assert exc.suggestions == ("twins",)
        assert exc.declared_in == ("/a/page.py", "/b/page.py")
        assert str(exc).endswith(
            "The name is declared only in /a/page.py, /b/page.py. "
            "Closest matches: 'twins'."
        )

    def test_reduce_keeps_the_declaring_files(self) -> None:
        """A revived refusal still knows where the name lives."""
        exc = FormActionNotFoundError(name="twin", declared_in=lambda: ["/a/page.py"])
        revived = copy.deepcopy(exc)
        assert revived.declared_in == ("/a/page.py",)
        assert str(revived) == str(exc)

    def test_backend_names_the_declaring_page(self) -> None:
        """A page-scoped lookup on another page lists the page that declares it."""
        backend = RegistryFormActionBackend()
        _register_action(backend, "twin", "/app/a/page.py", scope="page")
        with pytest.raises(FormActionNotFoundError) as excinfo:
            backend.get_action_url("twin", page_path="/app/b/page.py")
        assert excinfo.value.suggestions == ()
        assert excinfo.value.declared_in == ("/app/a/page.py",)

    def test_manager_names_the_declaring_page_across_backends(self) -> None:
        """Several backends pool the files that declare the name."""
        first = RegistryFormActionBackend()
        second = RegistryFormActionBackend()
        _register_action(first, "twin", "/app/a/page.py", scope="page")
        _register_action(second, "twin", "/app/c/page.py", scope="page")
        manager = FormActionManager(backends=[first, second])
        with pytest.raises(FormActionNotFoundError) as excinfo:
            manager.get_action_url("twin", page_path="/app/b/page.py")
        assert excinfo.value.declared_in == ("/app/a/page.py", "/app/c/page.py")
        assert "'twin'" not in str(excinfo.value).partition("Closest")[2]

    def test_require_action_meta_names_the_declaring_page(self) -> None:
        """The meta lookup refuses with the same pointer at the declaring page."""
        backend = RegistryFormActionBackend()
        _register_action(backend, "twin", "/app/a/page.py", scope="page")
        manager = FormActionManager(backends=[backend])
        with pytest.raises(FormActionNotFoundError) as excinfo:
            manager.require_action_meta("twin", page_path="/app/b/page.py")
        assert excinfo.value.suggestions == ()
        assert "declared only in /app/a/page.py" in str(excinfo.value)


class TestEmptyRegistryDiagnosis:
    """Lookup failures on an empty registry explain the autodiscover miss."""

    def test_backend_empty_registry_mentions_autodiscover(self) -> None:
        """An empty backend names the import miss instead of a bare typo message."""
        backend = RegistryFormActionBackend()
        with pytest.raises(FormActionNotFoundError) as excinfo:
            backend.get_action_url("save_note")
        assert excinfo.value.registry_empty is True
        assert "No form actions are registered" in str(excinfo.value)
        assert "FORM_AUTODISCOVER" in str(excinfo.value)

    def test_backend_with_actions_skips_the_diagnosis(self) -> None:
        """A populated backend reports a plain unknown-action failure."""
        backend = RegistryFormActionBackend()
        _register_action(backend, "delete_note")
        with pytest.raises(FormActionNotFoundError) as excinfo:
            backend.get_action_url("zzzzzz")
        assert excinfo.value.registry_empty is False
        assert "No form actions are registered" not in str(excinfo.value)

    def test_manager_empty_backends_mention_autodiscover(self) -> None:
        """The manager keeps the diagnosis when every backend is empty."""
        manager = FormActionManager(backends=[RegistryFormActionBackend()])
        with pytest.raises(FormActionNotFoundError) as excinfo:
            manager.get_action_url("save_note")
        assert excinfo.value.registry_empty is True
        assert "No form actions are registered" in str(excinfo.value)

    def test_manager_with_any_registered_action_skips_the_diagnosis(self) -> None:
        """One populated backend is enough to drop the empty-registry hint."""
        first = RegistryFormActionBackend()
        second = RegistryFormActionBackend()
        _register_action(second, "delete_note")
        manager = FormActionManager(backends=[first, second])
        with pytest.raises(FormActionNotFoundError) as excinfo:
            manager.get_action_url("zzzzzz")
        assert excinfo.value.registry_empty is False
        assert "No form actions are registered" not in str(excinfo.value)


class TestFormActionBackendAbstract:
    """FormActionBackend base methods keep their documented defaults."""

    def test_get_meta_returns_none(self) -> None:
        """Abstract backend get_meta returns None."""

        class StubBackend(FormActionBackend):
            def register_action(self, *args, **kwargs) -> None:
                pass

            def get_action_url(self, action_name: str, **kwargs) -> str:
                return ""

            def generate_urls(self) -> list:
                return []

            def dispatch(self, request: HttpRequest, uid: str) -> HttpResponse:
                return HttpResponse()

        stub = StubBackend()
        assert stub.get_meta("any") is None

    def test_render_invalid_page_returns_empty(self) -> None:
        """Abstract backend render_invalid_page returns empty string."""

        class StubBackend(FormActionBackend):
            def register_action(self, *args, **kwargs) -> None:
                pass

            def get_action_url(self, action_name: str, **kwargs) -> str:
                return ""

            def generate_urls(self) -> list:
                return []

            def dispatch(self, request: HttpRequest, uid: str) -> HttpResponse:
                return HttpResponse()

        stub = StubBackend()
        req = HttpRequest()
        assert stub.render_invalid_page(req, "x", None, None) == ""

    def test_hooks_accept_documented_keyword_names(self) -> None:
        """The base hooks keep the plain parameter names subclasses override."""

        class StubBackend(FormActionBackend):
            def register_action(self, *args, **kwargs) -> None:
                pass

            def get_action_url(self, action_name: str, **kwargs) -> str:
                return ""

            def generate_urls(self) -> list:
                return []

            def dispatch(self, request: HttpRequest, uid: str) -> HttpResponse:
                return HttpResponse()

        stub = StubBackend()
        req = HttpRequest()
        assert stub.get_meta(action_name="x", page_path="/p") is None
        rendered = stub.render_invalid_page(
            request=req,
            action_name="x",
            form=None,
            page_file_path=None,
            url_kwargs=None,
        )
        assert rendered == ""

    def test_shape_response_default_envelope(self) -> None:
        """Abstract backend shape_response delegates to the default envelope."""

        class StubBackend(FormActionBackend):
            def register_action(self, *args, **kwargs) -> None:
                pass

            def get_action_url(self, action_name: str, **kwargs) -> str:
                return ""

            def generate_urls(self) -> list:
                return []

            def dispatch(self, request: HttpRequest, uid: str) -> HttpResponse:
                return HttpResponse()

        stub = StubBackend()
        req = HttpRequest()
        outcome = ActionOutcome(
            kind=ActionOutcomeKind.RESULT, action_name="x", raw="hi"
        )
        resp = stub.shape_response(req, outcome)
        assert resp.status_code == 200
        assert resp.content == b"hi"


class _MinimalBackend(FormActionBackend):
    """Concrete backend that keeps every FormActionBackend default."""

    def register_action(self, registration: ActionRegistration) -> None:
        pass

    def get_action_url(self, action_name: str, *, page_path: str | None = None) -> str:
        return ""

    def generate_urls(self) -> list[URLPattern]:
        return []

    def dispatch(self, request: HttpRequest, uid: str) -> HttpResponse:
        return HttpResponse()


class TestIterActions:
    """iter_actions exposes every owned action across backend kinds."""

    def test_abstract_default_is_empty(self) -> None:
        """A backend that never overrides iter_actions yields nothing."""
        assert list(_MinimalBackend().iter_actions()) == []

    def test_registry_backend_yields_metas_with_names(self) -> None:
        """The registry backend yields stored metas carrying action names."""
        backend = RegistryFormActionBackend()
        for name in ("first_action", "second_action"):
            backend.register_action(
                ActionRegistration(
                    name=name,
                    file_path=_FAKE_FILE,
                    scope="shared",
                    handler=lambda: None,
                )
            )
        metas = list(backend.iter_actions())
        assert [meta.name for meta in metas] == ["first_action", "second_action"]
        assert all(meta.uid for meta in metas)

    def test_empty_registry_backend_yields_nothing(self) -> None:
        """A registry backend without registrations yields no metas."""
        assert list(RegistryFormActionBackend().iter_actions()) == []


class TestManagerBackendsAccessor:
    """FormActionManager.backends exposes backends in consultation order."""

    def test_returns_explicit_backends_in_order(self) -> None:
        """Explicitly supplied backends come back as an ordered tuple."""
        first = RegistryFormActionBackend()
        second = _MinimalBackend()
        manager = FormActionManager(backends=[first, second])
        assert manager.backends == (first, second)

    def test_loads_configuration_lazily(self, settings) -> None:
        """An unprimed manager builds its backends from settings."""
        settings.NEXT_FRAMEWORK = {"FORM_ACTION_BACKENDS": [_REGISTRY_BACKEND]}
        manager = FormActionManager()
        backends = manager.backends
        assert len(backends) == 1
        assert isinstance(backends[0], RegistryFormActionBackend)

    def test_empty_configuration_yields_empty_tuple(self, settings) -> None:
        """No configured backends produce an empty tuple, not an error."""
        settings.NEXT_FRAMEWORK = {"FORM_ACTION_BACKENDS": []}
        manager = FormActionManager()
        assert manager.backends == ()


class TestFormActionManagerReload:
    """`reload` reads `FORM_ACTION_BACKENDS` defensively."""

    def test_non_dict_entries_are_skipped(self, settings) -> None:
        """Non-dict entries inside the list are skipped without raising."""
        settings.NEXT_FRAMEWORK = {
            "FORM_ACTION_BACKENDS": ["not-a-dict", _REGISTRY_BACKEND]
        }
        manager = FormActionManager()
        manager.reload()
        assert len(manager._backends) == 1
        assert isinstance(manager._backends[0], RegistryFormActionBackend)

    @pytest.mark.parametrize(
        "broken",
        [
            pytest.param({"OPTIONS": {}}, id="missing-backend"),
            pytest.param({"BACKEND": "next.forms.NoSuchBackend"}, id="unimportable"),
            pytest.param({"BACKEND": "next.forms.ActionOutcome"}, id="outside-family"),
        ],
    )
    def test_broken_entry_is_logged_and_the_rest_of_the_list_loads(
        self, settings, caplog, broken
    ) -> None:
        """A broken entry costs its own backend and nothing else."""
        settings.NEXT_FRAMEWORK = {"FORM_ACTION_BACKENDS": [broken, _REGISTRY_BACKEND]}
        manager = FormActionManager()
        with caplog.at_level(logging.ERROR, logger="next.backends"):
            manager.reload()
        assert [type(backend) for backend in manager._backends] == [
            RegistryFormActionBackend
        ]
        assert "error resolving FormActionBackend from config" in caplog.text


class TestFormActionManagerLoadedFlag:
    """An empty settings list is cached, a list whose entries all failed is not."""

    def test_unusable_configuration_is_reread(self, settings) -> None:
        """Entries that all fail keep the manager rereading settings."""
        settings.NEXT_FRAMEWORK = {
            "FORM_ACTION_BACKENDS": [{"BACKEND": "next.forms.NoSuchBackend"}]
        }
        manager = FormActionManager()
        with patch(
            "next.forms.manager.load_backends", return_value=[]
        ) as load_backends_mock:
            assert manager.backends == ()
            with pytest.raises(ImproperlyConfigured, match="None of the 1 entries"):
                manager.get_action_meta("missing")
        assert load_backends_mock.call_count == 2

    def test_a_corrected_configuration_takes_effect(self, settings) -> None:
        """A fixed dotted path loads on the next access, without a restart."""
        settings.NEXT_FRAMEWORK = {
            "FORM_ACTION_BACKENDS": [{"BACKEND": "next.forms.NoSuchBackend"}]
        }
        manager = FormActionManager()
        assert manager.backends == ()

        settings.NEXT_FRAMEWORK = {"FORM_ACTION_BACKENDS": [_REGISTRY_BACKEND]}
        assert [type(backend) for backend in manager.backends] == [
            RegistryFormActionBackend
        ]

    def test_failed_entries_are_named_as_such(self, settings) -> None:
        """The raised message counts the entries instead of claiming none exist."""
        settings.NEXT_FRAMEWORK = {
            "FORM_ACTION_BACKENDS": [
                {"BACKEND": "next.forms.NoSuchBackend"},
                {"BACKEND": "next.forms.AlsoMissing"},
            ]
        }
        manager = FormActionManager()
        with pytest.raises(ImproperlyConfigured, match="None of the 2 entries"):
            manager.register_action(
                ActionRegistration(
                    name="never_registered",
                    file_path=_FAKE_FILE,
                    scope="shared",
                    handler=lambda: None,
                )
            )

    def test_empty_configuration_keeps_the_version_stable(self, settings) -> None:
        """No reload per call means the urlpatterns cache token stops churning."""
        settings.NEXT_FRAMEWORK = {"FORM_ACTION_BACKENDS": []}
        manager = FormActionManager()
        assert manager.backends == ()
        version = manager.version
        assert manager.backends == ()
        with pytest.raises(ImproperlyConfigured, match="No form action backends"):
            manager.get_action_meta("missing")
        assert manager.version == version

    def test_lookups_name_the_failed_entries(self, settings) -> None:
        """A lookup blames the unloadable config, not the caller's imports."""
        settings.NEXT_FRAMEWORK = {
            "FORM_ACTION_BACKENDS": [{"BACKEND": "next.forms.NoSuchBackend"}]
        }
        manager = FormActionManager()
        with pytest.raises(ImproperlyConfigured, match="None of the 1 entries"):
            manager.get_action_url("vote")
        with pytest.raises(ImproperlyConfigured, match="None of the 1 entries"):
            manager.require_action_meta("vote")

    @pytest.mark.parametrize(
        "entry",
        [
            {"BACKEND": "next.forms.NoSuchBackend"},
            {**_REGISTRY_BACKEND, "OPTIONS": ["SHAPER"]},
        ],
        ids=["path", "options"],
    )
    def test_a_lookup_past_a_read_of_the_routes_names_them_too(
        self, settings, entry
    ) -> None:
        """A resolver that read no route leaves the manager looking no deeper."""
        settings.NEXT_FRAMEWORK = {"FORM_ACTION_BACKENDS": [entry]}
        manager = FormActionManager()
        assert list(manager) == []
        with pytest.raises(ImproperlyConfigured, match="None of the 1 entries"):
            manager.get_action_url("vote")
        assert list(manager) == []

    def test_explicit_backends_are_not_replaced_by_settings(self, settings) -> None:
        """A manager built with backends never reads the settings list."""
        settings.NEXT_FRAMEWORK = {"FORM_ACTION_BACKENDS": [_REGISTRY_BACKEND]}
        explicit = _MinimalBackend()
        manager = FormActionManager(backends=[explicit])
        with patch("next.forms.manager.load_backends") as load_backends_mock:
            assert manager.backends == (explicit,)
        load_backends_mock.assert_not_called()


class TestGetActionUrlNoReverseMatchFallback:
    """get_action_url falls back to URL_NAME_FORM_ACTION if the reverse fails."""

    def test_fallback_when_named_url_fails(self, tmp_path) -> None:
        """A NoReverseMatch on the named reverse falls back to URL_NAME_FORM_ACTION."""
        backend = RegistryFormActionBackend()
        page_path = str(tmp_path / "page.py")

        def h() -> None:
            pass

        backend.register_action(
            ActionRegistration(
                name="fallback_action", file_path=page_path, scope="page", handler=h
            )
        )

        original_reverse = __import__("django.urls", fromlist=["reverse"]).reverse

        def mock_reverse(name: str, **kwargs) -> str:
            if name == "next:form_action":
                msg = "no such url"
                raise NoReverseMatch(msg)
            return original_reverse(name, **kwargs)

        with patch("next.forms.uid.reverse", side_effect=mock_reverse):
            url = backend.get_action_url("fallback_action", page_path=page_path)
        assert "_next/form/" in url


class TestActionUrlCache:
    """get_action_url memoises reversed URLs per uid on the backend instance."""

    @staticmethod
    def _backend_with_action() -> RegistryFormActionBackend:
        backend = RegistryFormActionBackend()
        backend.register_action(
            ActionRegistration(
                name="cached_action",
                file_path=_FAKE_FILE,
                scope="shared",
                handler=lambda: None,
            )
        )
        return backend

    def test_second_call_skips_reverse(self) -> None:
        """The second lookup is served from the cache without reversing again."""
        backend = self._backend_with_action()
        first = backend.get_action_url("cached_action")
        with patch("next.forms.backends.reverse_form_action") as mocked:
            second = backend.get_action_url("cached_action")
        assert second == first
        mocked.assert_not_called()

    def test_clear_registry_drops_url_cache(self) -> None:
        """clear_registry resets the URL cache together with the registry."""
        backend = self._backend_with_action()
        backend.get_action_url("cached_action")
        backend.clear_registry()
        assert len(backend._url_cache) == 0

    def test_root_urlconf_change_drops_url_cache(self) -> None:
        """Overriding ROOT_URLCONF invalidates cached URLs."""
        backend = self._backend_with_action()
        backend.get_action_url("cached_action")
        assert len(backend._url_cache) > 0
        with override_settings(ROOT_URLCONF="next.urls"):
            assert len(backend._url_cache) == 0

    def test_script_prefix_is_part_of_the_cache_key(self) -> None:
        """A request-scoped script prefix never serves another prefix's URL."""
        backend = self._backend_with_action()
        bare = backend.get_action_url("cached_action")
        try:
            set_script_prefix("/mounted/")
            prefixed = backend.get_action_url("cached_action")
        finally:
            clear_script_prefix()
        assert prefixed == f"/mounted{bare}"
        assert backend.get_action_url("cached_action") == bare

    def test_url_cache_is_bounded_across_script_prefixes(self) -> None:
        """Distinct script prefixes cannot grow the URL cache without limit."""
        backend = self._backend_with_action()
        try:
            for i in range(DEFAULT_CACHE_SIZE + 1):
                set_script_prefix(f"/mount{i}/")
                backend.get_action_url("cached_action")
        finally:
            clear_script_prefix()
        assert len(backend._url_cache) == DEFAULT_CACHE_SIZE


class TestManagerClearRegistries:
    """FormActionManager.clear_registries calls clear_registry on backends."""

    def test_clear_registries_calls_clear_registry(self) -> None:
        """clear_registries invokes clear_registry on every backend."""
        mock_backend = MagicMock(spec=FormActionBackend)

        manager = FormActionManager(backends=[mock_backend])
        manager.clear_registries()

        mock_backend.clear_registry.assert_called_once()

    def test_clear_registries_accepts_a_stateless_backend(self) -> None:
        """A backend keeping the contract default clears to a no-op."""
        backend = _MinimalBackend()

        manager = FormActionManager(backends=[backend])
        manager.clear_registries()

        assert backend.clear_registry() is None


class TestFormActionManagerVersion:
    """The `version` cache token moves on every registry mutation."""

    def test_register_action_bumps_version(self) -> None:
        """register_action moves the version after forwarding."""
        manager = FormActionManager(backends=[RegistryFormActionBackend()])
        before = manager.version
        manager.register_action(
            ActionRegistration(
                name="version_bump_action",
                file_path=_FAKE_FILE,
                scope="shared",
                handler=lambda: None,
            )
        )
        assert manager.version != before

    def test_clear_registries_bumps_version(self) -> None:
        """clear_registries moves the version."""
        manager = FormActionManager(backends=[RegistryFormActionBackend()])
        before = manager.version
        manager.clear_registries()
        assert manager.version != before

    def test_restore_actions_bumps_version(self) -> None:
        """A rollback changes what is registered, so the token has to move."""
        manager = FormActionManager(backends=[RegistryFormActionBackend()])
        saved = manager.snapshot_actions()
        before = manager.version

        manager.restore_actions(saved)

        assert manager.version != before

    def test_snapshot_actions_covers_every_backend(self) -> None:
        """The rollback reaches the backends behind the first one too."""
        first = RegistryFormActionBackend()
        second = RegistryFormActionBackend()
        manager = FormActionManager(backends=[first, second])
        saved = manager.snapshot_actions()
        _register(second, "late")
        assert second.get_meta("late") is not None

        manager.restore_actions(saved)

        assert second.get_meta("late") is None

    def test_reload_bumps_version(self, settings) -> None:
        """Reloading moves the version alongside the backend rebuild."""
        settings.NEXT_FRAMEWORK = {"FORM_ACTION_BACKENDS": [_REGISTRY_BACKEND]}
        manager = FormActionManager()
        before = manager.version
        manager.reload()
        assert manager.version != before

    def test_reload_rebuilds_from_the_current_settings(self, settings) -> None:
        """The public entry point swaps the backends for the configured ones."""
        manager = FormActionManager(backends=[RegistryFormActionBackend()])
        first = manager.backends[0]
        settings.NEXT_FRAMEWORK = {"FORM_ACTION_BACKENDS": [_REGISTRY_BACKEND]}

        manager.reload()

        assert manager.backends[0] is not first
        assert isinstance(manager.backends[0], RegistryFormActionBackend)


class TestFileToDottedModule:
    """file_to_dotted_module returns dotted module path for files inside packages."""

    def test_standalone_file_returns_stem(self, tmp_path) -> None:
        """File not in a package returns only the file stem."""
        f = tmp_path / "mymodule.py"
        f.write_text("")
        assert file_to_dotted_module(str(f)) == "mymodule"

    def test_file_in_package_returns_dotted_name(self, tmp_path) -> None:
        """File inside a package includes the top-level package in the dotted name."""
        pkg = tmp_path / "myapp"
        pkg.mkdir()
        (pkg / "__init__.py").write_text("")
        f = pkg / "forms.py"
        f.write_text("")
        result = file_to_dotted_module(str(f))
        assert result == "myapp.forms"

    def test_nested_package(self, tmp_path) -> None:
        """Deeply nested package returns the full dotted path from the top package."""
        deep = tmp_path / "a" / "b"
        deep.mkdir(parents=True)
        (tmp_path / "a" / "__init__.py").write_text("")
        (deep / "__init__.py").write_text("")
        f = deep / "forms.py"
        f.write_text("")
        result = file_to_dotted_module(str(f))
        assert result == "a.b.forms"


_DEPLOYED_PAGE = """
from django import forms as django_forms

from next.forms import Form, action


class ContactForm(Form):
    email = django_forms.EmailField()


@action
def subscribe() -> None:
    pass
"""


class TestScopeKeyFor:
    """scope_key_for keys page scope by tree-relative path and shared by module."""

    def test_page_under_base_dir_is_keyed_by_its_relative_path(
        self, settings, tmp_path
    ) -> None:
        """A page below BASE_DIR outside every app keys as `:<relative path>`."""
        settings.BASE_DIR = tmp_path
        page_file = write_page(tmp_path, "pages/contact")
        assert scope_key_for(str(page_file), "page") == ":pages/contact/page.py"

    def test_page_inside_an_app_is_keyed_by_the_app_label(
        self, settings, tmp_path
    ) -> None:
        """The deepest app holding the page names it, ahead of BASE_DIR."""
        settings.BASE_DIR = tmp_path
        outer = tmp_path / "shop"
        inner = outer / "billing"
        page_file = write_page(inner, "pages/pay")
        configs = fake_app_configs(("shop", outer), ("billing", inner))
        with patch.object(apps, "get_app_configs", return_value=configs):
            assert scope_key_for(str(page_file), "page") == "billing:pages/pay/page.py"

    def test_page_outside_apps_and_base_dir_keeps_its_resolved_path(
        self, settings, tmp_path
    ) -> None:
        """Without a stable root the absolute path is the only identity left."""
        settings.BASE_DIR = tmp_path / "project"
        page_file = write_page(tmp_path, "elsewhere")
        assert scope_key_for(str(page_file), "page") == str(page_file.resolve())

    def test_page_without_base_dir_or_ready_apps_keeps_its_resolved_path(
        self, settings, tmp_path
    ) -> None:
        """An unready app registry and an unset BASE_DIR leave the absolute path."""
        settings.BASE_DIR = None
        page_file = write_page(tmp_path, "early")
        with patch.object(
            apps, "get_app_configs", side_effect=AppRegistryNotReady("not yet")
        ):
            assert scope_key_for(str(page_file), "page") == str(page_file.resolve())

    def test_shared_scope_uses_dotted_module(self, tmp_path) -> None:
        """Shared scope keys are the dotted module of the declaring file."""
        pkg = tmp_path / "myapp"
        pkg.mkdir()
        (pkg / "__init__.py").write_text("")
        forms_file = pkg / "forms.py"
        forms_file.write_text("")
        assert scope_key_for(str(forms_file), "shared") == "myapp.forms"


class TestPageUidAcrossDeploys:
    """A page action keeps its uid when the same tree is deployed elsewhere."""

    @staticmethod
    def _deploy(settings, release: Path) -> list[str]:
        """Load the tree under `release` in a registry of its own, like a new process."""
        settings.BASE_DIR = release
        page_file = write_page(release, "pages/contact", _DEPLOYED_PAGE)
        with isolated_form_registries():
            _module, error = load_page_module(page_file)
            assert error is None
            backend = form_action_manager.default_backend
            metas = [
                backend.get_meta(name, page_path=str(page_file))
                for name in ("contact_form", "subscribe")
            ]
        assert all(meta is not None for meta in metas)
        return [meta.uid for meta in metas if meta is not None]

    def test_two_base_dirs_give_identical_uids(self, settings, tmp_path) -> None:
        """Blue and green releases of one tree answer the same dispatch URLs."""
        blue = self._deploy(settings, tmp_path / "releases" / "blue")
        green = self._deploy(settings, tmp_path / "srv" / "green")
        assert blue == green


class TestSharedScopeKeysAcrossApps:
    """Same-named shared forms in different app packages stay distinct."""

    def test_same_named_forms_in_two_apps_register_separately(self, tmp_path) -> None:
        """Two shared registrations from different packages get distinct keys and UIDs."""
        backend = RegistryFormActionBackend()
        for app in ("appone", "apptwo"):
            app_dir = tmp_path / app
            app_dir.mkdir()
            (app_dir / "__init__.py").write_text("")
            forms_file = app_dir / "forms.py"
            forms_file.write_text("")
            backend.register_action(
                ActionRegistration(
                    name="contact_form",
                    file_path=str(forms_file),
                    scope="shared",
                    handler=lambda: None,
                )
            )
        assert sorted(backend._registry) == [
            ("appone.forms", "contact_form"),
            ("apptwo.forms", "contact_form"),
        ]
        uids = {meta.uid for meta in backend._registry.values()}
        assert len(uids) == 2


def _register(backend: RegistryFormActionBackend, name: str) -> None:
    def handler() -> None:
        pass

    backend.register_action(
        ActionRegistration(
            name=name, file_path=_FAKE_FILE, scope="shared", handler=handler
        )
    )


class TestRegistryBackendSnapshotRestore:
    """`snapshot`/`restore` roll the action maps back without private access."""

    def test_restore_drops_actions_registered_after_the_snapshot(self) -> None:
        backend = RegistryFormActionBackend()
        _register(backend, "kept")
        saved = backend.snapshot()
        _register(backend, "extra")
        assert backend.get_meta("extra") is not None
        backend.restore(saved)
        assert backend.get_meta("extra") is None
        assert backend.get_meta("kept") is not None

    def test_snapshot_is_a_value_object_copy(self) -> None:
        backend = RegistryFormActionBackend()
        _register(backend, "kept")
        saved = backend.snapshot()
        assert isinstance(saved, RegistryBackendSnapshot)
        _register(backend, "extra")
        assert "extra" not in {name for _, name in saved.name_index.values()}

    def test_restore_resets_the_reverse_url_cache(self) -> None:
        backend = RegistryFormActionBackend()
        _register(backend, "kept")
        saved = backend.snapshot()
        _register(backend, "extra")
        backend.restore(saved)
        assert len(backend._url_cache) == 0

    def test_contract_default_hands_out_an_ignored_token(self) -> None:
        """A backend keeping no state of its own snapshots and restores nothing."""
        backend = _MinimalBackend()
        token = backend.snapshot()
        assert token is None
        backend.restore(token)
        assert backend.get_meta("anything") is None

    def test_restore_refuses_a_token_from_another_backend(self) -> None:
        """A foreign token is refused whole rather than applied in part."""
        backend = RegistryFormActionBackend()
        _register(backend, "kept")
        with pytest.raises(TypeError, match="expects the token its own snapshot"):
            backend.restore(_MinimalBackend().snapshot())
        assert backend.get_meta("kept") is not None


def _register_in_app(
    backend: RegistryFormActionBackend,
    tmp_path: Path,
    app: str,
    name: str,
    handler: Callable[[], str],
    *,
    claims_name_binding: bool = False,
) -> None:
    """Register a shared action declared by `app`'s own forms module."""
    app_dir = tmp_path / app
    app_dir.mkdir()
    (app_dir / "__init__.py").write_text("")
    forms_file = app_dir / "forms.py"
    forms_file.write_text("")
    backend.register_action(
        ActionRegistration(
            name=name,
            file_path=str(forms_file),
            scope="shared",
            handler=handler,
            claims_name_binding=claims_name_binding,
        )
    )


class TestNameBindingClaim:
    """A bare name binds first-wins unless a registration claims it."""

    def test_a_later_registration_leaves_the_binding_alone(self, tmp_path) -> None:
        backend = RegistryFormActionBackend()
        _register_in_app(backend, tmp_path, "appone", "contact", lambda: "first")
        _register_in_app(backend, tmp_path, "apptwo", "contact", lambda: "second")
        meta = backend.get_meta("contact")
        assert meta is not None
        assert meta.handler() == "first"

    def test_a_claiming_registration_takes_the_binding_over(self, tmp_path) -> None:
        backend = RegistryFormActionBackend()
        _register_in_app(backend, tmp_path, "appone", "contact", lambda: "first")
        _register_in_app(
            backend,
            tmp_path,
            "apptwo",
            "contact",
            lambda: "second",
            claims_name_binding=True,
        )
        meta = backend.get_meta("contact")
        assert meta is not None
        assert meta.handler() == "second"
        assert backend.get_meta("contact", "/no/such/page.py") == meta

    def test_a_claim_on_an_unbound_name_binds_it(self, tmp_path) -> None:
        backend = RegistryFormActionBackend()
        _register_in_app(
            backend,
            tmp_path,
            "appone",
            "contact",
            lambda: "only",
            claims_name_binding=True,
        )
        meta = backend.get_meta("contact")
        assert meta is not None
        assert meta.handler() == "only"

    def test_a_claim_still_reports_the_shared_name_collision(self, tmp_path) -> None:
        """Two shared actions under one name stay a collision, claimed or not."""
        backend = RegistryFormActionBackend()
        _register_in_app(backend, tmp_path, "appone", "contact", lambda: "first")
        _register_in_app(
            backend,
            tmp_path,
            "apptwo",
            "contact",
            lambda: "second",
            claims_name_binding=True,
        )
        assert registration_diagnostics.shared_name_collisions["contact"] == {
            "appone.forms",
            "apptwo.forms",
        }


class _AnsweringShaper(DecliningShaper):
    """Shaper that answers every outcome itself."""

    def shape(self, backend, request, outcome) -> HttpResponse:
        return HttpResponse("shaped", status=202)


class _ShapelessShaper:
    """Class whose instances define neither shape nor validate."""


class _ConfiguredShaper(DecliningShaper):
    """Shaper whose constructor needs an argument the backend never passes."""

    def __init__(self, prefix: str) -> None:
        self.prefix = prefix


_SHAPERS = "tests.forms.test_backends"


def _shaped_backend(shaper: object) -> RegistryFormActionBackend:
    return RegistryFormActionBackend(
        {**_REGISTRY_BACKEND, "OPTIONS": {"SHAPER": shaper}}
    )


def _result_outcome() -> ActionOutcome:
    return ActionOutcome(kind=ActionOutcomeKind.RESULT, action_name="x", raw="hi")


class TestResponseShaperOption:
    """`OPTIONS["SHAPER"]` names the response shaper a backend resolves once."""

    def test_a_backend_built_without_config_answers_through_the_partial_shaper(
        self,
    ) -> None:
        assert isinstance(RegistryFormActionBackend().shaper, FormShaper)

    @pytest.mark.parametrize(
        "config",
        [
            pytest.param(_REGISTRY_BACKEND, id="no-options"),
            pytest.param({**_REGISTRY_BACKEND, "OPTIONS": {}}, id="no-shaper"),
            pytest.param({**_REGISTRY_BACKEND, "OPTIONS": None}, id="options-none"),
        ],
    )
    def test_an_entry_naming_no_shaper_keeps_the_default(self, config) -> None:
        assert isinstance(RegistryFormActionBackend(config).shaper, FormShaper)

    def test_a_subclass_skipping_the_base_init_keeps_the_default(self) -> None:
        """A custom backend with its own `__init__` still shapes partial requests."""

        class OwnInitBackend(_MinimalBackend):
            def __init__(self, config=None) -> None:
                self.config = config

        backend = OwnInitBackend(
            {"OPTIONS": {"SHAPER": f"{_SHAPERS}._AnsweringShaper"}}
        )
        assert isinstance(backend.shaper, FormShaper)

    def test_the_named_class_answers(self) -> None:
        backend = _shaped_backend(DECLINING_SHAPER)
        assert isinstance(backend.shaper, DecliningShaper)

    def test_the_settings_entry_reaches_the_built_backend(self) -> None:
        config = {**_REGISTRY_BACKEND, "OPTIONS": {"SHAPER": DECLINING_SHAPER}}
        with override_settings(NEXT_FRAMEWORK={"FORM_ACTION_BACKENDS": [config]}):
            backends = FormActionManager().backends
        assert [type(backend.shaper) for backend in backends] == [DecliningShaper]

    def test_the_shaper_resolves_once(self) -> None:
        backend = _shaped_backend(DECLINING_SHAPER)
        with patch(
            "next.forms.backends.import_string", wraps=import_string
        ) as imported:
            first = backend.shaper
            assert backend.shaper is first
        assert imported.call_count == 1

    @pytest.mark.parametrize(
        ("dotted", "message"),
        [
            pytest.param(
                f"{_SHAPERS}._NoSuchShaper", "could not be imported", id="missing"
            ),
            pytest.param("shaper", "could not be imported", id="no-module"),
            pytest.param(
                f"{_SHAPERS}._ShapelessShaper",
                "is not a ResponseShaper class",
                id="shapeless",
            ),
            pytest.param(
                f"{_SHAPERS}._SHAPERS", "is not a ResponseShaper class", id="no-class"
            ),
            pytest.param(
                f"{_SHAPERS}._ConfiguredShaper",
                r"'tests\.forms\.test_backends\._ConfiguredShaper' .* cannot be built "
                "without arguments",
                id="needs-arguments",
            ),
            pytest.param(42, "by dotted path", id="no-string"),
        ],
    )
    def test_a_bad_option_fails_clearly_on_first_use(self, dotted, message) -> None:
        backend = _shaped_backend(dotted)
        with pytest.raises(ImproperlyConfigured, match=message):
            backend.shape_response(HttpRequest(), _result_outcome())


class TestShapeResponseAsksTheShaperFirst:
    """The shaper answers an outcome first and the default envelope takes the rest."""

    def test_a_declining_shaper_falls_back_to_the_default_envelope(self) -> None:
        backend = _shaped_backend(DECLINING_SHAPER)
        response = backend.shape_response(HttpRequest(), _result_outcome())
        assert response.status_code == 200
        assert response.content == b"hi"

    def test_an_answering_shaper_owns_the_response(self) -> None:
        backend = _shaped_backend(f"{_SHAPERS}._AnsweringShaper")
        response = backend.shape_response(HttpRequest(), _result_outcome())
        assert response.status_code == 202
        assert response.content == b"shaped"


@pytest.fixture()
def refused_shaping():
    """Spy on the intent the default shaper reads, failing any envelope it builds."""
    refused = AssertionError("a plain submission entered a partial envelope builder")
    with (
        patch.object(partial_shaper, "partial_intent", wraps=partial_intent) as reads,
        patch.object(partial_shaper, "shape_partial", side_effect=refused),
        patch.object(partial_shaper, "shape_validate", side_effect=refused),
    ):
        yield reads


def _post_simple(client, **data: str) -> HttpResponse:
    url = form_action_manager.get_action_url("simple_form")
    return client.post(url, data={**data, "_next_form_origin": "/"}, follow=False)


@pytest.mark.django_db()
class TestPlainSubmissionNeverShapes:
    """A non-partial submission reads the intent and never builds an envelope."""

    def test_an_invalid_submission_renders_the_origin_page(
        self, client_no_csrf, refused_shaping
    ) -> None:
        response = _post_simple(client_no_csrf, name="")
        assert response.status_code == 200
        assert response["X-Next-Form"] == "invalid"

    def test_a_submission_naming_no_validate_field_renders_in_full(
        self, client_no_csrf, refused_shaping
    ) -> None:
        response = _post_simple(client_no_csrf, name="Ada", email="")
        assert response.status_code == 200
        assert response["Content-Type"].startswith("text/html")
        assert response.content == b"<p>test page</p>\n"

    def test_the_intent_is_read(self, client_no_csrf, refused_shaping) -> None:
        _post_simple(client_no_csrf, name="")
        assert refused_shaping.call_count > 0


_LAZY_COMPONENT_ACTION = """
from django.http import HttpResponse

from next.forms import action


@action("lazy_save", public=True)
def lazy_save() -> HttpResponse:
    return HttpResponse("saved")
"""


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    "post", [Client().post, async_to_sync(AsyncClient().post)], ids=["wsgi", "asgi"]
)
def test_a_cold_process_dispatches_an_action_of_a_lazy_component(
    tmp_path, post
) -> None:
    """A process that never rendered the component still finds its action."""
    root = tmp_path / "pages"
    write_page(root, "", "from next.pages import page\npage.public()\n", body="x")
    folder = tmp_path / "kit" / "card"
    folder.mkdir(parents=True)
    (folder / "component.djx").write_text("card")
    module = folder / "component.py"
    module.write_text(_LAZY_COMPONENT_ACTION)
    backends = [{**COMPONENTS[0], "DIRS": [str(tmp_path / "kit")]}]
    uid = make_action_uid(scope_key_for(str(module), "page"), "lazy_save")
    with routed(root, COMPONENT_BACKENDS=backends, LAZY_COMPONENT_MODULES=True):
        response = post(f"/_next/form/{uid}/", {"_next_form_origin": "/"})
    assert response.content == b"saved"


_KIT_FORMS = """
from django import forms
from django.http import HttpResponse

from next.forms import Form


class KitNoteForm(Form):
    name = forms.CharField()

    class Meta:
        public = True

    def on_valid(self) -> HttpResponse:
        return HttpResponse("kit saved")
"""


@pytest.fixture()
def kit_package(tmp_path, monkeypatch, settings) -> Path:
    """Write a package of shared forms that only a `component.py` imports."""
    settings.BASE_DIR = tmp_path
    package = tmp_path / "coldkit"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "forms.py").write_text(_KIT_FORMS)
    (package / "helpers.py").write_text("from coldkit import forms\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    yield package / "forms.py"
    for name in ("coldkit", "coldkit.forms", "coldkit.helpers"):
        sys.modules.pop(name, None)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    "post", [Client().post, async_to_sync(AsyncClient().post)], ids=["wsgi", "asgi"]
)
def test_a_cold_process_dispatches_a_form_a_component_reaches_two_imports_deep(
    tmp_path, kit_package: Path, post
) -> None:
    """The walk before the request runs the component and every module it pulls in.

    A broken page of the tree is recorded by its loader and stops nothing.
    """
    root = tmp_path / "pages"
    write_page(root, "", "from next.pages import page\npage.public()\n", body="x")
    write_page(root, "broken", "raise RuntimeError('boom')\n", body="x")
    folder = tmp_path / "kit" / "card"
    folder.mkdir(parents=True)
    (folder / "component.djx").write_text("card")
    (folder / "component.py").write_text("from coldkit import helpers\n")
    backends = [{**COMPONENTS[0], "DIRS": [str(tmp_path / "kit")]}]
    uid = make_action_uid(scope_key_for(str(kit_package), "shared"), "kit_note_form")
    assert "coldkit.forms" not in sys.modules
    with routed(root, COMPONENT_BACKENDS=backends, LAZY_COMPONENT_MODULES=True):
        response = post(
            f"/_next/form/{uid}/", {"_next_form_origin": "/", "name": "Ada"}
        )
    assert response.content == b"kit saved"


@pytest.mark.django_db()
def test_an_unknown_uid_is_a_404_that_runs_no_file(tmp_path) -> None:
    root = tmp_path / "pages"
    write_page(root, "", "from next.pages import page\npage.public()\n", body="x")
    with routed(root):
        Client().get("/")
        with (
            patch("next.pages.scan.load_python_module_memo") as page_load,
            patch("next.components.backends.load_component_module") as component_load,
        ):
            response = Client().post("/_next/form/0123456789abcdef0123/", {})
    assert response.status_code == 404
    page_load.assert_not_called()
    component_load.assert_not_called()
