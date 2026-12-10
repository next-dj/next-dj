"""Check codes of the assets area."""

from typing import Final

from next.checks import CheckCode


E_ASSET_BACKEND_IMPORT_FAILED: Final = CheckCode("next.assets.E001")
"""An asset backend dotted path fails to import."""

E_ASSET_BACKEND_ENTRY_NOT_DICT: Final = CheckCode("next.assets.E002")
"""An `ASSET_BACKENDS` entry is not a dict.

A class outside the `AssetBackend` family is `next.assets.E006`.
"""

E_ASSET_BACKEND_DUPLICATE: Final = CheckCode("next.assets.E003")
"""`ASSET_BACKENDS` contains a duplicate `BACKEND` entry."""

E_ASSET_BACKEND_PATH_NOT_STRING: Final = CheckCode("next.assets.E005")
"""An `ASSET_BACKENDS` entry holds a `BACKEND` that is not a dotted string."""

E_ASSET_BACKEND_NOT_SUBCLASS: Final = CheckCode("next.assets.E006")
"""An `ASSET_BACKENDS` entry names a class that is no `AssetBackend` subclass."""

E_ASSET_SCRIPT_POLICY_UNKNOWN: Final = CheckCode("next.assets.E007")
"""`NEXT_JS_OPTIONS["policy"]` names no `ScriptInjectionPolicy`.

A render reads it through `NextScriptBuilder.from_options` and injects as `"auto"`.
"""

E_ASSET_TAG_TEMPLATE_UNFORMATTABLE: Final = CheckCode("next.assets.E008")
"""A custom tag template does not format with its fields.

The template is a `preload_template`, `script_tag_template`, `init_template`, or
`chunk_template` in `NEXT_JS_OPTIONS`, or a `css_tag`, `js_tag`, or `module_tag` in a
`ASSET_BACKENDS` entry. It fails to format with its fields, `{url}` or `{payload}` and
`{nonce_attr}`, through a stray brace or another field, and a render uses the default
tag in its place. A `chunk_template` that places `{payload}` outside the text of a
`<script>` element is refused too, since the payload is escaped for script text alone.
"""

E_ASSET_RENDERER_SIGNATURE: Final = CheckCode("next.assets.E009")
"""A registered asset kind renders through a backend method with a wrong signature.

The backend is the first `ASSET_BACKENDS` entry that loads, and its method for the kind
is missing or takes no `request` keyword, so every page holding such an asset fails, or
takes no `nonce` keyword, so such a page fails whenever its request carries a CSP nonce.
"""

E_ASSET_FINDER_MISSING: Final = CheckCode("next.assets.E011")
"""No `STATICFILES_FINDERS` entry is the co-located assets finder.

With `django.contrib.staticfiles` installed, no entry imports to
`next.assets.NextStaticFilesFinder` or a subclass of it, so `collectstatic` copies no
co-located page or component asset and the development server answers 404 for each. The
framework adds no finder itself, and listing this one after Django's two clears it.
"""

E_ASSET_STATIC_NAME_COLLISION: Final = CheckCode("next.assets.E012")
"""Two co-located `layout`, `template` or `component` assets get one static name.

Only the first in sorted path order reaches `collectstatic` and the page. Two trees
sharing a key, two stems of one role in one directory, or one component name in two
global roots or keyless trees produce it. The message names both files, and
:ref:`topics-assets-name-resolution-colocated` shows the renames that clear it.
"""

W_ASSET_BACKENDS_EMPTY: Final = CheckCode("next.assets.W001")
"""`ASSET_BACKENDS` is empty, so the framework uses `StaticFilesBackend`."""

W_ASSET_TAG_TEMPLATE_NO_URL: Final = CheckCode("next.assets.W002")
"""An `OPTIONS` tag template is missing the `{url}` placeholder."""

W_ASSET_SERIALIZER_NOT_STRING: Final = CheckCode("next.assets.W003")
"""`JS_CONTEXT_SERIALIZER` holds a value that is not a dotted-path string.

The failures of a path that is one carry `next.assets.W007` to `next.assets.W010`.
"""

W_ASSET_CONTEXT_KEY_RESERVED: Final = CheckCode("next.assets.W005")
"""A keyed `serialize=True` context uses a name the `next.min.js` init payload reserves.

A page or a component registers it, and the reserved names are `$csrf`, `$dev`,
`$chunks`, `$realtime`, `$scripts`, `$consent`, `$stream`, `$version`, `$protocol`, and
`$router`. The framework owns those names on every render, so the registered value never
reaches `window.Next.context` and no `context` patch updates it. The message names the
declaring `page.py` or `component.py` and asks for a rename. A keyless `serialize=True`
provider spreads its keys only at render time, out of reach of this check.
"""

W_ASSET_KIND_TAG_MISMATCH: Final = CheckCode("next.assets.W006")
"""An asset kind pairs a bundled renderer with a mismatched `inline_tag`.

The `inline_tag` is not the element that renderer's verb builds. The URL form of such a
kind travels in a patch envelope while its inline bodies carry no insertion verb and
reach the browser only on a full page render. Pair `render_link_tag` with
`inline_tag="style"` or `render_script_tag` with `inline_tag="script"`.
"""

W_ASSET_SERIALIZER_IMPORT_FAILED: Final = CheckCode("next.assets.W007")
"""The `JS_CONTEXT_SERIALIZER` dotted path cannot be imported."""

