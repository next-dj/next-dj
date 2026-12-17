from pathlib import Path

import pytest
from django.test import RequestFactory

from next.intercept import Intercept, intercepts
from next.pages import page
from next.partial.intercept import pick_intercept, served_page
from tests.support import write_page
from tests.support.access import PAGE_HEAD
from tests.support.cases.intercepts import PICK_CASES, PickCase, zone_body
from tests.support.partial_requests import partial_meta


pytestmark = pytest.mark.django_db


def _page(root: Path, trail: str, body: str, source: str = PAGE_HEAD) -> Path:
    return write_page(root, trail, source, body=body)


def _rule(target: Path, file: Path) -> Intercept:
    return Intercept(target, file, "(.)")


class TestPickIntercept:
    """The rule serving a zone is chosen from the declared zones, never a render."""

    @pytest.mark.parametrize("case", PICK_CASES, ids=lambda case: case.id)
    def test_the_rule_the_zones_select(self, root: Path, case: PickCase) -> None:
        target = _page(root, "photo", case.target)
        files = [_page(root, f"rule{i}", body) for i, body in enumerate(case.rules)]
        intercepts.publish(root, [_rule(target, file) for file in files])

        picked = pick_intercept(target, case.zones)

        expected = None if case.winner is None else files[case.winner]
        assert (picked.file if picked else None) == expected

    def test_a_miss_reads_no_template(
        self, root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        target = _page(root, "photo", "")
        other = _page(root, "other", zone_body("a"))
        intercepts.publish(root, [_rule(other, other)])
        reads: list[Path] = []
        monkeypatch.setattr(page, "composed_template_for", reads.append)

        assert pick_intercept(target, ("a",)) is None
        assert reads == []

    def test_no_zone_asked_reads_no_template(
        self, root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        target = _page(root, "photo", "")
        rule = _page(root, "rule", zone_body("a"))
        intercepts.publish(root, [_rule(target, rule)])
        reads: list[Path] = []
        monkeypatch.setattr(page, "composed_template_for", reads.append)

        assert pick_intercept(target, ()) is None
        assert reads == []


class TestServedPage:
    """The served page follows the zones a request names, whatever its method."""

    @pytest.mark.parametrize("method", ["get", "post"])
    @pytest.mark.parametrize("case", PICK_CASES, ids=lambda case: case.id)
    def test_the_page_the_zones_select(
        self, root: Path, case: PickCase, method: str
    ) -> None:
        target = _page(root, "photo", case.target)
        files = [_page(root, f"rule{i}", body) for i, body in enumerate(case.rules)]
        intercepts.publish(root, [_rule(target, file) for file in files])
        meta = partial_meta(zones=",".join(case.zones) or None)
        request = getattr(RequestFactory(), method)("/photo/", **meta)

        served = served_page(request, target)

        assert served == (target if case.winner is None else files[case.winner])
