from __future__ import annotations

import importlib
import uuid
from contextlib import ExitStack, contextmanager
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast
from unittest.mock import create_autospec, patch

from django.apps import AppConfig, apps as django_apps
from django.conf import settings
from django.test import override_settings

from next.forms.registration import registration_diagnostics
from next.urls.backends import _InstalledApps
from tests.support.helpers import ROUTER_OFF, file_router_config_entry
from tests.support.pages import write_page
from tests.support.patches import importable_dir


if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterable, Mapping
    from pathlib import Path


type AppFactory = Callable[..., str]


@contextmanager
def throwaway_apps(
    directory: Path, *, keep_installed: bool = True
) -> Generator[AppFactory, None, None]:
    """Yield a factory writing app packages under `directory` that count as installed.

    Turning `keep_installed` off hides the real apps, so discovery walks these alone.
    """
    made: list[AppConfig] = []
    original = django_apps.get_app_configs() if keep_installed else []

    def make(**bodies: str) -> str:
        name = f"discovered_{uuid.uuid4().hex}"
        package = directory / name
        package.mkdir()
        (package / "__init__.py").write_text("LOADS = []\n")
        for module, body in bodies.items():
            (package / f"{module}.py").write_text(body)
        # The finder caches a listing by mtime, which a same-tick write leaves as is.
        importlib.invalidate_caches()
        made.append(AppConfig.create(name))
        return name

    with (
        importable_dir(directory),
        patch.object(
            django_apps, "get_app_configs", side_effect=lambda: [*original, *made]
        ),
    ):
        yield make


def fake_app_configs(*pairs: tuple[str, Path]) -> list[AppConfig]:
    """Return app configs carrying each `(label, path)` pair and nothing else real."""
    configs: list[AppConfig] = []
    for label, path in pairs:
        config = create_autospec(AppConfig, instance=True)
        config.label = label
        config.path = str(path)
        configs.append(config)
    return configs


_URLCONF_IMPORTS = (
    "from django.urls import include, path, re_path",
    "from next.urls import pages",
)


def write_app(
    root: Path,
    name: str,
    trees: Mapping[str, Iterable[str]] | None = None,
    label: str | None = None,
) -> Path:
    """Write an importable app, `trees` mapping each subdirectory to its trails.

    A `label` replaces the one Django derives from the last segment of the name.
    """
    app = root
    for part in name.split("."):
        app /= part
        app.mkdir(parents=True, exist_ok=True)
        (app / "__init__.py").touch()
    (app / "apps.py").write_text(
        "from django.apps import AppConfig\n\n\n"
        "class Config(AppConfig):\n"
        f"    name = {name!r}\n" + ("" if label is None else f"    label = {label!r}\n")
    )
    for subdir, trails in ({"pages": ("",)} if trees is None else trees).items():
        (app / subdir).mkdir(parents=True, exist_ok=True)
        for trail in trails:
            write_page(app / subdir, trail)
    return app


def write_urlconf(
    root: Path, name: str, *entries: str, imports: Iterable[str] = ()
) -> str:
    """Write a URLconf whose `urlpatterns` holds `entries` and return its name.

    `imports` adds the import lines of what the entries name beyond the URL helpers.
    """
    head = "\n".join((*_URLCONF_IMPORTS, *imports))
    body = "".join(f"    {entry},\n" for entry in entries)
    (root / f"{name}.py").write_text(f"{head}\n\n\nurlpatterns = [\n{body}]\n")
    return name


def app_snapshot(
    directories: Mapping[str, Path], labels: Mapping[str, str] | None = None
) -> _InstalledApps:
    """Return a registry snapshot of `directories`, an app unlabelled named by its tail."""
    given = labels or {}
    return _InstalledApps(
        tuple(
            cast(
                "AppConfig",
                SimpleNamespace(
                    name=name,
                    path=str(path),
                    label=given.get(name, name.rpartition(".")[2]),
                ),
            )
            for name, path in directories.items()
        )
    )


@contextmanager
def installed_apps(
    root: Path,
    *names: str,
    urlconf: str | None = None,
    dirs: Iterable[Path] = (),
    framework: Mapping[str, object] | None = None,
    **overrides: object,
) -> Generator[None, None, None]:
    """Install the apps under `root` behind one app-tree router for the block.

    The URLconf is imported on first resolve, so its `pages()` calls find the apps.
    """
    entry = file_router_config_entry(app_dirs=True, dirs=list(dirs))
    merged = {"PAGE_BACKENDS": [entry], "ROUTER": ROUTER_OFF, **(framework or {})}
    with ExitStack() as stack:
        stack.callback(
            registration_diagnostics.restore, registration_diagnostics.snapshot()
        )
        stack.enter_context(importable_dir(root))
        stack.enter_context(
            override_settings(
                INSTALLED_APPS=[*settings.INSTALLED_APPS, *names],
                NEXT_FRAMEWORK=merged,
                **overrides,
            )
        )
        if urlconf is not None:
            stack.enter_context(override_settings(ROOT_URLCONF=urlconf))
        yield
