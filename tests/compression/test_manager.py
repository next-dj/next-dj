import asyncio
import inspect
import io
import json
import logging
import os
import re
import zlib
from unittest import mock

import django
import pytest
from django.core.exceptions import ImproperlyConfigured
from django.http import (
    FileResponse,
    HttpResponse,
    HttpResponseNotModified,
    StreamingHttpResponse,
)
from django.http.response import HttpResponseBase
from django.test import RequestFactory, override_settings

from next.caches import FRAMEWORK
from next.compression import (
    CompressionBackend,
    CompressionBackendError,
    GzipBackend,
    ZstdBackend,
    compression_backend_loaded,
    decode_response,
    no_compress,
)
from next.compression.manager import (
    GZIP_MIDDLEWARE,
    MIDDLEWARE,
    OPT_OUT,
    CompressionManager,
    _build as build_state,
    acompress_response,
    compress_response,
    compression_manager,
    offloads,
    prepare_stream,
    response_decoder,
)
from next.compression.signals import coding_negotiated, response_compressed
from next.errors import SettingShapeError
from next.testing import capture_signals, override_next_settings
from tests.support.compressors import fake_brotli, fake_stdlib_zstd, inflate, install
from tests.support.logs import logged
from tests.support.pools import spied_offloads


BODY = "<html><body>" + "<p>row</p>" * 300 + "</body></html>"
GZIP_ONLY = [{"BACKEND": "next.compression.GzipBackend"}]
BROTLI = "next.compression.BrotliBackend"
GZIP = "next.compression.GzipBackend"


def _request(accept: str = "gzip, br, zstd", method: str = "GET"):
    factory = RequestFactory()
    return factory.generic(method, "/", HTTP_ACCEPT_ENCODING=accept)


def _compression(**scope: object):
    return override_next_settings(COMPRESSION=scope)


def exclude_everything(request, response) -> bool:
    return True


def exclude_nothing(request, response) -> bool:
    return False


NOT_CALLABLE = 42


class LevelLess(CompressionBackend):
    coding = "custom"
    level = 2
    levels = (1, 9)
    window = None
    windows = None

    def available(self) -> bool:
        return True

    def create(self, level, window, *, pad=0):
        self.created = (level, window)
        return GzipBackend().create(level, window, pad=pad)

    def compress_once(self, data, level, *, pad=0):
        return GzipBackend().compress_once(data, level, pad=pad)


class OtherGzip(GzipBackend):
    pass


class UnreadBody(HttpResponse):
    """A response whose body a refusal must never read."""

    @property
    def content(self) -> bytes:
        raise AssertionError

    @content.setter
    def content(self, value: object) -> None:
        HttpResponse.content.fset(self, value)


def _held() -> object:
    """Return the backends the manager holds, `None` before a build or after a move."""
    return compression_manager._states._held


