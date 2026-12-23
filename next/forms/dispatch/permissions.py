"""Guard and permission-hook enforcement for the form action dispatch pipeline."""

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, Literal, cast

from django.core.exceptions import BadRequest, PermissionDenied
from django.forms import BaseModelForm
from django.http import Http404, HttpResponse, HttpResponseRedirect
from django.http.response import HttpResponseBase

from next.caches import (
    DEFAULT_CACHE_SIZE,
    ROUTES,
    SETTINGS,
    BoundedCache,
    PageCache,
    memo,
)
from next.discovery import iter_pages_roots_with_components_folder_names
from next.forms.build import resolve_and_call
from next.forms.origin import return_path
from next.forms.signals import form_access_denied
from next.pages import page
from next.pages.access import (
    AccessGate,
    AccessStamp,
    Admitted,
    access_stamp,
    enforce,
    owner_access,
    url_lookup,
)
from next.pages.loaders import PAGE_MODULE, in_page_tree
from next.permissions.access import declared, login_redirect, signed_in
from next.permissions.manager import permission_manager
from next.permissions.markers import OPEN, AccessRule, Requirement, joined
from next.ports import route_access_slot, served_page_slot
from next.urlconfs import current_urlconf

from .responses import refused_origin


if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from typing import Protocol

    from django import forms as django_forms
    from django.db.models import Model
    from django.http import HttpRequest

    from next.forms.backends import ActionGuard, ActionMeta
    from next.forms.base import PermissionOutcome
    from next.forms.origin import OriginMatch
    from next.pages.access import PageRefusal
    from next.permissions.access import Lookup
    from next.permissions.markers import AccessObject
    from next.urlconfs import Urlconf

    from . import DispatchState

    class _ViewPermissionHook(Protocol):
        """Anything exposing a DI-resolved view-level check_permissions classmethod."""

        @classmethod
        def check_permissions(cls) -> "PermissionOutcome": ...

    class _ObjectPermissionHook(Protocol):
        """A bound form exposing a DI-resolved object-level permission method."""

        def has_object_permission(self) -> "PermissionOutcome": ...

    class _PermissionHolder(Protocol):
        """A user Django's auth backends answer `has_perm` for."""

        def has_perm(self, perm: str, obj: "Model | None" = None) -> bool: ...

        def has_perms(self, perms: tuple[str, ...]) -> bool: ...


_NO_PERMISSIONS: tuple[str, ...] = ()

FORM_OBJECT: Final = "form"
"""The object of a guard permission that dispatch asks of the bound form."""

COMPONENT_MODULE: Final = "component.py"

type _Branch = Literal["wizard", "handler", "form"]

type DenialLayer = Literal["page", "view", "object"]
type HookLayer = Literal["view", "object"]
type DenialReason = Literal["raised", "denied", "response"]


def action_branch(meta: "ActionMeta") -> "_Branch | None":
    """Return the branch dispatch takes for an action, `None` when it declares none.

    The guard reads it too, so only the form branch defers its registered permissions.
    """
    if meta.wizard_class is not None:
        return "wizard"
    if meta.form_class is not None:
        return "form"
    if meta.handler is not None:
        return "handler"
    return None


@dataclass(frozen=True, slots=True)
class _GuardRule:
    """The rule of one guard and the permission registry version it was built under."""

    version: int
    rule: AccessRule


_guard_rules: BoundedCache[tuple["ActionGuard", str, bool], _GuardRule] = BoundedCache(
    depends=()
)


def _build_guard_rule(
    guard: "ActionGuard", source: Path, *, on_form: bool
) -> AccessRule:
    """Return the login and the permissions a guard asks, bound to its file.

    On the form branch a permission `add_perm` registered is asked of the bound form.
    """
    registered = tuple(
        perm
        for perm in guard.permissions
        if on_form and permission_manager.is_registered(perm)
    )
    static = (
        tuple(perm for perm in guard.permissions if perm not in registered)
        if registered
        else guard.permissions
    )
    requirements = [Requirement("login", source)]
    if static:
        requirements.append(Requirement("permission", source, static))
    if registered:
        requirements.append(Requirement("permission", source, registered, FORM_OBJECT))
    return AccessRule(tuple(requirements), sources=(source,))


def guard_rule(meta: "ActionMeta") -> AccessRule:
    """Return the rule the `Meta` guard of an action asks, the one dispatch enforces.

    The rule is kept per guard until the permission registry changes.
    """
    guard = meta.guard
    if guard is None:
        return OPEN
    file_path = meta.file_path
    on_form = action_branch(meta) == "form"
    key = (guard, file_path, on_form)
    version = permission_manager.version
    held = _guard_rules.get(key)
    if held is None or held.version != version:
        rule = _build_guard_rule(guard, Path(file_path), on_form=on_form)
        held = _guard_rules[key] = _GuardRule(version, rule)
    return held.rule


