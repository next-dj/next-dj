"""Value objects and kind registry for co-located assets."""

from __future__ import annotations

import posixpath
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, override
from urllib.parse import quote, unquote, urlsplit, urlunsplit

from next.caches import Registry

from .errors import AssetTraversalError


if TYPE_CHECKING:
    from pathlib import Path


# The client insertion verb each built-in renderer stands for.
_RENDERER_LOADS: Final[dict[str, str]] = {
    "render_link_tag": "link",
    "render_script_tag": "script",
    "render_module_tag": "module",
}

# The element the runtime wraps an inline body in per verb, `module` has none.
_LOAD_INLINE_TAGS: Final[dict[str, str]] = {"link": "style", "script": "script"}


_VERSION_QUERY_KEY: Final = "v"


def _with_query_param(url: str, key: str, value: str) -> str:
    """Return `url` carrying exactly one `key` pair, set to `value`."""
    split = urlsplit(url)
    kept = [
        pair
        for pair in split.query.split("&")
        if pair and unquote(pair.partition("=")[0]) != key
    ]
    kept.append(f"{quote(key, safe='')}={quote(value)}")
    return urlunsplit(
        (split.scheme, split.netloc, split.path, "&".join(kept), split.fragment)
    )


def with_version(url: str, version: object) -> str:
    """Return the URL carrying a `v` query parameter naming the given version.

    An opaque URI such as `data:` or `blob:` has no query and is returned unchanged.
    """
    value = "" if version is None else str(version)
    if not value:
        return url
    split = urlsplit(url)
    if split.scheme and not split.netloc:
        return url
    return _with_query_param(url, _VERSION_QUERY_KEY, value)


def static_name(reference: str) -> str | None:
    """Return the staticfiles name a reference holds, or None when it is a ready URL."""
    split = urlsplit(reference)
    if split.scheme or split.netloc or split.query or split.fragment:
        return None
    if not split.path or split.path.startswith("/"):
        return None
    name = posixpath.normpath(split.path)
    if name == ".." or name.startswith("../"):
        raise AssetTraversalError(reference)
    return name


class StaticNamespace:
    """Namespace constants used when building staticfiles URL paths.

    Public URLs have the form `/static/next/<logical_name>.<ext>`.
    """

    NEXT: Final = "next"


@dataclass(frozen=True, slots=True)
class CollectedAsset:
    """Immutable record of one asset, either a `url` or a pre-rendered `inline` body."""

    url: str
    kind: str
    source_path: Path | None = None
    inline: str | None = None


class KindRegistry(Registry):
    """Mutable registry mapping asset kinds to extension, slot, and renderer.

    Ships empty, so built-in kinds use the same public `register` call user code does.
    """

    def __init__(self) -> None:
        """Initialise an empty registry."""
        super().__init__()
        self._extensions: dict[str, str] = {}
        self._slots: dict[str, str] = {}
        self._renderers: dict[str, str] = {}
        self._inline_tags: dict[str, str] = {}
        self._unpatchable: set[str] = set()

    @override
    def clear(self) -> None:
        """Drop every kind."""
        self._extensions.clear()
        self._slots.clear()
        self._renderers.clear()
        self._inline_tags.clear()
        self._unpatchable.clear()

    def register(
        self,
        kind: str,
        *,
        extension: str,
        slot: str,
        renderer: str,
        inline_tag: str | None = None,
        patchable: bool = True,
    ) -> None:
        """Register an asset kind, a repeat with different parameters raises.

        `patchable=False` declares a kind that never travels in a patch envelope.
        """
        if not kind or not kind.isidentifier():
            msg = f"Invalid kind {kind!r}: must be a non-empty identifier"
            raise ValueError(msg)
        if not extension.startswith("."):
            msg = f"Extension {extension!r} must start with '.'"
            raise ValueError(msg)
        if not slot:
            msg = "Slot name must be a non-empty string"
            raise ValueError(msg)
        if not renderer:
            msg = "Renderer method name must be a non-empty string"
            raise ValueError(msg)
        existing = self._extensions.get(kind)
        if existing is not None:
            current = (
                existing,
                self._slots[kind],
                self._renderers[kind],
                self._inline_tags.get(kind),
                kind not in self._unpatchable,
            )
            incoming = (extension, slot, renderer, inline_tag, patchable)
            if current == incoming:
                return
            msg = (
                f"Kind {kind!r} is already registered with "
                f"extension={existing!r}, slot={self._slots[kind]!r}, "
                f"renderer={self._renderers[kind]!r}. Cannot re-register "
                f"with extension={extension!r}, slot={slot!r}, renderer={renderer!r}."
            )
            raise ValueError(msg)
        self._extensions[kind] = extension
        self._slots[kind] = slot
        self._renderers[kind] = renderer
        if inline_tag is not None:
            self._inline_tags[kind] = inline_tag
        if not patchable:
            self._unpatchable.add(kind)
        self.changed()

    def extension(self, kind: str) -> str:
        """Return the file extension registered for the given kind.

        Raises `KeyError` when the kind has not been registered.
        """
        if kind not in self._extensions:
            msg = f"Unsupported asset kind: {kind!r}"
            raise KeyError(msg)
        return self._extensions[kind]

    def slot(self, kind: str) -> str:
        """Return the placeholder slot name registered for the given kind."""
        if kind not in self._slots:
            msg = f"Unsupported asset kind: {kind!r}"
            raise KeyError(msg)
        return self._slots[kind]

    def renderer(self, kind: str) -> str:
        """Return the backend method name registered for the given kind."""
        if kind not in self._renderers:
            msg = f"Unsupported asset kind: {kind!r}"
            raise KeyError(msg)
        return self._renderers[kind]

    def load(self, kind: str, *, inline: bool = False) -> str | None:
        """Return the client insertion verb for the kind, or None when it has none.

        With `inline`, the verb also needs the kind's `inline_tag` to match.
        """
        renderer = self._renderers.get(kind)
        if renderer is None or kind in self._unpatchable:
            return None
        load = _RENDERER_LOADS.get(renderer)
        if load is None or not inline:
            return load
        expected = _LOAD_INLINE_TAGS.get(load)
        if expected is None or expected != self._inline_tags.get(kind):
            return None
        return load

    def patchable(self, kind: str) -> bool:
        """Return False for a kind registered to stay out of every patch envelope."""
        return kind not in self._unpatchable

    def inline_tag(self, kind: str) -> str | None:
        """Return the inline wrapper element for the kind or None.

        Without a wrapper registered the kind's inline bodies render verbatim.
        """
        return self._inline_tags.get(kind)

    def kind_for_extension(self, extension: str) -> str | None:
        """Return the kind registered for the given extension or None."""
        for kind, ext in self._extensions.items():
            if ext == extension:
                return kind
        return None

    def kinds(self) -> tuple[str, ...]:
        """Return all registered kinds in registration order."""
        return tuple(self._extensions)

    def __contains__(self, kind: object) -> bool:
        """Return True when the given value is a registered asset kind."""
        return isinstance(kind, str) and kind in self._extensions


default_kinds: KindRegistry = KindRegistry()