class TestManager:
    """`CompressionManager` builds the backends on first use and offers by `ORDER`."""

    def test_the_first_backend_of_a_coding_wins(self) -> None:
        with _compression(BACKENDS=[*GZIP_ONLY, {"BACKEND": f"{__name__}.OtherGzip"}]):
            assert type(compression_manager.backend("gzip")) is GzipBackend
            assert compression_manager.backend("br") is None

    def test_nothing_builds_before_a_compressible_response(self) -> None:
        compress_response(_request(), HttpResponse(b"x", content_type="image/png"))
        assert _held() is None
        compress_response(_request(), HttpResponse(BODY))
        assert _held() is not None

    def test_order_leaves_out_an_unavailable_coding(self, monkeypatch) -> None:
        install(monkeypatch, brotli=fake_brotli())
        with _compression(ORDER=["br", "zstd", "gzip", "br"]):
            assert compression_manager.offered() == ("br", "gzip")
            assert compression_manager.backend("zstd") is not None
            assert compression_manager.backend("deflate") is None

    def test_a_written_order_naming_an_unserved_coding_is_refused(self) -> None:
        with (
            _compression(ORDER=["gzip", "deflate", "deflate"]),
            pytest.raises(SettingShapeError) as caught,
        ):
            compression_manager.offered()
        (problem,) = caught.value.problems
        assert problem.startswith(
            "NEXT_FRAMEWORK['COMPRESSION']['ORDER'] names the coding"
        )
        assert "'deflate', which no BACKENDS entry serves." in problem
        assert _held() is None

    def test_the_default_order_names_codings_the_backends_may_drop(self) -> None:
        with _compression(BACKENDS=GZIP_ONLY):
            assert compression_manager.offered() == ("gzip",)

    def test_a_skipped_entry_leaves_the_written_order_to_its_warning(
        self, caplog
    ) -> None:
        with (
            caplog.at_level(logging.WARNING, "next.compression.manager"),
            _compression(
                BACKENDS=[{"BACKEND": "next.compression.Missing"}, *GZIP_ONLY],
                ORDER=["br", "gzip"],
            ),
        ):
            assert compression_manager.offered() == ("gzip",)
        assert "skips it" in caplog.text

    def test_without_a_zstd_library_the_client_gets_gzip(self, monkeypatch) -> None:
        install(monkeypatch, compression_zstd=fake_stdlib_zstd())
        monkeypatch.setattr(ZstdBackend, "available", lambda _self: False)
        assert compression_manager.offered() == ("gzip",)
        response = compress_response(_request("zstd, gzip"), HttpResponse(BODY))
        assert response["Content-Encoding"] == "gzip"

    def test_with_a_zstd_library_the_client_gets_zstd(self, monkeypatch) -> None:
        install(monkeypatch, compression_zstd=fake_stdlib_zstd())
        assert compression_manager.offered() == ("zstd", "gzip")
        response = compress_response(_request("zstd, gzip"), HttpResponse(BODY))
        assert response["Content-Encoding"] == "zstd"

    def test_settings_expose_the_scope(self) -> None:
        with _compression(MIN_SIZE=10):
            assert compression_manager.settings.min_size == 10

    def test_a_settings_change_rebuilds(self) -> None:
        assert compression_manager.offered() == ("gzip",)
        with _compression(ORDER=["zstd"]):
            assert compression_manager.offered() == ()
        assert compression_manager.offered() == ("gzip",)

    def test_a_receiver_reading_the_manager_back_sees_the_built_state(self) -> None:
        """The loaded signal goes out after the publish, so a read builds nothing."""
        seen: list[object] = []

        def receiver(**kwargs: object) -> None:
            seen.append(compression_manager.backend("gzip"))

        compression_backend_loaded.connect(receiver)
        try:
            with _compression(BACKENDS=GZIP_ONLY):
                backend = compression_manager.backend("gzip")
        finally:
            compression_backend_loaded.disconnect(receiver)
        assert seen == [backend]

    def test_a_build_a_reload_overtook_is_not_kept(self) -> None:
        def overtaken(settings: object) -> object:
            built = build_state(settings)
            FRAMEWORK.move()
            return built

        with mock.patch("next.compression.manager._build", overtaken):
            assert compression_manager.offered()
        assert _held() is None

    def test_a_framework_reload_drops_the_backends(self) -> None:
        compression_manager.offered()
        FRAMEWORK.move()
        assert _held() is None

    def test_each_loaded_backend_is_announced_with_its_entry(self) -> None:
        entry = {"BACKEND": "next.compression.GzipBackend", "OPTIONS": {"LEVEL": 6}}
        with (
            capture_signals(compression_backend_loaded) as recorder,
            _compression(BACKENDS=[entry]),
        ):
            compression_manager.offered()
        event = recorder.first_for(compression_backend_loaded)
        assert event.sender is GzipBackend
        assert event.kwargs["config"] == entry
        assert isinstance(event.kwargs["instance"], GzipBackend)

    @pytest.mark.parametrize(
        ("dotted", "problem"),
        [
            ("next.compression.Missing", "does not import"),
            ("next.compression.manager.compress_response", "names no class"),
            ("tests.support.broken.Backend", "raised RuntimeError"),
            ("next.compression.CompressionBackend", "abstract class"),
        ],
    )
    def test_an_unusable_backend_is_logged_and_skipped(
        self, caplog, dotted: str, problem: str
    ) -> None:
        with (
            caplog.at_level(logging.WARNING, "next.compression.manager"),
            _compression(BACKENDS=[{"BACKEND": dotted}, *GZIP_ONLY]),
        ):
            assert compression_manager.offered() == ("gzip",)
        assert problem in caplog.text
        assert "skips it" in caplog.text

    def test_a_backend_that_raises_on_import_logs_its_traceback(self, caplog) -> None:
        with (
            caplog.at_level(logging.WARNING, "next.compression.manager"),
            _compression(
                BACKENDS=[{"BACKEND": "tests.support.broken.Backend"}, *GZIP_ONLY]
            ),
        ):
            compression_manager.offered()
        (record,) = logged(caplog, "next.compression.manager")
        assert record.exc_info is not None
        assert isinstance(record.exc_info[1], ImportError)

    def test_an_unusable_backend_raises_under_debug(self) -> None:
        with (
            override_settings(DEBUG=True),
            _compression(BACKENDS=[{"BACKEND": "next.compression.Missing"}]),
            pytest.raises(CompressionBackendError, match="'BACKENDS'"),
        ):
            compression_manager.offered()

    @pytest.mark.parametrize(
        ("options", "expected"), [({"LEVEL": 9, "WINDOW": 20}, (9, 20)), ({}, (4, 18))]
    )
    def test_a_written_level_and_window_reach_the_codec(
        self, monkeypatch, options, expected
    ) -> None:
        install(monkeypatch, brotli=fake_brotli())
        entry = {"BACKEND": BROTLI, "OPTIONS": options}
        with _compression(BACKENDS=[entry, *GZIP_ONLY]):
            response = HttpResponse(BODY)
            response["Content-Type"] = "text/event-stream"
            encoding = prepare_stream(_request("br"), response)
        stream = encoding._compressor._stream
        assert (stream.quality, stream.lgwin) == expected

    @pytest.mark.parametrize(
        ("backends", "message"),
        [
            (
                [{"BACKEND": BROTLI, "OPTIONS": {"LEVEL": 99}}],
                "[0]['OPTIONS']['LEVEL'] must be an integer from 0 to 11 for the 'br'",
            ),
            (
                [{"BACKEND": BROTLI, "OPTIONS": {"WINDOW": 9}}],
                "[0]['OPTIONS']['WINDOW'] must be an integer from 10 to 24 for the",
            ),
            (
                [*GZIP_ONLY, {"BACKEND": GZIP, "OPTIONS": {"WINDOW": 15}}],
                "[1]['OPTIONS']['WINDOW'] must be left out for the 'gzip' codec",
            ),
        ],
    )
    def test_an_option_the_codec_does_not_take_is_refused(
        self, backends, message
    ) -> None:
        with (
            _compression(BACKENDS=backends),
            pytest.raises(SettingShapeError) as caught,
        ):
            compression_manager.offered()
        assert isinstance(caught.value, ImproperlyConfigured)
        (problem,) = caught.value.problems
        assert problem.startswith("NEXT_FRAMEWORK['COMPRESSION']['BACKENDS']" + message)
        assert _held() is None

    def test_a_codec_without_levels_takes_its_own_default(self) -> None:
        dotted = f"{__name__}.LevelLess"
        with _compression(BACKENDS=[{"BACKEND": dotted}], ORDER=["custom"]):
            response = StreamingHttpResponse([b"x"], content_type="text/html")
            encoding = prepare_stream(_request("custom"), response)
            backend = compression_manager.backend("custom")
        assert encoding.coding == "custom"
        assert backend.created == (2, None)


