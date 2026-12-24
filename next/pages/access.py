"""The access a `page.py` declares and the rule each page answers to under its tree.

A rule is read once per reload of a file in its chain, so a request reads one memo.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, replace
from operator import methodcaller
from typing import TYPE_CHECKING, Any, Final, Literal

from django.core.exceptions import PermissionDenied
from django.http import Http404

from next.caches import FRAMEWORK, PageCache
from next.conf.sentinels import UNSET
from next.deps.objects import loaded_rows, object_target, row_reads_request, url_row
from next.intercept import intercepts
from next.introspect import registering_site
from next.permissions.access import (
    answer,
    check,
    declarations,
    declare_public,
    declaring,
    login_by_default,
    login_redirect,
    require_login,
    require_permission,
    signed_in,
    static_perms,
)
from next.permissions.markers import chained, joined
from next.requests import next_of
from next.utils import exception_response, template_edits_watched

from .gating import run_guards
from .grants import Grant, GuardSeed, granted, keep_grant
from .graph import GuardAnswer
from .guards import GUARD_RAISES
from .loaders import (
    PAGE_MODULE,
    AncestorStamps,
    has_load_errors,
    in_page_tree,
    last_load_error,
    load_page_module,
    module_generation,
    module_version,
    serves,
)
from .signals import page_access_denied
from .visits import hand_back, visit_request


if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator, Mapping
    from pathlib import Path

    from django.db.models import Model
    from django.http import HttpRequest, HttpResponseRedirect
    from django.http.response import HttpResponseBase

    from next.conf.sentinels import Unset
    from next.deps.objects import DObject
    from next.permissions.access import Lookup
    from next.permissions.markers import AccessObject, AccessRule

    from .graph import ContextGraph
    from .registry import PageContextRegistry


def _url_model(obj: object) -> type[Model] | None:
    """Return the model an `obj=DObject[Model]` names, refusing any other value."""
    if obj is None:
        return None
    target = object_target(obj)
    if target is None:
        msg = (
            "permission_required(obj=) takes DObject[Model], as obj=DObject[Book], "
            f"got {obj!r}. The row loads by the URL kwarg named after the model."
        )
        raise TypeError(msg)
    model, parent = target
    if parent is not None:
        msg = (
            f"permission_required(obj=DObject[{model.__name__}, {parent!r}]) takes "
            "no parent, since the check runs before any context gives one."
        )
        raise TypeError(msg)
    return model


class PageDeclarations:
    """The access a `page.py` declares for its own page, and under `inherit` below it.

    Each binds to the file that calls it, read from the stack like `@context` reads it.
    """

    def login_required(self, *, inherit: bool = False) -> None:
        """Require a logged-in user, the way Django's `login_required` does."""
        require_login(declaring(registering_site()), inherit=inherit)

    def permission_required(
        self,
        perm: str | tuple[str, ...],
        *,
        obj: type[DObject[Any]] | None = None,
        inherit: bool = False,
    ) -> None:
        """Require every permission in `perm`, checked on the row `obj` names.

        The row loads through `visible_to(scope)` by the URL kwarg named like the model.
        """
        model = _url_model(obj)
        require_permission(declaring(registering_site()), perm, model, inherit=inherit)

    def public(self, *, inherit: bool = False) -> None:
        """Lift what every `page.py` above requires, for this page or the pages below.

        A requirement declared here, or by a `page.py` below, still binds.
        """
        declare_public(declaring(registering_site()), inherit=inherit)


@dataclass(frozen=True, slots=True)
class PageAccess:
    """The access rule of the page at `page_path` with the stamps of its chain.

    `broken` names the first file of the chain whose latest load failed, and `target`
    the page an intercept serves over, whose chain the stamps hold beside its own.
    """

    page_path: Path
    rule: AccessRule
    broken: Path | None
    ancestors: AncestorStamps
    version: int
    stamps: tuple[int | None, ...]
    rowless: bool
    target: Path | None
    table: int


logger = logging.getLogger(__name__)

_PAGES: PageCache[Path, PageAccess] = PageCache(depends=(FRAMEWORK,))

