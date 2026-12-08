from collections.abc import Iterator
from pathlib import Path

import pytest
from django.core.checks import run_checks
from django.test import override_settings

from next.checks import NEXT
from next.compression import GzipBackend
from next.compression.checks import (
    GZIP_MIDDLEWARE,
    MIDDLEWARE,
    check_compress_declarations,
    check_compression_codecs,
    check_compression_cookies,
    check_compression_middleware,
    check_compression_paths,
    check_compression_settings,
    check_stream_middleware,
)
from next.middleware import CompressionMiddleware
from next.pages.declarations import page_declarations
from next.pages.loaders import load_python_module_memo
from next.testing import override_next_settings
from tests.support.checks import written
from tests.support.compressors import fake_brotli, fake_zstandard, install


SECURITY = "django.middleware.security.SecurityMiddleware"
COMMON = "django.middleware.common.CommonMiddleware"
CONDITIONAL = "django.middleware.http.ConditionalGetMiddleware"
FETCH = "django.middleware.cache.FetchFromCacheMiddleware"
CACHE = "django.middleware.cache.CacheMiddleware"
UPDATE = "django.middleware.cache.UpdateCacheMiddleware"


GZIP = [{"BACKEND": "next.compression.GzipBackend"}]
ZSTD = "next.compression.ZstdBackend"
BROTLI = "next.compression.BrotliBackend"


class CustomCompression:
    pass


class Unshipped(GzipBackend):
    coding = "lz"

    def available(self) -> bool:
        return False


class Subclassed(CompressionMiddleware):
    pass


def _compression(**scope: object):
    return override_next_settings(COMPRESSION=scope)


def _entry(dotted: str, **options: int) -> dict[str, object]:
    return {"BACKEND": dotted, "OPTIONS": options}


def _ids(messages) -> list[str]:
    return [message.id for message in messages]


class TestSettingsShape:
    """`check_compression_settings` reports unknown keys and misfit values."""

    def test_silent_without_the_scope(self) -> None:
        with override_settings(NEXT_FRAMEWORK={}):
            assert check_compression_settings() == []

    def test_a_non_dict_scope_is_left_to_the_type_check(self) -> None:
        with written({"COMPRESSION": "on"}):
            assert check_compression_settings() == []

    def test_silent_on_a_valid_scope(self) -> None:
        with _compression(
            ENABLED=False,
            BACKENDS=[_entry("next.compression.GzipBackend", LEVEL=6)],
            CONTENT_TYPES=["text/*"],
        ):
            assert check_compression_settings() == []

    def test_an_unknown_key_yields_the_unknown_keys_error(self) -> None:
        with _compression(LEVEL=6):
            (message,) = check_compression_settings()
        assert message.id == "next.conf.E001"
        assert "NEXT_FRAMEWORK['COMPRESSION'] has unknown keys 'LEVEL'" in message.msg

    @pytest.mark.parametrize(
        "backends",
        [
            pytest.param(["next.compression.GzipBackend"], id="bare-path"),
            pytest.param([{"OPTIONS": {}}], id="no-backend"),
            pytest.param([{"BACKEND": ""}], id="empty-path"),
            pytest.param([{"BACKEND": ZSTD, "NAME": "z"}], id="stray-key"),
            pytest.param([{"BACKEND": ZSTD, "OPTIONS": []}], id="options-list"),
            pytest.param([_entry(ZSTD, PADDING=1)], id="stray-option"),
            pytest.param([_entry(ZSTD, LEVEL=True)], id="bool-level"),
            pytest.param({"BACKEND": ZSTD}, id="one-dict"),
        ],
    )
    def test_a_misfit_backend_entry_yields_the_wrong_shape_error(
        self, backends
    ) -> None:
        with _compression(BACKENDS=backends):
            (message,) = check_compression_settings()
        assert message.id == "next.conf.E005"
        assert "NEXT_FRAMEWORK['COMPRESSION']['BACKENDS'] must be" in message.msg

    def test_misfits_of_two_settings_yield_a_wrong_shape_error_each(self) -> None:
        with _compression(MIN_SIZE="1k", STREAMS="proxy"):
            messages = check_compression_settings()
        assert _ids(messages) == ["next.conf.E005", "next.conf.E005"]
        assert "NEXT_FRAMEWORK['COMPRESSION']['MIN_SIZE'] must be" in messages[0].msg
        assert "'self' or 'middleware'" in messages[1].msg