class TestEligibility:
    """`compress_response` encodes only what the client and the response allow."""

    def test_a_large_body_is_compressed_once(self) -> None:
        response = compress_response(_request(), HttpResponse(BODY))
        assert response["Content-Encoding"] == "gzip"
        assert response["Vary"] == "Accept-Encoding"
        body = zlib.decompress(response.content, 31)
        assert body.startswith(BODY.encode())
        assert response["Content-Length"] == str(len(response.content))

    def test_the_padding_follows_an_html_body(self) -> None:
        with _compression(PADDING=16):
            response = compress_response(_request(), HttpResponse(BODY))
        tail = zlib.decompress(response.content, 31)[len(BODY) :]
        assert tail.startswith(b"<!--")
        assert tail.endswith(b"-->")
        assert len(tail) <= 16 + 7

    @pytest.mark.parametrize(
        ("etag", "expected"), [('"v1"', 'W/"v1"'), ('W/"v1"', 'W/"v1"')]
    )
    def test_a_strong_etag_turns_weak(self, etag, expected) -> None:
        response = HttpResponse(BODY, headers={"ETag": etag})
        assert compress_response(_request(), response)["ETag"] == expected

    @pytest.mark.parametrize(
        "response",
        [
            HttpResponse(BODY, headers={"Content-Encoding": "br"}),
            HttpResponse(BODY, status=204),
            HttpResponse(BODY, status=206),
            HttpResponse(BODY, status=304),
            HttpResponse(BODY, status=101),
            HttpResponse(BODY, headers={"Content-Range": "bytes 0-9/100"}),
            HttpResponse(BODY, headers={"Cache-Control": "public, No-Transform"}),
            HttpResponse(BODY, content_type="image/png"),
        ],
        ids=["encoded", "204", "206", "304", "1xx", "range", "no_transform", "image"],
    )
    def test_a_response_that_cannot_vary_is_untouched(self, response) -> None:
        before = response.content
        compress_response(_request(), response)
        assert response.content == before
        assert "Vary" not in response
        assert response.get("Content-Encoding") in {None, "br"}

    @pytest.mark.parametrize(
        ("settings", "sent", "opted_out", "vary"),
        [
            ({}, "Cookie", False, "Cookie, Accept-Encoding"),
            ({}, None, False, None),
            ({}, "Cookie", True, "Cookie"),
            ({"ENABLED": False}, "Cookie", False, "Cookie"),
        ],
        ids=["varies", "names-no-vary", "opted-out", "disabled"],
    )
    def test_a_304_keeps_a_stored_copy_apart_by_its_coding(
        self, settings: dict, sent: str | None, vary: str | None, *, opted_out: bool
    ) -> None:
        response = HttpResponseNotModified(headers={"Vary": sent} if sent else {})
        if opted_out:
            setattr(response, OPT_OUT, False)
        with _compression(**settings):
            compress_response(_request(), response)
        assert response.get("Vary") == vary
        assert "Content-Encoding" not in response

    def test_the_opt_out_attribute(self) -> None:
        response = HttpResponse(BODY)
        setattr(response, OPT_OUT, False)
        compress_response(_request(), response)
        assert "Content-Encoding" not in response

    def test_a_file_response_keeps_the_server_file_path(self) -> None:
        response = FileResponse(io.BytesIO(BODY.encode()), content_type="text/html")
        compress_response(_request(), response)
        assert response.file_to_stream is not None
        assert "Content-Encoding" not in response
        assert "Vary" not in response
        assert b"".join(response) == BODY.encode()

    @_compression(PADDING=0)
    def test_a_file_response_over_an_iterator_compresses_as_a_stream(self) -> None:
        response = FileResponse(iter([BODY.encode()]), content_type="text/html")
        compress_response(_request(), response)
        assert response["Content-Encoding"] == "gzip"
        assert zlib.decompress(b"".join(response), 31) == BODY.encode()

    def test_no_transform_is_ignored_when_told(self) -> None:
        response = HttpResponse(BODY, headers={"Cache-Control": "no-transform"})
        with _compression(RESPECT_NO_TRANSFORM=False):
            compress_response(_request(), response)
        assert response["Content-Encoding"] == "gzip"

    @pytest.mark.parametrize(
        ("settings", "status", "content_type"),
        [
            ({"ENABLED": False}, 200, "text/html"),
            ({}, 304, "text/html"),
            ({}, 200, "image/png"),
        ],
        ids=["disabled", "not-modified", "incompressible"],
    )
    def test_a_refused_response_keeps_its_body_unread(
        self, settings: dict, status: int, content_type: str
    ) -> None:
        response = UnreadBody(BODY, status=status, content_type=content_type)
        with _compression(**settings):
            assert compress_response(_request(), response) is response

    def test_disabled_is_a_pass_through(self) -> None:
        response = HttpResponse(BODY)
        with _compression(ENABLED=False):
            compress_response(_request(), response)
        assert "Vary" not in response
        assert "Content-Encoding" not in response

    @pytest.mark.parametrize(
        ("content_types", "content_type", "encoded"),
        [
            (["text/*"], "text/css", True),
            (["application/json"], "application/json; charset=utf-8", True),
            (["application/json"], "text/html", False),
        ],
    )
    def test_content_types_filter(self, content_types, content_type, encoded) -> None:
        response = HttpResponse(BODY, content_type=content_type)
        with _compression(CONTENT_TYPES=content_types):
            compress_response(_request(), response)
        assert ("Content-Encoding" in response) is encoded

    @pytest.mark.parametrize(
        ("content_type", "encoded"),
        [
            ("application/vnd.next.patches+json", True),
            ("application/problem+json; charset=utf-8", True),
            ("application/atom+xml", True),
            ("text/vnd.a+json", True),
            ("image/vnd.a+json", False),
            ("application/json+zip", False),
            ("application/+json", False),
            ("application/zip", False),
        ],
    )
    def test_a_structured_suffix_matches_by_default(
        self, content_type, encoded
    ) -> None:
        response = HttpResponse(BODY, content_type=content_type)
        compress_response(_request(), response)
        assert ("Content-Encoding" in response) is encoded

    def test_a_patch_envelope_stays_valid_json(self) -> None:
        envelope = {"ops": [{"op": "html", "html": "<p>row</p>" * 2000}]}
        response = HttpResponse(
            json.dumps(envelope), content_type="application/vnd.next.patches+json"
        )
        with _compression(PADDING=64):
            compress_response(_request(), response)
        assert response["Content-Encoding"] == "gzip"
        assert json.loads(decode_response(response)) == envelope

    def test_a_body_under_min_size_does_not_vary(self) -> None:
        response = compress_response(_request(), HttpResponse("<p>short</p>"))
        assert "Content-Encoding" not in response
        assert "Vary" not in response

    def test_a_body_that_grows_is_kept(self) -> None:
        noise = os.urandom(2048)
        with _compression(MIN_SIZE=0, CONTENT_TYPES=["application/octet-stream"]):
            response = HttpResponse(noise, content_type="application/octet-stream")
            compress_response(_request(), response)
        assert response.content == noise
        assert "Content-Encoding" not in response

    @pytest.mark.parametrize("etag", ['"v1"', None])
    def test_head_carries_the_headers_of_get(self, etag) -> None:
        headers = {} if etag is None else {"ETag": etag}
        get = compress_response(_request(), HttpResponse(BODY, headers=headers))
        head = compress_response(
            _request(method="HEAD"), HttpResponse(BODY, headers=headers)
        )
        assert head["Content-Encoding"] == get["Content-Encoding"] == "gzip"
        assert head["Vary"] == get["Vary"]
        assert head.get("ETag") == get.get("ETag")
        assert "Content-Length" not in head
        assert head.content == BODY.encode()

    @pytest.mark.parametrize("is_async", [False, True])
    def test_a_head_stream_keeps_its_body(self, *, is_async) -> None:
        source = _aiter([b"<p>a</p>"]) if is_async else iter([b"<p>a</p>"])
        response = StreamingHttpResponse(source, headers={"Content-Length": "8"})
        compress_response(_request(method="HEAD"), response)
        assert response["Content-Encoding"] == "gzip"
        assert response["Vary"] == "Accept-Encoding"
        assert "Content-Length" not in response

        async def read() -> bytes:
            return b"".join([part async for part in response])

        body = asyncio.run(read()) if is_async else b"".join(response)
        assert body == b"<p>a</p>"

    @pytest.mark.parametrize("accept", ["", "identity", "deflate", "gzip;q=0"])
    def test_no_acceptable_coding(self, accept: str) -> None:
        response = compress_response(_request(accept), HttpResponse(BODY))
        assert "Content-Encoding" not in response
        assert response["Vary"] == "Accept-Encoding"

    def test_exclude_keeps_a_response_plain_without_vary(self) -> None:
        with _compression(EXCLUDE=f"{__name__}.exclude_everything"):
            response = compress_response(_request(), HttpResponse(BODY))
        assert "Content-Encoding" not in response
        assert "Vary" not in response

    def test_exclude_answering_false_compresses(self) -> None:
        with _compression(EXCLUDE=f"{__name__}.exclude_nothing"):
            response = compress_response(_request(), HttpResponse(BODY))
        assert response["Content-Encoding"] == "gzip"

    @pytest.mark.parametrize(
        ("dotted", "problem"),
        [
            (f"{__name__}.missing", "does not import"),
            (f"{__name__}.NOT_CALLABLE", "no callable"),
            ("tests.support.broken.exclude", "raised RuntimeError"),
        ],
    )
    def test_an_unusable_exclude_is_skipped(self, caplog, dotted, problem) -> None:
        with caplog.at_level(logging.WARNING), _compression(EXCLUDE=dotted):
            response = compress_response(_request(), HttpResponse(BODY))
        assert response["Content-Encoding"] == "gzip"
        assert problem in caplog.text

    def test_an_exclude_that_raises_on_import_logs_its_traceback(self, caplog) -> None:
        with (
            caplog.at_level(logging.WARNING, "next.compression.manager"),
            _compression(EXCLUDE="tests.support.broken.exclude"),
        ):
            compress_response(_request(), HttpResponse(BODY))
        (record,) = logged(caplog, "next.compression.manager")
        assert record.exc_info is not None

    def test_a_response_of_its_own_kind_is_left_alone(self) -> None:
        response = HttpResponseBase(content_type="text/html")
        assert compress_response(_request(), response) is response
        assert "Vary" not in response

    def test_the_chosen_coding_follows_the_client(self, monkeypatch) -> None:
        install(monkeypatch, compression_zstd=fake_stdlib_zstd(), brotli=fake_brotli())
        assert (
            compress_response(_request("br, gzip"), HttpResponse(BODY))[
                "Content-Encoding"
            ]
            == "br"
        )
        response = compress_response(_request("zstd"), HttpResponse(BODY))
        assert response["Content-Encoding"] == "zstd"
        assert inflate(response.content).startswith(BODY.encode())