type AccessStamp = tuple[int, int, int]
type RefusalReason = Literal["login", "permission", "not_found", "guard", "bad_request"]

_UNSEEDED: Final = GuardSeed()


def access_stamp() -> AccessStamp | None:
    """Return a stamp that holds while no rule of any page can have changed.

    Watched template edits re-read the disk per request, so they leave no stamp.
    """
    if template_edits_watched():
        return None
    return module_version(), module_generation(), declarations.version


def _target_of(file_path: Path) -> Path | None:
    """Return the page the intercept at `file_path` serves over, `None` for a page."""
    rule = intercepts.rule_for(file_path)
    return None if rule is None else rule.target_file


def _chained(paths: tuple[Path, ...], file_path: Path) -> AccessRule:
    """Return the rule the chain `paths` gives the page at `file_path`, root first.

    A `page.py` above passes down what it declares with `inherit=True` alone.
    """
    above = map(declarations.inherited, paths[:-1])
    return chained((*above, declarations.declared(file_path)))


def _joined(target: AccessRule, own: AccessRule) -> AccessRule:
    """Return an intercept rule, the requirements of its chain added to its target's.

    The target alone decides the default login, so a public chain lifts none of it.
    """
    if not own.requirements:
        return target
    if not target.requirements:
        return own
    return joined((target, own))


def _read(file_path: Path) -> PageAccess:
    """Load every `page.py` of the chain once and join what each declares, root first.

    An intercept loads the chain of its target too, whose rule its own chain extends.
    """
    table = intercepts.version
    version = declarations.version
    target = _target_of(file_path)
    own = AncestorStamps.begin(file_path).paths
    base = () if target is None else AncestorStamps.begin(target).paths
    ancestors = AncestorStamps.of(tuple(dict.fromkeys((*base, *own)))).loaded()[0]
    paths = ancestors.paths
    broken = None
    if has_load_errors():
        broken = next(
            (path for path in paths if last_load_error(path) is not None), None
        )
    rule = _chained(own, file_path)
    if target is not None:
        rule = _joined(_chained(base, target), rule)
    rowless = all(requirement.obj is None for requirement in rule.requirements)
    stamps = declarations.stamps(paths)
    return PageAccess(
        file_path, rule, broken, ancestors, version, stamps, rowless, target, table
    )


def _revalidated(held: PageAccess) -> PageAccess | None:
    """Return `held` while no file of its chain reloaded or redeclared, else `None`.

    A new intercept table keeps it while the page serves over the same target.
    """
    if held.broken is not None:
        return None
    table = intercepts.version
    if held.table != table:
        if _target_of(held.page_path) != held.target:
            return None
        held = replace(held, table=table)
    ancestors = held.ancestors.revalidated()
    if ancestors is None:
        return None
    version = declarations.version
    if held.version != version:
        if declarations.stamps(held.ancestors.paths) != held.stamps:
            return None
        held = replace(held, version=version)
    if ancestors is not held.ancestors:
        held = replace(held, ancestors=ancestors)
    return held


def page_access(file_path: Path) -> PageAccess:
    """Return the rule of the page at `file_path`, from the `page.py` chain to its own.

    A chain with a broken file is read again on every call, so a fix applies at once.
    """
    stored = _PAGES.get(file_path)
    held = None if stored is None else _revalidated(stored)
    if held is None:
        held = _read(file_path)
    if held is not stored:
        _PAGES[file_path] = held
    return held


def owner_access(file_path: Path) -> PageAccess | None:
    """Return the access over a file of a page tree, `None` for a file outside one.

    Any file answers with the rule of the page in its directory, a page or not.
    """
    directory = file_path.parent
    if not in_page_tree(directory):
        return None
    return page_access(directory / PAGE_MODULE)


def default_login(rule: AccessRule) -> bool:
    """Return whether a rule asking nothing and not public asks the default login."""
    return rule.undeclared and login_by_default()


def anonymous_admitted(access: PageAccess) -> bool:
    """Return whether an anonymous request reaches the page `access` guards."""
    rule = access.rule
    return access.broken is None and not rule.requirements and not default_login(rule)


