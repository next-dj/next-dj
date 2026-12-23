from __future__ import annotations

import types
from pathlib import Path

import pytest
from django.conf import settings
from django.test import RequestFactory

from next.checks.urlconfs import active_urlconf
from next.seo import RobotsRule
from next.seo.robots import DeclaredRobots, render_robots
from next.seo.views import robots_view
from tests.support import WITH_BASE, routed, write_robots, write_tree


AGENTS = (
    "GPTBot",
    "ClaudeBot",
    "Google-Extended",
    "Applebot-Extended",
    "Meta-ExternalAgent",
    "CCBot",
    "Bytespider",
    "OAI-SearchBot",
    "Claude-SearchBot",
    "PerplexityBot",
    "ChatGPT-User",
    "Claude-User",
    "Perplexity-User",
    "Meta-ExternalFetcher",
)
RULES = tuple(
    RobotsRule(user_agent=agent, disallow=("/private/", "/search/*?q="))
    for agent in AGENTS
)


class TestBenchRobots:
    """Rendering `/robots.txt` from the declared groups of the robots module."""

    @pytest.mark.benchmark(group="seo.robots")
    def test_render_every_ai_group(self, benchmark) -> None:
        sitemaps = ("https://acme.example/sitemap.xml",)
        assert render_robots(RULES, sitemaps).count("User-agent:") == len(AGENTS)
        benchmark(render_robots, RULES, sitemaps)

    @pytest.mark.benchmark(group="seo.robots")
    def test_rules_of_a_declared_module(self, benchmark) -> None:
        module = types.ModuleType("robots")
        module.rules = list(RULES)
        robots = DeclaredRobots(Path("robots.py"), module)
        benchmark(robots.render, None, "https://acme.example/sitemap.xml")

    @pytest.mark.benchmark(group="seo.robots")
    def test_robots_view(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, benchmark
    ) -> None:
        root = write_tree(tmp_path / "pages", sitemap="")
        seo = write_robots(tmp_path, monkeypatch).seo
        request = RequestFactory().get("/robots.txt")
        with routed(root, **WITH_BASE, **seo), active_urlconf(settings.ROOT_URLCONF):
            assert robots_view(request).status_code == 200
            benchmark(robots_view, request)
