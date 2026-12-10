"""System checks for what a routed `page.py` module declares."""

from __future__ import annotations

from typing import TYPE_CHECKING, NamedTuple

from django.conf import settings
from django.core.checks import CheckMessage, Tags

from next.checks import NEXT, register
from next.checks.common import WALK_HINT, async_callable_error, async_refusal
from next.discovery import (
    first_visit,
    get_page_roots,
    get_route_manager,
    page_tree_skip_names,
)
from next.pages.checks.access import declares_for_itself, passes_down
from next.pages.codes import (
    E_PAGE_ASYNC_CALLABLE,
    E_PAGE_BODY_SOURCE_MISSING,
    E_PAGE_FUNCTIONS_WALK_FAILED,
    E_PAGE_MODULE_IMPORT_FAILED,
    E_PAGE_RENDER_NOT_CALLABLE,
    W_PAGE_BODY_SOURCES_CONFLICT,
)
from next.pages.loaders import build_registered_loaders, load_page_module, serves
from next.pages.scan import iter_existing_scanned_pages
from next.permissions.access import declared
from next.ports import action_owners_slot
from next.utils import walk_page_tree


if TYPE_CHECKING:
    import types
    from collections.abc import Collection
    from pathlib import Path


# A page declares a body-source conflict only when two or more sources claim it.
_MIN_CONFLICTING_BODY_SOURCES = 2


class LoadedPage(NamedTuple):
    """One load of a `page.py` and whether it routes, read once for every body check."""

    module: types.ModuleType | None
    routed: bool

    @property
    def bodyless(self) -> bool:
        """Whether the module imported and gives the page no body."""
        return self.module is not None and not self.routed


def load_page(file_path: Path) -> LoadedPage:
    """Load a `page.py` once and tell whether it routes a URL of its own."""
    module, error = load_page_module(file_path)
    return LoadedPage(module, serves(file_path, module, error))


def serves_nothing(file_path: Path, loaded: LoadedPage) -> bool:
    """Return whether an imported `page.py` has no body and declares and passes nothing.

    Its directory's action still answers to it, so `next.pages.E005` weighs that apart.
    """
    return (
        loaded.bodyless
        and getattr(loaded.module, "render", None) is None
        and declared(file_path).undeclared
        and not passes_down(file_path)
    )


def render_broken(loaded: LoadedPage) -> bool:
    """Return whether a `page.py` sets a non-callable `render` (`next.pages.E006`)."""
    render = getattr(loaded.module, "render", None)
    return render is not None and not callable(render)


def declares_without_page(file_path: Path, loaded: LoadedPage) -> bool:
    """Return whether a `page.py` with no body declares something without inherit."""
    return loaded.bodyless and declares_for_itself(file_path)


def faulty(file_path: Path, loaded: LoadedPage) -> bool:
    """Return whether `next.pages.E005`, `next.pages.E006` or `next.forms.E022` hit it.

    Actions are left out, as they clear `next.pages.E005` and `next.forms.E022`.
    """
    return (
        serves_nothing(file_path, loaded)
        or render_broken(loaded)
        or declares_without_page(file_path, loaded)
    )


