from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

import pytest
from django.contrib.auth.models import Group, Permission
from django.core.exceptions import ImproperlyConfigured
from django.db import connection
from django.http import HttpRequest, HttpResponse
from django.test.utils import CaptureQueriesContext

from next.deps.objects import SCOPE_DEPENDENCY
from next.pages import PageContextCycleError, page
from next.pages.checks.intercepts import check_intercept_url_kwargs
from next.pages.signals import page_access_denied
from next.testing import NextClient, capture_signals, envelope_of
from tests.support import bound_dependency, routed, write_page
from tests.support.cases.admission import (
    ASKS_ORG,
    GIVES_GROUP,
    GIVES_HEAD,
    GIVES_MEMBER,
    GIVES_ORG,
    GIVES_PARENT,
    RAN,
    coloured,
)


pytestmark = pytest.mark.django_db

_TARGET = (
    GIVES_HEAD
    + """
from django.http import HttpResponse

from next.forms import action


@action("photo_save")
def photo_save() -> HttpResponse:
    RAN.append("handler")
    return HttpResponse("saved")
"""
)
_REVOKES = """
from django.http import HttpRequest

from next.forms import action
from next.partial import Patches


@action("photo_save")
def photo_save(request: HttpRequest) -> object:
    RAN.append("handler")
    return Patches(request).morph(zone="peek").response()
"""
_REVOKED = """

@context("gate", guard=True, inherit_context=True)
def gate() -> str:
    RAN.append("asked")
    if "handler" in RAN:
        {refuses}
    return "in"
"""
_PEEK = (
    '{% zone "peek" %}org={{ org }}|member={{ member }}|'
    '{% form "photo_save" zone="peek" %}{% endform %}{% endzone %}'
)
_REDIRECT = 'return HttpResponseRedirect("/elsewhere/")'


def _org(name: str) -> str:
    return GIVES_ORG.format(org=name)


def _asks(admits: str, refuses: str = "raise PermissionDenied") -> str:
    return ASKS_ORG.format(admits=admits, refuses=refuses)


def _noted(name: str, parameter: str, shown: str = "") -> str:
    """Return a guard step passed down that notes `name` and what it was handed."""
    return f"""

@context("{name}", guard=True, inherit_context=True)
def {name}({parameter}) -> str:
    RAN.append(f"{name} {shown}")
    return "in"
"""


class _Site:
    """A target with an action, the modal over it and the `page.py` files around."""

    def __init__(
        self, root: Path, target: str, modal: str, own: str = "", head: str = _TARGET
    ) -> None:
        self.root = root
        self.target = write_page(root, target, head + own, body="target")
        self.modal = write_page(root, modal, GIVES_HEAD, body=_PEEK)
        self.client = NextClient(raise_request_exception=False)

    def declare(self, trail: str, source: str) -> None:
        write_page(self.root, trail, GIVES_HEAD + source, body="page")

    @contextmanager
    def served(self) -> Generator[NextClient]:
        RAN.clear()
        with routed(self.root):
            yield self.client

    def zone(self, url: str) -> HttpResponse:
        return self.client.get_zones(url, "peek")

    def post(self, url: str) -> HttpResponse:
        return self.client.post_action(
            "photo_save", {}, origin=url, page=self.target.parent, partial="peek"
        )


_SENDS = pytest.mark.parametrize("send", ["zone", "post"])
_COLOURS = pytest.mark.parametrize("colour", ["sync", "async"])


