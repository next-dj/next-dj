"""Check codes of the static area."""

from typing import Final

from next.checks import CheckCode


E_STATIC_BACKEND_IMPORT_FAILED: Final = CheckCode("next.static.E001")
"""A static backend dotted path fails to import."""

E_STATIC_BACKEND_ENTRY_NOT_DICT: Final = CheckCode("next.static.E002")
"""A `STATIC_BACKENDS` entry is not a dict.

A class outside the `StaticBackend` family is `next.static.E006`.
"""

E_STATIC_BACKEND_DUPLICATE: Final = CheckCode("next.static.E003")
"""`STATIC_BACKENDS` contains a duplicate `BACKEND` entry."""

E_STATIC_FINDER_EXPOSES_FRAMEWORK: Final = CheckCode("next.static.E004")
"""`STATICFILES_FINDERS` lists a custom `AppDirectoriesFinder` subclass.

The subclass does not extend `next.static.NextAppDirectoriesFinder`, and the
configuration is refused rather than reported as a risk. The framework's `next/static`
directory is the `next.static` Python package, so such a finder hands `collectstatic`
the framework's own modules and their bytecode cache to publish into `STATIC_ROOT`.
Django's stock path is substituted automatically, so the check fires only for a project
finder, and subclassing `next.static.NextAppDirectoriesFinder` clears it.
"""

E_STATIC_BACKEND_PATH_NOT_STRING: Final = CheckCode("next.static.E005")
"""A `STATIC_BACKENDS` entry holds a `BACKEND` that is not a dotted string."""

E_STATIC_BACKEND_NOT_SUBCLASS: Final = CheckCode("next.static.E006")
"""A `STATIC_BACKENDS` entry names a class that is no `StaticBackend` subclass."""

E_STATIC_SCRIPT_POLICY_UNKNOWN: Final = CheckCode("next.static.E007")
"""`NEXT_JS_OPTIONS["policy"]` names no `ScriptInjectionPolicy`.

The value is read through `NextScriptBuilder.from_options` as a render reads it, and
pages inject the runtime as under `"auto"`.
"""

E_STATIC_TAG_TEMPLATE_UNFORMATTABLE: Final = CheckCode("next.static.E008")
"""A custom tag template does not format with its fields.

The template is a `preload_template`, `script_tag_template`, `init_template`, or
`chunk_template` in `NEXT_JS_OPTIONS`, or a `css_tag`, `js_tag`, or `module_tag` in a
`STATIC_BACKENDS` entry. It fails to format with its fields, `{url}` or `{payload}` and
`{nonce_attr}`, through a stray brace or another field. The check formats each with
blank values, and a render uses the default tag in its place. A `chunk_template` that
places `{payload}` outside the text of a `<script>` element is refused too, as the
payload is escaped for script text alone.
"""

E_STATIC_ASSET_RENDERER_SIGNATURE: Final = CheckCode("next.static.E009")
"""A registered asset kind renders through a backend method with a wrong signature.

The backend is the first `STATIC_BACKENDS` entry that loads, and its method for the kind
is missing or takes no `request` keyword, so every page holding such an asset fails, or
takes no `nonce` keyword, so such a page fails whenever its request carries a CSP nonce.
"""

E_STATIC_COLOCATED_NAME_COLLISION: Final = CheckCode("next.static.E010")
"""Two co-located `layout` or `template` assets get the same static name.

Only the first, in sorted path order, reaches `collectstatic` and the page. Two trees
that share a key or two stems of one role in one directory produce it, and the message
names both files. Renaming a key or dropping one of the files clears it, see
:ref:`topics-static-name-resolution-colocated`.
"""

W_STATIC_BACKENDS_EMPTY: Final = CheckCode("next.static.W001")
"""`STATIC_BACKENDS` is empty, so the framework uses `StaticFilesBackend`."""

W_STATIC_TAG_TEMPLATE_NO_URL: Final = CheckCode("next.static.W002")
"""An `OPTIONS` tag template is missing the `{url}` placeholder."""

W_STATIC_SERIALIZER_NOT_STRING: Final = CheckCode("next.static.W003")
"""`JS_CONTEXT_SERIALIZER` holds a value that is not a dotted-path string.

The failures of a path that is one carry `next.static.W007` to `next.static.W010`.
"""

W_STATIC_ASSET_KIND_NOT_INSERTABLE: Final = CheckCode("next.static.W004")
"""A registered asset kind names a renderer outside the three bundled ones.

The bundled renderers are `render_link_tag`, `render_script_tag`, and
`render_module_tag`, so the kind carries no client insertion verb. Assets of that kind
reach the browser only on a full page render, never through a patch envelope.
"""

W_STATIC_CONTEXT_KEY_RESERVED: Final = CheckCode("next.static.W005")
"""A keyed `serialize=True` context uses a name the `next.min.js` init payload reserves.

A page or a component registers it, and the reserved names are `$csrf`, `$dev`,
`$chunks`, `$realtime`, `$scripts`, `$consent`, `$stream`, `$version`, `$protocol`, and
`$router`. The framework owns those names on every render, so the registered value never
reaches `window.Next.context` and no `context` patch updates it. The message names the
declaring `page.py` or `component.py` and asks for a rename. A keyless `serialize=True`
provider spreads its keys only at render time, out of reach of this check.
"""