def static_gate(file_path: Path) -> bool | frozenset[str]:
    """Return who may open the page at `file_path`, by its rule read without a row.

    `True` admits everyone, `False` no one, a set a signed-in visitor holding all of it.
    """
    access = page_access(file_path)
    if access.broken is not None:
        return False
    if anonymous_admitted(access):
        return True
    return static_perms(access.rule)


def routed(file_path: Path) -> bool:
    """Return whether a `page.py`, real or virtual, serves a URL of its own."""
    return serves(file_path, *load_page_module(file_path))


def routed_pages(pages: Iterable[tuple[str, Path]]) -> Iterator[tuple[str, Path]]:
    """Yield the `(trail, page_file)` pairs of a walk that serve a URL of their own."""
    for trail, page_file in pages:
        if routed(page_file):
            yield trail, page_file


def refuse_broken(broken: Path) -> None:
    """Raise the import failure of `broken`, a 500, or a 404 once the file has none."""
    error = last_load_error(broken)
    if error is not None:
        raise error
    raise Http404


def url_lookup(
    request: HttpRequest | None,
    url_kwargs: Mapping[str, object],
    dep_cache: dict[str, Any],
) -> Lookup:
    """Return the lookup of the rows an `obj=` of a page or a `page.py` above names.

    A row read here is the one a `DObject` of the same model reads, from `dep_cache`.
    """

    def lookup(target: AccessObject) -> object:
        if isinstance(target, str):
            msg = (
                f"A page checks a permission on the context {target!r}, which only "
                "a component names. Pass obj=DObject[Model] to "
                "page.permission_required()."
            )
            raise TypeError(msg)
        return url_row(target, request, url_kwargs, dep_cache)

    return lookup


@dataclass(frozen=True, slots=True)
class AccessGate:
    """The row lookup builder and the login return path a caller of `enforce` brings.

    An open rule builds no lookup, since only a rule with requirements reads a row.
    """

    lookup: Callable[[HttpRequest, Mapping[str, object], dict[str, Any]], Lookup]
    next_url: Callable[[HttpRequest], str]


_PAGE_GATE = AccessGate(url_lookup, methodcaller("get_full_path"))


def enforce(
    rule: AccessRule,
    broken: Path | None,
    request: HttpRequest,
    url_kwargs: Mapping[str, object],
    dep_cache: dict[str, Any],
    *,
    undeclared: bool,
    gate: AccessGate,
) -> HttpResponseRedirect | None:
    """Return the login redirect `rule` owes `request`, raising a 403 or a 404 instead.

    An anonymous request meets the default login before a broken chain is refused.
    """
    user = getattr(request, "user", None)
    if broken is not None:
        if not rule.public and login_by_default() and not signed_in(user):
            return login_redirect(request, gate.next_url(request))
        refuse_broken(broken)
    if not rule.requirements:
        if undeclared and login_by_default() and not signed_in(user):
            return login_redirect(request, gate.next_url(request))
        return None
    denial = check(user, rule, gate.lookup(request, url_kwargs, dep_cache))
    return None if denial is None else answer(denial, request, gate.next_url(request))


def _visit(
    access: PageAccess,
    graph: ContextGraph | None,
    request: HttpRequest,
    visit_url: str | None,
) -> HttpRequest | None:
    """Return the GET visit of `visit_url` an admission asks, `None` to ask `request`.

    A signed-in user gets the same answer with no visit when the rule reads no request.
    """
    if graph is None and access.broken is None:
        user = getattr(request, "user", None)
        if signed_in(user) and (access.rowless or not row_reads_request()):
            return None
    return visit_request(request, visit_url)


@dataclass(frozen=True, slots=True)
class Admitted:
    """The outcome of a request a page admits."""


ADMITTED: Final = Admitted()
"""The one outcome every admitted request gets."""