def object_permissions(rule: AccessRule) -> tuple[str, ...]:
    """Return the guard permissions dispatch asks of the bound form, in guard order."""
    for requirement in rule.requirements:
        if requirement.obj == FORM_OBJECT:
            return requirement.perms
    return _NO_PERMISSIONS


def _return_page(request: "HttpRequest") -> str:
    """Return the page a login sends an action POST back to, the root without one."""
    return return_path(request) or "/"


def check_login(
    request: "HttpRequest", rule: AccessRule
) -> HttpResponseRedirect | None:
    """Send an anonymous user to log in when the guard rule asks a login.

    It reads no row, so dispatch asks it before any admission that may.
    """
    if any(item.kind == "login" for item in rule.requirements) and not signed_in(
        getattr(request, "user", None)
    ):
        return login_redirect(request, _return_page(request))
    return None


def check_permissions(request: "HttpRequest", rule: AccessRule) -> None:
    """Refuse a user short of a guard permission, a permission on the form aside."""
    user = cast("_PermissionHolder", getattr(request, "user", None))
    for requirement in rule.requirements:
        static = requirement.kind != "login" and requirement.obj is None
        if static and not user.has_perms(requirement.perms):
            raise PermissionDenied


@dataclass(frozen=True, slots=True)
class OwnerRule:
    """The rule an action owes its file, with the broken file of its chain."""

    rule: AccessRule
    broken: Path | None


def owner_rule(file_path: Path) -> OwnerRule | None:
    """Return the rule an action answers to by its file, `None` when nothing owns it.

    A `component.py` adds what it declares, so its actions refuse whom it hides from.
    """
    owner = owner_access(file_path)
    own = declared(file_path) if file_path.name == COMPONENT_MODULE else OPEN
    if not own.requirements:
        return None if owner is None else OwnerRule(owner.rule, owner.broken)
    if owner is None:
        return OwnerRule(own, None)
    return OwnerRule(joined((owner.rule, own)), owner.broken)


def _action_lookup(
    request: "HttpRequest",
    url_kwargs: "Mapping[str, object]",
    dep_cache: dict[str, Any],
) -> "Lookup":
    """Return the row lookup of an action, which finds no component context.

    A POST renders no component, so a permission on its context finds no object.
    """
    rows = url_lookup(request, url_kwargs, dep_cache)

    def lookup(target: "AccessObject") -> object:
        return None if isinstance(target, str) else rows(target)

    return lookup


_ACTION_GATE: Final = AccessGate(_action_lookup, _return_page)


@dataclass(frozen=True, slots=True)
class _Owner:
    """What one action file answers to, read once while no declaration changes.

    `page` is the `page.py` of its directory, `reach` the directory of pages serving it.
    """

    stamp: AccessStamp | None
    page: Path | None
    own: AccessRule
    reach: Path


_owners: PageCache[str, _Owner] = PageCache(depends=())


def _owner(file_path: str) -> _Owner:
    """Return the page an action file answers to and what a `component.py` adds.

    Past any load, or under watched edits, both are read again.
    """
    held = _owners.get(file_path)
    stamp = access_stamp()
    if held is None or held.stamp is None or held.stamp != stamp:
        source = Path(file_path)
        directory = source.parent
        owner = directory / PAGE_MODULE if in_page_tree(directory) else None
        own = declared(source) if source.name == COMPONENT_MODULE else OPEN
        held = _owners[file_path] = _Owner(stamp, owner, own, _reach(source))
    return held


def _reach(source: Path) -> Path:
    """Return the directory of the pages that may serve the actions of `source`.

    A component reaches every page that sees it, the directory above its folder.
    """
    directory = source.parent
    if source.name == COMPONENT_MODULE and directory.parent.name in {
        name for _root, name in iter_pages_roots_with_components_folder_names()
    }:
        return directory.parent.parent
    return directory


def _below(served_page: Path | None, reach: Path) -> bool:
    """Return whether the serving page sits in the directory `reach` or under it.

    The page walks the tree as served, a symlinked directory included.
    """
    if served_page is None:
        return False
    if served_page.parent.is_relative_to(reach):
        return True
    return served_page.resolve().parent.is_relative_to(reach)


def unowned(meta: "ActionMeta") -> bool:
    """Whether nothing states who may post the action, so dispatch refuses it.

    Outside every page tree only a guard or `public` of the action or component does.
    """
    if meta.declares_access:
        return False
    owner = _owner(meta.file_path)
    return owner.page is None and owner.own.undeclared