class TestStreams:
    """A stream without its own coding is wrapped and flushed per chunk."""

    @_compression(PADDING=0)
    def test_a_sync_stream(self) -> None:
        response = StreamingHttpResponse(
            iter([b"<p>a</p>", b"<p>b</p>"]), headers={"Content-Length": "16"}
        )
        compress_response(_request(), response)
        assert response["Content-Encoding"] == "gzip"
        assert "Content-Length" not in response
        assert zlib.decompress(b"".join(response), 31) == b"<p>a</p><p>b</p>"

    async def test_an_async_stream(self) -> None:
        async def source():
            yield b"<p>a</p>"
            yield b"<p>b</p>"

        with _compression(PADDING=0):
            response = StreamingHttpResponse(source())
            compress_response(_request(), response)
            assert response.is_async
            body = b"".join([part async for part in response])
        assert zlib.decompress(body, 31) == b"<p>a</p><p>b</p>"

    def test_a_foreign_sync_stream_flushes_every_chunk(self) -> None:
        rows = [b"row,1\n"] * 50
        response = StreamingHttpResponse(iter(rows), content_type="text/csv")
        with _compression(COALESCE=60):
            compress_response(_request(), response)
        reader = zlib.decompressobj(31)
        decoded = [reader.decompress(part) for part in response]
        assert decoded == [*rows, b""]
        assert reader.eof

    async def test_a_foreign_async_stream_coalesces_too(self) -> None:
        response = StreamingHttpResponse(_aiter([b"a"] * 5), content_type="text/csv")
        with _compression(COALESCE=60):
            compress_response(_request(), response)
        parts = [part async for part in response]
        assert len(parts) == 2
        assert zlib.decompress(b"".join(parts), 31) == b"aaaaa"

    @pytest.mark.parametrize("is_async", [False, True])
    def test_a_foreign_event_stream_flushes_every_event(self, *, is_async) -> None:
        events = [b"data: 1\n\n", b"data: 2\n\n"]
        source = _aiter(events) if is_async else iter(events)
        response = StreamingHttpResponse(source, content_type="text/event-stream")
        with _compression(COALESCE=60, PADDING=0):
            compress_response(_request(), response)
        reader = zlib.decompressobj(31)

        async def read() -> list[bytes]:
            return [reader.decompress(part) async for part in response]

        decoded = (
            asyncio.run(read())
            if is_async
            else [reader.decompress(part) for part in response]
        )
        assert decoded[:2] == events

    @pytest.mark.parametrize(("sse", "encoded"), [(True, True), (False, False)])
    def test_an_event_stream_follows_sse(self, sse, encoded) -> None:
        response = StreamingHttpResponse(
            iter([b"data: 1\n\n"]), content_type="text/event-stream"
        )
        with _compression(SSE=sse):
            compress_response(_request(), response)
        assert ("Content-Encoding" in response) is encoded


