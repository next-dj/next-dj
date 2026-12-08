"""System checks for the form classes and `@action` handlers a project registers."""

from pathlib import Path

from django.apps import apps
from django.conf import settings
from django.contrib.messages.storage.cookie import CookieStorage
from django.contrib.messages.storage.fallback import FallbackStorage
from django.core.checks import CheckMessage
from django.utils.module_loading import import_string

from next.checks import NEXT, register
from next.forms.base import BaseModelForm, unscoped_lookup
from next.forms.codes import (
    E_FORMS_ACTION_NAME_COLLISION,
    E_FORMS_ACTION_ON_CLASS,
    E_FORMS_ACTION_SCOPE_INVALID,
    E_FORMS_COMPONENT_ACTION_OBJECT_PERMISSION,
    E_FORMS_DECLARATION_WITHOUT_PAGE,
    E_FORMS_INSTANCE_FROM_URL_NOT_MODEL_FORM,
    E_FORMS_INSTANCE_FROM_URL_UNKNOWN_FIELD,
    E_FORMS_INSTANCE_FROM_URL_UNSCOPED,
    E_FORMS_META_SCOPE_INVALID,
    E_FORMS_SHARED_ACTION_COLLISION,
    E_FORMS_TRANSPORT_INVALID,
    W_FORMS_ACTION_ACCESS_UNDECLARED,
    W_FORMS_EMPTY_BRANCH,
    W_FORMS_OUTSIDE_ACTION_UNGUARDED,
    W_FORMS_OUTSIDE_BASE_DIR,
    W_FORMS_PERMISSION_WITHOUT_AUTH,
    W_FORMS_SUCCESS_MESSAGE_WITHOUT_MESSAGES,
    W_FORMS_TUNNELED_COOKIE_MESSAGES,
)
from next.forms.dispatch.permissions import COMPONENT_MODULE, owner_rule
from next.pages.checks.access import access_in_use, load_declarations, tree_pages
from next.pages.checks.branches import EmptyBranch, empty_branches
from next.pages.checks.modules import declares_without_page, load_page
from next.pages.loaders import PAGE_MODULE
from next.permissions.access import auth_installed, declared, login_by_default
from next.utils import middleware_listed

from .sources import action_owners, diagnostics, iter_registered_actions


_MESSAGE_MIDDLEWARE = "django.contrib.messages.middleware.MessageMiddleware"