W_ASSET_SERIALIZER_NOT_CLASS: Final = CheckCode("next.assets.W008")
"""The `JS_CONTEXT_SERIALIZER` path imports into something that is no class."""

W_ASSET_SERIALIZER_UNINSTANTIABLE: Final = CheckCode("next.assets.W009")
"""The `JS_CONTEXT_SERIALIZER` class cannot be instantiated with no arguments."""

W_ASSET_SERIALIZER_PROTOCOL: Final = CheckCode("next.assets.W010")
"""The `JS_CONTEXT_SERIALIZER` instance does not implement `JsContextSerializer`.

The protocol needs a `dumps(value) -> str` method.
"""

W_ASSET_RUNTIME_BUNDLE_UNDEPLOYED: Final = CheckCode("next.assets.W011")
"""The client runtime or a lazy chunk is unbuilt or missing from the static storage.

The runtime is `next/next.min.js` and a lazy chunk is any other than the dev one. Either
no static files finder answers it, or the static files storage, a hashing one such as
`ManifestStaticFilesStorage`, holds no entry for it. A page renders without the runtime,
or leaves the chunk out of `$chunks` and logs a warning while its render stays
shareable. The hint follows the cause, a build and Django's `AppDirectoriesFinder` for a
bundle no finder answers, and `manage.py collectstatic` under the production `STORAGES`
for a bundle the storage lacks. The check carries `deploy=True`.
"""

W_ASSET_NONCE_PLACEHOLDER_MISSING: Final = CheckCode("next.assets.W012")
"""A custom tag template holds no `{nonce_attr}` while a CSP nonce is active.

A custom `NEXT_JS_OPTIONS` or backend tag template renders a tag the CSP refuses.
"""

W_ASSET_NONCE_PRIVATE_PAGES: Final = CheckCode("next.assets.W013")
"""A CSP nonce is active while pages declare a `cache` a CDN may hold.

The nonce is active when `CSP_NONCE` is on and a nonce-minting middleware is installed.
A nonce belongs to one visitor, so each of those pages is sent with
`Cache-Control: private`, and the message lists them.
"""

W_ASSET_PAGE_ROOT_NO_KEY: Final = CheckCode("next.assets.W014")
"""A page tree has no static key, so its co-located assets are not served.

The co-located `layout` and `template` assets are the ones affected. The tree is a
`DIRS` root outside `BASE_DIR`, any `DIRS` root while `BASE_DIR` is unset, or a
`PageRoot` of a third-party router that gives no `key`. The pages render without their
co-located files. Moving the root under `BASE_DIR`, setting `BASE_DIR`, or giving the
`PageRoot` a `key` clears it, see :ref:`topics-assets-name-resolution-colocated`.
"""

W_ASSET_LAYOUT_ASSETS_UNSERVED: Final = CheckCode("next.assets.W015")
"""A `layout.djx` above every page tree has co-located assets.

The layout wraps a scanned page and has files such as a `layout.css`, but its files are
not served. A layout that a `{% layout root %}` below it cuts away wraps no page and
draws no warning. The message names the files. Moving the layout into the page tree or
the assets to a layout inside it clears it, see :ref:`topics-layouts`.
"""

W_ASSET_KIND_NOT_INSERTABLE: Final = CheckCode("next.assets.W016")
"""A registered asset kind names a renderer outside the three bundled ones.

The bundled renderers are `render_link_tag`, `render_script_tag`, and
`render_module_tag`, so the kind carries no client insertion verb. Assets of that kind
reach the browser only on a full page render, never through a patch envelope. A kind
registered with `patchable=False` declares exactly that and is not reported.
"""

__all__ = [
    "E_ASSET_BACKEND_DUPLICATE",
    "E_ASSET_BACKEND_ENTRY_NOT_DICT",
    "E_ASSET_BACKEND_IMPORT_FAILED",
    "E_ASSET_BACKEND_NOT_SUBCLASS",
    "E_ASSET_BACKEND_PATH_NOT_STRING",
    "E_ASSET_FINDER_MISSING",
    "E_ASSET_RENDERER_SIGNATURE",
    "E_ASSET_SCRIPT_POLICY_UNKNOWN",
    "E_ASSET_STATIC_NAME_COLLISION",
    "E_ASSET_TAG_TEMPLATE_UNFORMATTABLE",
    "W_ASSET_BACKENDS_EMPTY",
    "W_ASSET_CONTEXT_KEY_RESERVED",
    "W_ASSET_KIND_NOT_INSERTABLE",
    "W_ASSET_KIND_TAG_MISMATCH",
    "W_ASSET_LAYOUT_ASSETS_UNSERVED",
    "W_ASSET_NONCE_PLACEHOLDER_MISSING",
    "W_ASSET_NONCE_PRIVATE_PAGES",
    "W_ASSET_PAGE_ROOT_NO_KEY",
    "W_ASSET_RUNTIME_BUNDLE_UNDEPLOYED",
    "W_ASSET_SERIALIZER_IMPORT_FAILED",
    "W_ASSET_SERIALIZER_NOT_CLASS",
    "W_ASSET_SERIALIZER_NOT_STRING",
    "W_ASSET_SERIALIZER_PROTOCOL",
    "W_ASSET_SERIALIZER_UNINSTANTIABLE",
    "W_ASSET_TAG_TEMPLATE_NO_URL",
]