class TestAsyncBuffered:
    """`acompress_response` compresses a large body in a worker thread."""

    @pytest.mark.parametrize(("limit", "away"), [(16, True), (10**9, False)])
    async def test_the_offload_rule(self, monkeypatch, limit, away) -> None:
        offloaded = spied_offloads(monkeypatch)
        monkeypatch.setattr("next.compression.manager.OFFLOAD_BYTES", limit)
        response = await acompress_response(_request(), HttpResponse(BODY))
        assert offloads(b"x" * 17) is away
        assert response["Content-Encoding"] == "gzip"
        assert bool(offloaded) is away

    async def test_a_plain_response_passes(self) -> None:
        response = HttpResponse(b"x", content_type="image/png")
        assert await acompress_response(_request(), response) is response


class TestPrepareStream:
    """`prepare_stream` negotiates for a stream that compresses itself."""

    def test_a_document_stream_takes_the_coding(self) -> None:
        response = StreamingHttpResponse(
            [b""], content_type="text/html", headers={"ETag": '"a"'}
        )
        response["Content-Length"] = "10"
        encoding = prepare_stream(_request(), response)
        assert encoding.coding == "gzip"
        assert response["Content-Encoding"] == "gzip"
        assert response["Vary"] == "Accept-Encoding"
        assert response["ETag"] == 'W/"a"'
        assert "Content-Length" not in response
        out = zlib.decompressobj(31).decompress(encoding.write(b"<main>"))
        assert out.startswith(b"<main><!--")
        assert compress_response(_request(), response) is response

    def test_streams_owned_by_the_middleware(self) -> None:
        response = StreamingHttpResponse([b""], content_type="text/html")
        with _compression(STREAMS="middleware"):
            assert prepare_stream(_request(), response) is None
        assert "Vary" not in response
        assert getattr(response, OPT_OUT, True) is True

    def test_a_plain_answer_keeps_the_middleware_away(self) -> None:
        response = StreamingHttpResponse([b""], content_type="text/html")
        assert prepare_stream(_request("identity"), response) is None
        assert getattr(response, OPT_OUT) is False

    @pytest.mark.parametrize(
        ("mode", "sse", "coding"),
        [("off", True, None), ("shared", False, "gzip"), ("reset", True, "gzip")],
    )
    def test_a_topic_follows_sse_topics(self, mode, sse, coding) -> None:
        response = StreamingHttpResponse([b""], content_type="text/event-stream")
        with _compression(SSE_TOPICS=mode, SSE=sse):
            encoding = prepare_stream(_request(), response, topic=True)
        assert (encoding and encoding.coding) == coding
        if mode == "off":
            assert "Vary" not in response

    def test_reset_never_picks_brotli(self, monkeypatch) -> None:
        install(monkeypatch, brotli=fake_brotli())
        response = StreamingHttpResponse([b""], content_type="text/event-stream")
        with _compression(SSE_TOPICS="reset", ORDER=["br"]):
            assert prepare_stream(_request("br"), response, topic=True) is None

    def test_a_reset_encoding_drops_the_window_per_write(self) -> None:
        response = StreamingHttpResponse([b""], content_type="text/event-stream")
        with _compression(SSE_TOPICS="reset", PADDING=0):
            encoding = prepare_stream(_request(), response, topic=True)
        event = bytes(range(256))
        first, again = encoding.write(event), encoding.write(event)
        assert len(again) > len(event)
        assert zlib.decompressobj(31).decompress(first + again) == event * 2

    def test_partial_event_streams_follow_sse(self) -> None:
        response = StreamingHttpResponse([b""], content_type="text/event-stream")
        with _compression(SSE=False):
            assert prepare_stream(_request(), response) is None