class TestGuardOfTheSection:
    """A guard step passed down above the marker answers for the modal below it."""

    @pytest.fixture()
    def site(self, tmp_path: Path) -> _Site:
        site = _Site(tmp_path, "app/photo", "app/feed/(..)photo")
        site.declare("app", _org("outer"))
        return site

    @_SENDS
    @_COLOURS
    @pytest.mark.parametrize(
        ("source", "statuses"),
        [
            pytest.param(_asks("near"), {"zone": 200, "post": 200}, id="admitted"),
            pytest.param(_asks("outer"), {"zone": 403, "post": 403}, id="refused"),
            pytest.param(
                _asks("outer", _REDIRECT), {"zone": 302, "post": 200}, id="redirected"
            ),
        ],
    )
    def test_it_answers_with_the_values_of_the_section(
        self, site: _Site, send: str, colour: str, source: str, statuses: dict[str, int]
    ) -> None:
        site.declare("app", coloured(_org("outer"), colour))
        site.declare("app/feed", coloured(_org("near") + source, colour))

        with site.served():
            response = getattr(site, send)("/app/photo/")

        assert response.status_code == statuses[send]
        assert [name for name in RAN if name.startswith("asked")] == ["asked near"]
        admitted = source == _asks("near")
        assert ("handler" in RAN) is (send == "post" and admitted)

    def test_the_modal_gets_no_value_of_the_section(self, site: _Site) -> None:
        site.declare("app/feed", _org("near") + _asks("near"))

        with site.served():
            html = envelope_of(site.zone("/app/photo/")).html_for_zone("peek")

        assert "org=outer|member=|" in html

    def test_a_guard_the_section_keeps_leaves_the_modal_open(self, site: _Site) -> None:
        kept = _asks("nobody").replace(", inherit_context=True", "")
        site.declare("app/feed", kept)

        with site.served():
            assert site.zone("/app/photo/").status_code == 200
            assert page.guarded(site.modal) is False

    @pytest.mark.parametrize(
        ("refuses", "reason"),
        [
            pytest.param("raise PermissionDenied", "permission", id="raised"),
            pytest.param(_REDIRECT, "guard", id="answered"),
        ],
    )
    def test_the_refusal_is_the_one_of_the_modal(
        self, site: _Site, refuses: str, reason: str
    ) -> None:
        site.declare("app/feed", _org("near") + _asks("outer", refuses))

        with site.served(), capture_signals(page_access_denied) as recorder:
            site.zone("/app/photo/")
            asked = (page.guarded(site.modal), page.personal(site.modal))

        assert asked == (True, True)
        [event] = recorder.events
        assert event.kwargs["file_path"] == site.modal
        assert event.kwargs["reason"] == reason


class TestSharedLine:
    """A file over the section and the target runs once for both."""

    @_COLOURS
    def test_a_shared_guard_is_asked_once(self, tmp_path: Path, colour: str) -> None:
        site = _Site(tmp_path, "app/photo", "app/feed/(..)photo")
        top = _noted("top", "org: str", "{org}")
        site.declare("app", coloured(_org("near") + top, colour))
        site.declare("app/feed", _noted("section", "org: str", "{org}"))

        with site.served():
            assert site.zone("/app/photo/").status_code == 200

        assert RAN == ["near", "top near", "section near"]

    def test_a_value_both_read_is_given_once(self, tmp_path: Path) -> None:
        site = _Site(tmp_path, "app/photo", "app/feed/(..)photo")
        site.declare("app", _org("outer"))
        site.declare("app/feed", _asks("outer"))

        with site.served():
            assert site.zone("/app/photo/").status_code == 200

        assert RAN == ["outer", "asked outer"]

    @pytest.mark.parametrize(
        ("admits", "status"), [("outer", 200), ("near", 403)], ids=["right", "wrong"]
    )
    def test_a_target_over_its_section_keeps_its_values_to_itself(
        self, tmp_path: Path, admits: str, status: int
    ) -> None:
        near = _org("near")
        site = _Site(tmp_path, "app/deck", "app/deck/side/(..)(..)deck", near)
        site.declare("app", _org("outer"))
        site.declare("app/deck/side", _asks(admits))

        with site.served() as client:
            own = client.get("/app/deck/side/").status_code
            modal = site.zone("/app/deck/").status_code

        assert (own, modal) == (status, status)


def _member(org: str = "none") -> str:
    return f"member of {org}"


def _judges(name: str, admits: str = "", options: str = ", guard=True") -> str:
    """Return a callable reading the `member` dependency, refusing all but `admits`."""
    refuses = (
        f'    if member != "member of {admits}":\n        raise PermissionDenied\n'
        if admits
        else ""
    )
    return f"""

@context("{name}"{options})
def {name}(member: str = Depends("member")) -> str:
    RAN.append(f"{name} {{member}}")
{refuses}    return member
"""


