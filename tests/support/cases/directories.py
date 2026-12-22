from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class DirectoryContentCase:
    """What one directory of a page tree holds and whether the page checks see it.

    An entry ending in `/` is an empty directory, any other an empty file.
    """

    id: str
    entries: tuple[str, ...]
    present: bool


DIRECTORY_CONTENT_CASES: tuple[DirectoryContentCase, ...] = (
    DirectoryContentCase("nothing", (), present=False),
    DirectoryContentCase("bytecode", ("__pycache__/page.pyc",), present=False),
    DirectoryContentCase("nested_bytecode", ("a/b/__pycache__/x.pyc",), present=False),
    DirectoryContentCase("empty_directories", ("a/b/", "c/"), present=False),
    DirectoryContentCase("finder_file", (".DS_Store",), present=False),
    DirectoryContentCase("keep_file", ("a/.gitkeep",), present=False),
    DirectoryContentCase(
        "component_bytecode",
        ("_components/card/__pycache__/component.pyc",),
        present=False,
    ),
    DirectoryContentCase("any_visible_file", ("README.md",), present=True),
    DirectoryContentCase("a_file_at_depth", ("a/b/notes.txt",), present=True),
    DirectoryContentCase(
        "a_file_beside_bytecode", ("__pycache__/page.pyc", "layout.djx"), present=True
    ),
    DirectoryContentCase(
        "a_component", ("_components/card/component.djx",), present=True
    ),
    DirectoryContentCase(
        "a_page_in_a_dot_directory", (".well-known/page.py",), present=True
    ),
)


@dataclass(frozen=True, slots=True)
class RemovedPageCase:
    """A directory a removed page leaves and the codes it draws while it holds a file."""

    trail: str
    codes: tuple[str, ...]


REMOVED_PAGE_CASES: tuple[RemovedPageCase, ...] = (
    RemovedPageCase("foo", ("next.forms.W012",)),
    RemovedPageCase("[id]", ("next.pages.E003",)),
    RemovedPageCase("blog/[int:id]", ("next.pages.E003",)),
    RemovedPageCase("[]", ("next.pages.E001", "next.pages.E003")),
    RemovedPageCase("[[ ]]", ("next.pages.E002", "next.pages.E003")),
    RemovedPageCase("[bad", ("next.forms.W012", "next.pages.E016")),
    RemovedPageCase("(1x)", ("next.forms.W012", "next.pages.E043")),
    RemovedPageCase("(g)", ("next.forms.W012",)),
    RemovedPageCase("(.)ghost", ("next.forms.W012",)),
    RemovedPageCase("(..)ghost", ("next.forms.W012", "next.pages.E045")),
    RemovedPageCase("(.)a/(.)b", ("next.forms.W012", "next.pages.E046")),
)