class TestPaths:
    """`check_compression_paths` reports unusable backend and exclude paths."""

    def test_silent_by_default(self) -> None:
        assert check_compression_paths() == []

    @pytest.mark.parametrize(
        ("dotted", "problem"),
        [
            ("next.compression.Missing", "does not import"),
            ("tests.support.broken.Backend", "raised RuntimeError"),
            (f"{__name__}.CustomCompression", "no subclass of CompressionBackend"),
            ("next.compression.CompressionBackend", "abstract class"),
        ],
    )
    def test_a_backend_path(self, dotted: str, problem: str) -> None:
        with _compression(BACKENDS=[*GZIP, {"BACKEND": dotted}]):
            (message,) = check_compression_paths()
        assert message.id == "next.conf.E004"
        assert "['BACKENDS'][1]['BACKEND']" in message.msg
        assert problem in message.msg

    @pytest.mark.parametrize(
        ("dotted", "problem"),
        [
            (f"{__name__}.missing", "does not import"),
            ("tests.support.broken.exclude", "raised RuntimeError"),
            (f"{__name__}.CACHE", "no callable"),
        ],
    )
    def test_an_exclude_path(self, dotted: str, problem: str) -> None:
        with _compression(EXCLUDE=dotted):
            (message,) = check_compression_paths()
        assert message.id == "next.conf.E004"
        assert "['EXCLUDE']" in message.msg
        assert problem in message.msg

    def test_a_callable_exclude_is_silent(self) -> None:
        with _compression(EXCLUDE=f"{__name__}._ids"):
            assert check_compression_paths() == []


class TestCodecs:
    """`check_compression_codecs` reports codings, ranges and missing libraries."""

    def test_silent_with_every_library(self, monkeypatch) -> None:
        install(monkeypatch, zstandard=fake_zstandard(), brotli=fake_brotli())
        assert check_compression_codecs() == []

    def test_a_default_codec_without_its_library_is_left_out_quietly(self) -> None:
        assert check_compression_codecs() == []

    @pytest.mark.parametrize(
        "scope",
        [
            pytest.param({"ORDER": ["zstd", "gzip"]}, id="order"),
            pytest.param({"BACKENDS": [{"BACKEND": ZSTD}, *GZIP]}, id="backends"),
        ],
    )
    def test_a_named_zstd_without_its_library_is_refused(self, scope) -> None:
        with _compression(**scope):
            (message,) = check_compression_codecs()
        assert message.id == "next.compression.E004"
        assert "names the 'zstd' codec" in message.msg
        assert "pip install 'next.dj[zstd]'" in message.hint

    def test_backends_without_zstd_name_nothing(self) -> None:
        with _compression(
            BACKENDS=[{"BACKEND": "missing.Backend"}, *GZIP], ORDER=["gzip"]
        ):
            assert check_compression_codecs() == []

    def test_a_codec_of_no_extra_without_its_library_is_refused(self) -> None:
        with _compression(
            BACKENDS=[{"BACKEND": f"{__name__}.Unshipped"}, *GZIP], ORDER=["lz", "gzip"]
        ):
            (message,) = check_compression_codecs()
        assert "names the 'lz' codec" in message.msg
        assert "Install the library of the codec" in message.hint

    def test_a_missing_optional_codec_needs_a_written_order(self, monkeypatch) -> None:
        install(monkeypatch, zstandard=fake_zstandard())
        assert check_compression_codecs() == []
        with _compression(ORDER=["br", "gzip"]):
            (message,) = check_compression_codecs()
        assert "names the 'br' codec" in message.msg
        assert "pip install 'next.dj[brotli]'" in message.hint

    def test_disabled_skips_the_libraries(self) -> None:
        with _compression(ENABLED=False, SSE_TOPICS="reset", ORDER=["br"]):
            assert check_compression_codecs() == []

    def test_unknown_codings(self, monkeypatch) -> None:
        install(monkeypatch, zstandard=fake_zstandard(), brotli=fake_brotli())
        with _compression(ORDER=["gzip", "deflate", "deflate"]):
            (message,) = check_compression_codecs()
        assert message.id == "next.compression.E004"
        assert "['ORDER'] names the coding 'deflate'" in message.msg
        assert "br, gzip, zstd" in message.hint

    def test_no_backend_at_all(self) -> None:
        with _compression(BACKENDS=[], ORDER=["gzip"]):
            (message,) = check_compression_codecs()
        assert "['ORDER'] names the coding 'gzip'" in message.msg
        assert "(none)" in message.hint

    def test_a_skipped_entry_is_reported_by_its_path_alone(self) -> None:
        with _compression(
            BACKENDS=[{"BACKEND": "next.compression.Missing"}], ORDER=["gzip"]
        ):
            assert check_compression_codecs() == []
            (message,) = check_compression_paths()
        assert message.id == "next.conf.E004"

    def test_the_default_order_is_never_unserved(self) -> None:
        with _compression(BACKENDS=GZIP):
            assert check_compression_codecs() == []

    def test_levels_and_windows_out_of_range(self, monkeypatch) -> None:
        install(monkeypatch, zstandard=fake_zstandard(), brotli=fake_brotli())
        with _compression(
            BACKENDS=[
                _entry("next.compression.GzipBackend", LEVEL=10, WINDOW=15),
                _entry(BROTLI, LEVEL=11, WINDOW=25),
                _entry(ZSTD, LEVEL=0, WINDOW=20),
            ]
        ):
            messages = check_compression_codecs()
        texts = [message.msg for message in messages]
        assert _ids(messages) == ["next.compression.E004"] * 4
        expected = [
            "[0]['OPTIONS']['LEVEL'] must be an integer from 1 to 9 for the 'gzip'",
            "[0]['OPTIONS']['WINDOW'] must be left out for the 'gzip' codec, whose",
            "[1]['OPTIONS']['WINDOW'] must be an integer from 10 to 24 for the 'br'",
            "[2]['OPTIONS']['LEVEL'] must be an integer from 1 to 22 for the 'zstd'",
        ]
        assert all(map(str.__contains__, texts, expected))
        assert messages[0].hint == "Write a value the codec takes, or drop the option."

    def test_a_zstd_window_past_what_browsers_decode_is_refused(
        self, monkeypatch
    ) -> None:
        install(monkeypatch, zstandard=fake_zstandard())
        with _compression(BACKENDS=[_entry(ZSTD, WINDOW=24), *GZIP]):
            (message,) = check_compression_codecs()
        assert (
            "['WINDOW'] must be an integer from 10 to 23 for the 'zstd'" in message.msg
        )

    def test_reset_topics_need_a_resetting_codec(self, monkeypatch) -> None:
        install(monkeypatch, zstandard=fake_zstandard(), brotli=fake_brotli())
        with _compression(SSE_TOPICS="reset", ORDER=["br"]):
            (message,) = check_compression_codecs()
        assert "'SSE_TOPICS'] is 'reset'" in message.msg
        with _compression(SSE_TOPICS="reset"):
            assert check_compression_codecs() == []