_PASSED = ", guard=True, inherit_context=True"


class TestDependencyOfTheSection:
    """A `Depends` value follows the context it reads, so neither side lends its own."""

    @staticmethod
    def _site(root: Path, own: str, section: str) -> _Site:
        kept = _org("photo").replace(", inherit_context=True", "")
        site = _Site(root, "app/photo", "app/feed/(..)photo", kept + own)
        site.declare("app/feed", _org("feed") + section)
        return site

    @_SENDS
    @pytest.mark.parametrize(
        ("admits", "status"), [("feed", 200), ("photo", 403)], ids=["right", "wrong"]
    )
    def test_the_section_judges_its_own_value(
        self, tmp_path: Path, send: str, admits: str, status: int
    ) -> None:
        section = _judges("gate", admits, _PASSED)
        site = self._site(tmp_path, _judges("own"), section)

        with bound_dependency("member", _member), site.served() as client:
            own = client.get("/app/feed/").status_code
            RAN.clear()
            modal = getattr(site, send)("/app/photo/").status_code

        assert (own, modal) == (status, status)
        assert "own member of photo" in RAN
        assert "gate member of feed" in RAN
        assert ("handler" in RAN) is (send == "post" and status == 200)

    def test_the_modal_reads_no_value_of_the_section(self, tmp_path: Path) -> None:
        plan = _judges("plan", options="")
        site = self._site(tmp_path, plan, _judges("gate", "feed", _PASSED))
        write_page(
            tmp_path,
            "app/feed/(..)photo",
            GIVES_HEAD,
            body='{% zone "peek" %}plan={{ plan }}|{% endzone %}',
        )

        with bound_dependency("member", _member), site.served():
            html = envelope_of(site.zone("/app/photo/")).html_for_zone("peek")

        assert "plan=member of photo|" in html


