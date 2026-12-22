import logging
import threading
from collections.abc import Iterator, Sequence
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.test import Client, RequestFactory, override_settings
from django.urls import Resolver404, URLResolver, include, path

from next import caches
from next.backends import load_backends
from next.caches import FRAMEWORK, PAGE_HEADROOM, ROUTES, PageCache, Source
from next.forms import ActionRegistration, RegistryFormActionBackend
from next.forms.manager import FormActionManager, form_action_manager
from next.intercept import intercepts
from next.pages import page
from next.seo.manager import seo_manager
from next.testing import capture_signals, override_next_settings
from next.urls import (
    FilePageBackend,
    RouteManager,
    TrieURLResolver,
    route_manager,
    urlpatterns,
)
from next.urls.manager import (
    SEO_ROUTES,
    _LazyResolverSlot,
    _LazyUrlPatterns,
    build_url_resolver,
    reload_router_settings,
)
from next.urls.ports import RouteAccessImpl
from next.urls.signals import page_backend_loaded, routes_reloaded
from next.views import page_view
from tests.support import (
    NAMESPACED_URLCONF,
    EntryRouter,
    file_router,
    file_router_config_entry,
    importable_dir,
    named_temp_py,
    routed,
    write_tree,
)


lazy_urlpatterns = urlpatterns[0].urlconf_name


@pytest.fixture()
def seo_routes() -> Iterator[Source]:
    """Stand a fresh SEO routes source in for the module one, at version zero."""
    made = Source("test seo routes")
    with patch("next.urls.manager.SEO_ROUTES", made):
        yield made
    caches._SOURCES.remove(made)


class _StubManager:
    """Iterable manager stub carrying the `version` cache token."""

    def __init__(self, items, version=0, on_iter=None) -> None:
        self.items = list(items)
        self.version = version
        self.builds = 0
        self._on_iter = on_iter

    def __iter__(self) -> Iterator[str]:
        self.builds += 1
        if self._on_iter is not None:
            self._on_iter()
        return iter(self.items)

    def owned(self) -> Iterator[tuple[None, str]]:
        return ((None, item) for item in self)