class TestDocumentCoding:
    """The coding a document stream goes out in, read before the response exists."""

    def test_a_stream_that_encodes_itself_buffers_nowhere(self) -> None:
        with override_settings(MIDDLEWARE=[GZIP_MIDDLEWARE]):
            coding = compression_manager.document_coding(_request())
        assert coding == ("gzip", False)

    def test_identity_answers_nothing(self) -> None:
        assert compression_manager.document_coding(_request("identity")) == (
            None,
            False,
        )

    @pytest.mark.parametrize(
        "scope", [{"ENABLED": False}, {"STREAMS": "middleware"}, {"ORDER": ["zstd"]}]
    )
    def test_django_gzip_buffers_below_six_one(self, scope) -> None:
        with _compression(**scope), override_settings(MIDDLEWARE=[GZIP_MIDDLEWARE]):
            coding = compression_manager.document_coding(_request("gzip"))
        assert coding == ("gzip", django.VERSION[:2] < (6, 1))

    def test_the_middleware_owning_streams_flushes_them(self) -> None:
        with (
            _compression(STREAMS="middleware"),
            override_settings(MIDDLEWARE=[MIDDLEWARE]),
        ):
            coding = compression_manager.document_coding(_request())
        assert coding == ("gzip", False)

    def test_html_outside_content_types_is_left_to_django(self) -> None:
        with _compression(CONTENT_TYPES=["application/json"]):
            assert compression_manager.document_coding(_request()) == (None, False)


