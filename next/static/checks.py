"""System checks for the static subsystem."""

from __future__ import annotations

import inspect
from typing import TYPE_CHECKING, Any, Final

from django.conf import settings
from django.contrib.staticfiles import finders
from django.contrib.staticfiles.finders import AppDirectoriesFinder
from django.contrib.staticfiles.storage import staticfiles_storage
from django.core.checks import CheckMessage, Tags

from next.checks import NEXT, CheckCode, register
from next.checks.common import get_route_manager, import_backend_class
from next.components.sources import iter_serialized_component_context_keys
from next.conf import import_class_cached, next_framework_settings
from next.discovery import get_page_root_keys_for_watch
from next.pages.checks.layouts import iter_layout_ancestry
from next.pages.checks.responses import private_pages_warning
from next.pages.scan import iter_serialized_page_context_keys

from .assets import default_kinds
from .backends import DEFAULT_STATIC_BACKEND, StaticBackend, StaticFilesBackend
from .codes import (
    E_STATIC_ASSET_RENDERER_SIGNATURE,
    E_STATIC_BACKEND_DUPLICATE,
    E_STATIC_BACKEND_ENTRY_NOT_DICT,
    E_STATIC_BACKEND_IMPORT_FAILED,
    E_STATIC_BACKEND_NOT_SUBCLASS,
    E_STATIC_BACKEND_PATH_NOT_STRING,
    E_STATIC_COLOCATED_NAME_COLLISION,
    E_STATIC_FINDER_EXPOSES_FRAMEWORK,
    E_STATIC_SCRIPT_POLICY_UNKNOWN,
    E_STATIC_TAG_TEMPLATE_UNFORMATTABLE,
    W_STATIC_ASSET_KIND_NOT_INSERTABLE,
    W_STATIC_ASSET_KIND_TAG_MISMATCH,
    W_STATIC_BACKENDS_EMPTY,
    W_STATIC_CONTEXT_KEY_RESERVED,
    W_STATIC_LAYOUT_ASSETS_UNSERVED,
    W_STATIC_NONCE_PLACEHOLDER_MISSING,
    W_STATIC_NONCE_PRIVATE_PAGES,
    W_STATIC_PAGE_ROOT_NO_KEY,
    W_STATIC_RUNTIME_BUNDLE_UNDEPLOYED,
    W_STATIC_SERIALIZER_IMPORT_FAILED,
    W_STATIC_SERIALIZER_NOT_CLASS,
    W_STATIC_SERIALIZER_NOT_STRING,
    W_STATIC_SERIALIZER_PROTOCOL,
    W_STATIC_SERIALIZER_UNINSTANTIABLE,
    W_STATIC_TAG_TEMPLATE_NO_URL,
)
from .discovery import PathResolver, default_stems, find_role_files
from .finders import NextAppDirectoriesFinder, scan_page_tree_assets
from .nonce import nonce_active
from .runtime import (
    CHUNK_FIELDS,
    CHUNK_STATIC_PATHS,
    CHUNK_TEMPLATE,
    DEV_CHUNK_KEY,
    INIT_FIELDS,
    NEXT_JS_STATIC_PATH,
    RESERVED_PAYLOAD_KEYS,
    TAG_FIELDS,
    TEMPLATE_ERRORS,
    NextScriptBuilder,
    ScriptInjectionPolicy,
    dry_run_template,
    payload_in_script,
)
from .serializers import JsContextSerializer


if TYPE_CHECKING:
    from collections.abc import Callable, Iterable
    from pathlib import Path


def _validate_tag_template(
    tag_name: str, value: object, backend_index: int
) -> CheckMessage | None:
    if not isinstance(value, str):
        return None
    if "{url}" not in value:
        return W_STATIC_TAG_TEMPLATE_NO_URL.emit(
            (
                f"OPTIONS[{tag_name!r}] in STATIC_BACKENDS[{backend_index}] "
                "does not contain the '{url}' placeholder. Rendered tags will "
                "not include the asset URL."
            ),
            obj=settings,
        )
    return None


