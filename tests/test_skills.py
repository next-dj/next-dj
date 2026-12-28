import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from next.apps.areas import CODE_MODULES
from next.checks import declared_codes
from tests.support.imports import package_root


_REPO = Path(__file__).resolve().parents[1]
_DOCS = _REPO / "docs"
_CLIENT = _REPO / "next/client"
_NOT_CHECKED_OUT = "the documentation and the client source are not checked out"
_AGENTS = package_root() / ".agents"
_SKILLS = sorted(path.parent for path in _AGENTS.glob("skills/*/SKILL.md"))
_PAGES = sorted(_AGENTS.rglob("*.md"))
_SKILL = _AGENTS / "skills/next-dj-development"
_MANUAL = re.compile(r"https://next-dj\.readthedocs\.io/en/stable/([\w/-]+)\.html")
_FIELDS = frozenset(
    {"name", "description", "license", "compatibility", "metadata", "allowed-tools"}
)
_NAME = re.compile(r"next-dj(?:-[a-z0-9]+)+")
_FRONTMATTER = re.compile(r"\A---\n(.*?)\n---\n", re.DOTALL)
_LINK = re.compile(r"\]\(([^)\s]+)\)")
_CODE = re.compile(r"(?<![\w.])next\.[a-z]+\.[CDEIW][0-9]{3}\b")
_ATTRIBUTE = re.compile(r"data-next-[a-z]+(?:-[a-z]+)*")
_FILE = re.compile(
    r"^`((?:config|notes|tests)/[^`\n]+|pytest\.ini)`([^\n]*):\n\n```\w+\n(.*?)^```$",
    re.DOTALL | re.MULTILINE,
)
_REPLACING = re.compile(r", replacing the `(\w+)` callable")

_RUN = """
import os
import sys

import django
import pytest
from django.core.management import call_command

os.environ["DJANGO_SETTINGS_MODULE"] = "config.settings"
django.setup()
call_command("makemigrations", "notes", verbosity=0)
call_command("check", fail_level="WARNING")
sys.exit(pytest.main(["-p", "no:cacheprovider", "tests"]))
"""
_SETTINGS = """
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
SECRET_KEY = "skill-examples-need-a-key-of-fair-length"
DEBUG = True
ROOT_URLCONF = "config.urls"
STATIC_URL = "static/"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
DATABASES = {
    "default": {"ENGINE": "django.db.backends.sqlite3", "NAME": BASE_DIR / "db.sqlite3"}
}
MIDDLEWARE = [
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
]
"""
_COMPONENTS = "notes/pages/_components"

