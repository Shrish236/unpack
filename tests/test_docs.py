"""The documents tell the truth about the program, and their links lead somewhere."""

from __future__ import annotations

import argparse
import re
from pathlib import Path

import pytest

from cli.main import build_parser

ROOT = Path(__file__).parent.parent
PAGES = [*ROOT.glob("*.md"), *(p for d in ("docs", "cli", "deploy", "tests", "web", ".github") for p in (ROOT / d).glob("*.md"))]


def _commands() -> dict[str, argparse.ArgumentParser]:
    return next(a for a in build_parser()._actions if isinstance(a, argparse._SubParsersAction)).choices


def test_every_command_and_option_is_in_the_list_of_commands() -> None:
    text = (ROOT / "docs/commands.md").read_text()
    for name, parser in _commands().items():
        assert re.search(rf"`unpack {name}\b", text), f"unpack {name} is missing in docs/commands.md"
        for option in (o for a in parser._actions if a.help != argparse.SUPPRESS for o in a.option_strings if o not in ("-h", "--help")):
            assert option in text, f"unpack {name} {option} is missing in docs/commands.md"


@pytest.mark.parametrize("page", ["README.md", "docs/commands.md", "docs/self-hosting.md"])
def test_no_page_names_a_command_that_does_not_exist(page: str) -> None:
    named = set(re.findall(r"`unpack ([a-z]+)", (ROOT / page).read_text()))
    assert named, page
    assert not named - set(_commands())


@pytest.mark.parametrize("page", PAGES, ids=lambda p: str(p.relative_to(ROOT)))
def test_links_between_the_pages_work(page: Path) -> None:
    for link in re.findall(r"\]\(([^)\s]+)\)", page.read_text()):
        if "://" in link:
            continue
        path, _, part = link.partition("#")
        target = page.parent / path if path else page
        assert target.exists(), f"{page.name}: {link}"
        if part:
            heads = [re.sub(r"[^\w -]", "", h.lower()).replace(" ", "-") for h in re.findall(r"^#+ (.+)$", target.read_text(), re.MULTILINE)]
            assert part in heads, f"{page.name}: {link}"