@register(NEXT)
def check_page_functions(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Validate each page module for `render` or `template`. Warn when empty."""
    errors: list[CheckMessage] = []
    warnings: list[CheckMessage] = []

    route_manager, _init_errors = get_route_manager()
    if route_manager is None:
        return []

    # One `page.py` reached through several page trees is one page.
    seen: set[Path] = set()
    owners = action_owners_slot.get().page_files()
    for router in route_manager.backends:
        skip_dir_names = page_tree_skip_names(router)
        try:
            for root in get_page_roots(router):
                root_errors, root_warnings = _check_page_functions_in_directory(
                    root.path, root.label, seen, skip_dir_names, owners
                )
                errors.extend(root_errors)
                warnings.extend(root_warnings)
        except (AttributeError, OSError) as e:
            errors.append(
                E_PAGE_FUNCTIONS_WALK_FAILED.emit(
                    f"{type(router).__name__} page trees could not be walked to "
                    f"check page.py functions: {e}",
                    hint=WALK_HINT,
                    obj=settings,
                )
            )

    return errors + warnings


def _check_page_functions_in_directory(
    pages_path: Path,
    context: str,
    seen: set[Path],
    skip_dir_names: frozenset[str],
    owners: Collection[Path],
) -> tuple[list[CheckMessage], list[CheckMessage]]:
    """Check `page.py` files for render/template rules, skipping files in `seen`.

    A `page.py` under a directory the router skips serves no URL, so the walk skips it.
    """
    errors: list[CheckMessage] = []
    warnings: list[CheckMessage] = []

    if not pages_path.exists():
        return errors, warnings

    for _url_path, page_file in walk_page_tree(pages_path, skip_dir_names):
        # A virtual page has a path that never existed, its template.djx is its body.
        if not page_file.exists() or not first_visit(page_file, seen):
            continue
        loaded = load_page(page_file)
        if loaded.module is None:
            # A broken import is reported once by `next.pages.E007`, so checks skip it.
            continue
        if serves_nothing(page_file, loaded) and page_file not in owners:
            errors.append(
                E_PAGE_BODY_SOURCE_MISSING.emit(
                    f"{context} pages: {page_file.relative_to(pages_path)} "
                    "has no body source, passes nothing to the pages below, and no "
                    "action of its directory answers to it. Add a render function, a "
                    "template attribute, or a template a loader finds, like "
                    "template.djx.",
                    hint=(
                        "A layout.djx wraps the body of a page and is none itself. "
                        "A page.py needs no body source when it passes its access "
                        "with inherit=True or its context with inherit_context=True "
                        "to the pages below, or when its directory declares an action."
                    ),
                    obj=settings,
                )
            )
        elif render_broken(loaded):
            errors.append(
                E_PAGE_RENDER_NOT_CALLABLE.emit(
                    f"{context} pages: {page_file.relative_to(pages_path)} "
                    f"render attribute is not callable.",
                    obj=settings,
                )
            )
        elif shadow := _check_body_source_conflicts(page_file, loaded.module):
            warnings.append(shadow)

    return errors, warnings


def _active_body_sources(page_file: Path, module: types.ModuleType) -> list[str]:
    """Return the body sources declared on `page_file` in priority order."""
    sources: list[str] = []
    if callable(getattr(module, "render", None)):
        sources.append("render()")
    if isinstance(getattr(module, "template", None), str):
        sources.append("template")
    sources.extend(
        loader.source_name
        for loader in build_registered_loaders()
        if loader.can_load(page_file) and loader.source_name
    )
    return sources


def _check_body_source_conflicts(
    page_file: Path, module: types.ModuleType
) -> CheckMessage | None:
    """Warn (`next.pages.W003`) when `page_file` declares more than one body source."""
    sources = _active_body_sources(page_file, module)
    if len(sources) < _MIN_CONFLICTING_BODY_SOURCES:
        return None
    winner = sources[0]
    shadowed = ", ".join(sources[1:])
    return W_PAGE_BODY_SOURCES_CONFLICT.emit(
        f"{page_file} declares multiple body sources: {', '.join(sources)}. "
        f"{winner} takes priority and {shadowed} will not be used. "
        "Priority order: render() > template > registered TEMPLATE_LOADERS.",
        obj=str(page_file),
    )


def _page_import_error_message(page_path: Path, error: BaseException | None) -> str:
    """Compose the `next.pages.E007` text, naming the recorded failure when known."""
    if error is None:
        return (
            f"{page_path.name} at {page_path} could not be imported. Fix the syntax "
            "or import error so the framework stops skipping the module silently."
        )
    cause = error.__cause__
    return (
        f"{page_path.name} at {page_path} failed to import "
        f"({type(cause).__name__}: {cause}). A raising import in the module "
        "body counts the same as a syntax error. Fix it so the framework "
        "stops skipping the module silently."
    )


@register(Tags.templates, NEXT)
def check_page_module_imports(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Report each `page.py` that raises while importing (`next.pages.E007`).

    An async callable refused at import reports as `next.pages.E049`, which names it.
    """
    route_manager, _init_errors = get_route_manager()
    if route_manager is None:
        return []
    errors: list[CheckMessage] = []
    for path in iter_existing_scanned_pages(route_manager, set()):
        module, error = load_page_module(path)
        if module is not None:
            continue
        refusal = async_refusal(error)
        if refusal is not None:
            errors.append(async_callable_error(E_PAGE_ASYNC_CALLABLE, path, refusal))
        else:
            message = _page_import_error_message(path, error)
            errors.append(E_PAGE_MODULE_IMPORT_FAILED.emit(message, obj=str(path)))
    return errors


__all__ = [
    "LoadedPage",
    "check_page_functions",
    "check_page_module_imports",
    "declares_without_page",
    "faulty",
    "load_page",
]