# The files a reference leaves to its reader, by the reference that needs them.
_LEFT_TO_THE_READER = {
    "boundaries": {
        "notes/services.py": "\ndef find_similar(note, visible):\n    return [note]\n",
        "notes/pages/stats/template.djx": "<p>{{ notes|length }}</p>\n",
        "notes/pages/stats/loading.djx": "<p>Loading</p>\n",
        f"{_COMPONENTS}/similar_notes/component.djx": "<p>{{ similar|length }}</p>\n",
        f"{_COMPONENTS}/similar_notes/loading.djx": "<p>Loading</p>\n",
    },
    "components": {
        "notes/pages/archive/page.py": (
            "from next import context\n\n\n"
            '@context("notes")\ndef notes() -> list:\n    return []\n'
        )
    },
    "forms": {
        "notes/models.py": (
            "\nclass Attachment(models.Model):\n"
            "    note = models.ForeignKey(Note, on_delete=models.CASCADE)\n"
            "    file = models.FileField()\n"
        ),
        "notes/pages/notes/[int:note]/attach/template.djx": (
            '{% form "attach_form" %}{{ form.as_div }}{% endform %}\n'
        ),
        "tests/test_note_forms.py": (
            "\ndef test_settings_draw_every_widget(next_client, admin_user) -> None:\n"
            "    next_client.force_login(admin_user)\n"
            '    data = {"signature": "Ann", "digest": "weekly", "mail": "on"}\n'
            '    refused = data | {"signature": ""}\n'
            "    response = next_client.post_action(\n"
            '        "settings_form", refused, origin="/settings/"\n'
            "    )\n"
            "    html = response.content.decode()\n"
            '    assert html.count(" checked") == 2\n'
            "    assert next_client.post_action(\n"
            '        "settings_form", data, origin="/settings/"\n'
            "    ).status_code == 302\n"
            "\ndef test_bulk_page_saves_own_rows(next_client, admin_user) -> None:\n"
            '    note = Note.objects.create(owner=admin_user, title="Old")\n'
            "    next_client.force_login(admin_user)\n"
            '    rows = {"form-TOTAL_FORMS": "1", "form-INITIAL_FORMS": "1"}\n'
            '    rows |= {"form-0-id": str(note.pk), "form-0-title": "New"}\n'
            '    origin = "/notes/bulk/"\n'
            '    assert b"Old" in next_client.get(origin).content\n'
            '    refused = rows | {"form-0-title": ""}\n'
            '    response = next_client.post_action("save_notes", refused, origin=origin)\n'
            "    assert response.status_code == 200\n"
            '    response = next_client.post_action("save_notes", rows, origin=origin)\n'
            "    assert response.status_code == 302\n"
            "    note.refresh_from_db()\n"
            '    assert note.title == "New"\n'
        ),
    },
}


def _shown(path: Path) -> str:
    return path.relative_to(_AGENTS).as_posix()


def _links(page: Path) -> list[str]:
    return _LINK.findall(page.read_text(encoding="utf-8"))


def _fields(skill: Path) -> dict[str, str]:
    match = _FRONTMATTER.match((skill / "SKILL.md").read_text(encoding="utf-8"))
    lines = match.group(1).splitlines() if match else []
    return {name: value for name, _, value in (line.partition(": ") for line in lines)}


def _add(files: dict[str, str], page: Path) -> None:
    """Add the files a page shows, a fragment beside what the file already holds.

    A fragment for the inside of another block has no place of its own and stays out,
    and one replacing a callable takes the earlier declaration out.
    """
    for name, fragment, body in _FILE.findall(page.read_text(encoding="utf-8")):
        if fragment.startswith(", inside"):
            continue
        held = files.get(name, "") if fragment else ""
        replacing = _REPLACING.fullmatch(fragment)
        if replacing is not None:
            old = rf"^@[^\n]*\ndef {replacing[1]}\(.*?(?=^[^\s)]|\Z)"
            held, taken = re.subn(old, "", held, flags=re.DOTALL | re.MULTILINE)
            assert taken == 1
        parts = (held, body) if name.endswith((".py", ".mjs")) else (body, held)
        files[name] = "\n".join(part for part in parts if part)


def _project_files(references: tuple[str, ...]) -> dict[str, str]:
    """Return the core pattern with the examples of `references` on top."""
    setup: dict[str, str] = {}
    _add(setup, _SKILL / "references/project-setup.md")
    _add(setup, _SKILL / "references/testing.md")
    files = {name: setup[name] for name in ("config/urls.py", "pytest.ini")}
    login = "notes/templates/registration/login.html"
    files[login] = setup[login]
    _add(files, _SKILL / "SKILL.md")
    for reference in references:
        _add(files, _SKILL / f"references/{reference}.md")
        for name, body in _LEFT_TO_THE_READER.get(reference, {}).items():
            files[name] = files.get(name, "") + body
    apps = setup["config/settings.py"].partition("NEXT_FRAMEWORK")[0]
    return files | {
        "run.py": _RUN,
        "config/__init__.py": "",
        "config/settings.py": _SETTINGS + apps,
        "notes/__init__.py": "",
        "notes/migrations/__init__.py": "",
    }