class TestRouteManager:
    """RouteManager iteration, reload, and config access."""

    def test_init(self, manager) -> None:
        """Starts with empty routers, no config cache, and nothing loaded."""
        assert manager._backends == []
        assert manager._config_cache is None
        assert manager._loaded is False

    def test_repr(self, manager) -> None:
        """``repr`` shows router count and load state."""
        manager.reload()
        assert repr(manager) == "<RouteManager backends=1 loaded=True>"

    def test_repr_on_a_fresh_manager_does_not_load(self, manager) -> None:
        """Looking at a manager in a debugger never rebuilds the routes."""
        with patch.object(manager, "reload") as mock_reload:
            rendered = repr(manager)
        mock_reload.assert_not_called()
        assert rendered == "<RouteManager backends=0 loaded=False>"

    def test_backends_reports_the_loaded_list_in_order(self, manager) -> None:
        """``backends`` is the public read the other areas key their walks on."""
        first, second = Mock(), Mock()
        manager._backends = [first, second]
        manager._loaded = True
        assert manager.backends == (first, second)

    def test_backends_loads_the_configured_set_on_first_read(self, manager) -> None:
        """A read before the first resolve loads, instead of reporting nothing."""
        loaded = manager.backends
        assert manager._loaded is True
        assert [type(backend) for backend in loaded] == [FilePageBackend]

    def test_backends_reads_after_the_load_do_not_reload(self, manager) -> None:
        """The load happens once, later reads hand back the loaded list."""
        manager.reload()
        with patch.object(manager, "reload") as mock_reload:
            assert manager.backends == tuple(manager._backends)
            assert manager.backends == tuple(manager._backends)
            mock_reload.assert_not_called()

    def test_backends_snapshot_detaches_from_the_live_list(self, manager) -> None:
        """The returned tuple survives a later mutation of the live list."""
        snapshot = manager.backends
        manager._backends.append(Mock())
        assert len(snapshot) == len(manager._backends) - 1

    def test_empty_page_backends_loads_once_across_iterations(self, manager) -> None:
        """An empty ``PAGE_BACKENDS`` is a loaded state, not a reason to reload."""
        with (
            override_next_settings(PAGE_BACKENDS=[]),
            patch("next.urls.manager.load_backends", wraps=load_backends) as loads,
        ):
            assert list(manager) == []
            assert list(manager) == []
            assert loads.call_count == 1

    def test_manager_offers_neither_len_nor_indexing(self, manager) -> None:
        """Backends are read through ``backends``, iteration yields patterns."""
        manager.reload()
        with pytest.raises(TypeError, match="has no len"):
            len(manager)
        with pytest.raises(TypeError, match="not subscriptable"):
            _ = manager[0]
        assert manager.backends[0] is manager._backends[0]

    def test_iter_returns_url_patterns(self, manager) -> None:
        """Iteration concatenates generate_urls from each router."""
        mock_router1 = Mock()
        mock_router1.generate_urls.return_value = ["url1", "url2"]
        mock_router2 = Mock()
        mock_router2.generate_urls.return_value = ["url3"]

        manager._backends = [mock_router1, mock_router2]
        manager._loaded = True

        url_patterns = list(manager)
        assert url_patterns == ["url1", "url2", "url3"]

    def test_iter_loads_the_backends_on_first_use(self, manager) -> None:
        """Iteration on a manager that never loaded builds the backends it yields."""
        router = Mock()
        router.generate_urls.return_value = ["url1"]
        with patch("next.urls.manager.load_backends", return_value=[router]):
            assert list(manager) == ["url1"]
        assert manager._loaded is True

    def test_the_first_load_keeps_what_was_read_before_it(self, manager) -> None:
        """No route was read off an unloaded manager, so no cache of routes goes."""
        cleared, routes = intercepts.generation, ROUTES.version
        with (
            patch("next.urls.manager.clear_url_caches") as flush,
            capture_signals(page_backend_loaded, routes_reloaded) as recorder,
        ):
            loaded = manager.backends

        assert (intercepts.generation, ROUTES.version) == (cleared, routes)
        assert flush.call_args_list == []
        assert not recorder.events_for(routes_reloaded)
        assert [
            event.kwargs["instance"]
            for event in recorder.events_for(page_backend_loaded)
        ] == list(loaded)

    def test_a_first_load_read_by_its_own_build_drops_what_was_read(
        self, manager
    ) -> None:
        """A cache filled off the unfinished list goes once the build ends."""
        built = Mock()

        def build(klass, config) -> Mock:
            assert manager.backends == ()
            return built

        cleared, routes = intercepts.generation, ROUTES.version
        with (
            patch("next.backends.instantiate_backend", side_effect=build),
            patch("next.urls.manager.clear_url_caches") as flush,
            capture_signals(routes_reloaded) as recorder,
        ):
            assert manager.backends == (built,)

        flush.assert_called_once_with()
        assert len(recorder.events_for(routes_reloaded)) == 1
        assert intercepts.generation > cleared
        assert ROUTES.version > routes

    def test_reload_clears_cache(self, manager) -> None:
        """Reload replaces cache and builds routers from default framework config."""
        manager._config_cache = ["some", "cached", "config"]

        manager.reload()
        assert manager._config_cache is not None
        assert len(manager._config_cache) == 1
        assert manager._config_cache[0]["BACKEND"] == "next.urls.FilePageBackend"
        assert len(manager._backends) == 1
        assert isinstance(manager._backends[0], FilePageBackend)

    def test_a_backend_reading_the_manager_mid_build_neither_recurses_nor_grows(
        self, manager
    ) -> None:
        """Every construction reads `backends` and the build still ends at two."""
        seen_mid_build = []

        def build(klass, config):
            seen_mid_build.append(manager.backends)
            return Mock()

        with (
            patch.object(
                manager,
                "_get_next_pages_config",
                return_value=[file_router_config_entry(), file_router_config_entry()],
            ),
            patch("next.backends.instantiate_backend", side_effect=build),
        ):
            manager.reload()

        # The reads answer with the pre-rebuild list, empty on a first load.
        assert seen_mid_build == [(), ()]
        assert len(manager.backends) == 2
        assert manager._building_thread is None

    def test_a_read_racing_the_build_waits_instead_of_seeing_no_patterns(
        self, manager
    ) -> None:
        """The in-build escape is for the builder thread, not for every reader."""
        builder = threading.get_ident()
        reader_waiting = threading.Event()
        seen: list[tuple[str, ...]] = []

        class WatchedLock:
            """Reports the moment a non-builder thread asks for the lock."""

            def __init__(self, lock) -> None:
                self._lock = lock

            def __enter__(self) -> bool:
                if threading.get_ident() != builder:
                    reader_waiting.set()
                return self._lock.__enter__()

            def __exit__(self, *exc_info) -> None:
                self._lock.__exit__(*exc_info)

        reader = threading.Thread(target=lambda: seen.append(tuple(manager)))

        def build(klass, config):
            reader.start()
            reader_waiting.wait(timeout=5)
            backend = Mock()
            backend.generate_urls.return_value = ["url"]
            return backend

        manager._lock = WatchedLock(manager._lock)
        with (
            patch.object(
                manager,
                "_get_next_pages_config",
                return_value=[file_router_config_entry()],
            ),
            patch("next.backends.instantiate_backend", side_effect=build),
        ):
            manager.reload()
        reader.join(timeout=5)

        assert seen == [("url",)]

    def test_an_unexpected_backend_error_leaves_the_manager_loadable(
        self, manager
    ) -> None:
        """An error the reload does not catch still clears the in-build flag."""
        with (
            patch(
                "next.backends.instantiate_backend", side_effect=RuntimeError("boom")
            ),
            pytest.raises(RuntimeError, match="boom"),
        ):
            manager.reload()

        assert manager._building_thread is None
        assert len(manager.backends) == 1

    def test_reload_with_exception(self, manager) -> None:
        """Backend creation failure leaves routers empty but cache is still set."""
        with patch(
            "next.backends.instantiate_backend",
            side_effect=ImproperlyConfigured("Test error"),
        ):
            manager.reload()
            assert len(manager._backends) == 0
            assert manager._config_cache is not None
            assert len(manager._config_cache) == 1
            assert manager._config_cache[0]["BACKEND"] == "next.urls.FilePageBackend"

    def test_reload_swallows_a_misconfigured_entry(self, manager, caplog) -> None:
        """The one type a bad entry raises is logged and swallowed by the loader."""
        with (
            patch(
                "next.backends.instantiate_backend",
                side_effect=ImproperlyConfigured("boom"),
            ),
            caplog.at_level(logging.ERROR, logger="next.backends"),
        ):
            manager.reload()
        assert manager._backends == []
        assert "error creating PageBackend from config" in caplog.text

    def test_reload_propagates_unexpected_errors(self, manager) -> None:
        """Exceptions outside the config-error set escape reload."""
        with (
            patch(
                "next.backends.instantiate_backend", side_effect=RuntimeError("boom")
            ),
            pytest.raises(RuntimeError, match="boom"),
        ):
            manager.reload()

    def test_reload_moves_the_version_forward(self, manager) -> None:
        """Every reload leaves the token past the one the reload before it carried."""
        before = manager.version
        manager.reload()
        once = manager.version
        manager.reload()

        assert once > before
        assert manager.version > once

    def test_two_managers_never_share_a_version(self) -> None:
        """The counter is process-wide, so one manager's token never reads as another's."""
        first, second = RouteManager(), RouteManager()
        first.reload()
        second.reload()

        assert first.version != second.version

    def test_a_quiet_reload_keeps_the_url_caches_and_the_signal(self, manager) -> None:
        """A manager nobody serves from flushes no resolver cache and tells nobody."""
        with (
            patch("next.urls.manager.clear_url_caches") as flush,
            capture_signals(routes_reloaded) as recorder,
        ):
            manager.reload(notify=False)

        assert flush.call_args_list == []
        assert list(recorder) == []

    def test_a_quiet_reload_still_rebuilds_the_backends(self, manager) -> None:
        """Silence costs no work, so the manager is loaded once it returns."""
        manager.reload(notify=False)

        assert manager._loaded is True

    def test_get_next_pages_config_uses_cache(self, manager) -> None:
        """Returns cached list when present."""
        cached_config = ["cached", "config"]
        manager._config_cache = cached_config

        result = manager._get_next_pages_config()
        assert result == cached_config

    def test_get_next_pages_config_no_next_setting(self, manager) -> None:
        """When ``NEXT`` is unset, merged framework defaults include ``ROUTERS``."""
        with override_settings(NEXT_FRAMEWORK=None):
            manager._config_cache = None
            result = manager._get_next_pages_config()
            assert len(result) == 1
            assert result[0]["BACKEND"] == "next.urls.FilePageBackend"