def _check_single_backend(
    config: object, index: int, seen: set[str]
) -> Iterable[CheckMessage]:
    messages: list[CheckMessage] = []
    if not isinstance(config, dict):
        messages.append(
            E_STATIC_BACKEND_ENTRY_NOT_DICT.emit(
                f"STATIC_BACKENDS[{index}] must be a dict, got "
                f"{type(config).__name__!r}.",
                obj=settings,
            )
        )
        return messages
    backend_path = config.get("BACKEND", DEFAULT_STATIC_BACKEND)
    if not isinstance(backend_path, str):
        messages.append(
            E_STATIC_BACKEND_PATH_NOT_STRING.emit(
                f"STATIC_BACKENDS[{index}]['BACKEND'] must be a dotted "
                f"string, got {type(backend_path).__name__!r}.",
                obj=settings,
            )
        )
        return messages
    if backend_path in seen:
        messages.append(
            E_STATIC_BACKEND_DUPLICATE.emit(
                f"STATIC_BACKENDS has duplicate BACKEND entry {backend_path!r}.",
                obj=settings,
            )
        )
        return messages
    seen.add(backend_path)
    try:
        backend_class = import_class_cached(backend_path)
    except ImportError as e:
        messages.append(
            E_STATIC_BACKEND_IMPORT_FAILED.emit(
                f"Cannot import static backend {backend_path!r}: {e}", obj=settings
            )
        )
        return messages
    if not isinstance(backend_class, type) or not issubclass(
        backend_class, StaticBackend
    ):
        messages.append(
            E_STATIC_BACKEND_NOT_SUBCLASS.emit(
                f"Static backend {backend_path!r} is not a StaticBackend subclass.",
                obj=settings,
            )
        )
        return messages
    options: Any = config.get("OPTIONS") or {}
    if isinstance(options, dict):
        for tag_name in ("css_tag", "js_tag", "module_tag"):
            if tag_name not in options:
                continue
            message = _validate_tag_template(tag_name, options[tag_name], index)
            if message is not None:
                messages.append(message)
    return messages