class TestSkills:
    def test_package_ships_a_skill(self) -> None:
        assert [skill.name for skill in _SKILLS] == ["next-dj-development"]

    @pytest.mark.parametrize("skill", _SKILLS, ids=lambda skill: skill.name)
    def test_frontmatter_follows_the_specification(self, skill: Path) -> None:
        fields = _fields(skill)
        assert {"name", "description"} <= fields.keys() <= _FIELDS
        assert fields["name"] == skill.name
        assert _NAME.fullmatch(skill.name)
        assert 0 < len(fields["description"]) <= 1024
        assert re.search(r"[<>]|: | #", fields["description"]) is None

    @pytest.mark.parametrize("skill", _SKILLS, ids=lambda skill: skill.name)
    def test_body_stays_short(self, skill: Path) -> None:
        lines = (skill / "SKILL.md").read_text(encoding="utf-8").splitlines()
        assert len(lines) < 500

    @pytest.mark.parametrize("skill", _SKILLS, ids=lambda skill: skill.name)
    def test_body_links_every_reference(self, skill: Path) -> None:
        linked = {
            link
            for link in _links(skill / "SKILL.md")
            if "://" not in link and not link.startswith("#")
        }
        held = {path.relative_to(skill).as_posix() for path in skill.rglob("*.md")}
        assert linked == held - {"SKILL.md"}

    @pytest.mark.parametrize("page", _PAGES, ids=_shown)
    def test_relative_links_resolve(self, page: Path) -> None:
        targets = (link.partition("#")[0] for link in _links(page) if "://" not in link)
        assert [name for name in targets if not (page.parent / name).exists()] == []

    @pytest.mark.parametrize("page", _PAGES, ids=_shown)
    def test_check_codes_exist(self, page: Path) -> None:
        declared = {
            code.id
            for module in CODE_MODULES
            for code in declared_codes(module).values()
        }
        assert set(_CODE.findall(page.read_text(encoding="utf-8"))) <= declared

    @pytest.mark.skipif(not _DOCS.is_dir(), reason=_NOT_CHECKED_OUT)
    @pytest.mark.parametrize("page", _PAGES, ids=_shown)
    def test_documentation_links_name_a_page(self, page: Path) -> None:
        names = _MANUAL.findall(page.read_text(encoding="utf-8"))
        pages = [(_DOCS / name).with_suffix(".rst") for name in names]
        assert [path for path in pages if not path.is_file()] == []

    @pytest.mark.skipif(not _CLIENT.is_dir(), reason=_NOT_CHECKED_OUT)
    @pytest.mark.parametrize("page", _PAGES, ids=_shown)
    def test_markup_attributes_exist(self, page: Path) -> None:
        sources = [
            path.read_text(encoding="utf-8")
            for suffix in ("*.ts", "*.py")
            for path in package_root().rglob(suffix)
            if not path.name.endswith(".test.ts")
        ]
        known = set(_ATTRIBUTE.findall("\n".join(sources)))
        assert set(_ATTRIBUTE.findall(page.read_text(encoding="utf-8"))) <= known

    @pytest.mark.parametrize(
        "references",
        [
            pytest.param((), id="core"),
            pytest.param(("boundaries",), id="boundaries"),
            pytest.param(("components",), id="components"),
            pytest.param(("forms",), id="forms"),
            pytest.param(("form-wizard",), id="form-wizard"),
            pytest.param(("partial-rendering", "testing"), id="partial-rendering"),
            pytest.param(("realtime", "testing"), id="realtime"),
        ],
    )
    def test_examples_run(self, tmp_path: Path, references: tuple[str, ...]) -> None:
        for name, body in _project_files(references).items():
            target = tmp_path / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(body, encoding="utf-8")
        env = {name: os.environ[name] for name in os.environ if "PYTEST" not in name}
        completed = subprocess.run(
            [sys.executable, "run.py"],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert completed.returncode == 0, completed.stdout + completed.stderr
