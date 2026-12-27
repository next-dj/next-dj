import re
import zlib
from collections.abc import Iterator
from pathlib import Path
from unittest import mock

import pytest
from django.conf import settings
from django.http import HttpRequest
from django.test import AsyncClient, override_settings

from next.components.registry import DeferredComponents
from next.defer import (
    StreamingPageResponse,
    boundary_settled,
    page_stream_closed,
    page_stream_opened,
)
from next.defer.markers import Delivery
from next.defer.policy import (
    DeliveryDecision,
    DeliveryFacts,
    DeliveryPolicy,
    StreamSlots,
)
from next.defer.response import Chunks
from next.pages.metadata.resolve import self_path
from next.testing import (
    ManualClock,
    NextClient,
    aread_stream,
    boundary_errors,
    boundary_gate,
    capture_signals,
    override_next_settings,
    parallel_boundaries,
)
from tests.support import routed, write_page
from tests.support.access import COMPONENTS
from tests.support.components import write_component
from tests.support.hosts import DOWN, NONCE_VALUE
from tests.support.logs import count_logged
from tests.support.streams import Tag, after_opening, read_releasing, streaming


pytestmark = pytest.mark.django_db()


_PUBLIC = "x = 1\n"
_BOOM = "tests.support.hosts.Boom"
_NONCE = "tests.support.hosts.OwnNonce"
_LAYOUT = (
    "<!DOCTYPE html><html><head>{% collect_styles %}</head>"
    "<body>{% template %}{% collect_scripts %}</body></html>"
)
_SLOW = """
from next.components import component
from tests.support import hosts as host


@component.context("waited")
def waited() -> str:
    host.pause()
    return "yes"
"""
_RAISING = """
from django.core.exceptions import SuspiciousOperation
from django.http import Http404

from next.components import component


@component.context("value")
def value() -> str:
    raise {error}
"""
_EVIL = """
from next.components import component


@component.context("text")
def text() -> str:
    return "</script><!-- c --><script>alert(1)</script>\\u2028\\u2029"
"""
_MISSING_BODY = """
from django.http import Http404

from next.pages import context


@context("thing", guard=False)
def thing() -> str:
    raise Http404
"""


class Always(DeliveryPolicy):
    """A project policy that streams every request, the flagged one too."""

    def delivery(self, request: HttpRequest, facts: DeliveryFacts) -> DeliveryDecision:
        return DeliveryDecision(Delivery.STREAM, "always")


class _FailingCommit:
    """A transaction whose commit fails once the block it wraps returned.

    It notes the streams open as it fails, the response built inside still held.
    """

    def __init__(self, slots: StreamSlots) -> None:
        """Count against `slots`."""
        self.slots = slots
        self.seen: list[int] = []

    def __enter__(self) -> None:
        """Open nothing."""

    def __exit__(self, *exc_info: object) -> None:
        """Fail the commit of a block that returned."""
        if exc_info[0] is None:
            self.seen.append(self.slots.open)
            raise RuntimeError(DOWN)


@pytest.fixture()
def pages(tmp_path: Path, fresh_deferred_components: DeferredComponents) -> Path:
    root = tmp_path / "pages"
    root.mkdir()
    (root / "layout.djx").write_text(_LAYOUT)
    write_component(root, "slow", module=_SLOW, css=True)
    return root


_LATE_SHELL = """
from next.pages import context
from next.ports import current_clock


class Late:
    def __str__(self) -> str:
        current_clock().advance(60)
        return "drawn"


@context("late")
def late() -> Late:
    return Late()
"""


@pytest.fixture(params=["", " timeout='2s'"], ids=["deadline", "timeout"])
def late_shell(request: pytest.FixtureRequest, pages: Path) -> Iterator[None]:
    """Write `/late/`, whose shell takes a minute of the clock after its boundary."""
    write_page(
        pages,
        "late",
        _LATE_SHELL,
        body=f"<main>{{% component 'slow'{request.param} %}}{{{{ late }}}}</main>",
    )
    with ManualClock(), routed(pages, COMPONENT_BACKENDS=COMPONENTS):
        yield