class TestSectionAfterAHandler:
    """A render after the handler asks the section again, as it asks the modal."""

    @_COLOURS
    @pytest.mark.parametrize("place", ["app", "app/feed", "app/feed/(..)photo"])
    @pytest.mark.parametrize(
        ("refuses", "status"),
        [("raise PermissionDenied", 403), ("raise Http404", 404)],
        ids=["forbidden", "missing"],
    )
    def test_a_check_the_handler_turned_refuses_the_zone(
        self, tmp_path: Path, colour: str, place: str, refuses: str, status: int
    ) -> None:
        site = _Site(
            tmp_path, "app/photo", "app/feed/(..)photo", head=GIVES_HEAD + _REVOKES
        )
        gate = coloured(
            "\nfrom django.http import Http404\n" + _REVOKED.format(refuses=refuses),
            colour,
        )
        write_page(
            tmp_path, place, GIVES_HEAD + gate, body=_PEEK if "(" in place else "page"
        )

        with site.served():
            before = site.zone("/app/photo/").status_code
            RAN.clear()
            response = site.post("/app/photo/")

        assert (before, response.status_code) == (200, status)
        assert RAN == ["asked", "handler", "asked"]
        assert b"member=" not in response.content

    def test_a_section_that_still_admits_is_asked_once_more(
        self, tmp_path: Path
    ) -> None:
        site = _Site(
            tmp_path, "app/photo", "app/feed/(..)photo", head=GIVES_HEAD + _REVOKES
        )
        site.declare("app/feed", _noted("section", ""))

        with site.served():
            assert site.post("/app/photo/").status_code == 200

        assert RAN == ["section ", "handler", "section "]

    @pytest.mark.parametrize("shown", ["", "{{ org }}"], ids=["section-alone", "both"])
    def test_a_value_the_section_reads_runs_once_a_render(
        self, tmp_path: Path, shown: str
    ) -> None:
        site = _Site(
            tmp_path, "app/photo", "app/feed/(..)photo", head=GIVES_HEAD + _REVOKES
        )
        site.declare("app", _org("outer"))
        site.declare("app/feed", _asks("outer"))
        write_page(
            tmp_path,
            "app/feed/(..)photo",
            GIVES_HEAD,
            body='{% zone "peek" %}{% form "photo_save" zone="peek" %}{% endform %}'
            f"{shown}{{% endzone %}}",
        )

        with site.served():
            response = site.post("/app/photo/")

        assert RAN == ["outer", "asked outer", "handler", "outer", "asked outer"]
        assert ("outer" in envelope_of(response).html_for_zone("peek")) is bool(shown)

    def test_a_shared_guard_refuses_ahead_of_the_section(self, tmp_path: Path) -> None:
        head = GIVES_HEAD + _REVOKES.replace(
            '    RAN.append("handler")\n    return Patches(request)',
            '    patches = Patches(request).morph(zone="peek")\n'
            '    RAN.append("handler")\n    return patches',
        )
        site = _Site(tmp_path, "app/photo", "app/feed/(..)photo", head=head)
        site.declare("app", _REVOKED.format(refuses="raise PermissionDenied"))
        broken = _REVOKED.format(refuses="raise ValueError").replace("gate", "team")
        site.declare("app/feed", broken)

        with site.served():
            assert site.post("/app/photo/").status_code == 403

    @pytest.mark.parametrize(
        ("admitted", "rewritten", "asked"),
        [
            pytest.param(False, False, 2, id="never-admitted"),
            pytest.param(True, False, 1, id="admitted"),
            pytest.param(True, True, 2, id="admitted-under-other-steps"),
        ],
    )
    def test_a_render_asks_a_section_no_admission_answered_for(
        self,
        tmp_path: Path,
        http_request: HttpRequest,
        *,
        admitted: bool,
        rewritten: bool,
        asked: int,
    ) -> None:
        site = _Site(tmp_path, "app/photo", "app/feed/(..)photo")
        site.declare("app/feed", _noted("section", ""))

        with site.served() as client:
            client.get("/app/feed/")
            RAN.clear()
            if admitted:
                page.admits(site.modal, http_request, {}, {})
            if rewritten:
                page.contexts.register_context(site.modal, "late", _member)
            for _render in range(2):
                page.build_render_context(site.modal, http_request, {})

        assert (set(RAN), len(RAN)) == ({"section "}, asked)

    def test_a_shared_value_reads_the_kwargs_of_the_page_each_time(
        self, tmp_path: Path
    ) -> None:
        site = _Site(
            tmp_path,
            "app/photo/[int:pk]",
            "app/album/[int:pk]/(...)app/photo/[int:pk]",
            head=GIVES_HEAD + _REVOKES,
        )
        given = _org("{pk}").replace("def org()", "def org(pk: DUrl[int])")
        site.declare("app", given.replace('return "{pk}"', "return str(pk)"))
        site.declare("app/album/[int:pk]", _noted("section", "org: str", "{org}"))

        with site.served():
            assert site.post("/app/photo/3/").status_code == 200
            assert check_intercept_url_kwargs(None) == []

        asked = [name for name in RAN if name.startswith("section")]
        assert asked == ["section 3", "section 3"]


