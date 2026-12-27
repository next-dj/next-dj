import functools
import inspect
import logging
from collections.abc import Callable, Generator
from pathlib import Path
from typing import Literal

import pytest
from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ImproperlyConfigured, PermissionDenied
from django.http import Http404
from django.test import override_settings

from next.deps import Depends, DObject
from next.deps.objects import SCOPE_DEPENDENCY
from next.pages import PageContextCycleError, gating
from next.pages.gating import (
    GATE_KEY,
    SLOW_SHELL,
    Guards,
    SectionKwargs,
    ShellGate,
    Split,
    SplitPlan,
    note_slow,
    page_guards,
    plan_admission,
    plan_gating,
    run_guards,
)
from next.pages.graph import Blame, ContextGraph, Phase, Step, merged, run_phase
from next.pages.lineage import HostSection, LinePage, LineRole
from next.pages.loaders import BoundaryChain, PageBoundary
from next.pages.registry import PageContextRegistry
from next.serializers import DjangoJsonSerializer
from next.testing import NextClient, override_provider
from tests.support import bound_dependency, file_router_config_entry, routed, write_page
from tests.support.logs import logged
from tests.support.streams import streaming


ROOT = Path("/gating/page.py")
MID = Path("/gating/mid/page.py")
LEAF = Path("/gating/mid/leaf/page.py")
LEAF_LOADING = Path("/gating/mid/leaf/loading.djx")
MID_LOADING = Path("/gating/mid/loading.djx")
ROOT_LOADING = Path("/gating/loading.djx")

pytestmark = pytest.mark.usefixtures("framework_providers")


def _loading(level: int, source: Path, error: Path | None = None) -> PageBoundary:
    return PageBoundary(level, level, error, source)


def _plan(
    layered_registry: PageContextRegistry,
    *boundaries: PageBoundary,
    metadata: frozenset[str] = frozenset(),
) -> SplitPlan:
    return plan_gating(
        layered_registry.graph(LEAF),
        layered_registry.inherited_levels(LEAF),
        boundaries,
        metadata,
        LEAF,
    )


def _keys(plan: SplitPlan, steps: frozenset[int]) -> set[str | None]:
    return {plan.graph.steps[index].key for index in steps}


def _missing() -> str:
    raise Http404


def _row(group: DObject[Group]) -> str:
    return group.name


def _spread_row(group: DObject[Group]) -> dict[str, str]:
    return {"spread": group.name}


def _guard(
    registry: PageContextRegistry, key: str, func: Callable[..., object]
) -> None:
    registry.register_context(LEAF, key, func, guard=True)


@pytest.fixture()
def layered_registry() -> PageContextRegistry:
    """Return a registry with one inherited callable per ancestor and two own ones."""
    held = PageContextRegistry()
    held.register_context(ROOT, "site", lambda: "S", inherit_context=True)
    held.register_context(MID, "section", lambda: "M", inherit_context=True)
    held.register_context(LEAF, "body", lambda: "B")
    held.register_context(LEAF, "extra", lambda body: body + "!")
    return held


class TestSplit:
    """The innermost boundary above a callable's directory runs it, else the shell."""

    def test_a_boundary_of_the_page_directory_gates_only_the_page(
        self, layered_registry
    ) -> None:
        plan = _plan(layered_registry, _loading(0, LEAF_LOADING))

        assert _keys(plan, plan.split.shell) == {"site", "section"}
        assert _keys(plan, plan.split.job(LEAF_LOADING)) == {"body", "extra"}

    def test_the_callables_of_the_boundary_directory_stay_in_the_shell(
        self, layered_registry
    ) -> None:
        plan = _plan(layered_registry, _loading(1, MID_LOADING))

        assert _keys(plan, plan.split.shell) == {"site", "section"}

    def test_nested_boundaries_run_each_callable_in_the_innermost_above_it(
        self, layered_registry
    ) -> None:
        plan = _plan(
            layered_registry, _loading(0, LEAF_LOADING), _loading(2, ROOT_LOADING)
        )

        assert _keys(plan, plan.split.shell) == {"site"}
        assert _keys(plan, plan.split.job(ROOT_LOADING)) == {"section"}
        assert _keys(plan, plan.split.job(LEAF_LOADING)) == {"body", "extra"}

    def test_an_unknown_loading_file_owns_nothing(self, layered_registry) -> None:
        plan = _plan(layered_registry, _loading(0, LEAF_LOADING))

        assert plan.split.job(Path("/elsewhere/loading.djx")) == frozenset()

    def test_the_levels_name_the_directory_each_callable_feeds(
        self, layered_registry
    ) -> None:
        layered_registry.register_context(
            LEAF, "nav", lambda: "N", inherit_context=True
        )

        plan = _plan(layered_registry, _loading(0, LEAF_LOADING))

        assert plan.levels == (2, 1, 0, -1, -1)
        assert plan.inherited == (2, 1)

    def test_an_own_inheritable_callable_feeds_the_layout_of_its_directory(
        self, layered_registry
    ) -> None:
        layered_registry.register_context(
            LEAF, "nav", lambda: "N", inherit_context=True
        )

        own = _plan(layered_registry, _loading(0, LEAF_LOADING))
        above = _plan(layered_registry, _loading(1, MID_LOADING))

        assert "nav" in _keys(own, own.split.shell)
        assert "nav" in _keys(above, above.split.job(MID_LOADING))