class TestInstalledAppsMovesTheRouters:
    """`INSTALLED_APPS` moving under an `APP_DIRS` router changes what it routes."""

    def _write_app(self, root: Path, name: str, route: str) -> None:
        """Write an importable application package carrying one routed page."""
        (root / name).mkdir(parents=True)
        (root / name / "__init__.py").write_text("")
        page_dir = root / name / "pages" / route
        page_dir.mkdir(parents=True)
        (page_dir / "page.py").write_text('template = "ok"\n')

    def _routed_names(self) -> set[str]:
        """Return the reverse name of every pattern the served urlconf carries.

        Read through the lazy concat, which a stale version token would keep serving.
        """
        return {getattr(pattern, "name", None) for pattern in lazy_urlpatterns}

    def test_installing_an_app_brings_its_pages_into_the_patterns(
        self, tmp_path
    ) -> None:
        self._write_app(tmp_path, "catalogue_app", "catalogue")
        app_dirs_entry = {
            "BACKEND": "next.urls.FilePageBackend",
            "PAGES_DIR": "pages",
            "APP_DIRS": True,
            "DIRS": [],
            "OPTIONS": {},
        }

        with (
            importable_dir(tmp_path),
            override_settings(NEXT_FRAMEWORK={"PAGE_BACKENDS": [app_dirs_entry]}),
        ):
            before = self._routed_names()
            with override_settings(
                INSTALLED_APPS=[*settings.INSTALLED_APPS, "catalogue_app"]
            ):
                installed = self._routed_names()
            after = self._routed_names()

        assert "page_catalogue" not in before
        assert "page_catalogue" in installed
        assert "page_catalogue" not in after

    def test_swapping_the_urlconf_rebuilds_the_routers(self) -> None:
        """A swapped URLconf can mount other trees, so the routers follow it."""
        before = route_manager.version

        with override_settings(ROOT_URLCONF=NAMESPACED_URLCONF):
            during = route_manager.version

        assert before != during != route_manager.version

    def test_moving_the_base_dir_rebuilds_the_routers(self, tmp_path) -> None:
        """The relative `DIRS` roots and the static keys of the trees follow it."""
        before = route_manager.version

        with override_settings(BASE_DIR=tmp_path):
            during = route_manager.version

        assert before != during != route_manager.version

    def test_an_unrelated_setting_leaves_the_routers_where_they_are(self) -> None:
        """Only the app list rebuilds, so a stray setting costs no scan of the trees."""
        before = route_manager.version

        with override_settings(SECRET_KEY="another-secret"):
            assert route_manager.version == before

        assert route_manager.version == before