@pytest.mark.usefixtures("scoped_models")
class TestRowOfTheSection:
    """A row passed down above the marker is asked for with the shared kwargs."""

    @_SENDS
    @pytest.mark.parametrize(
        ("name", "statuses"),
        [
            pytest.param("mine:a", {"zone": 200, "post": 200}, id="visible"),
            pytest.param("other:a", {"zone": 404, "post": 400}, id="hidden"),
        ],
    )
    def test_a_hidden_row_refuses_the_modal(
        self, tmp_path: Path, name: str, statuses: dict[str, int], send: str
    ) -> None:
        site = _Site(
            tmp_path,
            "[int:group]/photo/[int:pk]",
            "[int:group]/feed/(..)photo/[int:pk]",
        )
        site.declare("[int:group]/feed", GIVES_GROUP)
        group = Group.objects.create(name=name)

        with bound_dependency(SCOPE_DEPENDENCY, lambda: "mine"), site.served():
            response = getattr(site, send)(f"/{group.pk}/photo/3/")

        assert response.status_code == statuses[send]
        assert ("handler" in RAN) is (send == "post" and name == "mine:a")

    @pytest.mark.parametrize(
        "guard", ["", _noted("beside", "")], ids=["alone", "beside-a-guard"]
    )
    @pytest.mark.parametrize(
        ("codename", "status"),
        [("change_group", 200), ("change_user", 404)],
        ids=["right", "foreign"],
    )
    def test_a_row_reads_a_parent_the_target_shares(
        self, tmp_path: Path, guard: str, codename: str, status: int
    ) -> None:
        top = "[int:permission]"
        site = _Site(tmp_path, f"{top}/photo", f"{top}/feed/(..)photo")
        site.declare(top, GIVES_PARENT.format(model="group"))
        site.declare(f"{top}/feed", GIVES_MEMBER + guard)
        url = f"/{Permission.objects.get(codename=codename).pk}"

        with bound_dependency(SCOPE_DEPENDENCY, lambda: "auth"), site.served():
            own = site.client.get(f"{url}/feed/").status_code
            modal = site.zone(f"{url}/photo/").status_code

        assert (own, modal) == (status, status)

    @pytest.mark.parametrize("reads", ["", "group: object"], ids=["alone", "read"])
    def test_a_row_above_both_is_loaded_once(self, tmp_path: Path, reads: str) -> None:
        top = "[int:group]"
        site = _Site(tmp_path, f"{top}/photo", f"{top}/feed/(..)photo")
        site.declare(top, GIVES_GROUP)
        site.declare(f"{top}/feed", _noted("section", reads))
        group = Group.objects.create(name="mine:a")

        with (
            bound_dependency(SCOPE_DEPENDENCY, lambda: "mine"),
            site.served(),
            CaptureQueriesContext(connection) as queries,
        ):
            status = site.zone(f"/{group.pk}/photo/").status_code

        loads = [query for query in queries if 'FROM "auth_group"' in query["sql"]]
        assert (status, len(loads)) == (200, 1)


_CIRCLE = """

@context("a", inherit_context=True, guard=True)
def a(b: object = None) -> str:
    RAN.append("a")
    return "a"


@context("b", inherit_context=True)
def b(a: object = None) -> str:
    RAN.append("b")
    return "b"
"""


@_SENDS
def test_a_circle_the_section_passes_down_refuses_the_modal(
    tmp_path: Path, send: str
) -> None:
    site = _Site(tmp_path, "app/photo", "app/feed/(..)photo")
    site.declare("app/feed", _CIRCLE)

    with site.served() as client:
        client.raise_request_exception = True
        with pytest.raises(PageContextCycleError, match="a -> b -> a"):
            getattr(site, send)("/app/photo/")

    assert RAN == []


_SPREADS_PK = """

@context(inherit_context=True)
def spread() -> dict[str, object]:
    return {"pk": "near"}
"""