class TestMiddleware:
    """`check_compression_middleware` reports the pair, the absence and the order."""

    @pytest.mark.parametrize(
        "middleware",
        [
            [SECURITY, MIDDLEWARE, COMMON, CONDITIONAL],
            [UPDATE, SECURITY, MIDDLEWARE, COMMON, FETCH],
            [MIDDLEWARE],
        ],
    )
    def test_silent_in_order(self, middleware) -> None:
        with override_settings(MIDDLEWARE=middleware):
            assert check_compression_middleware() == []

    def test_both_compressors_yield_the_duplicated_middleware_error(self) -> None:
        with override_settings(MIDDLEWARE=[MIDDLEWARE, GZIP_MIDDLEWARE]):
            (message,) = check_compression_middleware()
        assert message.id == "next.compression.E001"
        assert GZIP_MIDDLEWARE in message.hint

    def test_a_missing_middleware_is_silent(self) -> None:
        with override_settings(MIDDLEWARE=[SECURITY, GZIP_MIDDLEWARE]):
            assert check_compression_middleware() == []

    def test_a_missing_middleware_while_disabled_is_silent(self) -> None:
        with override_settings(MIDDLEWARE=[]), _compression(ENABLED=False):
            assert check_compression_middleware() == []

    @pytest.mark.parametrize(
        ("middleware", "named"),
        [
            ([COMMON, MIDDLEWARE], [COMMON]),
            ([CONDITIONAL, COMMON, MIDDLEWARE], [COMMON, CONDITIONAL]),
            ([CACHE, MIDDLEWARE], [FETCH]),
            ([FETCH, MIDDLEWARE, COMMON], [FETCH]),
        ],
    )
    def test_listed_below_a_body_reader_yields_the_middleware_order_warning(
        self, middleware, named
    ) -> None:
        with override_settings(MIDDLEWARE=middleware):
            (message,) = check_compression_middleware()
        assert message.id == "next.compression.W001"
        assert f"below {', '.join(named)}," in message.msg

    def test_a_subclass_counts(self) -> None:
        with override_settings(MIDDLEWARE=[f"{__name__}.Subclassed", GZIP_MIDDLEWARE]):
            assert _ids(check_compression_middleware()) == ["next.compression.E001"]

    def test_entries_that_do_not_import_are_skipped(self) -> None:
        with override_settings(MIDDLEWARE=["missing.Middleware", 42, MIDDLEWARE]):
            assert check_compression_middleware() == []