class TestGuards:
    """A declared guard runs in the shell, with its reads."""

    def test_a_declared_guard_moves_with_what_it_reads(self, layered_registry) -> None:
        _guard(layered_registry, "extra", lambda body: body + "!")

        plan = _plan(layered_registry, _loading(0, LEAF_LOADING))

        assert _keys(plan, plan.split.shell) == {"site", "section", "body", "extra"}
        assert plan.split.job(LEAF_LOADING) == frozenset()

    def test_a_declared_raising_callable_moves_to_the_shell(
        self, layered_registry
    ) -> None:
        _guard(layered_registry, "found", _missing)

        plan = _plan(layered_registry, _loading(0, LEAF_LOADING))

        assert "found" in _keys(plan, plan.split.shell)
        assert _keys(plan, frozenset(plan.split.guards)) == {"found"}

    def test_a_url_addressed_row_stays_in_its_job(self, layered_registry) -> None:
        layered_registry.register_context(LEAF, "row", _row)

        plan = _plan(layered_registry, _loading(0, LEAF_LOADING))

        assert plan.split.guards == ()
        assert "row" in _keys(plan, plan.split.job(LEAF_LOADING))

    def test_a_guard_takes_every_callable_before_it_into_the_shell(
        self, layered_registry
    ) -> None:
        _guard(layered_registry, "zz_found", _missing)

        plan = _plan(layered_registry, _loading(0, LEAF_LOADING))

        assert _keys(plan, plan.split.shell) == {
            "site",
            "section",
            "body",
            "extra",
            "zz_found",
        }
        assert _keys(plan, frozenset(plan.split.promoted)) == {
            "body",
            "extra",
            "zz_found",
        }

    def test_a_callable_after_the_last_guard_stays_in_the_job(
        self, layered_registry
    ) -> None:
        _guard(layered_registry, "found", _missing)
        layered_registry.register_context(LEAF, "late", lambda: "L")

        plan = _plan(layered_registry, _loading(0, LEAF_LOADING))

        assert _keys(plan, plan.split.job(LEAF_LOADING)) == {"late"}

    def test_an_undeclared_raising_callable_stays_in_the_job(
        self, layered_registry
    ) -> None:
        layered_registry.register_context(LEAF, "found", _missing)

        plan = _plan(layered_registry, _loading(0, LEAF_LOADING))

        assert "found" in _keys(plan, plan.split.job(LEAF_LOADING))

    def test_debug_logs_each_promotion(self, layered_registry, caplog) -> None:
        with (
            override_settings(DEBUG=True),
            caplog.at_level(logging.DEBUG, "next.pages.gating"),
        ):
            _plan(
                layered_registry,
                _loading(0, LEAF_LOADING),
                metadata=frozenset({"body"}),
            )
            _guard(layered_registry, "found", _missing)
            _plan(layered_registry, _loading(0, LEAF_LOADING))

        messages = [record.getMessage() for record in caplog.records]
        assert any("'_missing'" in m and "guard=True" in m for m in messages)
        assert any("provides 'body'" in message for message in messages)
        assert any("gated @context callables" in message for message in messages)

    def test_debug_logs_nothing_for_a_plan_that_promotes_nothing(
        self, layered_registry, caplog
    ) -> None:
        with (
            override_settings(DEBUG=True),
            caplog.at_level(logging.DEBUG, "next.pages.gating"),
        ):
            plan = _plan(layered_registry, _loading(0, LEAF_LOADING))

        assert plan.split.promoted == ()
        assert logged(caplog, "next.pages.gating") == []


class _Claiming:
    """A stub provider with a fixed verdict, and the contract and reach it reports."""

    def __init__(self, verdict, *, answers=None, reach=None, handles=True) -> None:
        """Hold what the provider reports and record each parameter it fills."""
        self.verdict = verdict
        self.handles = handles
        self.filled: list[str] = []
        if answers is not None:
            self.static_answers = lambda _param: answers
        if reach is not None:
            self.static_reach = lambda _param: reach

    def static_can_handle(self, _param) -> object:
        return self.verdict

    def can_handle(self, _param, _context) -> bool:
        return self.handles

    def resolve(self, param, _context) -> None:
        self.filled.append(param.name)


class _Stub:
    """A resolver stub holding providers and a skip rule."""

    version = 0

    def __init__(self, *providers, skips=lambda _param: False) -> None:
        """Hold the providers."""
        self.providers = providers
        self.skips = skips


STUB_PAGE = Path("/gating/stub/page.py")


def _one_step(func: Callable[..., object]) -> ContextGraph:
    step = Step(
        "value", func, is_async=False, serialize=False, serializer=None, group=-1
    )
    return ContextGraph((step,), (frozenset(),), ((0,),), parallel=False, guarded=False)


def _row_names(plan: Guards) -> list[str]:
    return [param.name for _index, fills in plan.rows for _provider, param in fills]


def _taking(value):
    return value


def _hinted(value):
    return value


_hinted.__annotations__ = {"value": "Unresolved"}