class TestGlobalInstances:
    """Module level route_manager, urlpatterns, and integration style coverage."""

    def test_route_manager_instance(self) -> None:
        """``route_manager`` is a RouteManager instance."""
        assert route_manager is not None
        assert isinstance(route_manager, RouteManager)

    def test_route_manager_reload_clears_cache(self) -> None:
        """Global manager reload refreshes config cache."""
        len(route_manager._backends)
        route_manager.reload()
        assert route_manager._config_cache is not None

    def test_urlpatterns_dynamic(self) -> None:
        """``urlpatterns`` is one TrieURLResolver over the lazy pattern sequence."""
        assert isinstance(urlpatterns, _LazyResolverSlot)
        assert len(urlpatterns) == 1
        assert isinstance(urlpatterns[0], TrieURLResolver)
        assert isinstance(urlpatterns[0].urlconf_name, _LazyUrlPatterns)

        with (
            patch.object(route_manager, "_backends", [Mock()]),
            patch.object(route_manager, "_loaded", True),
        ):
            mock_router = route_manager._backends[0]
            mock_router.generate_urls.return_value = ["url1", "url2"]

            patterns = list(route_manager)
            assert patterns == ["url1", "url2"]

    def test_empty_app_trees_yield_no_urls(self) -> None:
        """Empty per app URLs yield empty generate_urls."""
        router = file_router()

        with patch.object(router, "_tree_urls", return_value=[]):
            urls = router.generate_urls()
            assert urls == []

    def test_generate_root_urls_returns_empty_when_no_pages_path(self) -> None:
        """No root pages paths means no root URL patterns."""
        router = file_router()
        with patch.object(router, "_get_root_pages_paths", return_value=[]):
            urls = router._generate_root_urls()
            assert urls == []

    def test_generate_urls_with_empty_patterns_from_apps(self) -> None:
        """Apps with empty per app patterns still run the app loop."""
        router = file_router()

        with (
            patch.object(router, "_get_installed_apps", return_value=["app1", "app2"]),
            patch.object(router, "_tree_urls", return_value=[]),
        ):
            urls = router.generate_urls()
            assert urls == []

    def test_view_wrapper_scenarios(self, tmp_path) -> None:
        """View callback behavior when `render()` returns a string body."""
        router = file_router()
        render_module_path = tmp_path / "page.py"
        render_module_path.write_text(
            "def render(request, **kwargs):\n    return 'success'"
        )

        pattern = page.create_url_pattern(
            "test/[[args]]", render_module_path, router._url_parser, page_view
        )
        assert pattern is not None

        view_func = pattern.callback
        response = view_func(RequestFactory().get("/"), other_param="value")
        assert response.status_code == 200
        assert response.content == b"success"

    def test_view_wrapper_render_returning_non_str_raises(self, tmp_path) -> None:
        """A `render()` returning no text, template or response raises TypeError."""
        router = file_router()
        render_module_path = tmp_path / "page.py"
        render_module_path.write_text(
            "def render(request, **kwargs):\n    return kwargs"
        )

        pattern = page.create_url_pattern(
            "test/[[args]]", render_module_path, router._url_parser, page_view
        )
        assert pattern is not None

        view_func = pattern.callback
        with pytest.raises(
            TypeError, match="must return a str, a compiled Template or"
        ):
            view_func(RequestFactory().get("/test/"), other_param="value")

    def test_generate_root_urls_returns_empty_when_base_dir_none(self) -> None:
        """BASE_DIR None yields no root URLs."""
        router = file_router()
        mock_s = Mock()
        mock_s.BASE_DIR = None
        with patch("next.utils.settings", mock_s):
            urls = router._generate_root_urls()
            assert urls == []

    def test_create_backend_real_execution(self) -> None:
        """A third-party backend is built from its entry without file-router fields."""
        backend = RouteAccessImpl().create_backend(
            {"BACKEND": "tests.support.routers.EntryRouter"}
        )

        assert isinstance(backend, EntryRouter)
        assert not hasattr(backend, "pages_dir")

    def test_generate_urls_comprehensive_coverage(self) -> None:
        """generate_urls walks apps and collects patterns from existing pages paths."""
        router = file_router()

        with (
            patch.object(
                router, "_get_installed_apps", return_value=["testapp1", "testapp2"]
            ),
            patch.object(router, "_get_app_pages_path") as mock_get_path,
        ):
            mock_get_path.side_effect = [None, Path("/tmp/pages")]

            with patch.object(
                router, "_generate_patterns_from_directory"
            ) as mock_gen_patterns:
                mock_gen_patterns.return_value = ["pattern1", "pattern2"]

                with patch(
                    "next.urls.backends.page.create_url_pattern",
                    return_value="url_pattern",
                ):
                    urls = router.generate_urls()
                    assert urls == ["pattern1", "pattern2"]

    def test_generate_root_urls_with_patterns(self) -> None:
        """Root patterns come from _generate_patterns_from_directory."""
        router = file_router()

        with (
            patch.object(
                router, "_get_root_pages_paths", return_value=[Path("/tmp/pages")]
            ),
            patch.object(
                router,
                "_generate_patterns_from_directory",
                return_value=iter(["p1", "p2"]),
            ),
        ):
            urls = router._generate_root_urls()
            assert urls == ["p1", "p2"]

    def test_scan_pages_directory_real_filesystem(self, tmp_path) -> None:
        """Nested page.py files produce URL path segments on disk."""
        router = file_router()

        pages_dir = tmp_path / "testapp" / "pages"
        pages_dir.mkdir(parents=True, exist_ok=True)

        (pages_dir / "home").mkdir(parents=True, exist_ok=True)
        (pages_dir / "home" / "page.py").write_text(
            "def render(request):\n    return 'home'\n"
        )

        (pages_dir / "items" / "[int:id]").mkdir(parents=True, exist_ok=True)
        (pages_dir / "items" / "[int:id]" / "page.py").write_text(
            "def render(request, id):\n    return id\n"
        )

        (pages_dir / "blog" / "post").mkdir(parents=True, exist_ok=True)
        (pages_dir / "blog" / "post" / "page.py").write_text(
            "def render(request):\n    return 'post'\n"
        )

        results = list(router._scan_pages_directory(pages_dir))
        url_paths = {u for (u, _f) in results}

        assert "home" in url_paths
        assert "items/[int:id]" in url_paths
        assert "blog/post" in url_paths

    def test_create_url_pattern_with_template_attribute(self) -> None:
        """Template only module gets a named pattern and callback."""
        router = file_router()

        with named_temp_py('template = "Hello {{ name }}!"') as temp_file:
            pattern = page.create_url_pattern(
                "test", temp_file, router._url_parser, page_view
            )
            assert pattern is not None
            assert hasattr(pattern, "callback")
            assert hasattr(pattern, "name")
            assert pattern.name == "page_test"

    def test_create_url_pattern_template_view_function_without_args(self) -> None:
        """Template view renders the module's `template` attribute with kwargs."""
        router = file_router()

        with named_temp_py('template = "Hello {{ name }}!"') as temp_file:
            pattern = page.create_url_pattern(
                "test", temp_file, router._url_parser, page_view
            )

            view_func = pattern.callback
            response = view_func(RequestFactory().get("/"), name="John")

            assert response.status_code == 200
            assert response.content == b"Hello John!"

    def test_create_url_pattern_template_view_function_args_not_in_parameters(
        self,
    ) -> None:
        """Args passed as keyword flow through to the rendered template."""
        router = file_router()

        with named_temp_py('template = "Hello {{ name }}!"') as temp_file:
            pattern = page.create_url_pattern(
                "test", temp_file, router._url_parser, page_view
            )

            view_func = pattern.callback
            response = view_func(
                RequestFactory().get("/"), args="arg1/arg2/arg3", name="Mia"
            )

            assert response.status_code == 200
            assert response.content == b"Hello Mia!"

    def test_create_url_pattern_template_view_function_args_not_in_kwargs(self) -> None:
        """[[args]] in path without an `args` call-kwarg still renders the template."""
        router = file_router()

        with named_temp_py('template = "Hello {{ name }}!"') as temp_file:
            pattern = page.create_url_pattern(
                "test/[[args]]", temp_file, router._url_parser, page_view
            )

            view_func = pattern.callback
            response = view_func(RequestFactory().get("/"), name="John")

            assert response.status_code == 200
            assert response.content == b"Hello John!"

    def test_create_url_pattern_no_template_no_render(self) -> None:
        """Neither template nor render returns no pattern."""
        router = file_router()

        with named_temp_py('some_variable = "test"') as temp_file:
            pattern = page.create_url_pattern(
                "test", temp_file, router._url_parser, page_view
            )
            assert pattern is None

    def test_create_url_pattern_spec_from_file_location_returns_none(self) -> None:
        """Missing import spec yields no pattern."""
        router = file_router()

        with patch("importlib.util.spec_from_file_location", return_value=None):
            pattern = page.create_url_pattern(
                "test", Path("/nonexistent/file.py"), router._url_parser, page_view
            )
            assert pattern is None

    def test_create_url_pattern_spec_loader_is_none(self) -> None:
        """Spec with no loader returns no pattern."""
        router = file_router()

        mock_spec = Mock()
        mock_spec.loader = None

        with patch("importlib.util.spec_from_file_location", return_value=mock_spec):
            pattern = page.create_url_pattern(
                "test", Path("/some/file.py"), router._url_parser, page_view
            )
            assert pattern is None


