from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from unittest.mock import patch

import pytest
from django.http import HttpRequest
from django.middleware.csrf import _unmask_cipher_token, get_token, rotate_token
from django.template import Context
from django.template.context_processors import csrf
from django.test import RequestFactory, override_settings

from next.assets import AssetCollector
from next.boundaries.failures import ErrorKind, unrun_error
from next.components import render_component
from next.components.facade import render_component_error, render_component_loading
from next.components.modules import load_component_module
from next.csrf import token_minted, token_secret
from next.defer import reload as reload_module, render as job_module
from next.defer.components import SiteCapture, capture
from next.djx import Template
from next.pages.boundaries import Caught
from next.pages.jobs import PageErrorUI, PageJob
from next.pages.loaders import PageBoundary, forget_layout_texts
from next.pages.manager import page
from next.pages.skeletons import render_skeleton
from next.partial import layers, render_zone
from next.seeding import REQUEST_KEY, TEMPLATE_PATH_KEY
from tests.pages.shells import error_shell
from tests.support import rewrite_in_tick, write_page
from tests.support.components import component_info, serve_components


type Place = Callable[[Path, str, HttpRequest], str]

_FAILING = (
    "from next.pages import context\n\n\n"
    '@context("result")\n'
    "def result():\n"
    '    raise ValueError("context")\n'
)
_KEYED = (
    "from next.pages import context\n\n\n"
    '@context("csrf_token")\n'
    "def csrf_token():\n"
    '    return "own"\n'
)
_LINK = '<a href="/sheet/" data-next-layer="sheet">open</a>'


@dataclass(frozen=True, slots=True)
class _Drawn:
    """A page body drawn by a function over the context a page render builds."""

    draw: Callable[[Context], str]

    def render(self, context: Context) -> str:
        with context.bind_template(Template("")):
            return self.draw(context)


def _written(path: Path, source: str) -> Path:
    rewrite_in_tick(path, source)
    forget_layout_texts()
    return path


def _over(root: Path, request: HttpRequest, template: object, **data: object) -> str:
    """Return `template` rendered as the body of a page under `root`."""
    data[REQUEST_KEY] = request
    html, _collector = page.render_with_assets(
        root / "page.py", template, data, request=request
    )
    return html


def _page(root: Path, source: str, request: HttpRequest) -> str:
    return _over(root, request, Template(source))


def _include_only(root: Path, source: str, request: HttpRequest) -> str:
    template = Template("{% include part only %}")
    return _over(root, request, template, part=Template(source))


def _page_error(root: Path, source: str, request: HttpRequest) -> str:
    ui = PageErrorUI(_written(root / "error.djx", source), None, _site(request))
    return ui.render(unrun_error(ErrorKind.ERROR), ErrorKind.ERROR)


def _page_loading(root: Path, source: str, request: HttpRequest) -> str:
    loading = _written(root / "loading.djx", source)
    job = PageJob(None, None, Template("").nodelist, loading, "l")
    return job.loading(_site(request))[0]


def _after_failure(root: Path, source: str, request: HttpRequest) -> str:
    """Return the content a job renders once a boundary inside it caught a failure."""
    boundary = PageBoundary(0, 0, root / "error.djx", None)
    job = PageJob(None, None, Template(source).nodelist, root / "loading.djx", "l")
    caught = Caught(boundary, ValueError("context"))
    shell = error_shell(root / "error.djx")
    return _over(
        root, request, _Drawn(lambda context: job._failed(context, caught, shell))
    )


def _zone(root: Path, source: str, request: HttpRequest) -> str:
    page_file = write_page(
        root, "zoned", "x = 1\n", body='{% zone "z" %}' + source + "{% endzone %}"
    )
    return render_zone(page_file, ("z",), request).html["z"]


def _zone_error(root: Path, source: str, request: HttpRequest) -> str:
    pages = root / "pages"
    page_file = write_page(
        pages, "z", _FAILING, body='{% zone "z" %}{{ result }}{% endzone %}'
    )
    (pages / "layout.djx").write_text("<html>{% template %}</html>")
    (pages / "z" / "error.djx").write_text(source)
    result = render_zone(page_file, ("z",), request)
    assert result.failed
    return result.html["z"]


def _skeleton(root: Path, source: str, request: HttpRequest) -> str:
    return render_skeleton(_written(root / "loading.z.djx", source), _site(request))


def _layer(root: Path, source: str, request: HttpRequest) -> str:
    skeleton = _written(root / "loading.sheet.djx", source)
    with patch.object(layers, "_skeleton", return_value=skeleton):
        return layers.stash_layers(_LINK, AssetCollector(), request)


def _simple(root: Path, source: str, request: HttpRequest) -> str:
    info = component_info(root, template=source, is_simple=True)
    return render_component(info, {}, request=request)


def _composite(root: Path, source: str, request: HttpRequest) -> str:
    module = root / "component.py"
    module.write_text("# no render\n")
    load_component_module(module)
    info = component_info(root, template=source, module=module)
    return render_component(info, {}, request=request)


def _tagged(root: Path, source: str, request: HttpRequest) -> str:
    with serve_components(root, {"probe": source}) as page_path:
        return _over(
            root,
            request,
            Template('{% component "probe" %}'),
            **{TEMPLATE_PATH_KEY: page_path},
        )


