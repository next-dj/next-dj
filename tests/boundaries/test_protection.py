import threading
from collections.abc import Callable
from contextlib import suppress
from functools import partial

import pytest
from django.contrib.auth.models import Group
from django.db import (
    DatabaseError,
    IntegrityError,
    connection,
    connections,
    transaction,
)
from django.db.backends.signals import connection_created
from django.test.utils import CaptureQueriesContext

from next.assets import AssetCollector
from next.assets.assets import CollectedAsset
from next.boundaries import contain, protection as protection_module
from next.boundaries.calls import Addressing
from next.boundaries.failures import Boundary, BoundaryFailure, ErrorKind
from next.boundaries.protection import Protection, protect
from next.boundaries.scope import current, keep_held, render_boundaries
from next.testing import capture_signals
from next.transactions import block_hooks, on_rollback, savepoints
from tests.support.boundaries import RecordingErrorUI, raising
from tests.support.statements import statement_log


class TestJournal:
    """The failed subtree takes back its assets, notes and JS context."""

    def test_the_failed_subtree_rolls_back_and_the_error_ui_keeps(self) -> None:
        collector = AssetCollector()
        collector.add(CollectedAsset(url="/before.css", kind="css"))

        def render() -> str:
            collector.add(CollectedAsset(url="/failed.css", kind="css"))
            collector.note("zones", "failed")
            collector.add_js_context("failed", 1)
            raise ValueError

        def error_ui(error: BoundaryFailure, kind: ErrorKind) -> str:
            collector.add(CollectedAsset(url="/error.css", kind="css"))
            return "x"

        contain(
            Boundary("card", Addressing.COMPONENT, collector=collector),
            render,
            RecordingErrorUI(render=error_ui),
        )
        urls = [asset.url for asset in collector.assets_in_slot("styles")]
        assert urls == ["/before.css", "/error.css"]
        assert list(collector.notes("zones")) == []
        assert "failed" not in collector.js_context()
        assert collector._journal is None

    def test_a_success_keeps_the_assets_and_drops_the_journal(self) -> None:
        collector = AssetCollector()

        def render() -> str:
            collector.add(CollectedAsset(url="/kept.css", kind="css"))
            return "ok"

        contain(
            Boundary("card", Addressing.COMPONENT, collector=collector),
            render,
            RecordingErrorUI(),
        )
        assert [a.url for a in collector.assets_in_slot("styles")] == ["/kept.css"]
        assert collector._journal is None

    def test_an_inner_failure_keeps_the_outer_assets(self) -> None:
        collector = AssetCollector()

        def outer_render() -> str:
            collector.add(CollectedAsset(url="/outer.css", kind="css"))
            return contain(
                Boundary("inner", Addressing.COMPONENT, collector=collector),
                raising(ValueError()),
                RecordingErrorUI(),
            )

        contain(
            Boundary("outer", Addressing.COMPONENT, collector=collector),
            outer_render,
            RecordingErrorUI(),
        )
        assert [a.url for a in collector.assets_in_slot("styles")] == ["/outer.css"]


def _write(name: str) -> Callable[[], str]:
    def render() -> str:
        Group.objects.create(name=name)
        return ""

    return render


def _write_then_fail(*names: str) -> Callable[[], str]:
    def render() -> str:
        for name in names:
            Group.objects.create(name=name)
        raise ValueError(names)

    return render


def _error_ui_writes(name: str) -> RecordingErrorUI:
    def render(error: BoundaryFailure, kind: ErrorKind) -> str:
        Group.objects.create(name=name)
        return str(Group.objects.count())

    return RecordingErrorUI(render=render)


def _bulk_create_then_fail() -> str:
    Group.objects.bulk_create([Group(name="bulk"), Group(pk=10**6, name="keyed")])
    raise ValueError


def _durable_then(*, fails: bool) -> Callable[[], str]:
    def render() -> str:
        with transaction.atomic(durable=True):
            Group.objects.create(name="durable")
        if fails:
            raise ValueError
        return "card"

    return render


@pytest.mark.django_db()
class TestDurableBlockUnderATestCase:
    """A durable block nests in a boundary as it nests in the test case alone."""

    def test_a_kept_subtree_keeps_its_durable_writes(self) -> None:
        html = contain(
            Boundary("card", Addressing.COMPONENT),
            _durable_then(fails=False),
            RecordingErrorUI(),
        )
        assert html == "card"
        assert list(Group.objects.values_list("name", flat=True)) == ["durable"]

    def test_a_failed_subtree_renders_the_error_ui(self) -> None:
        html = contain(
            Boundary("card", Addressing.COMPONENT),
            _durable_then(fails=True),
            RecordingErrorUI(),
        )
        assert "<p>sorry</p>" in html
        assert not Group.objects.exists()


