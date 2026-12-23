"""`pages()`, which mounts one application page tree wherever a URLconf includes it."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, override

from django.apps import apps
from django.core.exceptions import ImproperlyConfigured

from next.caches import KeyedMemo, Unkept
from next.urlconfs import current_urlconf
from next.utils import resolved_tree

from .backends import FilePageBackend, is_plain_subdir
from .errors import UndeclaredUrlconfError
from .manager import build_url_resolver, route_manager, routed_pages
from .urlconf import Mount, MountedPatterns, project_mounts


if TYPE_CHECKING:
    from collections.abc import Sequence

    from django.apps import AppConfig
    from django.urls import URLPattern, URLResolver

    from .backends import PageBackend
    from .urlconf import ProjectMounts


def _app_config(app: str) -> AppConfig:
    """Return the installed app whose label or dotted name is `app`."""
    for config in apps.get_app_configs():
        if app in {config.label, config.name}:
            return config
    msg = f"pages() names {app!r}, which is neither the label nor the name of an app."
    raise LookupError(msg)


def tree_router() -> FilePageBackend | None:
    """Return the file router that builds every tree a `pages()` include mounts."""
    return next(
        (
            backend
            for backend in route_manager.backends
            if isinstance(backend, FilePageBackend)
        ),
        None,
    )


def _tree_patterns(mount: Mount) -> list[URLPattern | URLResolver]:
    """Build the patterns of a mounted tree through the tree router."""
    router = tree_router()
    patterns = [] if router is None else router.generate_tree_urls(mount.path)
    routed_pages.fit(mount, patterns)
    return patterns


class _TreePatterns(MountedPatterns):
    """The patterns of one mounted tree, built on first read and per router version."""

    mount: Mount

    def __init__(self, mount: Mount) -> None:
        """Hold the tree, with no patterns built yet."""
        self.mount = mount
        self._memo: KeyedMemo[int, list[URLPattern | URLResolver]] = KeyedMemo(
            depends=()
        )

    def version_token(self) -> tuple[int]:
        """Return the router version the patterns of the tree are built at."""
        return (route_manager.version,)

    @override
    def owner(self, entry: URLPattern | URLResolver) -> PageBackend | None:
        """Return the file router every tree a `pages()` include mounts is built by."""
        return tree_router()

    @override
    def _patterns(self) -> list[URLPattern | URLResolver]:
        return self._memo.get(route_manager.version, self._built)

    def _built(self, _version: int) -> list[URLPattern | URLResolver]:
        return _tree_patterns(self.mount)


def _require_declared(mount: Mount, mounts: ProjectMounts) -> None:
    """Refuse a tree no served URLconf mounts, once the walk behind `mounts` is whole.

    It compares the tree, so a URLconf made per request serves a tree another declares.
    """
    if mounts.complete and (mount.name, mount.subdir) not in mounts.claimed:
        raise UndeclaredUrlconfError(mount.app, mount.subdir, current_urlconf())


class MountedTree(MountedPatterns):
    """The include target of `pages()`, one resolver rebuilt per router version."""

    mount: Mount

    def __init__(self, mount: Mount) -> None:
        """Hold the tree, with no resolver built yet."""
        self.mount = mount
        self._memo: KeyedMemo[int, tuple[URLPattern | URLResolver, ...]] = KeyedMemo(
            depends=()
        )

    @override
    def __repr__(self) -> str:
        """Name the app and the subdirectory of the tree."""
        return f"<{type(self).__name__} {self.mount.app}/{self.mount.subdir}>"

    @override
    def _patterns(self) -> tuple[URLPattern | URLResolver, ...]:
        return self._memo.get(route_manager.version, self._built)

    def _built(
        self, _version: int
    ) -> tuple[URLPattern | URLResolver, ...] | Unkept[tuple[URLResolver, ...]]:
        mounts = project_mounts()
        _require_declared(self.mount, mounts)
        patterns = (build_url_resolver(_TreePatterns(self.mount)),)
        # A URLconf still importing may declare the tree, so the next read asks again.
        return patterns if mounts.complete else Unkept(patterns)

    @override
    def __len__(self) -> int:
        return 1


def _tree_subdir(app: str, subdir: str | None) -> str:
    """Return the directory `pages()` mounts, by default the router's `PAGES_DIR`."""
    if subdir is not None:
        if not is_plain_subdir(subdir):
            msg = (
                f"pages({app!r}, {subdir!r}) takes one plain directory name of the app."
            )
            raise ImproperlyConfigured(msg)
        return subdir
    router = tree_router()
    if router is None:
        msg = (
            f"pages({app!r}) mounts the PAGES_DIR of the first file router, and "
            "PAGE_BACKENDS lists none. Pass the directory to mount as subdir."
        )
        raise ImproperlyConfigured(msg)
    return router.pages_dir


def pages(
    app: str, subdir: str | None = None, *, namespace: str | None = None
) -> tuple[Sequence[URLPattern | URLResolver], str, str]:
    """Mount the page tree `subdir` of `app` where a URLconf includes the result."""
    config = _app_config(app)
    directory = _tree_subdir(app, subdir)
    tree = Path(config.path) / directory
    if not tree.is_dir():
        call = f"{app!r}" if subdir is None else f"{app!r}, {subdir!r}"
        msg = f"pages({call}) names {tree}, which is no directory."
        raise ImproperlyConfigured(msg)
    mount = Mount(
        app=config.label, name=config.name, subdir=directory, path=resolved_tree(tree)
    )
    own = config.label if namespace is None else namespace
    return MountedTree(mount), config.label, own


__all__ = ["MountedTree", "pages", "tree_router"]