W_STATIC_ASSET_KIND_TAG_MISMATCH: Final = CheckCode("next.static.W006")
"""An asset kind pairs a bundled renderer with a mismatched `inline_tag`.

The `inline_tag` is not the element that renderer's verb builds. The URL form of such a
kind travels in a patch envelope while its inline bodies carry no insertion verb and
reach the browser only on a full page render. Pair `render_link_tag` with
`inline_tag="style"` or `render_script_tag` with `inline_tag="script"`.
"""

W_STATIC_SERIALIZER_IMPORT_FAILED: Final = CheckCode("next.static.W007")
"""The `JS_CONTEXT_SERIALIZER` dotted path cannot be imported."""

W_STATIC_SERIALIZER_NOT_CLASS: Final = CheckCode("next.static.W008")
"""The `JS_CONTEXT_SERIALIZER` path imports into something that is no class."""

W_STATIC_SERIALIZER_UNINSTANTIABLE: Final = CheckCode("next.static.W009")
"""The `JS_CONTEXT_SERIALIZER` class cannot be instantiated with no arguments."""

W_STATIC_SERIALIZER_PROTOCOL: Final = CheckCode("next.static.W010")
"""The `JS_CONTEXT_SERIALIZER` instance does not implement `JsContextSerializer`.

The protocol needs a `dumps(value) -> str` method.
"""

W_STATIC_RUNTIME_BUNDLE_UNDEPLOYED: Final = CheckCode("next.static.W011")
"""The client runtime or a lazy chunk is unbuilt or missing from the static storage.

The runtime is `next/next.min.js` and a lazy chunk is any other than the dev one. Either
no static files finder answers it, or the static files storage, a hashing one such as
`ManifestStaticFilesStorage`, holds no entry for it. A page renders without the runtime,
or leaves the chunk out of `$chunks` and logs a warning while its render stays
shareable. The hint follows the cause, a build of the runtime for a bundle no finder
answers, and `manage.py collectstatic` under the production `STORAGES` for a bundle the
storage lacks. The check carries `deploy=True`.
"""

W_STATIC_NONCE_PLACEHOLDER_MISSING: Final = CheckCode("next.static.W012")
"""A custom tag template holds no `{nonce_attr}` while a CSP nonce is active.

The template is a custom `NEXT_JS_OPTIONS` or backend tag template, and the browser
refuses the tag it renders under the nonce policy.
"""

W_STATIC_NONCE_PRIVATE_PAGES: Final = CheckCode("next.static.W013")
"""A CSP nonce is active while pages declare a `cache` a CDN may hold.

The nonce is active when `CSP_NONCE` is on and a nonce-minting middleware is installed.
A nonce belongs to one visitor, so each of those pages is sent with
`Cache-Control: private`, and the message lists them.
"""

W_STATIC_PAGE_ROOT_NO_KEY: Final = CheckCode("next.static.W014")
"""A page tree has no static key, so its co-located assets are not served.

The co-located `layout` and `template` assets are the ones affected. The tree is a
`DIRS` root outside `BASE_DIR`, any `DIRS` root while `BASE_DIR` is unset, or a
`PageRoot` of a third-party router that gives no `key`. The site keeps running and the
pages render, only their co-located files are missing from the static tree. Moving the
root under `BASE_DIR`, setting `BASE_DIR`, or giving the `PageRoot` a `key` clears it,
see :ref:`topics-static-name-resolution-colocated`.
"""

W_STATIC_LAYOUT_ASSETS_UNSERVED: Final = CheckCode("next.static.W015")
"""A `layout.djx` above every page tree has co-located assets.

The layout wraps a scanned page and has files such as a `layout.css`, but its files are
not served. A layout that a `{% layout root %}` below it cuts away wraps no page and
draws no warning. The message names the files. Moving the layout into the page tree or
the assets to a layout inside it clears it, see :ref:`topics-layouts`.
"""

__all__ = [
    "E_STATIC_ASSET_RENDERER_SIGNATURE",
    "E_STATIC_BACKEND_DUPLICATE",
    "E_STATIC_BACKEND_ENTRY_NOT_DICT",
    "E_STATIC_BACKEND_IMPORT_FAILED",
    "E_STATIC_BACKEND_NOT_SUBCLASS",
    "E_STATIC_BACKEND_PATH_NOT_STRING",
    "E_STATIC_COLOCATED_NAME_COLLISION",
    "E_STATIC_FINDER_EXPOSES_FRAMEWORK",
    "E_STATIC_SCRIPT_POLICY_UNKNOWN",
    "E_STATIC_TAG_TEMPLATE_UNFORMATTABLE",
    "W_STATIC_ASSET_KIND_NOT_INSERTABLE",
    "W_STATIC_ASSET_KIND_TAG_MISMATCH",
    "W_STATIC_BACKENDS_EMPTY",
    "W_STATIC_CONTEXT_KEY_RESERVED",
    "W_STATIC_LAYOUT_ASSETS_UNSERVED",
    "W_STATIC_NONCE_PLACEHOLDER_MISSING",
    "W_STATIC_NONCE_PRIVATE_PAGES",
    "W_STATIC_PAGE_ROOT_NO_KEY",
    "W_STATIC_RUNTIME_BUNDLE_UNDEPLOYED",
    "W_STATIC_SERIALIZER_IMPORT_FAILED",
    "W_STATIC_SERIALIZER_NOT_CLASS",
    "W_STATIC_SERIALIZER_NOT_STRING",
    "W_STATIC_SERIALIZER_PROTOCOL",
    "W_STATIC_SERIALIZER_UNINSTANTIABLE",
    "W_STATIC_TAG_TEMPLATE_NO_URL",
]