@register(NEXT)
def check_static_backends(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Validate the structure of `NEXT_FRAMEWORK['STATIC_BACKENDS']`."""
    messages: list[CheckMessage] = []
    configs = next_framework_settings.STATIC_BACKENDS
    if len(configs) == 0:
        messages.append(
            W_STATIC_BACKENDS_EMPTY.emit(
                "NEXT_FRAMEWORK['STATIC_BACKENDS'] is empty. The "
                f"framework falls back to {DEFAULT_STATIC_BACKEND}.",
                obj=settings,
            )
        )
        return messages

    seen: set[str] = set()
    for index, config in enumerate(configs):
        messages.extend(_check_single_backend(config, index, seen))
    return messages


@register(NEXT)
def check_asset_kinds_are_loadable(
    *args: object, **kwargs: object
) -> list[CheckMessage]:
    """Warn about a registered kind the partial runtime cannot insert."""
    return [
        W_STATIC_ASSET_KIND_NOT_INSERTABLE.emit(
            f"Asset kind {kind!r} is registered with renderer "
            f"{default_kinds.renderer(kind)!r}, which carries no client "
            "insertion verb. Assets of this kind reach the browser only on a "
            "full page render, never through a patch envelope. Register the "
            "kind with render_link_tag, render_script_tag, or render_module_tag.",
            obj=settings,
        )
        for kind in default_kinds.kinds()
        if default_kinds.load(kind) is None
    ]


_RENDER_KEYWORDS: Final = frozenset({"request", "nonce"})
_NAMED: Final = frozenset(
    {inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY}
)


def _rendering_backend() -> tuple[str, type[StaticBackend]]:
    """Return the backend every render takes its tags from, the first one that loads."""
    configs = next_framework_settings.STATIC_BACKENDS
    for config in configs:
        if not isinstance(config, dict):
            continue
        path = config.get("BACKEND", DEFAULT_STATIC_BACKEND)
        if not isinstance(path, str):
            continue
        try:
            backend = import_class_cached(path)
        except ImportError:
            continue
        if isinstance(backend, type) and issubclass(backend, StaticBackend):
            return path, backend
    return DEFAULT_STATIC_BACKEND, StaticFilesBackend


def _missing_render_keywords(method: Callable[..., object]) -> frozenset[str]:
    """Return the render keywords a renderer cannot accept, empty when it takes both.

    Every render passes `request`, and one whose request carries a nonce passes `nonce`.
    """
    try:
        parameters = inspect.signature(method).parameters.values()
    except (TypeError, ValueError):
        return frozenset()
    if any(param.kind is inspect.Parameter.VAR_KEYWORD for param in parameters):
        return frozenset()
    named = {param.name for param in parameters if param.kind in _NAMED}
    return _RENDER_KEYWORDS - named


def _renderer_problem(backend: type[StaticBackend], name: str) -> str | None:
    """Return why renderer `name` fails a render, `None` when no render fails."""
    method = getattr(backend, name, None)
    if not callable(method):
        return (
            f"has no {name} method, so every page holding such an asset fails to render"
        )
    missing = _missing_render_keywords(method)
    if "request" in missing:
        return (
            f"defines {name} without the request keyword, so every page holding "
            "such an asset fails to render"
        )
    if missing:
        return (
            f"defines {name} without the nonce keyword, so a page holding such an "
            "asset fails to render whenever its request carries a CSP nonce"
        )
    return None


@register(NEXT)
def check_asset_renderers(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Report a kind whose renderer the backend cannot call (`next.static.E009`)."""
    path, backend = _rendering_backend()
    return [
        E_STATIC_ASSET_RENDERER_SIGNATURE.emit(
            f"Asset kind {kind!r} renders through {path}, which {problem}.",
            hint=(
                "Define the renderer as (self, url, *, request=None, nonce=None) and "
                "give the tag it returns a nonce attribute whenever nonce is set."
            ),
            obj=settings,
        )
        for kind in default_kinds.kinds()
        if (problem := _renderer_problem(backend, default_kinds.renderer(kind)))
    ]


def _loses_inline_bodies(kind: str) -> bool:
    """Return True when a kind's URL form has a verb but its inline bodies do not."""
    if default_kinds.inline_tag(kind) is None:
        return False
    return (
        default_kinds.load(kind) is not None
        and default_kinds.load(kind, inline=True) is None
    )


@register(NEXT)
def check_inline_asset_bodies_are_loadable(
    *args: object, **kwargs: object
) -> list[CheckMessage]:
    """Warn about a kind whose inline bodies the partial runtime cannot insert."""
    return [
        W_STATIC_ASSET_KIND_TAG_MISMATCH.emit(
            f"Asset kind {kind!r} is registered with renderer "
            f"{default_kinds.renderer(kind)!r} and inline_tag "
            f"{default_kinds.inline_tag(kind)!r}, which name different elements. "
            "URL-form assets of this kind travel in a patch envelope, but their "
            "inline bodies carry no client insertion verb and reach the browser "
            "only on a full page render. Pair render_link_tag with "
            "inline_tag='style' or render_script_tag with inline_tag='script'.",
            obj=settings,
        )
        for kind in default_kinds.kinds()
        if _loses_inline_bodies(kind)
    ]


def _reserved_key_warning(origin: str, source_path: Path, key: str) -> CheckMessage:
    """Return the `next.static.W005` warning for one reserved-key collision."""
    return W_STATIC_CONTEXT_KEY_RESERVED.emit(
        f"{origin} context key {key!r} in {source_path} is reserved for the "
        f"next.min.js init payload. The framework owns {key} on every render, so "
        "the automatically injected payload drops the registered value before it "
        "reaches window.Next.context and no context patch can update it. "
        "Rename the key.",
        obj=str(source_path),
    )


@register(NEXT)
def check_reserved_js_context_keys(
    *args: object, **kwargs: object
) -> list[CheckMessage]:
    """Warn about a page or component context key the init payload reserves.

    Pages and components feed the same init payload, so both registries are walked.
    """
    sources = (
        ("Page", iter_serialized_page_context_keys()),
        ("Component", iter_serialized_component_context_keys()),
    )
    return [
        _reserved_key_warning(origin, source_path, key)
        for origin, entries in sources
        for source_path, key in entries
        if key in RESERVED_PAYLOAD_KEYS
    ]


def _serializer_warning(message: str, code: CheckCode) -> CheckMessage:
    """Return a JS_CONTEXT_SERIALIZER warning tied to settings as the object."""
    return code.emit(message, obj=settings)


@register(NEXT)
def check_js_context_serializer(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Validate that `JS_CONTEXT_SERIALIZER` resolves to a protocol implementation."""
    message = _js_context_serializer_message()
    return [message] if message is not None else []


def _js_context_serializer_message() -> CheckMessage | None:
    """Return the configuration warning for `JS_CONTEXT_SERIALIZER`, if any."""
    raw_framework = getattr(settings, "NEXT_FRAMEWORK", {}) or {}
    if not isinstance(raw_framework, dict):
        return None
    path = raw_framework.get("JS_CONTEXT_SERIALIZER")
    if path is None or path == "":
        return None
    if not isinstance(path, str):
        return _serializer_warning(
            f"NEXT_FRAMEWORK['JS_CONTEXT_SERIALIZER'] must be a dotted path "
            f"string, got {type(path).__name__!r}.",
            W_STATIC_SERIALIZER_NOT_STRING,
        )
    return _js_context_serializer_instance_message(path)


def _js_context_serializer_instance_message(path: str) -> CheckMessage | None:
    """Import and instantiate the configured serializer, reporting any failure."""
    try:
        cls: Any = import_class_cached(path)
    except ImportError as e:
        return _serializer_warning(
            f"Cannot import JS_CONTEXT_SERIALIZER {path!r}: {e}",
            W_STATIC_SERIALIZER_IMPORT_FAILED,
        )
    if not isinstance(cls, type):
        return _serializer_warning(
            f"JS_CONTEXT_SERIALIZER {path!r} is not a class.",
            W_STATIC_SERIALIZER_NOT_CLASS,
        )
    try:
        instance = cls()
    except (TypeError, ImportError) as e:
        return _serializer_warning(
            f"JS_CONTEXT_SERIALIZER {path!r} cannot be instantiated: {e}",
            W_STATIC_SERIALIZER_UNINSTANTIABLE,
        )
    if not isinstance(instance, JsContextSerializer):
        return _serializer_warning(
            f"JS_CONTEXT_SERIALIZER {path!r} does not implement the "
            "JsContextSerializer protocol (needs a `dumps(value) -> str` method).",
            W_STATIC_SERIALIZER_PROTOCOL,
        )
    return None


def _publishes_framework_package(path: object) -> bool:
    """Return whether a finder walks app static dirs without skipping this package."""
    if not isinstance(path, str):
        return False
    try:
        finder_class = import_backend_class(path)
    except ImportError:
        return False
    return (
        isinstance(finder_class, type)
        and issubclass(finder_class, AppDirectoriesFinder)
        and not issubclass(finder_class, NextAppDirectoriesFinder)
    )


@register(NEXT)
def check_app_directories_finder(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Refuse an app-directories finder that publishes the framework package."""
    return [
        E_STATIC_FINDER_EXPOSES_FRAMEWORK.emit(
            f"STATICFILES_FINDERS entry {path!r} extends Django's "
            "AppDirectoriesFinder without extending "
            "next.static.NextAppDirectoriesFinder, so it treats next/static as "
            "an app static directory. That directory is the next.static Python "
            "package, so collectstatic would publish the framework's own modules "
            "and their bytecode cache into STATIC_ROOT. Subclass "
            "next.static.NextAppDirectoriesFinder instead.",
            obj=settings,
        )
        for path in getattr(settings, "STATICFILES_FINDERS", [])
        if _publishes_framework_package(path)
    ]


_RUNTIME_TEMPLATES: Final = (
    "preload_template",
    "script_tag_template",
    "init_template",
    "chunk_template",
)
_BACKEND_TEMPLATES: Final = ("css_tag", "js_tag", "module_tag")


def _templates() -> Iterable[tuple[str, object]]:
    """Yield every configured tag template with the setting that holds it."""
    options = next_framework_settings.NEXT_JS_OPTIONS
    if isinstance(options, dict):
        for key in _RUNTIME_TEMPLATES:
            yield f"NEXT_JS_OPTIONS[{key!r}]", options.get(key)
    configs = next_framework_settings.STATIC_BACKENDS
    for index, config in enumerate(configs):
        opts = config.get("OPTIONS") if isinstance(config, dict) else None
        if isinstance(opts, dict):
            for key in _BACKEND_TEMPLATES:
                yield f"STATIC_BACKENDS[{index}]['OPTIONS'][{key!r}]", opts.get(key)


@register(NEXT)
def check_nonce_templates(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Warn about a custom tag template with no `{nonce_attr}` (`next.static.W012`)."""
    if not nonce_active():
        return []
    return [
        W_STATIC_NONCE_PLACEHOLDER_MISSING.emit(
            f"{where} holds no {{nonce_attr}} placeholder while a CSP nonce is "
            "active, so the tag it renders is refused by the policy. Add "
            "{nonce_attr} where the attributes go.",
            obj=settings,
        )
        for where, template in _templates()
        if isinstance(template, str) and template and "{nonce_attr}" not in template
    ]


@register(NEXT)
def check_nonce_on_shared_pages(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Warn that an active CSP nonce makes shared pages private (`next.static.W013`)."""
    if not nonce_active():
        return []
    return private_pages_warning(
        "a CSP nonce is active and a nonce belongs to one visitor. Set "
        "NEXT_FRAMEWORK['CSP_NONCE'] to False and allow the scripts by hash or "
        "source, or drop the shared cache.",
        W_STATIC_NONCE_PRIVATE_PAGES,
    )


@register(NEXT)
def check_colocated_name_collisions(
    *args: object, **kwargs: object
) -> list[CheckMessage]:
    """Reject two page-tree assets sharing one static name (`next.static.E010`)."""
    return [
        E_STATIC_COLOCATED_NAME_COLLISION.emit(
            f"{kept} and {lost} are both served as the static name {name}, so "
            "only the first reaches collectstatic and the page.",
            hint="Move or rename one of the two files so each name has one source.",
            obj=settings,
        )
        for name, kept, lost in scan_page_tree_assets().collisions
    ]


@register(NEXT)
def check_page_roots_have_keys(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Warn about a page tree with no static key (`next.static.W014`)."""
    return [
        W_STATIC_PAGE_ROOT_NO_KEY.emit(
            f"The page tree {root} has no static key, so its co-located layout and "
            "template assets are not served.",
            hint=(
                "Keep the tree under BASE_DIR, set BASE_DIR, or give the PageRoot "
                "a key."
            ),
            obj=settings,
        )
        for root, key in get_page_root_keys_for_watch()
        if key is None
    ]


@register(Tags.templates, NEXT)
def check_layout_assets_above_trees(
    *args: object, **kwargs: object
) -> list[CheckMessage]:
    """Warn about assets of a layout above every page tree (`next.static.W015`)."""
    route_manager, _init_errors = get_route_manager()
    if route_manager is None:
        return []
    page_roots = tuple(get_page_root_keys_for_watch())
    resolver = PathResolver(lambda: page_roots)
    warnings: list[CheckMessage] = []
    for layout_file in iter_layout_ancestry(route_manager):
        if resolver.find_page_root(layout_file) is not None:
            continue
        found = find_role_files(
            layout_file.parent, logical_name="", role="layout", stems=default_stems
        )
        if found:
            names = ", ".join(sorted({asset.source_path.name for asset in found}))
            warnings.append(
                W_STATIC_LAYOUT_ASSETS_UNSERVED.emit(
                    f"Layout file {layout_file} sits above every page tree and has "
                    f"co-located assets ({names}). It still wraps the pages under it, "
                    "but its assets are not served. Move the layout into a page tree "
                    "or the assets to a layout inside one.",
                    obj=str(layout_file),
                )
            )
    return warnings


@register(NEXT)
def check_script_policy(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Require `NEXT_JS_OPTIONS["policy"]` to name a policy (`next.static.E007`).

    The builder reads it the way a render does, so the two cannot disagree.
    """
    options = next_framework_settings.NEXT_JS_OPTIONS
    if not isinstance(options, dict):
        return []
    policy = options.get("policy", ScriptInjectionPolicy.AUTO)
    try:
        NextScriptBuilder.from_options("", {"policy": policy})
    except ValueError:
        allowed = ", ".join(repr(member.value) for member in ScriptInjectionPolicy)
        return [
            E_STATIC_SCRIPT_POLICY_UNKNOWN.emit(
                f"NEXT_JS_OPTIONS['policy'] is {policy!r}, which names no injection "
                f"policy, so pages inject the runtime as under 'auto'. Write one of "
                f"{allowed}.",
                obj=settings,
            )
        ]
    return []


def _template_fields(where: str) -> tuple[str, ...]:
    if "init_template" in where:
        return INIT_FIELDS
    if "chunk_template" in where:
        return CHUNK_FIELDS
    return TAG_FIELDS


@register(NEXT)
def check_tag_templates_format(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Require custom tag templates to format with their fields (`next.static.E008`)."""
    errors: list[CheckMessage] = []
    for where, template in _templates():
        if not isinstance(template, str) or not template:
            continue
        fields = _template_fields(where)
        try:
            dry_run_template(template, fields)
        except TEMPLATE_ERRORS as exc:
            listed = ", ".join(f"{{{name}}}" for name in fields)
            errors.append(
                E_STATIC_TAG_TEMPLATE_UNFORMATTABLE.emit(
                    f"{where} is {template!r}, which does not format with {listed} "
                    f"({type(exc).__name__}: {exc}), so the default tag renders "
                    "instead.",
                    hint="Double every literal brace as {{ or }} and name no other "
                    "field.",
                    obj=settings,
                )
            )
            continue
        if where == CHUNK_TEMPLATE and not payload_in_script(template):
            errors.append(
                E_STATIC_TAG_TEMPLATE_UNFORMATTABLE.emit(
                    f"{where} is {template!r}, which puts {{payload}} outside the "
                    "text of a <script> element, where its escaping does not hold, so "
                    "the default chunk renders instead.",
                    hint="Place {payload} in the text of the script element alone.",
                    obj=settings,
                )
            )
    return errors


_DEPLOYED_BUNDLES: Final = (
    NEXT_JS_STATIC_PATH,
    *dict.fromkeys(
        path for key, path in CHUNK_STATIC_PATHS.items() if key != DEV_CHUNK_KEY
    ),
)
"""The runtime bundles a production page may load, the dev chunk left out."""


_UNBUILT_HINT: Final = (
    "Build the client runtime (npm run build:next in a source checkout) and run "
    "manage.py collectstatic."
)
_UNCOLLECTED_HINT: Final = (
    "Run manage.py collectstatic under the production STORAGES, so the storage "
    "holds the bundles the installed runtime ships."
)


def _bundle_problem(path: str) -> tuple[str, str] | None:
    """Return why the storage cannot serve a runtime bundle and the fix, or `None`."""
    if not finders.find(path):
        return (
            "no static files finder answers it, so the client runtime is unbuilt",
            _UNBUILT_HINT,
        )
    try:
        staticfiles_storage.url(path)
    except ValueError:
        return "the static files storage holds no entry for it", _UNCOLLECTED_HINT
    return None


@register(NEXT, deploy=True)
def check_runtime_bundles_deployed(
    *args: object, **kwargs: object
) -> list[CheckMessage]:
    """Warn about a runtime bundle the storage cannot serve (`next.static.W011`)."""
    return [
        W_STATIC_RUNTIME_BUNDLE_UNDEPLOYED.emit(
            f"{path}: {problem[0]}. Pages render without the runtime, or without the "
            "feature the chunk carries.",
            hint=problem[1],
            obj=settings,
        )
        for path in _DEPLOYED_BUNDLES
        if (problem := _bundle_problem(path)) is not None
    ]