@memo(SETTINGS, ROUTES, maxsize=DEFAULT_CACHE_SIZE)
def _answers(owner_page: Path, urlconf: "Urlconf | None") -> bool:
    """Return whether the tree of an action's page answers in `urlconf`."""
    return route_access_slot.get().answers_in(owner_page.parent, urlconf)


def _owner_refusal(
    request: "HttpRequest",
    meta: "ActionMeta",
    origin_match: "OriginMatch",
    served: Path | None,
    dep_cache: dict[str, Any],
) -> HttpResponseBase | None:
    """Return the response the file of an action owes, raising a 403 or a 404.

    A page-scoped action asks the guard steps of its page, a public one no default. It
    runs only under a URLconf its page answers in, so no host takes one of another's.
    """
    if unowned(meta):
        raise PermissionDenied
    owner = _owner(meta.file_path)
    own, owner_page = owner.own, owner.page
    paged = meta.scope == "page" and owner_page is not None
    if paged and not _answers(cast("Path", owner_page), current_urlconf()):
        raise PermissionDenied
    kwargs = origin_match.url_kwargs
    public = meta.public
    if owner_page is None or own.requirements:
        denial = enforce(
            own,
            None,
            request,
            kwargs,
            dep_cache,
            undeclared=not public,
            gate=_ACTION_GATE,
        )
        if denial is not None or owner_page is None:
            return denial
    if owner_page == origin_match.page_path:
        return None
    guards = meta.scope == "page" and page.guarded(owner_page)
    if guards and not _below(served, owner.reach):
        raise PermissionDenied
    return _admission(
        owner_page, request, origin_match, dep_cache, guards=guards, lifted=public
    )


def _admission(
    page_path: Path,
    request: "HttpRequest",
    origin_match: "OriginMatch",
    dep_cache: dict[str, Any],
    *,
    guards: bool = True,
    lifted: bool = False,
) -> HttpResponseBase | None:
    """Return the refusal a page answers a visit of the form page with, `None` to admit.

    The rule asks the visit, so its own login would return to the form page instead.
    """
    outcome = page.admits(
        page_path,
        request,
        origin_match.url_kwargs,
        dep_cache,
        visit_url=origin_match.origin,
        guards=guards,
        lifted=lifted,
    )
    if isinstance(outcome, Admitted):
        return None
    page.announce(request, outcome)
    _announce_intercept(request, page_path, origin_match.page_path, outcome)
    answer = outcome.answer
    if isinstance(answer, Exception):
        raise answer
    if outcome.reason == "login":
        return login_redirect(request, _return_page(request))
    return answer


def _origin_refusal(
    served: Path,
    request: "HttpRequest",
    origin_match: "OriginMatch",
    dep_cache: dict[str, Any],
) -> HttpResponseBase | None:
    """Return the refusal of the page serving the origin, a 404 raised as no origin.

    No refusal of an intercept tells that the origin under it answers a 404 itself.
    """
    try:
        denial = _admission(served, request, origin_match, dep_cache)
    except Http404 as error:
        raise refused_origin(request) from error
    except (PermissionDenied, BadRequest) as error:
        if _hides(served, request, origin_match, dep_cache):
            raise refused_origin(request) from error
        raise
    if denial is not None and _hides(served, request, origin_match, dep_cache):
        raise refused_origin(request)
    return denial


def _hides(
    served: Path,
    request: "HttpRequest",
    origin_match: "OriginMatch",
    dep_cache: dict[str, Any],
) -> bool:
    """Whether `served` is an intercept over a page that answers its visitor a 404."""
    origin_page = origin_match.page_path
    if origin_page is None or served == origin_page:
        return False
    outcome = page.admits(
        origin_page,
        request,
        origin_match.url_kwargs,
        dep_cache,
        visit_url=origin_match.origin,
    )
    return not isinstance(outcome, Admitted) and isinstance(outcome.error, Http404)


def _announce_intercept(
    request: "HttpRequest",
    page_path: Path,
    origin_page: Path | None,
    refusal: "PageRefusal",
) -> None:
    """Announce the refusal of `page_path` as an intercept's when it serves the POST.

    A zone GET of the modal announces the same refusal, so a receiver sees both alike.
    """
    if origin_page is None or page_path == origin_page:
        return
    serving = served_page_slot.get()
    if serving.pick(request, origin_page) == page_path:
        serving.refused(request, origin_page, refusal)