class TestDecodeResponse:
    """`decode_response` reads a body back from whatever coding it was sent in."""

    def test_a_plain_body_reads_as_itself(self) -> None:
        response = HttpResponse(BODY)
        assert decode_response(response) == BODY.encode()
        response["Content-Encoding"] = "identity"
        assert decode_response(response) == BODY.encode()

    def test_a_buffered_body_decodes(self) -> None:
        response = compress_response(_request(), HttpResponse(BODY))
        assert decode_response(response).startswith(BODY.encode())

    @_compression(PADDING=0)
    def test_a_stream_decodes_write_by_write(self, monkeypatch) -> None:
        install(monkeypatch, brotli=fake_brotli())
        stream = StreamingHttpResponse(iter([b"<p>a</p>", b"<p>b</p>"]))
        compress_response(_request("br"), stream)
        assert stream["Content-Encoding"] == "br"
        decode = response_decoder(stream)
        assert [decode(part) for part in stream] == [b"<p>a</p>", b"<p>b</p>", b""]

    def test_an_unknown_coding_is_refused(self) -> None:
        response = HttpResponse(b"x", headers={"Content-Encoding": "deflate"})
        with pytest.raises(ValueError, match="'deflate'"):
            decode_response(response)


class TestNoCompress:
    """`no_compress` keeps every response of a plain view uncompressed."""

    def test_a_sync_view_is_marked(self) -> None:
        @no_compress
        def view(request):
            return HttpResponse(BODY)

        response = compress_response(_request(), view(_request()))
        assert getattr(response, OPT_OUT) is False
        assert "Content-Encoding" not in response
        assert view.__name__ == "view"

    async def test_an_async_view_stays_async_and_is_marked(self) -> None:
        @no_compress
        async def view(request):
            return HttpResponse(BODY)

        assert inspect.iscoroutinefunction(view)
        response = await view(_request())
        assert getattr(response, OPT_OUT) is False


