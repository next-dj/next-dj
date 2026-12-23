from collections.abc import Callable
from pathlib import Path

import pytest
from django.core.checks import CheckMessage

from next.pages.checks import (
    check_hidden_guards,
    check_intercept_inert_declarations,
    check_intercept_protocol,
    check_intercept_render,
    check_intercept_url_kwargs,
    check_protocol_declarations,
    check_render_refusals,
)
from next.pages.checks.protocol import bare_pages
from next.pages.loaders import load_python_module_memo
from tests.support import routed, write_app, write_page, write_urlconf
from tests.support.access import COMPONENTS, PAGE_HEAD
from tests.support.cases.intercepts import zone_body
from tests.support.cases.protocol import LEAF, OUTSIDE, PROTOCOL_CASES, ProtocolCase
from tests.support.checks import located, run_check, write_files
from tests.support.urlconfs import two_hosts


_REFUSING = (
    "\nfrom django.http import Http404\n\n\ndef render(request):\n    raise Http404\n"
)
_ACTING = (
    "\nfrom next.forms import action\n\n\n"
    '@action("save_note")\n'
    "def save_note():\n"
    "    return None\n"
)
_ANSWERING = (
    "\nfrom django.http import Http404\n\n"
    "from next.pages import context\n\n\n"
    '@context("item")\n'
    "def item():\n"
    "    raise Http404\n"
)
_LOADED = (
    'from next.components import component\n\ncomponent.defer("load", props=("n",))\n'
)


@pytest.mark.usefixtures("fresh_declarations")
class TestProtocolDeclarations:
    """next.pages.E061 names a `page.protocol()` call made outside a `page.py`."""

    @pytest.mark.parametrize(
        ("name", "flagged"),
        [
            pytest.param("page.py", False, id="page"),
            pytest.param("helpers.py", True, id="helper"),
            pytest.param("component.py", True, id="component"),
        ],
    )
    def test_only_a_page_module_declares(
        self, tmp_path: Path, name: str, *, flagged: bool
    ) -> None:
        source = tmp_path / name
        source.write_text(OUTSIDE)
        load_python_module_memo(source)

        messages = check_protocol_declarations()

        assert [(m.id, m.obj) for m in messages] == (
            [("next.pages.E061", str(source))] if flagged else []
        )


class TestBarePages:
    """`bare_pages` names each page whose own view answers outside the protocol."""

    @pytest.mark.parametrize("case", PROTOCOL_CASES, ids=lambda c: c.id)
    def test_the_nearest_declaration_decides(
        self, root: Path, case: ProtocolCase
    ) -> None:
        case.write(root, "<p>leaf</p>")

        with routed(root):
            found = bare_pages()

        assert found == ((root / LEAF,) if case.outside else ())

    def test_an_intercept_is_left_out(self, root: Path) -> None:
        write_page(root, "photo")
        write_page(root, "(.)photo", OUTSIDE, body=zone_body("peek"))

        with routed(root):
            assert bare_pages() == ()

    def test_a_page_of_two_urlconfs_is_named_once(self, tmp_path: Path) -> None:
        app = write_app(tmp_path, "protocol_blog", {"pages": ()})
        hidden = write_page(app / "pages", "hidden", f'{OUTSIDE}template = "x"\n')
        main = write_urlconf(
            tmp_path, "protocol_main_urls", 'path("a/", pages("protocol_blog"))'
        )
        sub = write_urlconf(
            tmp_path, "protocol_sub_urls", 'path("b/", pages("protocol_blog"))'
        )

        with two_hosts(tmp_path, "protocol_blog", main=main, sub=sub):
            assert bare_pages() == (hidden,)