@pytest.mark.django_db()
class TestSavepointInsideAnAtomicBlock:
    """Inside a request transaction the failed subtree rolls back to its savepoint."""

    def test_the_failed_writes_roll_back_and_the_error_ui_writes_stay(self) -> None:
        with transaction.atomic():
            Group.objects.create(name="before")
            html = contain(
                Boundary("card", Addressing.COMPONENT),
                _write_then_fail("one", "two"),
                _error_ui_writes("error-ui"),
            )
            names = set(Group.objects.values_list("name", flat=True))
        assert names == {"before", "error-ui"}
        assert ">2</div>" in html

    def test_a_query_free_subtree_takes_its_savepoint_on_entry(self) -> None:
        with transaction.atomic(), statement_log() as log:
            contain(
                Boundary("card", Addressing.COMPONENT),
                raising(ValueError()),
                RecordingErrorUI(),
            )
            contain(
                Boundary("card", Addressing.COMPONENT), lambda: "ok", RecordingErrorUI()
            )
        assert log == [
            "SAVEPOINT sp",
            "ROLLBACK TO SAVEPOINT sp",
            "RELEASE SAVEPOINT sp",
            "SAVEPOINT sp",
            "RELEASE SAVEPOINT sp",
        ]

    def test_a_first_bulk_create_still_renders_the_error_ui(self) -> None:
        with transaction.atomic():
            Group.objects.create(name="before")
            html = contain(
                Boundary("card", Addressing.COMPONENT),
                _bulk_create_then_fail,
                RecordingErrorUI(),
            )
            assert not transaction.get_rollback()
            names = list(Group.objects.values_list("name", flat=True))
        assert names == ["before"]
        assert "<p>sorry</p>" in html

    def test_a_kept_subtree_keeps_its_writes(self) -> None:
        with transaction.atomic():
            contain(
                Boundary("card", Addressing.COMPONENT),
                _write("kept"),
                RecordingErrorUI(),
            )
            assert Group.objects.filter(name="kept").exists()

    def test_reading_rows_inside_a_boundary_share_its_one_savepoint(self) -> None:
        def row() -> str:
            list(Group.objects.all())
            return "r"

        def page() -> str:
            return "".join(
                contain(Boundary("row", Addressing.COMPONENT), row, RecordingErrorUI())
                for _ in range(100)
            )

        with transaction.atomic(), CaptureQueriesContext(connection) as queries:
            contain(Boundary("page", Addressing.PAGE), page, RecordingErrorUI())
        leads = [q["sql"].split()[0] for q in queries.captured_queries]
        assert leads == ["SAVEPOINT", *["SELECT"] * 100, "RELEASE"]

    def test_a_failed_read_without_a_savepoint_is_held_by_the_boundary_above(
        self,
    ) -> None:
        def broken_row() -> str:
            with connection.cursor() as cursor:
                cursor.execute("SELECT * FROM next_missing_table")
            return "r"

        def page() -> str:
            Group.objects.create(name="page")
            return contain(
                Boundary("row", Addressing.COMPONENT),
                broken_row,
                RecordingErrorUI("row"),
            )

        with transaction.atomic():
            html = contain(
                Boundary("page", Addressing.PAGE), page, RecordingErrorUI("<p>page</p>")
            )
            Group.objects.create(name="after")
        assert "<p>page</p>" in html
        assert list(Group.objects.values_list("name", flat=True)) == ["after"]


def _savepoints(queries: CaptureQueriesContext) -> list[str]:
    """Name each savepoint statement's target by the order it was created in."""
    order: dict[str, int] = {}
    named: list[str] = []
    for query in queries.captured_queries:
        words = query["sql"].split()
        if words[0] in {"SAVEPOINT", "RELEASE", "ROLLBACK"}:
            number = order.setdefault(words[-1], len(order) + 1)
            named.append(f"{words[0]} {number}")
    return named


def _caught_then_fail() -> str:
    with suppress(LookupError), transaction.atomic():
        Group.objects.create(name="caught")
        raise LookupError
    Group.objects.create(name="card")
    raise ValueError