@dataclass(frozen=True, slots=True)
class PageRefusal:
    """The outcome of a request a page refuses, with the response or error answering it.

    A raised refusal keeps its error, which a transport answers as Django would.
    """

    file_path: Path
    status: int
    reason: RefusalReason
    answer: HttpResponseBase | Exception

    @property
    def error(self) -> Exception | None:
        """Return the error a guard or the rule raised, `None` for a response."""
        answer = self.answer
        return answer if isinstance(answer, Exception) else None

    @property
    def missing(self) -> Http404 | None:
        """Return the 404 a guard or the rule raised, `None` for any other refusal."""
        answer = self.answer
        return answer if isinstance(answer, Http404) else None


type Admission = Admitted | PageRefusal


def _raised(file_path: Path, error: Exception) -> PageRefusal:
    """Return the refusal a raised 404, 403 or 400 stands for."""
    if isinstance(error, Http404):
        return PageRefusal(file_path, 404, "not_found", error)
    if isinstance(error, PermissionDenied):
        return PageRefusal(file_path, 403, "permission", error)
    return PageRefusal(file_path, 400, "bad_request", error)


class PageAdmission:
    """Whether a request may be served a page, the one answer every entry asks for.

    A broken chain, the declared rule, the guard steps and rows answer, once a request.
    """

    _context_manager: PageContextRegistry

    def guarded(self, file_path: Path) -> bool:
        """Return whether the context of the page at `file_path` runs a guard step.

        A `DObject` row the admission loads counts, since it answers 404 the same way.
        """
        return self._context_manager.admission_graph(file_path) is not None

    def personal(self, file_path: Path) -> bool:
        """Return whether the page answers each visitor by who they are, never shared.

        A requirement, the default login, a guard step or a row makes it personal.
        """
        rule = page_access(file_path).rule
        return bool(rule.requirements) or default_login(rule) or self.guarded(file_path)

    def admits(
        self,
        file_path: Path,
        request: HttpRequest,
        url_kwargs: Mapping[str, object],
        dep_cache: dict[str, Any],
        *,
        visit_url: str | Unset | None = UNSET,
        guards: bool = True,
        lifted: bool = False,
    ) -> Admission:
        """Return whether a page admits `request`, announcing nothing.

        `visit_url` asks a GET visit of it, `guards` and `lifted` narrow what is asked.
        """
        access = page_access(file_path)
        graph = self._context_manager.admission_graph(file_path) if guards else None
        rule = access.rule
        undeclared = rule.undeclared and not lifted
        asks = rule.requirements or (undeclared and login_by_default())
        if graph is None and access.broken is None and not asks:
            return ADMITTED
        return self._asked(
            access,
            graph,
            request,
            url_kwargs,
            dep_cache,
            visit_url=visit_url,
            lifted=lifted,
        )

    def hidden(
        self,
        file_path: Path,
        request: HttpRequest,
        url_kwargs: Mapping[str, object],
        dep_cache: dict[str, Any],
        *,
        visit_url: str | Unset | None = UNSET,
    ) -> Http404 | None:
        """Return the 404 a page answers `request` with, announcing nothing."""
        outcome = self.admits(
            file_path, request, url_kwargs, dep_cache, visit_url=visit_url
        )
        return None if isinstance(outcome, Admitted) else outcome.missing

    def refusal_response(
        self, request: HttpRequest, refusal: PageRefusal
    ) -> HttpResponseBase:
        """Return the response that answers `refusal`, announcing it once a request."""
        self.announce(request, refusal)
        answer = refusal.answer
        if isinstance(answer, Exception):
            return exception_response(request, answer)
        return answer

    def announce(self, request: HttpRequest, refusal: PageRefusal) -> None:
        """Send `page_access_denied` for the first refusal a request is answered with.

        A failing receiver is logged, so it never turns the refusal into a 500.
        """
        namespace = next_of(request)
        if namespace.refusal is not None:
            return
        namespace.refusal = refusal
        sender = type(self)
        if not page_access_denied.has_listeners(sender):
            return
        replies = page_access_denied.send_robust(
            sender=sender,
            file_path=refusal.file_path,
            request=request,
            status=refusal.status,
            reason=refusal.reason,
        )
        for receiver, reply in replies:
            if isinstance(reply, Exception):
                logger.error(
                    "A page_access_denied receiver %r raised.", receiver, exc_info=reply
                )

    def _asked(
        self,
        access: PageAccess,
        graph: ContextGraph | None,
        request: HttpRequest,
        url_kwargs: Mapping[str, object],
        dep_cache: dict[str, Any],
        *,
        visit_url: str | Unset | None,
        lifted: bool,
    ) -> Admission:
        """Ask the rule of `access`, then the guard steps and rows of `graph`, once.

        Guard steps asked on a visit resolve on a cache of their own, the live one kept.
        """
        file_path = access.page_path
        rule = access.rule
        grant = granted(request, file_path, url_kwargs)
        ruled = grant is not None
        if grant is not None and (graph is None or grant.holds(graph.steps, visit_url)):
            return ADMITTED
        visit = (
            None if visit_url is UNSET else _visit(access, graph, request, visit_url)
        )
        asked = request if visit is None else visit
        refused: PageRefusal | None = None
        seed = _UNSEEDED
        try:
            if not ruled:
                denial = enforce(
                    rule,
                    access.broken,
                    asked,
                    url_kwargs,
                    dep_cache,
                    undeclared=rule.undeclared and not lifted,
                    gate=_PAGE_GATE,
                )
                if denial is not None:
                    refused = PageRefusal(
                        file_path, denial.status_code, "login", denial
                    )
            if refused is None and graph is not None:
                seed = _guarded(graph, file_path, asked, url_kwargs, dep_cache, visit)
        except GuardAnswer as answered:
            response = answered.response
            refused = PageRefusal(file_path, response.status_code, "guard", response)
        except GUARD_RAISES as error:
            refused = _raised(file_path, error)
        finally:
            if visit is not None:
                hand_back(visit, request)
        if refused is not None:
            return refused
        if not lifted or not rule.undeclared:
            _keep(grant, request, file_path, url_kwargs, graph, visit_url, seed)
        return ADMITTED