def _component_error(root: Path, source: str, request: HttpRequest) -> str:
    info = component_info(root, template="", error=source)
    return render_component_error(info, {"error": None}, request)


def _component_loading(root: Path, source: str, request: HttpRequest) -> str:
    info = component_info(root, template="", loading=source)
    return render_component_loading(info, {}, request)


def _job(root: Path, source: str, request: HttpRequest) -> str:
    taken = SiteCapture({REQUEST_KEY: request}, None, True, None, None)
    return Template(source).render(job_module._context(taken, AssetCollector()))


def _reload(root: Path, source: str, request: HttpRequest) -> str:
    context = reload_module._context(request, AssetCollector(), root / "page.py")
    return Template(source).render(context)


def _site(request: HttpRequest) -> Context:
    return Context({REQUEST_KEY: request})


PLACES: dict[str, Place] = {
    "page": _page,
    "include-only": _include_only,
    "page-error": _page_error,
    "page-loading": _page_loading,
    "after-failure": _after_failure,
    "zone": _zone,
    "zone-error": _zone_error,
    "zone-skeleton": _skeleton,
    "layer-skeleton": _layer,
    "simple-component": _simple,
    "composite-component": _composite,
    "component-call": _tagged,
    "component-error": _component_error,
    "component-loading": _component_loading,
    "deferred-job": _job,
    "reload": _reload,
}


@pytest.fixture()
def visit(rf: RequestFactory) -> HttpRequest:
    request = rf.get("/", {"q": "a"})
    request.current_app = "first"
    return request


@pytest.mark.urls("tests.support.instances")
@pytest.mark.parametrize(
    ("source", "shown"),
    [
        pytest.param("{% querystring page=2 %}", "?q=a&amp;page=2", id="querystring"),
        pytest.param("{% url 'polls:index' %}", "/first/", id="url"),
        pytest.param("{% csrf_token %}", 'name="csrfmiddlewaretoken"', id="csrf"),
    ],
)
@pytest.mark.parametrize("place", PLACES.values(), ids=PLACES)
def test_a_tag_reading_the_request_works_in_every_place(
    tmp_path: Path, visit: HttpRequest, place: Place, source: str, shown: str
) -> None:
    assert shown in place(tmp_path, source, visit)


@pytest.mark.parametrize("place", PLACES.values(), ids=PLACES)
def test_a_render_showing_no_token_mints_none(
    tmp_path: Path, visit: HttpRequest, place: Place
) -> None:
    assert "bare" in place(tmp_path, "bare", visit)
    assert (token_minted(visit), token_secret(visit)) == (False, None)


@pytest.mark.parametrize(
    "processor",
    [
        pytest.param(lambda _request: {}, id="lazy-layer"),
        pytest.param(csrf, id="django-processor"),
    ],
)
def test_a_capture_of_a_page_mints_no_token(
    tmp_path: Path, visit: HttpRequest, processor: Callable
) -> None:
    taken: list[SiteCapture] = []

    def draw(context: Context) -> str:
        taken.append(capture(context))
        job_module._context(taken[0], AssetCollector())
        return ""

    _over(tmp_path, visit, _Drawn(draw), **processor(visit))
    assert not token_minted(visit)
    assert len(str(taken[0].data["csrf_token"])) == len(get_token(visit))


def own_token(request: HttpRequest) -> dict[str, str]:
    return {"csrf_token": "own"}


@pytest.mark.parametrize(
    ("source", "processors"),
    [
        pytest.param(_KEYED, [], id="context"),
        pytest.param("x = 1\n", [f"{__name__}.own_token"], id="processor"),
    ],
)
def test_a_page_giving_its_own_token_wins_over_the_lazy_one(
    tmp_path: Path, visit: HttpRequest, source: str, processors: list[str]
) -> None:
    body = '{% zone "z" %}[{{ csrf_token }}{% component "probe" %}]{% endzone %}'
    page_file = write_page(tmp_path, "own", source, body=body)
    engine = {
        "BACKEND": "next.templates.NextTemplates",
        "OPTIONS": {"context_processors": processors},
    }
    with (
        override_settings(TEMPLATES=[engine]),
        serve_components(tmp_path, {"probe": "-{{ csrf_token }}"}),
    ):
        whole = page.render(page_file, visit)
        zone = render_zone(page_file, ("z",), visit).html["z"]
    assert "[own-own]" in whole
    assert "[own-own]" in zone
    assert not token_minted(visit)


@pytest.mark.parametrize("place", [_page, _tagged], ids=["page", "component-call"])
def test_a_token_read_after_a_login_is_the_new_one(
    tmp_path: Path, visit: HttpRequest, place: Place
) -> None:
    visit.login = lambda: rotate_token(visit) or ""
    source = "{{ csrf_token }}|{{ csrf_token }}|{{ request.login }}{{ csrf_token }}"
    before, again, after = place(tmp_path, source, visit).split("|")
    assert before == again
    assert _unmask_cipher_token(before) != _unmask_cipher_token(after)
    assert _unmask_cipher_token(after) == token_secret(visit)