def _page(card: Callable[[], str], *, fails: bool = False) -> Callable[[], str]:
    def render() -> str:
        Group.objects.create(name="page")
        html = contain(
            Boundary("card", Addressing.COMPONENT),
            card,
            RecordingErrorUI("<p>card</p>"),
        )
        if fails:
            raise ValueError
        return html

    return render


def _get_or_create() -> str:
    Group.objects.get_or_create(name="card")
    return "card"


@pytest.mark.django_db(transaction=True)
class TestApplicationBlocksInsideNestedBoundaries:
    """An inner boundary's savepoint is never nested inside an application block."""

    def _render(self, render: Callable[[], str]) -> tuple[str, list[str]]:
        with transaction.atomic(), CaptureQueriesContext(connection) as queries:
            html = contain(
                Boundary("page", Addressing.PAGE),
                render,
                RecordingErrorUI("<p>page</p>"),
            )
        return html, _savepoints(queries)

    def test_a_first_get_or_create_keeps_every_savepoint_valid(self) -> None:
        html, savepoints = self._render(_page(_get_or_create))
        assert html == "card"
        assert savepoints == [
            "SAVEPOINT 1",
            "SAVEPOINT 2",
            "SAVEPOINT 3",
            "RELEASE 3",
            "RELEASE 2",
            "RELEASE 1",
        ]
        assert set(Group.objects.values_list("name", flat=True)) == {"page", "card"}

    def test_a_failing_card_after_a_caught_block_undoes_only_its_writes(self) -> None:
        html, savepoints = self._render(_page(_caught_then_fail))
        assert "<p>card</p>" in html
        assert savepoints == [
            "SAVEPOINT 1",
            "SAVEPOINT 2",
            "SAVEPOINT 3",
            "ROLLBACK 3",
            "RELEASE 3",
            "ROLLBACK 2",
            "RELEASE 2",
            "RELEASE 1",
        ]
        assert list(Group.objects.values_list("name", flat=True)) == ["page"]

    def test_a_failing_page_undoes_the_get_or_create_of_its_card(self) -> None:
        html, savepoints = self._render(_page(_get_or_create, fails=True))
        assert "<p>page</p>" in html
        assert savepoints == [
            "SAVEPOINT 1",
            "SAVEPOINT 2",
            "SAVEPOINT 3",
            "RELEASE 3",
            "RELEASE 2",
            "ROLLBACK 1",
            "RELEASE 1",
        ]
        assert list(Group.objects.values_list("name", flat=True)) == []

    def test_a_read_only_page_in_autocommit_takes_no_savepoint(self) -> None:
        def card() -> str:
            list(Group.objects.all())
            return "card"

        def page() -> str:
            list(Group.objects.all())
            return contain(
                Boundary("card", Addressing.COMPONENT), card, RecordingErrorUI()
            )

        with CaptureQueriesContext(connection) as queries:
            contain(Boundary("page", Addressing.PAGE), page, RecordingErrorUI())
        assert _savepoints(queries) == []
        assert len(queries.captured_queries) == 2


def test_a_render_without_queries_opens_no_connection() -> None:
    held: list[list[str]] = []

    def render() -> None:
        with render_boundaries():
            contain(
                Boundary("page", Addressing.PAGE),
                lambda: contain(
                    Boundary("row", Addressing.COMPONENT),
                    lambda: "r",
                    RecordingErrorUI(),
                ),
                RecordingErrorUI(),
            )
        held.append([c.alias for c in connections.all(initialized_only=True)])

    with capture_signals(connection_created) as created:
        worker = threading.Thread(target=render)
        worker.start()
        worker.join()
    assert held == [[]]
    assert created.events == []


@pytest.mark.django_db(transaction=True)
class TestAutocommit:
    """In autocommit a boundary opens no transaction, so a failed subtree keeps its writes."""

    def test_the_writes_of_a_failed_subtree_stay_beside_the_error_ui(self) -> None:
        def render() -> str:
            Group.objects.create(name="one")
            assert not connection.in_atomic_block
            assert connection.execute_wrappers == []
            raise ValueError

        html = contain(
            Boundary("card", Addressing.COMPONENT), render, _error_ui_writes("error-ui")
        )
        assert ">2</div>" in html
        assert sorted(Group.objects.values_list("name", flat=True)) == [
            "error-ui",
            "one",
        ]

    def test_a_block_opened_inside_the_render_is_protected(self) -> None:
        def nested() -> str:
            with transaction.atomic():
                return contain(
                    Boundary("inner", Addressing.COMPONENT),
                    _write_then_fail("inner"),
                    RecordingErrorUI(),
                )

        contain(Boundary("outer", Addressing.COMPONENT), nested, RecordingErrorUI())
        assert list(Group.objects.values_list("name", flat=True)) == []

    def test_a_read_only_subtree_opens_no_transaction(self) -> None:
        def render() -> str:
            list(Group.objects.all())
            raise ValueError

        with CaptureQueriesContext(connection) as queries:
            contain(Boundary("card", Addressing.COMPONENT), render, RecordingErrorUI())
        assert [q["sql"].split()[0] for q in queries.captured_queries] == ["SELECT"]