@pytest.fixture()
def one_page(pages: Path) -> Path:
    """Write the page `/one/` holding the slow component."""
    return write_page(pages, "one", _PUBLIC, body="<main>{% component 'slow' %}</main>")


def _stream(pages: Path, url: str, **extra: object):
    with routed(pages, COMPONENT_BACKENDS=COMPONENTS):
        return NextClient().get_stream(url, **extra)


def _plain(html: str) -> str:
    """Return `html` without what only differs between two renders of one page."""
    html = re.sub(r"<!--/?b-[0-9a-f]{8}-\d+:?[a-z]*-->", "", html)
    html = re.sub(r"b-[0-9a-f]{8}-", "b-", html)
    html = re.sub(r'"\$csrf":\{[^}]*\}', "", html)
    html = re.sub(r"<link[^>]*>\n?", "", html)
    html = html.replace(" data-next-streamed", "")
    html = re.sub(
        r'<script async src="[^"]*next\.boundaries\.min\.js"></script>\n', "", html
    )
    html = html.replace(',"$stream":true', "")
    return re.sub(r"<noscript>.*?</noscript>", "", html)


class TestStreamedPage:
    """A page with deferred calls writes its shell, then a chunk per boundary."""

    @pytest.mark.usefixtures("one_page")
    def test_the_shell_arrives_before_any_job_finished(self, pages: Path) -> None:
        tag = Tag()
        with (
            routed(pages, COMPONENT_BACKENDS=COMPONENTS),
            capture_signals(boundary_settled, where=tag) as recorder,
            boundary_gate(component="slow") as gate,
            streaming(),
        ):
            response = NextClient().get("/one/", headers=tag.headers)
            writes = iter(response.streaming_content)
            shell = next(writes)
            settled_before = len(recorder.events)
            gate.release()
            rest = b"".join(writes)
            response.close()
        assert isinstance(response, StreamingPageResponse)
        assert b'data-next-state="loading" aria-busy="true"' in shell
        assert b"<p>loading</p>" in shell
        assert settled_before == 0
        assert b"yes" in rest

    @pytest.mark.usefixtures("one_page")
    def test_the_shell_declares_the_reader_at_once(self, pages: Path) -> None:
        page = _stream(pages, "/one/")
        reader = '<script async src="/static/next/next.boundaries.min.js"></script>\n'
        assert reader in page.shell
        assert page.shell.index(reader) < page.shell.index("Next._init(")

    def test_chunks_arrive_in_completion_order(self, pages: Path) -> None:
        write_component(pages, "quick", module=None, body="<p>quick</p>")
        write_page(
            pages,
            "two",
            _PUBLIC,
            body="<main>{% component 'slow' n=1 %}{% component 'quick' %}</main>",
        )
        with (
            routed(pages, COMPONENT_BACKENDS=COMPONENTS),
            boundary_gate(component="slow") as gate,
            parallel_boundaries(),
            streaming(),
        ):
            response = NextClient().get("/two/")
            page = read_releasing(response, gate, after_opening)
        assert [chunk.html for chunk in page.chunks] == ["<p>quick</p>", "<p>1 yes</p>"]
        assert page.ended is True

    @pytest.mark.usefixtures("one_page")
    def test_each_chunk_carries_an_envelope(self, pages: Path) -> None:
        (chunk,) = _stream(pages, "/one/").chunks
        assert chunk.state == "ready"
        assert chunk.kind is None
        assert chunk.op == "inner"
        assert chunk.envelope.ops[0].target == {"boundary": chunk.id}
        assert chunk.envelope.version

    def test_the_applied_page_equals_the_assembled_one(self, pages: Path) -> None:
        write_component(
            pages,
            "outer",
            module=None,
            body="<section>{% component 'slow' n=9 %}</section>",
        )
        write_page(
            pages,
            "mixed",
            _PUBLIC,
            body="<main>{% component 'outer' %}{% component 'slow' n=3 %}</main>",
        )
        streamed = _stream(pages, "/mixed/")
        with routed(pages, COMPONENT_BACKENDS=COMPONENTS):
            assembled = NextClient().get("/mixed/")
        assert not isinstance(assembled, StreamingPageResponse)
        assert _plain(streamed.final_html()) == _plain(assembled.content.decode())

    def test_script_breaking_text_stays_inside_the_template(self, pages: Path) -> None:
        text = (
            "</script><!-- c --><script>alert(1)</script>" + chr(0x2028) + chr(0x2029)
        )
        write_component(pages, "evil", module=_EVIL, body="<p>{{ text|safe }}</p>")
        write_page(pages, "evil", _PUBLIC, body="<main>{% component 'evil' %}</main>")
        page = _stream(pages, "/evil/")
        written = b"".join(page.writes[1:]).decode()
        (chunk,) = page.chunks
        template = f'<template id="nx-{chunk.id}"><p>{text}</p></template>'
        assert written.startswith(template)
        script = written.removeprefix(template)
        script = script[: script.index("</script>")]
        assert script.startswith("<script>(self.$nx||=[]).push(")
        assert "<" not in script.removeprefix("<script>")
        assert chunk.html == f"<p>{text}</p>"

    def test_a_nested_boundary_follows_its_parent_and_names_it(
        self, pages: Path
    ) -> None:
        write_component(
            pages,
            "outer",
            module=None,
            body="<section>{% component 'slow' n=9 %}</section>",
        )
        write_page(pages, "nest", _PUBLIC, body="<main>{% component 'outer' %}</main>")
        page = _stream(pages, "/nest/")
        parent, child = page.chunks
        assert parent.parent is None
        assert child.parent is not None
        assert page.boundary(child.parent) is parent
        assert "<!--" not in parent.html
        assert child.html == "<p>9 yes</p>"

    def test_an_adopted_root_is_replaced(self, pages: Path) -> None:
        write_component(
            pages,
            "row",
            module=None,
            body="<tr><td>{{ n }}</td></tr>",
            loading="<tr><td>wait</td></tr>",
        )
        write_page(
            pages,
            "table",
            _PUBLIC,
            body="<table><tbody>{% component 'row' n=4 %}</tbody></table>",
        )
        page = _stream(pages, "/table/")
        (chunk,) = page.chunks
        assert chunk.op == "replace"
        assert chunk.html.startswith(f'<tr id="{chunk.id}"')
        assert "<td>4</td>" in page.final_html()

    def test_an_erroring_job_settles_as_an_error(self, pages: Path) -> None:
        write_component(
            pages,
            "broken",
            module=_RAISING.format(error='ValueError("down")'),
            error="<p>broken {{ error.kind }}</p>",
        )
        write_page(pages, "broken", _PUBLIC, body="{% component 'broken' %}")
        with boundary_errors("render"):
            (chunk,) = _stream(pages, "/broken/").chunks
        assert (chunk.state, chunk.kind) == ("error", "error")
        assert chunk.op == "replace"
        assert chunk.html.startswith(f'<div id="{chunk.id}"')
        assert "<p>broken error</p>" in chunk.html

    def test_a_job_past_its_timeout_settles_as_timeout(self, pages: Path) -> None:
        write_page(
            pages, "late", _PUBLIC, body="{% component 'slow' n=1 timeout='50ms' %}"
        )
        with (
            routed(pages, COMPONENT_BACKENDS=COMPONENTS),
            boundary_gate(component="slow"),
            parallel_boundaries(),
        ):
            (chunk,) = NextClient().get_stream("/late/").chunks
        assert (chunk.state, chunk.kind) == ("error", "timeout")

    @pytest.mark.usefixtures("late_shell")
    def test_a_slow_shell_takes_no_time_from_a_job(self) -> None:
        page = NextClient().get_stream("/late/")
        assert "drawn" in page.shell
        assert [chunk.state for chunk in page.chunks] == ["ready"]

    @pytest.mark.usefixtures("late_shell")
    async def test_a_slow_shell_takes_no_time_from_a_job_under_asgi(self) -> None:
        page = await aread_stream(AsyncClient(), "/late/")
        assert "drawn" in page.shell
        assert [chunk.state for chunk in page.chunks] == ["ready"]

    @pytest.mark.parametrize(
        ("error", "kind"),
        [
            ("Http404", "not_found"),
            ('SuspiciousOperation("tampered")', "bad_request"),
            ('ValueError("down")', "error"),
        ],
    )
    def test_an_exception_after_the_first_byte_maps_to_its_kind(
        self, pages: Path, error: str, kind: str, caplog: pytest.LogCaptureFixture
    ) -> None:
        write_component(pages, "raising", module=_RAISING.format(error=error))
        write_page(pages, "raising", _PUBLIC, body="{% component 'raising' %}")
        with boundary_errors("render"), caplog.at_level("ERROR"):
            page = _stream(pages, "/raising/")
        assert page.response.status_code == 200
        (chunk,) = page.chunks
        assert (chunk.state, chunk.kind) == ("error", kind)
        security = [r for r in caplog.records if r.name.startswith("django.security")]
        assert [r.name for r in security] == (
            ["django.security.SuspiciousOperation"] if kind == "bad_request" else []
        )

    def test_a_missing_page_body_adds_noindex(self, pages: Path) -> None:
        section = pages / "shop"
        section.mkdir()
        (section / "loading.djx").write_text("<p>loading shop</p>")
        (section / "layout.djx").write_text("<section>{% template %}</section>")
        write_page(section, "item", _MISSING_BODY, body="<b>{{ thing }}</b>")
        page = _stream(pages, "/shop/item/")
        (chunk,) = page.chunks
        assert page.response.status_code == 200
        assert chunk.kind == "not_found"
        assert chunk.envelope.ops[-1].as_dict() == {"op": "meta", "robots": "noindex"}
        assert '<meta name="robots" content="noindex">' in page.final_html()

    def test_the_ledger_sends_a_shared_stylesheet_once(self, pages: Path) -> None:
        write_component(
            pages,
            "outer",
            module=None,
            body="<section>{% component 'inner' %}{% component 'inner' %}</section>",
            css=True,
        )
        write_component(pages, "inner", module=None, body="<i>in</i>", css=True)
        write_page(
            pages,
            "assets",
            _PUBLIC,
            body="<main>{% component 'outer' %}{% component 'slow' %}</main>",
        )
        page = _stream(pages, "/assets/")
        sent = [asset.url for chunk in page.chunks for asset in chunk.envelope.assets]
        assert sent == ["/static/next/components/inner.css"]
        assert "outer.css" in page.shell
        assert "slow.css" in page.shell

    def test_a_small_shell_is_padded_and_the_end_comes_with_the_tail(
        self, pages: Path
    ) -> None:
        (pages / "layout.djx").write_text("<body>{% template %}</body>")
        write_page(pages, "small", _PUBLIC, body="{% component 'slow' %}")
        page = _stream(pages, "/small/")
        assert page.padded == 1024
        assert (
            page.writes[-1]
            .rstrip()
            .endswith(b"push(0);document.currentScript?.remove()</script></body>")
        )
        assert page.tail.strip() == "</body>"

    @pytest.mark.usefixtures("one_page")
    def test_a_machinery_failure_still_writes_the_end_and_the_tail(
        self, pages: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        with (
            mock.patch.object(Chunks, "script", side_effect=RuntimeError("down")),
            caplog.at_level("ERROR", logger="next.defer"),
        ):
            page = _stream(pages, "/one/")
        assert page.ended is True
        assert page.tail.strip() == "</body></html>"
        assert count_logged(caplog, "next.defer", "A frame of a stream failed") == 1

    @pytest.mark.usefixtures("one_page")
    def test_closing_mid_stream_cancels_the_jobs_and_frees_the_slot(
        self, pages: Path, slots: StreamSlots
    ) -> None:
        tag = Tag()
        with (
            routed(pages, COMPONENT_BACKENDS=COMPONENTS),
            capture_signals(
                page_stream_closed, boundary_settled, where=tag
            ) as recorder,
            streaming(),
        ):
            response = NextClient().get("/one/", headers=tag.headers)
            assert slots.open == 1
            next(iter(response.streaming_content))
            assert slots.open == 1
            response.close()
        closed = [e for e in recorder.events if e.signal is page_stream_closed]
        assert [event.kwargs["aborted"] for event in closed] == [True]
        assert not [e for e in recorder.events if e.signal is boundary_settled]
        assert slots.open == 0

    @pytest.mark.usefixtures("one_page")
    def test_a_stream_failing_in_the_view_frees_its_slot(
        self, pages: Path, slots: StreamSlots
    ) -> None:
        with (
            routed(pages, COMPONENT_BACKENDS=COMPONENTS),
            streaming(),
            mock.patch(
                "next.views.pages.finish_response", side_effect=RuntimeError(DOWN)
            ),
            pytest.raises(RuntimeError, match=DOWN),
        ):
            NextClient().get("/one/")
        assert slots.open == 0

    def test_a_commit_failing_after_the_stream_frees_its_slot(
        self, pages: Path, slots: StreamSlots
    ) -> None:
        source = "from next.pages import page\n\npage.transaction(atomic=True)\n"
        write_page(pages, "one", source, body="<main>{% component 'slow' %}</main>")
        commit = _FailingCommit(slots)
        tag = Tag()
        with (
            routed(pages, COMPONENT_BACKENDS=COMPONENTS),
            streaming(),
            mock.patch(
                "next.transactions.lifecycle.request_atomic", return_value=commit
            ),
            capture_signals(boundary_settled, where=tag) as recorder,
            pytest.raises(RuntimeError, match=DOWN) as raised,
        ):
            NextClient().get("/one/", headers=tag.headers)
        assert raised.tb is not None
        assert commit.seen == [1]
        assert slots.open == 0
        assert recorder.events == []

    @pytest.mark.usefixtures("one_page")
    def test_a_middleware_failing_after_the_view_holds_no_slot(
        self, pages: Path, slots: StreamSlots
    ) -> None:
        with (
            routed(pages, COMPONENT_BACKENDS=COMPONENTS),
            override_next_settings(DEFER={"MAX_STREAMS": 1}),
            streaming(),
        ):
            with override_settings(MIDDLEWARE=[_BOOM, *settings.MIDDLEWARE]):
                client = NextClient(raise_request_exception=False)
                failed = [client.get("/one/").status_code for _ in range(3)]
            del client
            assert slots.open == 0
            response = NextClient().get("/one/")
            response.close()
        assert failed == [500, 500, 500]
        assert isinstance(response, StreamingPageResponse)

    @pytest.mark.usefixtures("one_page")
    def test_past_max_streams_the_page_is_assembled(
        self, pages: Path, slots: StreamSlots
    ) -> None:
        with (
            routed(pages, COMPONENT_BACKENDS=COMPONENTS),
            override_next_settings(DEFER={"MAX_STREAMS": 1}),
            streaming(),
        ):
            first = NextClient().get("/one/")
            next(iter(first.streaming_content))
            second = NextClient().get("/one/")
            first.close()
        assert isinstance(first, StreamingPageResponse)
        assert not isinstance(second, StreamingPageResponse)
        assert b" yes</p>" in second.content

    def test_a_page_without_a_job_answers_plainly(self, pages: Path) -> None:
        write_page(pages, "plain", _PUBLIC, body="<p>plain</p>")
        with routed(pages, COMPONENT_BACKENDS=COMPONENTS), streaming():
            response = NextClient().get("/plain/")
        assert not isinstance(response, StreamingPageResponse)
        with pytest.raises(AssertionError, match="without a stream"):
            _stream(pages, "/plain/")

    @pytest.mark.usefixtures("one_page")
    def test_the_stream_headers_are_settled(self, pages: Path) -> None:
        response = _stream(pages, "/one/").response
        assert response["Cache-Control"] == "private, no-cache"
        assert response["X-Accel-Buffering"] == "no"
        vary = response["Vary"]
        assert "Accept-Encoding" in vary
        assert "Accept" in vary.split(", ")
        assert "X-Next-Request" in vary
        assert not response.has_header("Content-Length")
        assert not response.has_header("X-Next-Stream")

    @override_settings(DEBUG=True)
    @pytest.mark.usefixtures("one_page")
    def test_head_names_the_shell_delivery(self, pages: Path) -> None:
        with routed(pages, COMPONENT_BACKENDS=COMPONENTS), streaming():
            response = NextClient().head("/one/")
        assert response["X-Next-Stream"] == "shell (head)"
        assert response["X-Next-Boundaries"] == "slow=stream"

    def test_a_page_set_no_store_survives_the_stream(self, pages: Path) -> None:
        write_page(
            pages, "one", "cache = False\n", body="<main>{% component 'slow' %}</main>"
        )
        response = _stream(pages, "/one/").response
        directives = response["Cache-Control"].split(", ")
        assert "no-store" in directives
        assert directives[-2:] == ["private", "no-cache"]

    @pytest.mark.usefixtures("one_page")
    def test_every_inline_tag_carries_the_nonce_of_the_shell(self, pages: Path) -> None:
        with override_settings(MIDDLEWARE=[*settings.MIDDLEWARE, _NONCE]):
            page = _stream(pages, "/one/")
        written = b"".join(page.writes).decode()
        tags = re.findall(
            r"<(?:script|style)(?=[\t\n\f\r />])[^>]*>", written, re.IGNORECASE
        )
        inline = [tag for tag in tags if "src=" not in tag]
        assert len(inline) >= 4
        assert all(f'nonce="{NONCE_VALUE}"' in tag for tag in inline)

    def test_a_page_opting_out_streams_plain(self, pages: Path) -> None:
        source = "from next.pages import page\n\npage.compress(enabled=False)\n"
        write_page(pages, "one", source, body="<main>{% component 'slow' %}</main>")
        page = _stream(pages, "/one/", HTTP_ACCEPT_ENCODING="gzip")
        assert not page.response.has_header("Content-Encoding")
        assert page.ended is True

    @pytest.mark.usefixtures("one_page")
    def test_get_stream_decodes_a_compressed_page(self, pages: Path) -> None:
        page = _stream(pages, "/one/", HTTP_ACCEPT_ENCODING="gzip")
        assert page.response["Content-Encoding"] == "gzip"
        assert page.ended is True
        assert page.chunks[0].html.endswith("yes</p>")
        assert page.tail == "</body></html>"

    @override_settings(DEBUG=True)
    @pytest.mark.usefixtures("one_page")
    def test_debug_names_the_delivery_and_the_boundaries(self, pages: Path) -> None:
        page = _stream(pages, "/one/")
        assert page.response["X-Next-Stream"] == "stream"
        assert page.response["X-Next-Boundaries"] == "slow=stream"
        assert set(page.chunks[0].debug or {}) == {
            "lane",
            "placement",
            "queue_ms",
            "run_ms",
        }
        with routed(pages, COMPONENT_BACKENDS=COMPONENTS):
            inline = NextClient().get("/one/")
        assert inline["X-Next-Stream"] == "inline (sync_worker)"
        assert inline["X-Next-Boundaries"] == "slow=stream"

    @pytest.mark.usefixtures("one_page")
    def test_the_stream_is_announced_open_and_closed(self, pages: Path) -> None:
        tag = Tag()
        with capture_signals(
            page_stream_opened, page_stream_closed, where=tag
        ) as recorder:
            _stream(pages, "/one/", headers=tag.headers)
        opened, closed = recorder.events
        assert opened.kwargs["reason"] == "stream"
        assert opened.kwargs["boundaries"] == (("slow", "stream"),)
        assert opened.kwargs["request_lane"] == "atomic"
        assert closed.kwargs["aborted"] is False
        assert (closed.kwargs["sent"], closed.kwargs["failed"]) == (1, 0)

    @pytest.mark.usefixtures("one_page")
    def test_a_negotiated_stream_decodes_write_by_write(self, pages: Path) -> None:
        with (
            routed(pages, COMPONENT_BACKENDS=COMPONENTS),
            boundary_gate(component="slow") as gate,
            streaming(),
        ):
            response = NextClient().get("/one/", HTTP_ACCEPT_ENCODING="gzip")
            decoder = zlib.decompressobj(31)
            writes = iter(response.streaming_content)
            shell = decoder.decompress(next(writes))
            gate.release()
            rest = [decoder.decompress(write) for write in writes]
            response.close()
        assert response["Content-Encoding"] == "gzip"
        assert b'data-next-state="loading"' in shell
        assert b"data-next-streamed" in shell
        assert all(rest)
        assert b"yes" in rest[0]
        assert (
            b"push(0);document.currentScript?.remove()</script></body></html><!--"
            in rest[-1]
        )
        assert decoder.eof is True

    async def test_the_async_client_reads_the_stream(self, pages: Path) -> None:
        write_component(
            pages,
            "broken",
            module=_RAISING.format(error='ValueError("down")'),
            error="<p>broken</p>",
        )
        write_page(
            pages,
            "both",
            _PUBLIC,
            body="<main>{% component 'slow' %}{% component 'broken' %}</main>",
        )
        tag = Tag()
        with (
            routed(pages, COMPONENT_BACKENDS=COMPONENTS),
            boundary_errors("render"),
            capture_signals(boundary_settled, where=tag) as recorder,
        ):
            page = await aread_stream(AsyncClient(), "/both/", headers=tag.headers)
        assert page.response.is_async is True
        assert sorted(chunk.state for chunk in page.chunks) == ["error", "ready"]
        assert page.ended is True
        assert len(recorder.events) == 2


@pytest.mark.usefixtures("one_page")
class TestWithoutScripts:
    """A reader without scripts goes on to the page assembled whole."""

    def test_the_shell_leads_to_the_assembled_page_first_thing(
        self, pages: Path
    ) -> None:
        page = _stream(pages, "/one/?q=a")
        assert page.shell.startswith(
            "<!DOCTYPE html><html data-next-streamed><head><noscript>"
            '<meta http-equiv="refresh" content="0;url=?q=a&amp;_nojs=1">'
        )

    def test_the_flagged_request_is_assembled_whole_and_not_led_again(
        self, pages: Path
    ) -> None:
        with routed(pages, COMPONENT_BACKENDS=COMPONENTS):
            response = NextClient().get("/one/?q=a&_nojs=1")
        html = response.content.decode()
        assert not isinstance(response, StreamingPageResponse)
        assert "yes" in html
        assert "<noscript>" not in html
        assert 'http-equiv="refresh"' not in html

    def test_a_page_without_the_noscript_option_leads_nowhere(
        self, pages: Path
    ) -> None:
        with routed(pages, COMPONENT_BACKENDS=COMPONENTS, DEFER={"NOSCRIPT": False}):
            page = NextClient().get_stream("/one/")
        assert "<noscript>" not in page.shell

    def test_a_policy_streaming_the_flagged_request_leads_nowhere(
        self, pages: Path
    ) -> None:
        policy = {"DELIVERY": {"BACKEND": "tests.views.pages.test_streaming.Always"}}
        with routed(pages, COMPONENT_BACKENDS=COMPONENTS, DEFER=policy):
            page = NextClient().get_stream("/one/?_nojs=1")
        assert 'http-equiv="refresh"' not in page.shell
        assert "[data-next-state=loading]{display:none}" in page.shell

    def test_the_flag_stays_out_of_the_self_url(self, rf) -> None:
        assert self_path(rf.get("/one/?q=a&_nojs=1")) == "/one/"