class TestInterceptProtocol:
    """next.pages.E062 flags an intercept or a target outside the protocol."""

    @pytest.mark.parametrize(
        ("target", "intercept", "text", "declaring"),
        [
            pytest.param(PAGE_HEAD, PAGE_HEAD, None, None, id="both-inside"),
            pytest.param(
                OUTSIDE, PAGE_HEAD, "the intercept never opens", "photo", id="target"
            ),
            pytest.param(
                OUTSIDE, OUTSIDE, "the intercept never opens", "photo", id="both"
            ),
            pytest.param(
                PAGE_HEAD,
                OUTSIDE,
                "the declaration hides nothing",
                "(.)photo",
                id="intercept",
            ),
        ],
    )
    def test_each_side_outside_is_flagged(
        self,
        root: Path,
        target: str,
        intercept: str,
        text: str | None,
        declaring: str | None,
    ) -> None:
        write_page(root, "photo", target, body="<p>photo</p>")
        write_page(root, "(.)photo", intercept, body=zone_body("peek"))

        messages = run_check(check_intercept_protocol, root)

        if text is None:
            assert messages == []
            return
        [message] = messages
        assert located(messages, root) == [("next.pages.E062", "(.)photo/page.py")]
        assert text in message.msg
        assert f"in {root / declaring / 'page.py'}, or remove" in message.hint

    def test_an_intercept_under_a_hidden_section_is_flagged(self, root: Path) -> None:
        write_page(root, "photo")
        write_page(root, "feed", f'{OUTSIDE}template = "feed"\n')
        write_files(root, {"feed/(..)photo/template.djx": zone_body("peek")})

        messages = run_check(check_intercept_protocol, root)

        assert located(messages, root) == [
            ("next.pages.E062", "feed/(..)photo/page.py")
        ]

    def test_a_page_py_without_a_body_is_silent(self, root: Path) -> None:
        write_page(root, "photo", f'{OUTSIDE}template = "photo"\n')
        write_page(root, "(.)photo", f"{PAGE_HEAD}page.public(inherit=True)\n")

        assert run_check(check_intercept_protocol, root) == []


class TestInterceptChecksOverABareTarget:
    """The other checks of an intercept leave a target outside to next.pages.E062."""

    @pytest.mark.parametrize(
        "check",
        [
            check_intercept_render,
            check_intercept_url_kwargs,
            check_intercept_inert_declarations,
        ],
        ids=lambda check: check.__name__,
    )
    @pytest.mark.parametrize(
        ("target", "flagged"),
        [
            pytest.param(PAGE_HEAD, True, id="inside"),
            pytest.param(OUTSIDE, False, id="outside"),
        ],
    )
    def test_they_judge_a_target_in_the_protocol_alone(
        self,
        root: Path,
        check: Callable[..., list[CheckMessage]],
        target: str,
        *,
        flagged: bool,
    ) -> None:
        write_page(root, "photo", target, body="<p>photo</p>")
        write_page(
            root,
            "feed/[int:id]/(...)photo",
            f"{PAGE_HEAD}cache = 60\n\n\ndef render(request):\n    return ''\n",
            body=zone_body("peek"),
        )

        assert bool(run_check(check, root)) is flagged


class TestRenderRefusals:
    """next.pages.E060 counts no zone of a page outside the protocol."""

    @pytest.mark.parametrize(
        ("head", "source", "hosted"),
        [
            pytest.param(PAGE_HEAD, _REFUSING, "a zone", id="inside"),
            pytest.param(OUTSIDE, _REFUSING, None, id="outside"),
            pytest.param(
                OUTSIDE, f"{_ACTING}{_REFUSING}", "a form action", id="outside-action"
            ),
        ],
    )
    def test_the_zone_of_a_layout(
        self, root: Path, head: str, source: str, hosted: str | None
    ) -> None:
        write_files(root, {"layout.djx": f"{zone_body('nav')}{{% template %}}"})
        write_page(root, "hidden", f"{head}{source}")

        messages = run_check(check_render_refusals, root)

        assert [m.id for m in messages] == (
            [] if hosted is None else ["next.pages.E060"]
        )
        assert all(f"the page hosts {hosted} while" in m.msg for m in messages)


class TestHiddenGuards:
    """next.pages.W033 leaves a page outside the protocol, whose status stands."""

    @pytest.mark.parametrize(
        "files",
        [
            pytest.param({"note/loading.djx": "wait"}, id="page-boundary"),
            pytest.param(
                {
                    "note/template.djx": '{% component "card" n=1 %}',
                    "_components/card/component.py": _LOADED,
                    "_components/card/component.djx": "<b>{{ n }}</b>",
                },
                id="client-trip",
            ),
        ],
    )
    @pytest.mark.parametrize(
        ("head", "flagged"),
        [
            pytest.param(PAGE_HEAD, ["next.pages.W033"], id="inside"),
            pytest.param(OUTSIDE, [], id="outside"),
        ],
    )
    def test_an_unguarded_status(
        self, root: Path, files: dict[str, str], head: str, flagged: list[str]
    ) -> None:
        write_files(
            root,
            {
                "note/page.py": f"{head}{_ANSWERING}",
                "note/template.djx": "<p>{{ item }}</p>",
                **files,
            },
        )

        messages = run_check(check_hidden_guards, root, COMPONENT_BACKENDS=COMPONENTS)

        assert [m.id for m in messages] == flagged