@pytest.mark.django_db(transaction=True)
class TestProtect:
    """Work outside a template undoes its writes inside a transaction alone."""

    def test_in_autocommit_an_undone_protection_keeps_the_writes(self) -> None:
        protection = protect()
        Group.objects.create(name="one")
        assert protection.undo()
        assert list(Group.objects.values_list("name", flat=True)) == ["one"]

    def test_in_a_transaction_an_undone_protection_rolls_the_writes_back(self) -> None:
        with transaction.atomic():
            protection = protect()
            Group.objects.create(name="one")
            assert protection.undo()
            Group.objects.create(name="after")
        assert list(Group.objects.values_list("name", flat=True)) == ["after"]

    def test_a_kept_protection_keeps_the_writes(self) -> None:
        with transaction.atomic():
            protection = protect()
            Group.objects.create(name="kept")
            protection.keep()
        assert list(Group.objects.values_list("name", flat=True)) == ["kept"]


def _hooked(name: str, undone: list[str]) -> None:
    """Write a row and set the hook that takes back what went with it."""
    on_rollback(partial(undone.append, name))
    Group.objects.create(name=name)


@pytest.mark.django_db(transaction=True)
class TestOverlap:
    """A part drawn around a page level opens after it and closes later.

    Each keeps or loses its own rows, and only the lost ones call for their hooks.
    """

    @pytest.mark.parametrize("caught", [False, True], ids=["clean", "caught"])
    @pytest.mark.parametrize("around", [False, True], ids=["nested", "around"])
    @pytest.mark.parametrize("fails", [False, True], ids=["kept", "failed"])
    def test_two(self, *, around: bool, fails: bool, caught: bool) -> None:
        undone: list[str] = []
        with block_hooks(transaction.atomic()):
            level = protect()
            _hooked("level", undone)
            part = protect()
            _hooked("part", undone)
            if caught:
                with suppress(IntegrityError):
                    Group.objects.create(name="level")
            if around:
                level.keep()
                _hooked("late", undone)
            if fails:
                assert part.undo()
            else:
                part.keep()
            if not around:
                level.keep()
        lost = {"part"} if fails or caught else set()
        if around and fails:
            lost.add("late")
        rows = {"level", "part", "late"} if around else {"level", "part"}
        assert set(undone) == lost
        assert set(_names()) == rows - lost

    @pytest.mark.parametrize("ending", ["inner", "level", "none"])
    def test_three(self, ending: str) -> None:
        undone: list[str] = []
        with block_hooks(transaction.atomic()):
            before = len(connection.savepoint_ids)
            first = protect()
            _hooked("first", undone)
            level = protect()
            _hooked("level", undone)
            outer = protect()
            _hooked("outer", undone)
            inner = protect()
            _hooked("inner", undone)
            level.keep()
            if ending == "level":
                assert first.undo()
            if ending == "inner":
                assert inner.undo()
            else:
                inner.keep()
            outer.keep()
            if ending != "level":
                first.keep()
            assert len(connection.savepoint_ids) == before
        rows = {"first", "level", "outer", "inner"}
        lost = {"inner": {"inner"}, "level": rows, "none": set()}[ending]
        assert set(undone) == lost
        assert set(_names()) == rows - lost

    def test_a_second_error_takes_back_no_part_that_is_kept_already(self) -> None:
        undone: list[str] = []
        with block_hooks(transaction.atomic()):
            before = len(connection.savepoint_ids)
            parts = {}
            for name in ("section", "leaf", "shell"):
                parts[name] = protect()
                _hooked(name, undone)
            parts["leaf"].keep()
            with suppress(IntegrityError):
                Group.objects.create(name="leaf")
            parts["section"].keep()
            # The save fails ahead of any statement, inside a block without a savepoint.
            with suppress(ValueError):
                Group(id="x", name="unsaved").save()
            parts["shell"].keep()
            assert len(connection.savepoint_ids) == before
        assert undone == ["shell"]
        assert _names() == ["leaf", "section"]

    @pytest.mark.parametrize("fails", [False, True], ids=["kept", "failed"])
    def test_a_block_of_the_project_open_as_the_level_closes(
        self, *, fails: bool
    ) -> None:
        undone: list[str] = []
        with block_hooks(transaction.atomic()):
            level = protect()
            _hooked("level", undone)
            part = protect()
            _hooked("part", undone)
            with transaction.atomic():
                with suppress(IntegrityError):
                    Group.objects.create(name="level")
                level.keep()
            if fails:
                assert part.undo()
            else:
                part.keep()
        assert undone == (["part"] if fails else [])
        assert _names() == (["level"] if fails else ["level", "part"])