class TestContract:
    """A parameter a provider fills by contract is a row the admission loads."""

    def test_a_dobject_behind_a_factory_is_a_row(self) -> None:
        def row(group: DObject[Group]) -> Group:
            return group

        def shown(found: Group = Depends(row)) -> str:
            return found.name

        assert _row_names(plan_admission(_one_step(shown))) == ["group"]
        assert _row_names(plan_admission(_one_step(lambda: 1))) == []

    @pytest.mark.parametrize(
        ("func", "providers", "skipped", "rows"),
        [
            pytest.param(_taking, (_Claiming(True),), False, [], id="no-contract"),
            pytest.param(
                _taking,
                (_Claiming(None), _Claiming(True), _Claiming(True, answers=True)),
                False,
                [],
                id="claimed-before-the-contract",
            ),
            pytest.param(
                _taking,
                (_Claiming(None, answers=True),),
                False,
                ["value"],
                id="deferring-contract",
            ),
            pytest.param(
                _taking,
                (_Claiming(True, reach=((None, _taking),)),),
                False,
                [],
                id="reach-back",
            ),
            pytest.param(
                42, (_Claiming(True, answers=True),), False, [], id="no-signature"
            ),
            pytest.param(
                _hinted,
                (_Claiming(True, answers=True),),
                False,
                ["value"],
                id="unresolved-hints",
            ),
            pytest.param(
                _hinted, (_Claiming(True, answers=True),), True, [], id="skipped"
            ),
        ],
    )
    def test_the_walk_over_the_providers(
        self,
        monkeypatch: pytest.MonkeyPatch,
        func: Callable[..., object],
        providers: tuple[_Claiming, ...],
        *,
        skipped: bool,
        rows: list[str],
    ) -> None:
        stub = _Stub(*providers, skips=lambda _param: skipped)
        monkeypatch.setattr(gating, "current_resolver", lambda: stub)

        plan = plan_admission(_one_step(func))

        assert _row_names(plan) == rows


def _member(permission: DObject[Permission, Literal["content_type"]]) -> str:
    return permission.codename


class TestAdmissionPlan:
    """An admission runs the guard steps with what they read, the rest gives rows."""

    def test_a_graph_without_a_guard_or_a_row_asks_nothing(
        self, layered_registry
    ) -> None:
        plan = plan_admission(layered_registry.graph(LEAF))

        assert (plan.steps, plan.rows, plan.asks) == (frozenset(), (), False)

    @pytest.mark.parametrize(
        ("declare", "keys"),
        [
            pytest.param(
                lambda held: _guard(held, "body_found", _missing),
                {"body_found"},
                id="alone",
            ),
            pytest.param(
                lambda held: _guard(held, "body_found", lambda body: body),
                {"body", "body_found"},
                id="with-its-reads",
            ),
            pytest.param(
                lambda held: held.register_context(
                    ROOT, "site", lambda: "S", inherit_context=True, guard=True
                ),
                {"site"},
                id="inherited",
            ),
            pytest.param(lambda held: _guard(held, "row", _row), {"row"}, id="row"),
        ],
    )
    def test_a_guard_runs_with_what_it_reads(
        self,
        layered_registry,
        declare: Callable[[PageContextRegistry], None],
        keys: set[str],
    ) -> None:
        declare(layered_registry)
        graph = layered_registry.graph(LEAF)

        plan = plan_admission(graph)

        assert {graph.steps[index].key for index in plan.steps} == keys
        assert {index for index, _fills in plan.rows} <= plan.steps

    def test_a_row_step_gives_its_row_and_runs_nothing(self, layered_registry) -> None:
        layered_registry.register_context(LEAF, "row", _row)
        graph = layered_registry.graph(LEAF)

        plan = plan_admission(graph)

        ((index, ((_provider, param),)),) = plan.rows
        assert (graph.steps[index].key, param.name) == ("row", "group")
        assert (plan.steps, plan.asks) == (frozenset(), True)

    def test_the_step_giving_a_parent_runs_with_the_guards(
        self, layered_registry
    ) -> None:
        layered_registry.register_context(LEAF, "content_type", lambda: "C")
        layered_registry.register_context(LEAF, "member", _member)
        graph = layered_registry.graph(LEAF)

        plan = plan_admission(graph)

        assert {graph.steps[index].key for index in plan.steps} == {"content_type"}
        assert [graph.steps[index].key for index, _fills in plan.rows] == ["member"]

    def test_a_row_runs_no_parent_another_file_kept_to_itself(
        self, layered_registry
    ) -> None:
        for file_path in (ROOT, MID):
            layered_registry.register_context(
                file_path, "content_type", lambda: "C", inherit_context=True
            )
        layered_registry.register_context(LEAF, "member", _member)
        graph = layered_registry.graph(LEAF)

        plan = plan_admission(graph)

        assert [graph.steps[index].group for index in plan.steps] == [0]


async def _refused() -> str:
    raise PermissionDenied


class _Silent:
    """A provider that tells neither which parameters it claims nor what it reads."""

    def can_handle(self, param: inspect.Parameter, context: object) -> bool:
        return False

    def static_can_handle(self, param: inspect.Parameter) -> None:
        return None

    def resolve(self, param: inspect.Parameter, context: object) -> object:
        raise NotImplementedError