class TestLazyUrlPatterns:
    """Sequence protocol, laziness, and the versioned concat cache."""

    @pytest.fixture(autouse=True)
    def _reset_urlpatterns_cache(self):
        """Keep the module-level concat and trie index caches empty around each test."""
        lazy_urlpatterns._cache = None
        urlpatterns[0]._indexes = None
        yield
        lazy_urlpatterns._cache = None
        urlpatterns[0]._indexes = None

    @pytest.fixture()
    def _csrf_marker(self):
        """Stand one marker in for the framework endpoints, mounted before the actions."""
        with patch("next.urls.manager._ENDPOINTS", ("c1",)):
            yield

    @pytest.fixture()
    def _one_seo_route(self):
        """Stand one marker in for the SEO routes, which close the concat."""
        routes = SimpleNamespace(patterns=lambda: ["s1"])
        port = SimpleNamespace(peek=lambda: routes)
        with patch("next.urls.manager.seo_routes_slot", port):
            yield

    @pytest.mark.usefixtures("_one_seo_route", "_csrf_marker")
    def test_sequence_protocol_without_list_inheritance(self) -> None:
        """Iteration, len, indexing, slicing, and reversed work without list."""
        with (
            patch("next.urls.manager.route_manager", _StubManager(["r1", "r2"])),
            patch("next.urls.manager.form_action_manager", _StubManager(["f1"])),
        ):
            lazy = _LazyUrlPatterns()
            assert not isinstance(lazy, list)
            assert list(lazy) == ["c1", "f1", "r1", "r2", "s1"]
            assert len(lazy) == 5
            assert lazy[0] == "c1"
            assert lazy[-1] == "s1"
            assert lazy[1:] == ["f1", "r1", "r2", "s1"]
            assert list(reversed(lazy)) == ["s1", "r2", "r1", "f1", "c1"]

    @pytest.mark.usefixtures("_csrf_marker")
    def test_an_early_build_leaves_the_seo_routes_out_and_caches_nothing(self) -> None:
        """A resolve before the app is ready builds, and the bound port joins later."""
        unbound = SimpleNamespace(peek=lambda: None)
        routes = SimpleNamespace(patterns=lambda: ["s1"])
        bound = SimpleNamespace(peek=lambda: routes)
        with (
            patch("next.urls.manager.route_manager", _StubManager(["r1"])),
            patch("next.urls.manager.form_action_manager", _StubManager(["f1"])),
        ):
            lazy = _LazyUrlPatterns()
            with patch("next.urls.manager.seo_routes_slot", unbound):
                assert list(lazy) == ["c1", "f1", "r1"]
            with patch("next.urls.manager.seo_routes_slot", bound):
                assert list(lazy) == ["c1", "f1", "r1", "s1"]

    def test_the_token_is_the_router_form_action_and_seo_versions(self) -> None:
        assert lazy_urlpatterns.version_token() == (
            route_manager.version,
            form_action_manager.version,
            SEO_ROUTES.version,
        )

    def test_a_reset_of_the_seo_sources_moves_the_token(self) -> None:
        """The routes follow the sources, so the reset pushes a version no read saw."""
        before = lazy_urlpatterns.version_token()
        seo_manager.reset()
        after = lazy_urlpatterns.version_token()
        assert after[:2] == before[:2]
        assert after[2] not in {0, before[2]}

    @pytest.mark.usefixtures("_csrf_marker")
    def test_an_seo_reset_rebuilds_the_concat(self, seo_routes: Source) -> None:
        """The routes a source backs join or leave on the next read after a reset."""
        served = [["s1"]]
        routes = SimpleNamespace(patterns=lambda: served[0])
        with (
            patch("next.urls.manager.route_manager", _StubManager(["r1"])),
            patch("next.urls.manager.form_action_manager", _StubManager(["f1"])),
            patch(
                "next.urls.manager.seo_routes_slot",
                SimpleNamespace(peek=lambda: routes),
            ),
        ):
            lazy = _LazyUrlPatterns()
            assert list(lazy) == ["c1", "f1", "r1", "s1"]
            served[0] = []
            assert list(lazy) == ["c1", "f1", "r1", "s1"]
            seo_routes.move()
            assert list(lazy) == ["c1", "f1", "r1"]

    @pytest.mark.usefixtures("seo_routes")
    def test_routes_no_area_published_read_as_version_zero(self) -> None:
        """Before the SEO port binds no source is known, so nothing is versioned."""
        assert lazy_urlpatterns.version_token()[2] == 0

    def test_reversed_override_builds_patterns_once(self) -> None:
        """Explicit ``__reversed__`` walks one ``_patterns()`` build, not one per index."""
        assert type(lazy_urlpatterns).__reversed__ is not Sequence.__reversed__
        with patch.object(
            type(lazy_urlpatterns), "_patterns", return_value=["r1", "r2", "f1"]
        ) as mock_patterns:
            assert list(reversed(lazy_urlpatterns)) == ["f1", "r2", "r1"]
        assert mock_patterns.call_count == 1

    def test_cache_hit_builds_once(self) -> None:
        """Two accesses with stable versions expand the routers once."""
        with patch.object(
            RouteManager, "owned", side_effect=lambda *args: iter([])
        ) as mock_iter:
            first = list(lazy_urlpatterns)
            second = list(lazy_urlpatterns)
        assert mock_iter.call_count == 1
        assert second == first

    def test_invalidated_by_router_reload(self) -> None:
        """`route_manager.reload()` bumps the version and forces a rebuild."""
        with patch.object(
            RouteManager, "owned", side_effect=lambda *args: iter([])
        ) as mock_iter:
            list(lazy_urlpatterns)
            route_manager.reload()
            list(lazy_urlpatterns)
        assert mock_iter.call_count == 2

    @pytest.mark.usefixtures("_one_seo_route", "_csrf_marker")
    def test_late_action_appears_after_forms_version_bump(self) -> None:
        """A bumped forms version rebuilds the concat, so late actions appear."""
        router = _StubManager([])
        forms = _StubManager(["f1"])
        with (
            patch("next.urls.manager.route_manager", router),
            patch("next.urls.manager.form_action_manager", forms),
        ):
            lazy = _LazyUrlPatterns()
            assert list(lazy) == ["c1", "f1", "s1"]
            assert list(lazy) == ["c1", "f1", "s1"]
            assert forms.builds == 1
            forms.items.append("f2")
            forms.version += 1
            assert list(lazy) == ["c1", "f1", "f2", "s1"]
            assert forms.builds == 2

    def test_invalidated_by_register_action(self) -> None:
        """`FormActionManager.register_action` invalidates the cached concat."""
        router = _StubManager(["r1"])
        forms = FormActionManager(backends=[RegistryFormActionBackend()])
        with (
            patch("next.urls.manager.route_manager", router),
            patch("next.urls.manager.form_action_manager", forms),
        ):
            lazy = _LazyUrlPatterns()
            list(lazy)
            list(lazy)
            assert router.builds == 1
            forms.register_action(
                ActionRegistration(
                    name="late_lazy_action",
                    file_path="/fake/app/forms.py",
                    scope="shared",
                    handler=lambda: None,
                    public=True,
                )
            )
            list(lazy)
            assert router.builds == 2

    def test_invalidated_by_clear_registries(self) -> None:
        """`FormActionManager.clear_registries` invalidates the cached concat."""
        router = _StubManager(["r1"])
        forms = FormActionManager(backends=[RegistryFormActionBackend()])
        with (
            patch("next.urls.manager.route_manager", router),
            patch("next.urls.manager.form_action_manager", forms),
        ):
            lazy = _LazyUrlPatterns()
            list(lazy)
            assert router.builds == 1
            forms.clear_registries()
            list(lazy)
            assert router.builds == 2

    @pytest.mark.usefixtures("_one_seo_route", "_csrf_marker")
    def test_registration_during_build_keeps_cache_valid(self) -> None:
        """Actions registered while pages expand do not stale the cache."""
        forms = _StubManager(["f1"])

        def register_during_expand() -> None:
            forms.items = ["f1", "f2"]
            forms.version += 1

        router = _StubManager(["r1"], on_iter=register_during_expand)
        with (
            patch("next.urls.manager.route_manager", router),
            patch("next.urls.manager.form_action_manager", forms),
        ):
            lazy = _LazyUrlPatterns()
            assert list(lazy) == ["c1", "f1", "f2", "r1", "s1"]
            assert list(lazy) == ["c1", "f1", "f2", "r1", "s1"]
            assert router.builds == 1
            assert forms.builds == 1

    @pytest.mark.usefixtures("_one_seo_route", "_csrf_marker")
    def test_sequence_reads_share_one_cached_build(self) -> None:
        """reversed, len, indexing, and slicing all read the cached concat."""
        router = _StubManager(["r1", "r2"])
        forms = _StubManager(["f1"])
        with (
            patch("next.urls.manager.route_manager", router),
            patch("next.urls.manager.form_action_manager", forms),
        ):
            lazy = _LazyUrlPatterns()
            assert list(reversed(lazy)) == ["s1", "r2", "r1", "f1", "c1"]
            assert len(lazy) == 5
            assert lazy[0] == "c1"
            assert lazy[1:] == ["f1", "r1", "r2", "s1"]
            assert list(lazy) == ["c1", "f1", "r1", "r2", "s1"]
            assert router.builds == 1
            assert forms.builds == 1

    def test_include_defers_materialisation_until_first_resolve(self) -> None:
        """``include()`` does not iterate patterns, the first resolve does."""
        with patch.object(
            RouteManager, "owned", side_effect=lambda *args: iter([])
        ) as mock_iter:
            included = include("next.urls")
            mock_iter.assert_not_called()
            resolver = path("lazy/", included)
            mock_iter.assert_not_called()
            patterns = resolver.url_patterns
            mock_iter.assert_not_called()
            with pytest.raises(Resolver404):
                resolver.resolve("lazy/miss/")
            mock_iter.assert_called_once()
        assert patterns is urlpatterns