def check_tree_access(
    request: "HttpRequest",
    meta: "ActionMeta",
    origin_match: "OriginMatch",
    dep_cache: dict[str, Any],
    *,
    action_name: str,
    sender: type,
) -> HttpResponseBase | None:
    """Ask the page serving a POST, then the file of its action, whether each admits.

    The origin leads, so an owner refusal never tells a hidden page from no page. A
    serving intercept answers for it, and a forged origin lifts no owner rule.
    """
    origin_page = origin_match.page_path
    serving = served_page_slot.get()
    served = None if origin_page is None else serving.pick(request, origin_page)
    denial: HttpResponseBase | None = None
    try:
        if served is not None:
            denial = _origin_refusal(served, request, origin_match, dep_cache)
        if denial is None:
            denial = _owner_refusal(request, meta, origin_match, served, dep_cache)
    except PermissionDenied:
        emit_form_access_denied(
            request, action_name, meta.uid, layer="page", reason="denied", sender=sender
        )
        raise
    return denial


def _normalize_permission(raw: object) -> "HttpResponse | None":
    """Map a permission-hook return to a denial response, or None to allow."""
    if raw is None or raw is True:
        return None
    if raw is False:
        raise PermissionDenied
    if isinstance(raw, HttpResponse):
        return raw
    msg = (
        f"permission hook returned unsupported {type(raw).__name__}, return "
        "None or True to allow, False or raise PermissionDenied to deny, or an "
        "HttpResponse to short-circuit."
    )
    raise TypeError(msg)


def emit_form_access_denied(
    request: "HttpRequest",
    action_name: str,
    uid: str | None,
    *,
    layer: DenialLayer,
    reason: DenialReason,
    sender: type,
) -> None:
    """Send `form_access_denied` when a receiver listens for this sender."""
    if form_access_denied.has_listeners(sender):
        form_access_denied.send(
            sender=sender,
            action_name=action_name,
            uid=uid,
            request=request,
            layer=layer,
            reason=reason,
        )


def _enforce_permission_hook(
    request: "HttpRequest",
    state: "DispatchState",
    *,
    hook: "Callable[..., Any] | None",
    layer: HookLayer,
) -> "HttpResponse | None":
    """Run a DI-resolved permission hook for one layer, recording a denial on `state`.

    A `None` hook means the layer is undeclared, so dispatch continues.
    """
    if hook is None:
        return None
    try:
        raw = resolve_and_call(
            hook, request, state.url_kwargs, deps=(state.dep_cache, state.dep_stack)
        )
    except PermissionDenied:
        state.refuse(layer, "raised")
        raise
    return _resolve_permission_outcome(raw, state, layer=layer)


def _resolve_permission_outcome(
    raw: object, state: "DispatchState", *, layer: HookLayer
) -> "HttpResponse | None":
    """Normalise a hook return, recording a denial on `state`."""
    try:
        denial = _normalize_permission(raw)
    except PermissionDenied:
        state.refuse(layer, "denied")
        raise
    if denial is not None:
        state.refuse(layer, "response")
    return denial


def enforce_view_permissions(
    form_class: type, request: "HttpRequest", state: "DispatchState"
) -> "HttpResponse | None":
    """Run the view-level check_permissions hook, recording a denial on `state`."""
    present = getattr(form_class, "_has_check_permissions", False)
    hook = (
        cast("type[_ViewPermissionHook]", form_class).check_permissions
        if present
        else None
    )
    return _enforce_permission_hook(request, state, hook=hook, layer="view")


def declared_view_permissions(
    meta: "ActionMeta", request: "HttpRequest", state: "DispatchState"
) -> "HttpResponse | None":
    """Run the `check_permissions` of the wizard or the form class the action declares.

    A `form_class` factory may load the row its form edits, so dispatch checks it later.
    """
    declared: object = meta.wizard_class
    if declared is None:
        declared = meta.form_class
    if not isinstance(declared, type):
        return None
    return enforce_view_permissions(declared, request, state)


def _permission_object(form: "django_forms.Form") -> "Model | None":
    """Return the saved instance a model form edits, `None` for anything else."""
    if not isinstance(form, BaseModelForm):
        return None
    instance: Model = form.instance
    return None if instance._state.adding else instance


def enforce_registered_permissions(
    form: "django_forms.Form",
    request: "HttpRequest",
    permissions: tuple[str, ...],
    state: "DispatchState",
) -> None:
    """Check each registered guard permission against the object the form binds.

    A denial raises PermissionDenied, as a `has_object_permission` returning False does.
    """
    if not permissions:
        return
    obj = _permission_object(form)
    user = cast("_PermissionHolder", request.user)
    for perm in permissions:
        if not user.has_perm(perm, obj):
            state.refuse("object", "denied")
            raise PermissionDenied


def enforce_object_permissions(
    form: "django_forms.Form", request: "HttpRequest", state: "DispatchState"
) -> "HttpResponse | None":
    """Run the object-level has_object_permission hook after the form binds."""
    present = getattr(type(form), "_has_object_permission", False)
    hook = (
        cast("_ObjectPermissionHook", form).has_object_permission if present else None
    )
    return _enforce_permission_hook(request, state, hook=hook, layer="object")