async def _aiter(items):
    for item in items:
        yield item


class TestMiddlewareFiller:
    """The middleware pads a framework stream at each flush and a foreign one never."""

    @staticmethod
    async def _read(response: StreamingHttpResponse) -> list[bytes]:
        reader = zlib.decompressobj(31)
        return [reader.decompress(part) async for part in response]

    @staticmethod
    def _framework(response: StreamingHttpResponse) -> StreamingHttpResponse:
        """Hand `response` to the middleware the way a framework page stream reaches it."""
        assert prepare_stream(_request(), response) is None
        return response

    async def test_each_coalesced_flush_of_a_framework_stream_carries_filler(
        self,
    ) -> None:
        with _compression(PADDING=32, COALESCE=0, STREAMS="middleware"):
            response = self._framework(
                StreamingHttpResponse(
                    _aiter([b"<p>a</p>", b"<p>b</p>"]), content_type="text/html"
                )
            )
            compress_response(_request(), response)
        flushed = [part for part in await self._read(response) if part]
        assert all(re.search(rb"<!--[\w.]*-->$", part) for part in flushed)
        stripped = [re.sub(rb"<!--[\w.]*-->", b"", part) for part in flushed]
        assert b"".join(stripped) == b"<p>a</p><p>b</p>"

    def test_a_sync_framework_stream_pads_every_write(self) -> None:
        with _compression(PADDING=32, STREAMS="middleware"):
            response = self._framework(
                StreamingHttpResponse(
                    iter([b"<p>a</p>", b"<p>b</p>"]), content_type="text/html"
                )
            )
            compress_response(_request(), response)
        decoded = zlib.decompress(b"".join(response), 31)
        assert decoded.count(b"<!--") == 2
        assert re.sub(rb"<!--[\w.]*-->", b"", decoded) == b"<p>a</p><p>b</p>"

    async def test_a_foreign_stream_is_never_padded(self) -> None:
        response = StreamingHttpResponse(
            _aiter([b"<p title=", b'"x">a</p>']), content_type="text/html"
        )
        with _compression(PADDING=32, COALESCE=0):
            compress_response(_request(), response)
        assert b"".join(await self._read(response)) == b'<p title="x">a</p>'

    async def test_a_type_without_a_frame_flushes_bare(self) -> None:
        with _compression(
            PADDING=32, COALESCE=0, STREAMS="middleware", CONTENT_TYPES=["text/csv"]
        ):
            response = self._framework(
                StreamingHttpResponse(
                    _aiter([b"a,1\n", b"b,2\n"]), content_type="text/csv"
                )
            )
            compress_response(_request(), response)
        assert b"".join(await self._read(response)) == b"a,1\nb,2\n"


class TestCompressionSignals:
    """The chosen coding and the bytes a buffered body shrank to are announced."""

    def test_the_negotiated_coding_is_announced(self) -> None:
        request = _request("gzip")
        with capture_signals(coding_negotiated) as recorder:
            compress_response(request, HttpResponse(BODY))
        event = recorder.first_for(coding_negotiated)
        assert event.sender is CompressionManager
        assert event.kwargs["coding"] == "gzip"
        assert event.kwargs["request"] is request

    def test_a_buffered_body_announces_both_sizes(self) -> None:
        with capture_signals(response_compressed) as recorder:
            response = compress_response(_request("gzip"), HttpResponse(BODY))
        event = recorder.first_for(response_compressed)
        assert event.kwargs["coding"] == "gzip"
        assert event.kwargs["size"] == len(BODY)
        assert event.kwargs["compressed_size"] == len(response.content)
        assert event.kwargs["response"] is response

    def test_no_coding_announces_nothing(self) -> None:
        with capture_signals(coding_negotiated, response_compressed) as recorder:
            compress_response(_request("identity"), HttpResponse(BODY))
        assert recorder.events_for(coding_negotiated) == []
        assert recorder.events_for(response_compressed) == []