@register(NEXT)
def check_form_action_collisions(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Flag two `@action` calls that share a name but come from different handlers."""
    return [
        E_FORMS_ACTION_NAME_COLLISION.emit(
            f"Form action {name!r} is registered by {len(fps)} different "
            "handlers. Rename one of them or move one to a different scope "
            "to avoid the collision.",
            obj=settings,
        )
        for name, fps in diagnostics().action_collisions.items()
    ]


@register(NEXT)
def check_shared_action_name_collisions(
    *args: object, **kwargs: object
) -> list[CheckMessage]:
    """Error when one shared action name is declared by two different modules."""
    return [
        E_FORMS_SHARED_ACTION_COLLISION.emit(
            f"Shared form action {name!r} is declared in "
            f"{len(scope_keys)} modules: "
            f"{', '.join(repr(key) for key in sorted(scope_keys))}. "
            "Lookups by bare name resolve to whichever module imported "
            "first. Rename one class or set Meta.scope = 'page' on one "
            "of them.",
            obj=settings,
        )
        for name, scope_keys in diagnostics().shared_name_collisions.items()
    ]


@register(NEXT)
def check_forms_outside_base_dir(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Warn when form classes are declared outside BASE_DIR."""
    return [
        W_FORMS_OUTSIDE_BASE_DIR.emit(
            f"Form class {cls_name!r} declared in {file_path!r} which is outside "
            "BASE_DIR. It won't be registered automatically."
        )
        for cls_name, file_path in diagnostics().outside_base_dir
    ]


@register(NEXT)
def check_invalid_form_meta_scope(
    *args: object, **kwargs: object
) -> list[CheckMessage]:
    """Error when a form class Meta.scope or an @action scope is invalid."""
    class_errors: list[CheckMessage] = [
        E_FORMS_META_SCOPE_INVALID.emit(
            f"Form class {cls_name!r} has Meta.scope = {bad_value!r}. "
            "Valid values are 'page' and 'shared'."
        )
        for cls_name, bad_value in diagnostics().invalid_meta_scope
    ]
    action_errors: list[CheckMessage] = [
        E_FORMS_ACTION_SCOPE_INVALID.emit(
            f"Action {qualname!r} declares scope={bad_value!r}. "
            "Valid values are 'page' and 'shared'."
        )
        for qualname, bad_value in diagnostics().invalid_action_scope
    ]
    return class_errors + action_errors


@register(NEXT)
def check_invalid_action_transport(
    *args: object, **kwargs: object
) -> list[CheckMessage]:
    """Error when an @action transport or a form class Meta.transport is unknown."""
    return [
        E_FORMS_TRANSPORT_INVALID.emit(
            f"{owner} declares transport={bad_value!r}. Valid values are 'http' "
            "and 'any'.",
            hint="The action answers over HTTP alone until the value is fixed.",
        )
        for owner, bad_value in diagnostics().invalid_transport
    ]


@register(NEXT)
def check_action_applied_to_class(
    *args: object, **kwargs: object
) -> list[CheckMessage]:
    """Error when @action decorator was applied to a class."""
    return [
        E_FORMS_ACTION_ON_CLASS.emit(
            f"@action was applied to class {cls_name!r}. "
            "Form classes register automatically through __init_subclass__."
        )
        for cls_name in diagnostics().action_applied_to_class
    ]


@register(NEXT)
def check_instance_from_url_unknown_field(
    *args: object, **kwargs: object
) -> list[CheckMessage]:
    """Error when Meta.instance_from_url references a field absent on the model."""
    return [
        E_FORMS_INSTANCE_FROM_URL_UNKNOWN_FIELD.emit(
            f"Form class {cls_name!r} sets Meta.instance_from_url referencing "
            f"{field!r}, which is not a field on {model_label}."
        )
        for (
            cls_name,
            model_label,
            field,
        ) in diagnostics().instance_from_url_unknown_field
    ]


@register(NEXT)
def check_instance_from_url_on_non_model_form(
    *args: object, **kwargs: object
) -> list[CheckMessage]:
    """Error when Meta.instance_from_url is set on a class that is not a ModelForm."""
    return [
        E_FORMS_INSTANCE_FROM_URL_NOT_MODEL_FORM.emit(
            f"Form class {cls_name!r} sets Meta.instance_from_url but is not a "
            "ModelForm. Subclass next.forms.ModelForm to load instances by URL."
        )
        for cls_name in diagnostics().instance_from_url_on_non_model_form
    ]


def _url_lookups() -> list[type[BaseModelForm]]:
    """Return every registered model form that declares `Meta.instance_from_url`."""
    found: dict[type[BaseModelForm], None] = {}
    for meta in iter_registered_actions():
        form_class = meta.get("form_class")
        if not (isinstance(form_class, type) and issubclass(form_class, BaseModelForm)):
            continue
        if getattr(getattr(form_class, "Meta", None), "instance_from_url", None):
            found[form_class] = None
    return list(found)


@register(NEXT)
def check_instance_from_url_unscoped(
    *args: object, **kwargs: object
) -> list[CheckMessage]:
    """Error when a Meta.instance_from_url row would load without a scope."""
    messages: list[CheckMessage] = []
    for form_class in _url_lookups():
        model = form_class._meta.model
        gap = unscoped_lookup(model)
        if gap is None:
            continue
        messages.append(
            E_FORMS_INSTANCE_FROM_URL_UNSCOPED.emit(
                f"Form class {form_class.__qualname__!r} loads the row its "
                f"Meta.instance_from_url names through {gap}",
                hint=f"Give the default manager of {model._meta.label} a method "
                "visible_to(self, scope) returning the rows the scope may see, or "
                "returning self.all() for a lookup open to every visitor on purpose, "
                "and register the scope in the deps.py of an app with "
                '@current_resolver().dependency("scope").',
                obj=form_class,
            )
        )
    return messages


@register(NEXT)
def check_action_guard_permissions(
    *args: object, **kwargs: object
) -> list[CheckMessage]:
    """Warn when permission_required is declared without django.contrib.auth.

    Only the static `ActionGuard` is inspected, the per-request hooks run user code.
    """
    if auth_installed():
        return []
    return [
        W_FORMS_PERMISSION_WITHOUT_AUTH.emit(
            f"Form action {meta.get('name')!r} declares permission_required "
            "but django.contrib.auth is not in INSTALLED_APPS, so the "
            "permission check cannot resolve users or permissions.",
            obj=settings,
        )
        for meta in iter_registered_actions()
        if (guard := meta.get("guard")) is not None and guard.permissions
    ]


def _open_actions() -> dict[Path, list[str]]:
    """Return the actions of each page tree file that nothing guards, by file.

    An action declared outside every tree is left to `next.forms.W016`.
    """
    found: dict[Path, list[str]] = {}
    for meta in iter_registered_actions():
        if meta.get("guard") is not None or meta.get("public"):
            continue
        source = Path(meta["file_path"])
        owner = owner_rule(source)
        if owner is None or owner.broken is not None:
            continue
        if owner.rule.requirements or owner.rule.public:
            continue
        found.setdefault(source, []).append(meta["name"])
    return found


@register(NEXT)
def check_public_actions(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Warn about an action of a page tree that nothing guards (`next.forms.W018`).

    It waits for the project to declare access, and the default login or a guard counts.
    """
    if login_by_default() or not access_in_use():
        return []
    return [
        W_FORMS_ACTION_ACCESS_UNDECLARED.emit(
            f"{source} declares the actions {', '.join(map(repr, names))}, and no "
            "declaration of its page or of a page.py above it, no Meta guard and "
            "no default login guard them, so anyone may post to them.",
            hint=(
                "Declare page.login_required() or permission_required(), with "
                "inherit=True in a page.py above to guard a whole directory, set "
                "login_required on the action Meta, turn on "
                'NEXT_FRAMEWORK["LOGIN_REQUIRED"], or declare page.public(), or public '
                "on the action itself, if the actions are meant for everyone."
            ),
            obj=str(source),
        )
        for source, names in _open_actions().items()
    ]


def _outside_actions() -> dict[Path, list[str]]:
    """Return the actions declared outside every page tree that nothing guards, by file.

    A `component.py` that declares a requirement owns its actions, so it is not here.
    """
    found: dict[Path, list[str]] = {}
    for meta in iter_registered_actions():
        if meta.get("guard") is not None or meta.get("public"):
            continue
        source = Path(meta["file_path"])
        if owner_rule(source) is not None or declared(source).public:
            continue
        found.setdefault(source, []).append(meta["name"])
    return found


@register(NEXT)
def check_outside_actions(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Warn about an unguarded action outside every page tree (`next.forms.W016`).

    It waits for the project to declare access, like `next.forms.W018` for a tree file.
    """
    if login_by_default() or not access_in_use():
        return []
    return [
        W_FORMS_OUTSIDE_ACTION_UNGUARDED.emit(
            f"{source} declares the actions {', '.join(map(repr, names))} outside "
            "every page tree with no guard, so only the rule of the origin page a "
            "client names guards them.",
            hint=(
                "Set login_required or permission_required on the form Meta or the "
                "@action, or declare the action public, with Meta.public = True or "
                "@action(public=True), if it is meant for everyone."
            ),
            obj=str(source),
        )
        for source, names in _outside_actions().items()
    ]


@register(NEXT)
def check_declarations_without_page(
    *args: object, **kwargs: object
) -> list[CheckMessage]:
    """Flag a bodyless `page.py` whose declaration binds nothing (`next.forms.E022`).

    An action beside the file answers to its rule, so a directory with one passes.
    """
    owners = action_owners()
    return [
        E_FORMS_DECLARATION_WITHOUT_PAGE.emit(
            f"{file_path} has no body, so it serves no page, no action of its "
            "directory answers to it, and it declares access without inherit=True, "
            "which only its own page would. The declaration protects nothing.",
            hint=(
                "Add inherit=True to guard the pages below it, or give the file a "
                "render function, a template attribute, or a template.djx."
            ),
            obj=str(file_path),
        )
        for file_path in sorted(entry.page_path for entry in tree_pages())
        if file_path not in owners
        and declares_without_page(file_path, load_page(file_path))
    ]


def _vain_reach(branch: EmptyBranch) -> str:
    """Return what reaches no page in an empty branch, for the `next.forms.W012` text.

    A file pairing `public()` with a requirement passes no `public()` to its subtree.
    """
    source = branch.source
    if source is None:
        return "it routes nothing"
    if source.name != PAGE_MODULE:
        return f"{source} wraps no page"
    if branch.access.undeclared:
        return f"the inherit_context=True context of {source} reaches no page"
    if branch.context:
        return (
            f"the inherit=True access and the inherit_context=True context of {source} "
            "reach no page"
        )
    effect = "opens" if branch.access.public else "guards"
    return f"the inherit=True access of {source} {effect} no page"


@register(NEXT)
def check_empty_branches(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Warn about a page-tree directory with no page and no action (`next.forms.W012`).

    One warning names the outermost such directory, since one fix there fills it all.
    """
    action_dirs = {owner.parent for owner in action_owners()}
    return [
        W_FORMS_EMPTY_BRANCH.emit(
            f"{branch.directory} holds no page and no action, so "
            f"{_vain_reach(branch)}.",
            hint=(
                "Add a page.py with a render function or a template attribute, or a "
                "template.djx, in this directory or below it. Otherwise delete the "
                "directory, or move what it holds over the pages it is meant for."
            ),
            obj=str(branch.directory),
        )
        for branch in empty_branches(action_dirs)
    ]


def _context_objects(source: Path) -> tuple[str, ...]:
    """Return the context names the permissions of a `component.py` are checked on."""
    if source.name != COMPONENT_MODULE:
        return ()
    found = (item.obj for item in declared(source).requirements)
    return tuple(dict.fromkeys(obj for obj in found if isinstance(obj, str)))


@register(NEXT)
def check_component_action_objects(
    *args: object, **kwargs: object
) -> list[CheckMessage]:
    """Flag a component action whose permission names a context (`next.forms.E021`).

    A POST renders no component, so the context is never there and the action refuses.
    """
    load_declarations()
    found: dict[Path, tuple[tuple[str, ...], list[str]]] = {}
    for meta in iter_registered_actions():
        source = Path(meta["file_path"])
        if objects := _context_objects(source):
            found.setdefault(source, (objects, []))[1].append(meta["name"])
    return [
        E_FORMS_COMPONENT_ACTION_OBJECT_PERMISSION.emit(
            f"{source} declares permission_required(obj=) on the context "
            f"{', '.join(map(repr, objects))} and the actions "
            f"{', '.join(map(repr, names))}. An action POST renders no component, "
            "so the context is never there and the actions refuse every user.",
            hint=(
                "Check the object in the form the action binds, through "
                "has_object_permission() or a Meta permission_required on a permission "
                "add_perm() registers, or move the actions to the page.py of the page."
            ),
            obj=str(source),
        )
        for source, (objects, names) in found.items()
    ]


def _declares_success_message(target: object) -> bool:
    """Return True when the class declares a non-empty Meta.success_message."""
    return bool(getattr(getattr(target, "Meta", None), "success_message", ""))


@register(NEXT)
def check_success_message_framework(
    *args: object, **kwargs: object
) -> list[CheckMessage]:
    """Warn when Meta.success_message is declared without the messages framework."""
    has_app = "django.contrib.messages" in settings.INSTALLED_APPS
    has_middleware = middleware_listed(settings.MIDDLEWARE or (), _MESSAGE_MIDDLEWARE)
    if has_app and has_middleware:
        return []
    return [
        W_FORMS_SUCCESS_MESSAGE_WITHOUT_MESSAGES.emit(
            f"Form action {meta.get('name')!r} declares Meta.success_message "
            "but the messages framework is not fully installed. Add "
            "django.contrib.messages to INSTALLED_APPS and MessageMiddleware "
            "to MIDDLEWARE, or the submission will raise MessageFailure.",
            obj=settings,
        )
        for meta in iter_registered_actions()
        if _declares_success_message(meta.get("form_class"))
        or _declares_success_message(meta.get("wizard_class"))
    ]


def _cookie_messages() -> bool:
    """Whether installed messages keep their `MESSAGE_STORAGE` in a cookie."""
    if not apps.is_installed("django.contrib.messages"):
        return False
    try:
        storage = import_string(settings.MESSAGE_STORAGE)
    except ImportError:
        return False
    return isinstance(storage, type) and issubclass(
        storage, CookieStorage | FallbackStorage
    )


@register(NEXT)
def check_tunneled_cookie_messages(
    *args: object, **kwargs: object
) -> list[CheckMessage]:
    """Warn when a socket-capable action flashes messages into a cookie.

    A tunneled reply cannot set a new cookie, so a flashed message refuses it.
    """
    tunneled = [
        meta.get("name")
        for meta in iter_registered_actions()
        if meta.get("transport") == "any"
    ]
    if not tunneled or not _cookie_messages():
        return []
    return [
        W_FORMS_TUNNELED_COOKIE_MESSAGES.emit(
            f"Form actions {', '.join(map(repr, tunneled))} admit transport='any' "
            f"while MESSAGE_STORAGE {settings.MESSAGE_STORAGE!r} keeps messages in a "
            "cookie, so a message flashed over the WebSocket tunnel refuses the "
            "reply with http_only after the action ran.",
            hint=(
                "Set MESSAGE_STORAGE to "
                "'django.contrib.messages.storage.session.SessionStorage'."
            ),
            obj=settings,
        )
    ]


__all__ = [
    "check_action_applied_to_class",
    "check_action_guard_permissions",
    "check_component_action_objects",
    "check_declarations_without_page",
    "check_empty_branches",
    "check_form_action_collisions",
    "check_forms_outside_base_dir",
    "check_instance_from_url_on_non_model_form",
    "check_instance_from_url_unknown_field",
    "check_instance_from_url_unscoped",
    "check_invalid_form_meta_scope",
    "check_outside_actions",
    "check_public_actions",
    "check_shared_action_name_collisions",
    "check_success_message_framework",
    "check_tunneled_cookie_messages",
]