class TestRunGuards:
    """The guard steps of a page run alone, read once per graph of its path."""

    def test_a_page_without_a_guard_runs_nothing(self, layered_registry, rf) -> None:
        ran: list[str] = []
        layered_registry.register_context(LEAF, "seen", lambda: ran.append("seen"))
        graph = layered_registry.graph(LEAF)

        assert run_guards(graph, LEAF, rf.get("/"), {}, {}) == {}

        assert ran == []
        assert page_guards(graph, LEAF).asks is False

    def test_a_guard_raises_what_it_raises_in_a_render(
        self, layered_registry, rf
    ) -> None:
        _guard(layered_registry, "body_found", _missing)
        graph = layered_registry.graph(LEAF)

        with pytest.raises(Http404):
            run_guards(graph, LEAF, rf.get("/"), {}, {})

    @pytest.mark.parametrize("guard", [True, False], ids=["guard-step", "row"])
    def test_a_circle_is_refused_before_a_guard_meets_a_default(
        self, layered_registry, rf, *, guard: bool
    ) -> None:
        ran: list[str] = []

        def limit(allowed=None, row: DObject[Group] = None) -> None:
            ran.append("limit")

        def allowed(limit=None) -> None:
            ran.append("allowed")

        layered_registry.register_context(LEAF, "limit", limit)
        layered_registry.register_context(LEAF, "allowed", allowed, guard=guard)
        graph = layered_registry.graph(LEAF)

        with pytest.raises(PageContextCycleError, match="limit -> allowed -> limit"):
            run_guards(graph, LEAF, rf.get("/"), {}, {})

        assert ran == []
        assert page_guards(graph, LEAF).asks is True

    @pytest.mark.usefixtures("framework_providers")
    def test_a_provider_silent_on_its_reads_keeps_a_guard_ahead_of_the_work(
        self, layered_registry, rf
    ) -> None:
        ran: list[str] = []

        def known(pk: int) -> None:
            ran.append("guard")

        layered_registry.register_context(LEAF, "known", known, guard=True)
        layered_registry.register_context(LEAF, "rows", lambda: ran.append("rows"))

        with override_provider(_Silent()):
            graph = layered_registry.graph(LEAF)
            run_guards(graph, LEAF, rf.get("/"), {"pk": 1}, {})

        assert ran == ["guard"]

    def test_a_step_past_the_last_guard_never_runs(self, layered_registry, rf) -> None:
        ran: list[str] = []
        _guard(layered_registry, "found", lambda: ran.append("guard"))
        layered_registry.register_context(LEAF, "late", lambda: ran.append("late"))
        graph = layered_registry.graph(LEAF)

        run_guards(graph, LEAF, rf.get("/"), {}, {})

        assert ran == ["guard"]

    def test_an_async_guard_runs_through_the_bridge(self, layered_registry, rf) -> None:
        _guard(layered_registry, "refused", _refused)
        graph = layered_registry.graph(LEAF)

        with pytest.raises(PermissionDenied):
            run_guards(graph, LEAF, rf.get("/"), {}, {})

    def test_an_async_guard_that_passes_returns_what_ran(
        self, layered_registry, rf
    ) -> None:
        ran: list[str] = []

        async def passed() -> None:
            ran.append("guard")

        _guard(layered_registry, "passed", passed)
        graph = layered_registry.graph(LEAF)

        taken = run_guards(graph, LEAF, rf.get("/"), {}, {})

        assert ran == ["guard"]
        assert set(taken) == page_guards(graph, LEAF).steps

    def test_the_steps_are_read_once_a_graph(
        self, layered_registry, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _guard(layered_registry, "body_found", _missing)
        graph = layered_registry.graph(LEAF)
        read: list[object] = []
        plan = plan_admission(graph)
        monkeypatch.setattr(
            gating, "plan_admission", lambda held: read.append(held) or plan
        )

        assert page_guards(graph, MID) is page_guards(graph, MID) is plan
        layered_registry.register_context(LEAF, "more", lambda: "x")
        assert page_guards(layered_registry.graph(LEAF), MID) is plan

        assert len(read) == 2

    @pytest.mark.parametrize(
        ("handles", "filled"),
        [
            pytest.param(True, ["value"], id="claimed"),
            pytest.param(False, [], id="declined"),
        ],
    )
    def test_a_deferring_provider_fills_only_a_row_it_claims(
        self, monkeypatch: pytest.MonkeyPatch, rf, *, handles: bool, filled: list[str]
    ) -> None:
        provider = _Claiming(None, answers=True, handles=handles)
        monkeypatch.setattr(gating, "current_resolver", lambda: _Stub(provider))

        taken = run_guards(_one_step(_taking), STUB_PAGE, rf.get("/"), {}, {})

        assert (taken, provider.filled) == ({}, filled)


def _counted(ran: list[str], func: Callable[..., object]) -> Callable[..., object]:
    @functools.wraps(func)
    def counting(*args: object, **kwargs: object) -> object:
        ran.append(func.__name__)
        return func(*args, **kwargs)

    return counting


@pytest.mark.django_db()
@pytest.mark.usefixtures("scoped_models")
class TestRowLoading:
    """The admission loads the rows of the steps it leaves, each body unrun."""

    @pytest.fixture()
    def ran(self) -> Generator[list[str], None, None]:
        with bound_dependency(SCOPE_DEPENDENCY, lambda: "t"):
            yield []

    def test_a_visible_row_lands_in_the_cache(self, layered_registry, rf, ran) -> None:
        layered_registry.register_context(LEAF, "row", _counted(ran, _row))
        layered_registry.register_context(LEAF, None, _counted(ran, _spread_row))
        group = Group.objects.create(name="t:ada")
        cache: dict[str, object] = {}

        taken = run_guards(
            layered_registry.graph(LEAF), LEAF, rf.get("/"), {"group": group.pk}, cache
        )

        assert (taken, ran) == ({}, [])
        assert list(cache.values()) == ["t", group]

    def test_a_hidden_row_answers_404(self, layered_registry, rf, ran) -> None:
        layered_registry.register_context(LEAF, "row", _counted(ran, _row))
        group = Group.objects.create(name="other:ada")

        with pytest.raises(Http404):
            run_guards(
                layered_registry.graph(LEAF), LEAF, rf.get("/"), {"group": group.pk}, {}
            )

        assert ran == []

    @pytest.mark.parametrize(
        ("outer", "guard"),
        [
            pytest.param(lambda: "S", False, id="plain"),
            pytest.param(lambda: "S", True, id="guard-step"),
            pytest.param(_row, False, id="row"),
        ],
    )
    def test_the_row_of_a_step_under_a_taken_key_is_asked_for(
        self, layered_registry, rf, ran, outer: Callable[..., object], *, guard: bool
    ) -> None:
        def other(permission: DObject[Permission]) -> str:
            ran.append("other")
            return permission.codename

        layered_registry.register_context(
            ROOT, "site", outer, inherit_context=True, guard=guard
        )
        layered_registry.register_context(MID, "site", other, inherit_context=True)
        group = Group.objects.create(name="t:ada")
        hidden = Permission.objects.get(codename="change_group")

        with pytest.raises(Http404):
            run_guards(
                layered_registry.graph(LEAF),
                LEAF,
                rf.get("/"),
                {"group": group.pk, "permission": hidden.pk},
                {},
            )

        assert ran == []

    def test_a_row_reads_the_parent_its_own_file_gives(
        self, layered_registry, rf, ran
    ) -> None:
        chosen = Permission.objects.select_related("content_type").get(
            codename="change_group"
        )
        other = ContentType.objects.exclude(pk=chosen.content_type_id).first()
        layered_registry.register_context(
            ROOT, "content_type", lambda: other, inherit_context=True
        )
        layered_registry.register_context(
            ROOT, "member", lambda: "outer", inherit_context=True
        )
        layered_registry.register_context(
            MID, "content_type", lambda: chosen.content_type, inherit_context=True
        )
        layered_registry.register_context(
            MID, "member", _counted(ran, _member), inherit_context=True
        )
        cache: dict[str, object] = {}

        with bound_dependency(SCOPE_DEPENDENCY, lambda: chosen.content_type.app_label):
            run_guards(
                layered_registry.graph(LEAF),
                LEAF,
                rf.get("/"),
                {"permission": chosen.pk},
                cache,
            )

        assert ran == []
        assert chosen in cache.values()

    def test_a_row_never_reads_what_another_file_kept_to_itself(self, rf, ran) -> None:
        chosen = Permission.objects.select_related("content_type").get(
            codename="change_group"
        )
        other = ContentType.objects.exclude(pk=chosen.content_type_id).first()
        registry = PageContextRegistry()
        for file_path, key, func, guard in (
            (ROOT, "content_type", lambda: chosen.content_type, False),
            (ROOT, "member", lambda: "outer", True),
            (MID, "content_type", lambda: other, True),
            (LEAF, "member", _counted(ran, _member), False),
        ):
            registry.register_context(
                file_path, key, func, inherit_context=True, guard=guard
            )
        deep = LEAF.parent / "deep" / "page.py"
        kwargs = {"permission": chosen.pk}
        cache: dict[str, object] = {}

        with bound_dependency(SCOPE_DEPENDENCY, lambda: chosen.content_type.app_label):
            run_guards(registry.graph(deep), deep, rf.get("/"), kwargs, cache)

        assert ran == []
        assert chosen in cache.values()

    def test_the_step_giving_a_parent_runs_before_the_row(
        self, layered_registry, rf, ran
    ) -> None:
        chosen = Permission.objects.select_related("content_type").get(
            codename="change_group"
        )

        def content_type() -> ContentType:
            return chosen.content_type

        layered_registry.register_context(
            LEAF, "content_type", _counted(ran, content_type)
        )
        layered_registry.register_context(LEAF, "member", _counted(ran, _member))
        cache: dict[str, object] = {}

        with bound_dependency(SCOPE_DEPENDENCY, lambda: chosen.content_type.app_label):
            taken = run_guards(
                layered_registry.graph(LEAF),
                LEAF,
                rf.get("/"),
                {"permission": chosen.pk},
                cache,
            )

        assert ran == ["content_type"]
        assert list(taken.values()) == [chosen.content_type]
        assert chosen in cache.values()


class TestSectionKwargs:
    """A check of a section reads the kwargs its URL shares with the target."""

    @pytest.fixture()
    def kwargs(self) -> SectionKwargs:
        pages = (LinePage(MID, -1, LineRole.INHERITED),)
        place = HostSection(pages, frozenset({"album"}), frozenset({"photo"}))
        return SectionKwargs({"org": "acme", "photo": 3}, place)

    def test_only_the_shared_ones_are_held(self, kwargs: SectionKwargs) -> None:
        assert (dict(kwargs), len(kwargs)) == ({"org": "acme"}, 1)
        assert "photo" not in kwargs
        assert kwargs.get("photo") is None

    @pytest.mark.parametrize(
        "read",
        [
            pytest.param(lambda held: held["album"], id="item"),
            pytest.param(lambda held: held.get("album"), id="get"),
            pytest.param(lambda held: "album" in held, id="contains"),
        ],
    )
    def test_one_of_the_section_alone_is_refused(
        self, kwargs: SectionKwargs, read: Callable[[SectionKwargs], object]
    ) -> None:
        with pytest.raises(ImproperlyConfigured, match='URL kwarg "album"'):
            read(kwargs)


class TestMetadata:
    """A key the page metadata reads pulls its gated provider into the shell."""

    def test_a_gated_provider_is_pulled_with_what_it_reads(
        self, layered_registry
    ) -> None:
        plan = _plan(
            layered_registry, _loading(0, LEAF_LOADING), metadata=frozenset({"extra"})
        )

        assert _keys(plan, plan.split.shell) == {"site", "section", "body", "extra"}
        assert [key for _index, key in plan.split.pulled] == ["extra"]

    @pytest.mark.parametrize(
        "key",
        [
            pytest.param("site", id="the-shell-provides-it"),
            pytest.param("slug", id="no-keyed-callable-provides-it"),
        ],
    )
    def test_a_key_pulls_nothing(self, layered_registry, key: str) -> None:
        plan = _plan(
            layered_registry, _loading(0, LEAF_LOADING), metadata=frozenset({key})
        )

        assert plan.split.pulled == ()

    def test_a_key_an_outer_file_took_pulls_nothing(self, layered_registry) -> None:
        for file_path in (ROOT, MID):
            layered_registry.register_context(
                file_path, "title", lambda: "T", inherit_context=True
            )

        plan = _plan(
            layered_registry, _loading(2, ROOT_LOADING), metadata=frozenset({"title"})
        )

        assert plan.split.pulled == ()

    def test_a_key_no_keyed_callable_provides_pulls_the_gated_keyless_ones(
        self, layered_registry
    ) -> None:
        layered_registry.register_context(LEAF, None, lambda: {"title": "T"})

        plan = _plan(
            layered_registry, _loading(0, LEAF_LOADING), metadata=frozenset({"title"})
        )

        steps = plan.graph.steps
        assert [(steps[index].key, key) for index, key in plan.split.pulled] == [
            (None, "title")
        ]
        assert None in _keys(plan, plan.split.shell)
        assert _keys(plan, plan.split.job(LEAF_LOADING)) == {"body", "extra"}

    def test_a_keyless_callable_the_shell_runs_pulls_nothing_more(
        self, layered_registry
    ) -> None:
        layered_registry.register_context(
            MID, None, lambda: {"title": "T"}, inherit_context=True
        )

        plan = _plan(
            layered_registry, _loading(0, LEAF_LOADING), metadata=frozenset({"title"})
        )

        assert plan.split.pulled == ()


class TestPlan:
    """The plan answers what the checks and the shell ask of it."""

    def test_the_gated_keys_are_those_only_a_job_provides(
        self, layered_registry
    ) -> None:
        plan = _plan(layered_registry, _loading(0, LEAF_LOADING))

        assert set(plan.gated()) == {"body", "extra"}

    def test_a_keyless_job_callable_provides_no_gated_key(
        self, layered_registry
    ) -> None:
        layered_registry.register_context(LEAF, None, lambda: {"title": "T"})

        plan = _plan(layered_registry, _loading(0, LEAF_LOADING))

        assert set(plan.gated()) == {"body", "extra"}

    @pytest.mark.parametrize(("group", "level"), [(-1, -1), (0, 2), (1, 1), (5, -1)])
    def test_the_failed_level_reads_the_blamed_group(
        self, layered_registry, group: int, level: int
    ) -> None:
        plan = _plan(layered_registry, _loading(0, LEAF_LOADING))
        blamed = Blame()
        blamed.group = group

        assert plan.failed_level(blamed) == level

    def test_awaits_tells_whether_a_step_is_async(self, layered_registry) -> None:
        async def later() -> str:
            return "L"

        layered_registry.register_context(LEAF, "later", later)
        plan = _plan(layered_registry, _loading(0, LEAF_LOADING))

        assert plan.awaits(plan.split.job(LEAF_LOADING)) is True
        assert plan.awaits(plan.split.shell) is False

    def test_a_split_holds_its_parts(self) -> None:
        split = Split(frozenset({0}), ((LEAF_LOADING, frozenset({1})),))

        assert split.job(LEAF_LOADING) == frozenset({1})
        assert split.guards == ()


class TestNoteSlow:
    """A slow shell names its slowest callable under `DEBUG`."""

    @pytest.fixture()
    def plan(self, layered_registry) -> SplitPlan:
        return _plan(layered_registry, _loading(1, MID_LOADING))

    @pytest.mark.parametrize(
        ("timings", "elapsed"), [(None, 1.0), ({}, 1.0), ({0: 0.1}, SLOW_SHELL)]
    )
    def test_a_fast_or_untimed_shell_logs_nothing(
        self, plan, caplog, timings, elapsed
    ) -> None:
        with caplog.at_level(logging.DEBUG, "next.pages.gating"):
            note_slow(plan, LEAF, timings, elapsed)

        assert logged(caplog, "next.pages.gating") == []

    def test_a_callable_of_the_boundary_directory_is_named_as_such(
        self, plan, caplog
    ) -> None:
        with caplog.at_level(logging.DEBUG, "next.pages.gating"):
            note_slow(plan, LEAF, {0: 0.01, 1: 0.3}, 0.31)

        message = logged(caplog, "next.pages.gating")[0].getMessage()
        assert "'<lambda>'" in message
        assert "belongs to the directory of a loading.djx" in message

    def test_a_callable_above_every_boundary_is_named_as_such(
        self, plan, caplog
    ) -> None:
        with caplog.at_level(logging.DEBUG, "next.pages.gating"):
            note_slow(plan, LEAF, {0: 0.3, 1: 0.01}, 0.31)

        message = logged(caplog, "next.pages.gating")[0].getMessage()
        assert "sits above every loading.djx" in message


def _gate(
    layered_registry: PageContextRegistry, *boundaries: PageBoundary
) -> ShellGate:
    plan = _plan(layered_registry, *boundaries)
    results = run_phase(
        plan.graph,
        LEAF,
        Phase(plan.split.shell, {}),
        request=None,
        url_kwargs={},
        dep_cache={},
    )
    chain = BoundaryChain.of(boundaries)
    taken = merged(plan.graph, LEAF, results)
    return ShellGate(plan, chain, LEAF, None, {}, {}, results, taken, frozenset())


class TestGate:
    """Each page boundary job runs its own callables over what the shell took."""

    def test_the_level_of_a_boundary_reads_from_its_file(
        self, layered_registry
    ) -> None:
        gate = _gate(layered_registry, _loading(0, LEAF_LOADING))

        assert gate.level(LEAF_LOADING) == 0
        assert gate.level(MID_LOADING) is None

    def test_a_directory_below_the_boundary_sits_inside_its_job(
        self, layered_registry
    ) -> None:
        gate = _gate(layered_registry, _loading(1, MID_LOADING))

        assert gate.inside(MID_LOADING, 0) is True
        assert gate.inside(MID_LOADING, 1) is False
        assert gate.inside(LEAF_LOADING, 0) is False

    def test_the_blame_holds_the_inherited_results_then_the_failed_ones(
        self, layered_registry
    ) -> None:
        gate = _gate(layered_registry, _loading(0, LEAF_LOADING))
        failed = Blame()
        failed.settle(1, "late", "L")

        blame = gate.blame(failed)

        assert blame.settled == [
            (0, "site", "S"),
            (1, "section", "M"),
            (1, "late", "L"),
        ]
        assert gate.blame().cut(frozenset({0, 1})) == {"site": "S", "section": "M"}

    def test_a_job_adds_the_merged_context_and_the_next_gate(
        self, layered_registry
    ) -> None:
        gate = _gate(layered_registry, _loading(0, LEAF_LOADING))

        advanced = gate.advance(LEAF_LOADING)

        assert advanced.layer["extra"] == "B!"
        assert "site" not in advanced.layer
        following = advanced.layer[GATE_KEY]
        assert isinstance(following, ShellGate)
        assert set(following.results) == {0, 1, 2, 3}
        assert following.merged.context_data["site"] == "S"

    def test_a_job_with_nothing_gated_adds_nothing(self, layered_registry) -> None:
        gate = _gate(layered_registry, _loading(0, LEAF_LOADING))

        advanced = gate.advance(MID_LOADING)

        assert advanced.layer == {}
        assert advanced.published == {}

    def test_a_job_publishes_only_what_it_serialized(self, layered_registry) -> None:
        serializer = DjangoJsonSerializer()
        layered_registry.register_context(
            LEAF, "shown", lambda: 1, serialize=True, serializer=serializer
        )
        gate = _gate(layered_registry, _loading(0, LEAF_LOADING))

        advanced = gate.advance(LEAF_LOADING)

        assert advanced.published == {"shown": 1}
        assert advanced.serializers == {"shown": serializer}

    def test_an_async_callable_runs_through_the_graph(self, layered_registry) -> None:
        async def later(body: str) -> str:
            return body + "?"

        layered_registry.register_context(LEAF, "later", later)
        gate = _gate(layered_registry, _loading(0, LEAF_LOADING))

        assert gate.advance(LEAF_LOADING).layer["later"] == "B?"


_ROW_PAGE = """
from django.contrib.auth.models import Group

from next.deps import DObject
from next.pages import context


@context("shown")
def shown(group: DObject[Group]) -> str:
    return group.name
"""
_SHELL = "<!DOCTYPE html><html><head></head><body>{% template %}</body></html>"


@pytest.fixture()
def streamed_rows(tmp_path: Path, scoped_models) -> Generator[Path, None, None]:
    root = tmp_path / "pages"
    root.mkdir()
    (root / "layout.djx").write_text(_SHELL)
    shop = root / "shop"
    shop.mkdir()
    (shop / "loading.djx").write_text("<p>loading</p>")
    write_page(shop, "[int:group]", _ROW_PAGE, body="<b>{{ shown }}</b>")
    with bound_dependency(SCOPE_DEPENDENCY, lambda: "t"), routed(root):
        yield root


@pytest.mark.django_db()
@pytest.mark.usefixtures("streamed_rows")
class TestStreamedRow:
    """A row the URL addresses settles before the first byte of a streamed page."""

    @pytest.mark.parametrize(
        "name", [pytest.param("other:x", id="hidden"), pytest.param(None, id="gone")]
    )
    @pytest.mark.parametrize("streamed", [True, False], ids=["streamed", "inline"])
    def test_a_row_the_scope_does_not_see_answers_404(self, name, *, streamed) -> None:
        pk = 999 if name is None else Group.objects.create(name=name).pk

        if streamed:
            with streaming():
                response = NextClient().get(f"/shop/{pk}/")
        else:
            response = NextClient().get(f"/shop/{pk}/")

        assert response.status_code == 404

    def test_a_visible_row_renders_in_the_shell(self) -> None:
        group = Group.objects.create(name="t:x")

        page = NextClient().get_stream(f"/shop/{group.pk}/")

        assert page.response.status_code == 200
        assert "<b>t:x</b>" in page.final_html()


_HIDDEN_PAGE = """
from django.http import Http404

from next.pages import context


class _Catalog:
    def find(self, slug: str) -> str:
        raise Http404(slug)


catalog = _Catalog()


@context("item")
def item() -> str:
    return catalog.find("gone")
"""


_BOT = "Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)"


@pytest.fixture()
def hidden_pages(tmp_path: Path) -> Path:
    root = tmp_path / "pages"
    root.mkdir()
    (root / "layout.djx").write_text(_SHELL)
    shop = root / "shop"
    shop.mkdir()
    (shop / "loading.djx").write_text("<p>loading</p>")
    (shop / "error.djx").write_text("<p>{{ error.kind }}</p>")
    write_page(shop, "item", _HIDDEN_PAGE, body="<b>{{ item }}</b>")
    marked = _HIDDEN_PAGE.replace('@context("item")', '@context("item", guard=True)')
    write_page(shop, "marked", marked, body="<b>{{ item }}</b>")
    return root


@pytest.mark.django_db()
class TestLateStatus:
    """Only a declared guard or a row the admission loads answers before a byte."""

    def test_an_unmarked_404_streams_as_its_error_ui(
        self, hidden_pages: Path, caplog
    ) -> None:
        with routed(hidden_pages), caplog.at_level(logging.WARNING, "next.defer"):
            page = NextClient().get_stream("/shop/item/")

        (chunk,) = page.chunks
        assert page.response.status_code == 200
        assert chunk.kind == "not_found"
        assert '<meta name="robots" content="noindex">' in page.final_html()
        (record,) = [r for r in caplog.records if "after the stream" in r.getMessage()]
        assert record.status_code == 404
        assert "guard=True" in record.getMessage()

    def test_a_bot_is_assembled_inline_and_gets_the_404(
        self, hidden_pages: Path
    ) -> None:
        with routed(hidden_pages), streaming():
            response = NextClient().get("/shop/item/", headers={"User-Agent": _BOT})

        assert response.status_code == 404

    @pytest.mark.parametrize("streamed", [True, False], ids=["streamed", "inline"])
    def test_a_marked_404_answers_404(self, hidden_pages: Path, *, streamed) -> None:
        with routed(hidden_pages):
            if streamed:
                with streaming():
                    response = NextClient().get("/shop/marked/")
            else:
                response = NextClient().get("/shop/marked/")

        assert response.status_code == 404

    def test_an_unmarked_404_answers_404_inline(self, hidden_pages: Path) -> None:
        with routed(hidden_pages):
            response = NextClient().get("/shop/item/")

        assert response.status_code == 404


_TITLED_PAGE = """
from next.pages import context


@context("title")
def title() -> str:
    return "C"
"""


def title_processor(request) -> dict[str, object]:
    return {"title": "P"}


class TestProcessorKeys:
    """A context processor wins over a key a job computes, as it does inline."""

    @pytest.mark.parametrize(
        ("deferred", "streamed"),
        [(False, False), (True, False), (True, True)],
        ids=["inline", "deferred", "streamed"],
    )
    def test_the_processor_value_shows_however_the_page_renders(
        self, tmp_path: Path, *, deferred: bool, streamed: bool
    ) -> None:
        root = tmp_path / "pages"
        root.mkdir()
        (root / "layout.djx").write_text(_SHELL)
        shop = root / "shop"
        shop.mkdir()
        if deferred:
            (shop / "loading.djx").write_text("<p>loading</p>")
        write_page(shop, "item", _TITLED_PAGE, body="<b>{{ title }}</b>")
        processors = {"context_processors": [f"{__name__}.title_processor"]}
        entry = file_router_config_entry(pages_dir=root, options=processors)
        client = NextClient()
        with routed(root, PAGE_BACKENDS=[entry]):
            if streamed:
                page = client.get_stream("/shop/item/")
                assert page.chunks
                html = page.final_html()
            else:
                html = client.get("/shop/item/").content.decode()
        assert "<b>P</b>" in html
