"""The `/robots.txt` source, the module `NEXT_FRAMEWORK["SEO"]["ROBOTS"]` names."""

from __future__ import annotations

import importlib
import importlib.util
import logging
import re
import traceback
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final
from urllib.parse import urlsplit

from next.deps.resolver import current_resolver
from next.introspect import describe_callable
from next.stamps import snapshot
from next.utils import WEB_SCHEMES

from .discovery import BrokenSource, declared_cache
from .markers import RobotsRule


if TYPE_CHECKING:
    import types
    from collections.abc import Sequence

    from django.http import HttpRequest

    from next.pages.responses import CacheControl


logger = logging.getLogger(__name__)

_BREAKS: Final = re.compile(r"[\r\n]")
_FAILED_IMPORT: Final = "%s failed to import, so /robots.txt answers 503"


def render_group(rule: RobotsRule) -> str:
    """Render one `User-agent` group, adding `Disallow:` to a group without rules.

    Under RFC 9309 a group of agent lines alone merges into the next group.
    """
    lines = [f"User-agent: {agent}" for agent in rule.user_agents]
    lines.extend(f"Allow: {path}" for path in rule.allow)
    lines.extend(f"Disallow: {path}" for path in rule.disallow)
    if not rule.allow and not rule.disallow:
        lines.append("Disallow:")
    if rule.crawl_delay is not None:
        lines.append(f"Crawl-delay: {rule.crawl_delay}")
    return "\n".join(lines)


def render_robots(rules: Sequence[RobotsRule], sitemaps: Sequence[str]) -> str:
    """Render the groups, or one allowing every crawler, then the sitemap lines."""
    blocks = [render_group(rule) for rule in rules or (RobotsRule(),)]
    if sitemaps:
        blocks.append("\n".join(f"Sitemap: {url}" for url in sitemaps))
    return "\n\n".join(blocks) + "\n"


def rules_of(value: object) -> tuple[RobotsRule, ...]:
    """Return the `RobotsRule` items of a declared list or tuple, ignoring the rest."""
    if not isinstance(value, list | tuple):
        return ()
    return tuple(rule for rule in value if isinstance(rule, RobotsRule))


def declared_rules(module: types.ModuleType) -> tuple[RobotsRule, ...]:
    """Return the groups a robots module lists, empty when `rules` is a callable."""
    return rules_of(getattr(module, "rules", ()))


def is_sitemap_url(value: object) -> bool:
    """Whether a declared `Sitemap:` line is an absolute http or https URL."""
    if not isinstance(value, str) or _BREAKS.search(value) is not None:
        return False
    try:
        parts = urlsplit(value)
    except ValueError:
        return False
    return parts.scheme in WEB_SCHEMES and bool(parts.netloc)


def sitemap_urls_of(value: object) -> tuple[str, ...]:
    """Return the absolute sitemap URLs a declared list or tuple holds."""
    if not isinstance(value, list | tuple):
        return ()
    return tuple(url for url in value if is_sitemap_url(url))


@dataclass(frozen=True, slots=True)
class DeclaredRobots:
    """A robots module whose `rules` and `sitemaps` are lists or callables."""

    path: Path
    module: types.ModuleType

    def _declared(self, name: str, request: HttpRequest | None) -> object:
        """Return the attribute `name`, a callable called through the resolver."""
        declared = getattr(self.module, name, ())
        if not callable(declared):
            return declared
        try:
            resolved = current_resolver().resolve_dependencies(
                declared, request=request
            )
            return declared(**resolved)
        except Exception as exc:
            exc.add_note(
                f"Raised by the {name} callable {describe_callable(declared)} "
                f"of {self.path}."
            )
            raise

    def rules(self, request: HttpRequest | None) -> tuple[RobotsRule, ...]:
        """Return the groups the module declares for `request`."""
        return rules_of(self._declared("rules", request))

    def sitemaps(self, request: HttpRequest | None) -> tuple[str, ...]:
        """Return the extra sitemap URLs the module declares for `request`."""
        return sitemap_urls_of(self._declared("sitemaps", request))

    @property
    def cache(self) -> CacheControl | None:
        """Return the cache control the module declares for the response."""
        return declared_cache(self.module)

    def render(self, request: HttpRequest | None, sitemap_url: str | None) -> str:
        """Render the groups, then the framework sitemap ahead of the declared ones."""
        own = () if sitemap_url is None else (sitemap_url,)
        return render_robots(self.rules(request), (*own, *self.sitemaps(request)))


type RobotsSource = DeclaredRobots | BrokenSource


def _on_path(name: str | None, dotted: str) -> bool:
    """Whether the module `name` is `dotted` or one of its parent packages."""
    return name is not None and (dotted == name or dotted.startswith(f"{name}."))


def module_file(dotted: str) -> Path | None:
    """Return the source file of the module `dotted` names, `None` when none is found.

    Finding it imports the parent packages, and what a parent raises propagates.
    """
    if dotted.startswith("."):
        return None
    try:
        spec = importlib.util.find_spec(dotted)
    except ModuleNotFoundError as exc:
        if not _on_path(exc.name, dotted):
            raise
        return None
    if spec is None or spec.origin is None or not spec.has_location:
        return None
    return Path(spec.origin)


def failed_files(exc: BaseException) -> tuple[Path, ...]:
    """Return every source file the traceback of `exc` ran through, in order."""
    names = [frame.filename for frame in traceback.extract_tb(exc.__traceback__)]
    if isinstance(exc, SyntaxError) and exc.filename:
        names.append(exc.filename)
    return tuple(dict.fromkeys(Path(name) for name in names if Path(name).is_file()))


def _broken(
    exc: Exception, held: tuple[Path, int | None] | None = None
) -> BrokenSource:
    """Return the source of a failed import, stamping every file it ran through.

    `held` is the module file with the stamp taken before the import ran.
    """
    path = None if held is None else held[0]
    rest = ((file, snapshot(file)) for file in failed_files(exc) if file != path)
    stamps = (*(() if held is None else (held,)), *rest)
    return BrokenSource(path, exc, stamps)


def load_robots(dotted: str) -> RobotsSource:
    """Import the module `dotted` names, keeping an import failure for the checks.

    A name the import system finds no file for is never imported, see `next.conf.E004`.
    """
    try:
        path = module_file(dotted)
    except Exception as exc:
        logger.exception(_FAILED_IMPORT, dotted)
        return _broken(exc)
    if path is None:
        return BrokenSource(None)
    # Stamped before the import, so a write in between leaves the source stale.
    held = (path, snapshot(path))
    try:
        module = importlib.import_module(dotted)
    except Exception as exc:
        logger.exception(_FAILED_IMPORT, dotted)
        return _broken(exc, held)
    return DeclaredRobots(path, module)


def rule_pattern(path: str) -> re.Pattern[str]:
    """Compile a robots path, `*` matching anything and a final `$` anchoring it."""
    anchored = path.endswith("$")
    body = ".*".join(re.escape(part) for part in path.removesuffix("$").split("*"))
    return re.compile(body + ("$" if anchored else ""))


__all__ = [
    "DeclaredRobots",
    "RobotsSource",
    "declared_rules",
    "failed_files",
    "is_sitemap_url",
    "load_robots",
    "module_file",
    "render_group",
    "render_robots",
    "rule_pattern",
    "rules_of",
    "sitemap_urls_of",
]