class TestKwargsOfTheSection:
    """A check of the section reads the kwargs of the segments both URLs start with."""

    @staticmethod
    def _site(root: Path, segment: str, section: str, own: str = "") -> _Site:
        album = f"album/[int:{segment}]"
        modal = f"{album}/(...)photo/[int:pk]"
        site = _Site(root, "photo/[int:pk]", modal, own)
        site.declare(album, section)
        return site

    @_SENDS
    @pytest.mark.parametrize(
        ("segment", "parameter"),
        [
            pytest.param("album", "album: int", id="by-name"),
            pytest.param("album", "album: DUrl[int]", id="marker"),
            pytest.param("album", "album: int = 0", id="default"),
            pytest.param("pk", "pk: int", id="one-name-in-two-places"),
        ],
    )
    def test_a_segment_of_the_section_alone_fails_closed(
        self, tmp_path: Path, send: str, segment: str, parameter: str
    ) -> None:
        site = self._site(tmp_path, segment, _noted("section", parameter))

        with site.served() as client:
            assert getattr(site, send)("/photo/3/").status_code == 500
            client.raise_request_exception = True
            with pytest.raises(ImproperlyConfigured, match=f'URL kwarg "{segment}"'):
                getattr(site, send)("/photo/3/")

        assert RAN == []

    @pytest.mark.parametrize("parameter", ["album: int", "album: int = 0"])
    def test_a_target_without_a_segment_fails_closed_too(
        self, tmp_path: Path, parameter: str
    ) -> None:
        site = _Site(tmp_path, "photo", "album/[int:album]/(...)photo")
        site.declare("album/[int:album]", _noted("section", parameter))

        with site.served():
            assert site.zone("/photo/").status_code == 500

        assert RAN == []

    def test_a_segment_the_target_adds_below_a_shared_one_is_absent(
        self, tmp_path: Path
    ) -> None:
        photo = "photo/[int:pk]"
        site = _Site(tmp_path, f"[slug:org]/{photo}", f"[slug:org]/feed/(..){photo}")
        section = _noted("section", "org: str, pk: int = 0", "{org} {pk}")
        site.declare("[slug:org]/feed", section)

        with site.served():
            assert site.zone("/acme/photo/3/").status_code == 200

        assert RAN == ["section acme 0"]

    @pytest.mark.parametrize(
        ("section", "reader"),
        [
            pytest.param(_noted("section", "pk: int"), "section", id="by-name"),
            pytest.param(_noted("section", "pk: int = 0"), "section", id="default"),
            pytest.param(_noted("section", "pk: DUrl[int]"), "section", id="marker"),
            pytest.param(
                _noted("section", 'shown: DUrl["pk", int]'), "section", id="named"
            ),
            pytest.param(
                _noted("section", 'shown: object = Depends("by_pk")'),
                "section",
                id="behind-a-dependency",
            ),
            pytest.param(
                _noted("section", "org: str")
                + _org("near").replace("org()", "org(pk: int)"),
                "org",
                id="behind-a-callable",
            ),
            pytest.param(
                GIVES_GROUP.replace("group: DObject", "pk: DObject").replace(
                    "return group", "return pk"
                ),
                "group",
                id="row",
            ),
            pytest.param(
                _org("near").replace("org()", "org(pk: int)"), None, id="no-check"
            ),
            pytest.param(_noted("section", "pk: DQuery[int]"), None, id="query"),
            pytest.param(
                _noted("section", "pk: object") + _org("near").replace("org", "pk"),
                None,
                id="context-key",
            ),
            pytest.param(
                _noted("section", "pk: object") + _SPREADS_PK, None, id="keyless-value"
            ),
        ],
    )
    def test_the_check_names_the_modal_a_request_answers_500(
        self, tmp_path: Path, section: str, reader: str | None
    ) -> None:
        site = self._site(tmp_path, "pk", section)

        with bound_dependency("by_pk", lambda pk: pk), site.served():
            status = site.zone("/photo/3/").status_code
            messages = check_intercept_url_kwargs(None)

        assert status == (200 if reader is None else 500)
        assert [message.id for message in messages] == (
            [] if reader is None else ["next.pages.E048"]
        )
        assert all(f'"{reader}"' in message.msg for message in messages)

    def test_a_segment_of_the_target_alone_is_absent(self, tmp_path: Path) -> None:
        section = _noted("section", "pk: int = 0", "{pk}")
        site = self._site(tmp_path, "album", section)

        with site.served():
            assert site.zone("/photo/3/").status_code == 200

        assert RAN == ["section 0"]

    @pytest.mark.parametrize(
        ("target", "section", "url", "ran"),
        [
            pytest.param(
                "photo/[int:pk]",
                "album/[int:album]",
                "/photo/3/",
                ["target 3", "section None"],
                id="apart",
            ),
            pytest.param(
                "[int:pk]/photo",
                "[int:pk]/album",
                "/3/photo/",
                ["target 3", "section 3"],
                id="one-url",
            ),
        ],
    )
    def test_a_dependency_is_resolved_again_for_the_section(
        self, tmp_path: Path, target: str, section: str, url: str, ran: list[str]
    ) -> None:
        takes = 'shown: object = Depends("shown")'
        own = _noted("target", takes, "{shown}")
        site = _Site(tmp_path, target, f"{section}/(...){target}", own)
        site.declare(section, _noted("section", takes, "{shown}"))
        calls: list[object] = []

        def shown(pk: object = None) -> object:
            calls.append(pk)
            return pk

        with bound_dependency("shown", shown), site.served():
            assert site.zone(url).status_code == 200

        assert (RAN, len(calls)) == (ran, 2)