def _guarded(
    graph: ContextGraph,
    file_path: Path,
    asked: HttpRequest,
    url_kwargs: Mapping[str, object],
    dep_cache: dict[str, Any],
    visit: HttpRequest | None,
) -> GuardSeed:
    """Run the guard steps and rows of `graph`, a visit on a cache of its own.

    The rows a visit loads go to the grant, so a render of the page alone reads them.
    """
    if visit is None:
        return GuardSeed(run_guards(graph, file_path, asked, url_kwargs, dep_cache))
    cache = dict(dep_cache)
    taken = run_guards(graph, file_path, asked, url_kwargs, cache)
    return GuardSeed(taken, rows=loaded_rows(cache, dep_cache))


def _keep(
    grant: Grant | None,
    request: HttpRequest,
    file_path: Path,
    url_kwargs: Mapping[str, object],
    graph: ContextGraph | None,
    visit_url: str | Unset | None,
    seed: GuardSeed,
) -> None:
    """Keep the grant an admission settled, with what its guard steps ran and loaded."""
    if grant is None:
        grant = Grant(file_path, dict(url_kwargs), getattr(request, "user", None))
        keep_grant(request, grant)
    if graph is not None:
        grant.visit_url = visit_url
        grant.steps = graph.steps
        grant.taken = seed.taken
        grant.rows = seed.rows
        grant.asked = frozenset()


def forget_page_access(**kwargs: object) -> None:
    """Drop every memoised rule, so a settings reload reads the chains again."""
    _PAGES.clear()


__all__ = [
    "ADMITTED",
    "AccessGate",
    "AccessStamp",
    "Admission",
    "Admitted",
    "PageAccess",
    "PageAdmission",
    "PageDeclarations",
    "PageRefusal",
    "RefusalReason",
    "access_stamp",
    "anonymous_admitted",
    "default_login",
    "enforce",
    "forget_page_access",
    "owner_access",
    "page_access",
    "refuse_broken",
    "routed",
    "routed_pages",
    "static_gate",
    "url_lookup",
]
