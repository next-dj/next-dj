import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from django.contrib.staticfiles.storage import staticfiles_storage

from next.assets import AssetCollector, CollectedAsset, StaticFilesBackend
from next.conf import next_framework_settings


class ViteBuildError(RuntimeError):
    """A Vite asset has neither a dev server nor a built file to be served from."""


class ViteManifestBackend(StaticFilesBackend):
    """Asset backend that serves one asset kind through Vite.

    With `DEV_ORIGIN` the kind loads from the dev server, otherwise from the manifest.
    """

    def __init__(self, config: Mapping[str, Any] | None = None) -> None:
        """Read `KIND`, `DIST`, `DEV_ORIGIN`, `VITE_ROOT` and `MANIFEST_PATH`."""
        super().__init__(config)
        opts = dict(self.config.get("OPTIONS") or {})
        self._kind = str(opts.get("KIND", ""))
        self._dist = str(opts.get("DIST", ""))
        self._dev_origin = str(opts.get("DEV_ORIGIN", ""))
        self._vite_root = str(opts.get("VITE_ROOT", ""))
        self._manifest_path = str(opts.get("MANIFEST_PATH", ""))
        self._manifest: dict[str, Any] | None = None

    def register_file(self, source_path: Path, logical_name: str, kind: str) -> str:
        """Return the URL of a discovered file, the Vite one for the configured kind.

        A source file cannot run in a browser, so a missing build raises, not a 200.
        """
        if kind != self._kind:
            return super().register_file(source_path, logical_name, kind)
        entry = self._entry(source_path)
        if self._dev_origin:
            return f"{self._dev_origin}/{entry}"
        built = self._built().get(entry)
        if built is None:
            msg = (
                f"The Vite manifest does not contain {entry}, so the build is stale. "
                "Run `npm run build` again."
            )
            raise ViteBuildError(msg)
        return str(staticfiles_storage.url(f"{self._dist}/{built['file']}"))

    def _entry(self, source_path: Path) -> str:
        """Return the path Vite knows the file by, relative to its root when inside."""
        if self._vite_root:
            try:
                return str(source_path.relative_to(Path(self._vite_root)))
            except ValueError:
                pass
        return source_path.name

    def _built(self) -> dict[str, Any]:
        """Return the manifest, read once, refusing a deployment without a build."""
        if self._manifest is None:
            path = Path(self._manifest_path)
            if not self._manifest_path or not path.exists():
                where = f"is missing at {path}" if self._manifest_path else "is not set"
                msg = (
                    "There is no Vite manifest and no dev server. "
                    f"The manifest {where} and DEV_ORIGIN is empty. "
                    "Run `npm install && npm run build`, or start `npm run dev` "
                    "and point DEV_ORIGIN at it."
                )
                raise ViteBuildError(msg)
            self._manifest = json.loads(path.read_text())
        return self._manifest


def dev_origin() -> str:
    """Return the `DEV_ORIGIN` the configured static backends load Vite assets from."""
    for backend in next_framework_settings.ASSET_BACKENDS:
        origin = (backend.get("OPTIONS") or {}).get("DEV_ORIGIN", "")
        if origin:
            return str(origin)
    return ""


def prepend_dev_client(
    collector: AssetCollector, origin: str, kind: str, *before: CollectedAsset
) -> None:
    """Put `before` and the Vite HMR client ahead of the scripts of a `kind` page.

    Prepended assets keep the order they are added in, so `before` lands first.
    """
    scripts = collector.assets_in_slot("scripts")
    if not origin or not any(asset.kind == kind for asset in scripts):
        return
    client = CollectedAsset(url=f"{origin}/@vite/client", kind="module")
    for asset in (*before, client):
        collector.add(asset, prepend=True)