class TestStreamMiddleware:
    """`check_stream_middleware` warns when streams go to a missing middleware."""

    def test_streams_left_to_a_missing_middleware_yield_the_no_middleware_warning(
        self,
    ) -> None:
        with (
            override_settings(MIDDLEWARE=[SECURITY, GZIP_MIDDLEWARE]),
            _compression(STREAMS="middleware"),
        ):
            (message,) = check_stream_middleware()
        assert message.id == "next.compression.W003"
        assert "['STREAMS'] is 'middleware'" in message.msg
        assert MIDDLEWARE in message.hint

    @pytest.mark.parametrize(
        ("middleware", "scope"),
        [
            pytest.param([SECURITY], {}, id="self"),
            pytest.param(
                [SECURITY, MIDDLEWARE], {"STREAMS": "middleware"}, id="listed"
            ),
            pytest.param(
                [f"{__name__}.Subclassed"], {"STREAMS": "middleware"}, id="subclass"
            ),
            pytest.param(
                [], {"STREAMS": "middleware", "ENABLED": False}, id="disabled"
            ),
        ],
    )
    def test_silent_otherwise(self, middleware, scope) -> None:
        with override_settings(MIDDLEWARE=middleware), _compression(**scope):
            assert check_stream_middleware() == []


class TestCookies:
    """Cross-site cookies draw next.compression.W002 from the cookies check."""

    @pytest.mark.parametrize(
        ("session", "csrf", "named"),
        [
            ("None", "Lax", "SESSION_COOKIE_SAMESITE"),
            ("Lax", "none", "CSRF_COOKIE_SAMESITE"),
            ("None", "None", "SESSION_COOKIE_SAMESITE and CSRF_COOKIE_SAMESITE"),
        ],
    )
    def test_a_cross_site_cookie(self, session, csrf, named) -> None:
        with override_settings(
            SESSION_COOKIE_SAMESITE=session, CSRF_COOKIE_SAMESITE=csrf
        ):
            (message,) = check_compression_cookies()
        assert message.id == "next.compression.W002"
        assert message.msg.startswith(f"{named} is 'None'")

    @pytest.mark.parametrize("value", ["Lax", "Strict", False, None])
    def test_silent_otherwise(self, value) -> None:
        with override_settings(
            SESSION_COOKIE_SAMESITE=value, CSRF_COOKIE_SAMESITE=value
        ):
            assert check_compression_cookies() == []

    def test_silent_while_disabled(self) -> None:
        with (
            override_settings(SESSION_COOKIE_SAMESITE="None"),
            _compression(ENABLED=False),
        ):
            assert check_compression_cookies() == []


class TestCompressDeclarations:
    """`next.compression.E003` names a `page.compress()` call outside a `page.py`."""

    @pytest.fixture(autouse=True)
    def _fresh(self) -> Iterator[None]:
        page_declarations.reset()
        yield
        page_declarations.reset()

    def test_a_page_call_is_silent(self, tmp_path: Path) -> None:
        page_file = tmp_path / "page.py"
        page_file.write_text(
            "from next.pages import page\n\npage.compress(enabled=False)\n"
        )
        load_python_module_memo(page_file)
        assert check_compress_declarations() == []

    def test_a_misplaced_call(self, tmp_path: Path) -> None:
        helper = tmp_path / "helpers.py"
        helper.write_text(
            "from next.pages import page\n\npage.compress(enabled=False)\n"
        )
        load_python_module_memo(helper)
        [found] = check_compress_declarations()
        assert found.id == "next.compression.E003"
        assert found.msg == (
            f"page.compress() in {helper} declares nothing, since the call sits "
            "outside a page.py and so names no page."
        )


def test_the_checks_run_under_the_next_tag() -> None:
    with (
        override_settings(MIDDLEWARE=[COMMON, MIDDLEWARE, GZIP_MIDDLEWARE]),
        _compression(ORDER=["zstd", "gzip"]),
    ):
        found = set(_ids(run_checks(tags=[NEXT])))
    with override_settings(MIDDLEWARE=[]), _compression(STREAMS="middleware"):
        found.update(_ids(run_checks(tags=[NEXT])))
    assert {
        "next.compression.E001",
        "next.compression.E004",
        "next.compression.W001",
        "next.compression.W003",
    } <= found