class TestPageCacheBound:
    """Each URL build sizes the page caches by the pages it mounts, in both directions."""

    @pytest.fixture(autouse=True)
    def _small_default(self, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
        monkeypatch.setattr("next.caches.DEFAULT_CACHE_SIZE", 1)
        yield
        monkeypatch.undo()
        PageCache.fit(0)

    def test_the_bound_follows_the_routed_pages(self, tmp_path: Path) -> None:
        many = write_tree(tmp_path / "many", pages=("", "a", "b"))
        few = write_tree(tmp_path / "few", pages=("",))
        with routed(many):
            Client().get("/")
            assert PageCache._bound == 3 * PAGE_HEADROOM
            lazy_urlpatterns._cache = None
            list(lazy_urlpatterns)
            assert PageCache._bound == 3 * PAGE_HEADROOM
        with routed(few):
            Client().get("/")
            assert PageCache._bound == PAGE_HEADROOM


class TestBuildUrlResolver:
    """The URL_RESOLVER factory behind urlpatterns[0]."""

    def test_default_short_circuits_the_import_helper(self) -> None:
        """The default dotted path binds TrieURLResolver without importing."""
        with patch("next.backends.import_class_cached") as import_helper:
            resolver = build_url_resolver()
        import_helper.assert_not_called()
        assert type(resolver) is TrieURLResolver
        assert isinstance(resolver.urlconf_name, _LazyUrlPatterns)

    def test_explicit_default_string_override_builds_trie_resolver(self) -> None:
        """A user override naming the default class still yields the trie."""
        with override_next_settings(URL_RESOLVER="next.urls.TrieURLResolver"):
            assert type(urlpatterns[0]) is TrieURLResolver

    def test_invalid_dotted_path_raises_improperly_configured(self) -> None:
        """An unimportable dotted path fails loudly at build time."""
        mock_nf = SimpleNamespace(URL_RESOLVER="no_such_module_zzz.Resolver")
        with (
            patch("next.backends.next_framework_settings", mock_nf),
            pytest.raises(ImproperlyConfigured, match="could not be imported"),
        ):
            build_url_resolver()

    @pytest.mark.parametrize(
        "dotted",
        ["next.urls.RouteManager", "next.urls.manager.urlpatterns"],
        ids=["class_not_a_resolver", "not_a_class"],
    )
    def test_non_resolver_target_raises_improperly_configured(self, dotted) -> None:
        """Importable targets outside URLResolver subclasses are rejected."""
        mock_nf = SimpleNamespace(URL_RESOLVER=dotted)
        with (
            patch("next.backends.next_framework_settings", mock_nf),
            pytest.raises(
                ImproperlyConfigured, match=r"not a subclass of django\.urls"
            ),
        ):
            build_url_resolver()

    def test_settings_reload_swaps_urlpatterns_head_in_place(self) -> None:
        """A reload replaces urlpatterns[0] while the list keeps its identity."""
        head_before = urlpatterns[0]
        with override_next_settings(URL_RESOLVER="django.urls.resolvers.URLResolver"):
            head_during = urlpatterns[0]
            assert head_during is not head_before
            assert type(head_during) is URLResolver
            assert not isinstance(head_during, TrieURLResolver)
            assert isinstance(head_during.urlconf_name, _LazyUrlPatterns)
        assert type(urlpatterns[0]) is TrieURLResolver


class TestRouteManagerNextPagesConfig:
    """``RouteManager._get_next_pages_config`` defensive branches."""

    def test_an_entry_that_is_not_a_dict_is_no_entry(self) -> None:
        """A malformed entry never reaches the factory that would choke on it."""
        mock_nf = SimpleNamespace(PAGE_BACKENDS=["not-a-dict", {"BACKEND": "x"}])
        with patch("next.backends.next_framework_settings", mock_nf):
            assert RouteManager()._get_next_pages_config() == [{"BACKEND": "x"}]


class TestLazyResolverSlot:
    """One-slot sequence protocol, deferred build, and reset on settings reload."""

    def test_build_deferred_until_first_read(self) -> None:
        """A fresh slot holds nothing until something reads it."""
        slot = _LazyResolverSlot()
        with patch(
            "next.urls.manager.build_url_resolver", return_value="resolver"
        ) as mock_build:
            assert mock_build.call_count == 0
            assert slot[0] == "resolver"
            assert slot[0] == "resolver"
        assert mock_build.call_count == 1

    def test_sequence_protocol_without_list_inheritance(self) -> None:
        """Iteration, len, indexing, and slicing work without list inheritance."""
        slot = _LazyResolverSlot()
        with patch("next.urls.manager.build_url_resolver", return_value="resolver"):
            assert not isinstance(slot, list)
            assert list(slot) == ["resolver"]
            assert len(slot) == 1
            assert slot[-1] == "resolver"
            assert slot[:] == ["resolver"]

    def test_reset_forces_a_rebuild(self) -> None:
        """`reset()` drops the built resolver so the next read builds again."""
        slot = _LazyResolverSlot()
        with patch(
            "next.urls.manager.build_url_resolver", side_effect=["first", "second"]
        ):
            assert slot[0] == "first"
            slot.reset()
            assert slot[0] == "second"

    def test_settings_reload_reloads_the_routers(self) -> None:
        """The settings-reload receiver rebuilds the page backends."""
        with patch.object(route_manager, "reload") as mock_reload:
            reload_router_settings()
        assert mock_reload.call_count == 1

    def test_a_framework_move_drops_the_built_resolver(self) -> None:
        """The module slot rebuilds its resolver from the settings after a reload."""
        built = urlpatterns[0]
        FRAMEWORK.move()
        assert urlpatterns[0] is not built