def _names() -> list[str]:
    return sorted(Group.objects.values_list("name", flat=True))


def _hold_two_levels() -> tuple[Protection, Protection]:
    """Open an outer and an inner level in the render, each with one write."""
    state = current()
    assert state is not None
    outer = state.holding().open("outer")
    Group.objects.create(name="outer")
    inner = state.holding().open("inner")
    Group.objects.create(name="inner")
    return outer, inner


def _render_two_levels(*, fails: bool) -> None:
    with render_boundaries():
        _hold_two_levels()
        if fails:
            msg = "render failed"
            raise ValueError(msg)


@pytest.mark.django_db(transaction=True)
class TestHeldLevels:
    """A level closes the ones opened inside it first, and the render closes the rest."""

    def test_a_level_no_part_took_is_kept_with_the_render(self) -> None:
        with transaction.atomic():
            _render_two_levels(fails=False)
            assert connection.savepoint_ids == []
        assert _names() == ["inner", "outer"]

    def test_a_level_no_part_took_is_undone_with_a_failed_render(self) -> None:
        with transaction.atomic():
            with pytest.raises(ValueError, match="render failed"):
                _render_two_levels(fails=True)
            Group.objects.create(name="after")
        assert _names() == ["after"]

    @pytest.mark.parametrize(
        ("close", "expected"),
        [
            pytest.param(Protection.keep, ["inner", "outer"], id="keep"),
            pytest.param(Protection.undo, [], id="undo"),
        ],
    )
    def test_the_outer_level_closes_the_inner_one_first(
        self, close: Callable[[Protection], object], expected: list[str]
    ) -> None:
        with transaction.atomic(), render_boundaries():
            outer, _ = _hold_two_levels()
            close(outer)
            assert connection.savepoint_ids == []
        assert _names() == expected

    def test_an_inner_level_that_fails_to_close_undoes_the_outer_one(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def refuse(*args: object) -> None:
            raise DatabaseError

        with transaction.atomic(), render_boundaries():
            outer, _ = _hold_two_levels()
            with monkeypatch.context() as patch:
                patch.setattr(type(connections["default"]), "savepoint_commit", refuse)
                with pytest.raises(DatabaseError):
                    outer.keep()
            assert connection.savepoint_ids == []
        assert _names() == []

    @pytest.mark.parametrize(
        ("key", "expected"),
        [
            pytest.param(None, ["inner", "outer"], id="every-level"),
            pytest.param("outer", ["inner", "outer"], id="outer"),
            pytest.param("inner", ["inner"], id="inner"),
            pytest.param("missing", [], id="missing"),
        ],
    )
    def test_a_kept_level_leaves_no_part_to_undo_it(
        self, key: str | None, expected: list[str]
    ) -> None:
        with transaction.atomic(), render_boundaries():
            _hold_two_levels()
            keep_held(key)
            held = current().holding()
            assert [
                name for name in ("inner", "outer") if held.claim(name, None) is None
            ] == expected

    def test_nothing_is_kept_outside_a_render(self) -> None:
        keep_held()
        assert current() is None

    def test_a_part_takes_the_innermost_level_of_its_name(self) -> None:
        with transaction.atomic(), render_boundaries():
            state = current()
            assert state is not None
            held = state.holding()
            first, second = held.open("same"), held.open("same")
            assert held.claim("same", None) is second
            second.keep()
            assert held.claim("same", None) is first
            assert held.claim("other", None) is None


def test_each_protection_probes_and_an_empty_probe_opens_no_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    probes: list[int] = []
    monkeypatch.setattr(
        protection_module, "probe_atomic_aliases", lambda: probes.append(1) or ()
    )
    with render_boundaries():
        protect().keep()
        assert protect().undo()
        assert savepoints._local.get().session is None
    assert probes == [1, 1]
