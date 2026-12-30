"""The documents tell the truth about the program, and their links lead somewhere."""

from __future__ import annotations

import argparse
import re
import subprocess
from pathlib import Path

import pytest

from cli.main import build_parser

ROOT = Path(__file__).parent.parent
PAGES = [*ROOT.glob("*.md"), *(p for d in ("docs", "cli", "deploy", "server", "tests", "unpack_core", "web", ".github") for p in (ROOT / d).glob("*.md"))]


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


def test_every_setting_is_on_the_page_about_settings_and_no_other() -> None:
    """Read from the text of the code, because these tests also run without the server's libraries."""
    page = (ROOT / "docs/configuration.md").read_text()
    server = set(re.findall(r"^    ([A-Z][A-Z_]+):", (ROOT / "server/app/config.py").read_text(), re.MULTILINE))
    code = "".join(p.read_text() for d in ("cli", "server/app") for p in (ROOT / d).rglob("*.py"))
    machine = set(re.findall(r"""environ(?:\.get\(|\[)"(UNPACK_[A-Z_]+)""", code))
    compose = set(re.findall(r"\$\{([A-Z_]+)", (ROOT / "docker-compose.yml").read_text() + (ROOT / "deploy/docker-compose.prod.yml").read_text())) | {"UNPACK_REGISTRY"}
    own = set(re.findall(r"""(?:load_config\(\)|own|source)\.get\("([a-z_]+)""", "".join((ROOT / "cli" / f).read_text() for f in ("main.py", "auth.py", "paths.py", "kiro/ai.py", "harness.py"))))
    assert len(server) > 30 and len(machine) > 5 and len(own) > 6
    named = set(re.findall(r"^\| `([A-Za-z_]+)`", page, re.MULTILINE))
    assert named == server | machine | compose | own


@pytest.mark.parametrize("file", [".env.example", "deploy/.env.prod.example", "cli/local_server.py"])
def test_the_example_files_set_only_what_exists(file: str) -> None:
    page = (ROOT / "docs/configuration.md").read_text()
    names = re.findall(r"^([A-Z][A-Z_]+)=", (ROOT / file).read_text(), re.MULTILINE)
    assert len(names) > 5 and not [n for n in names if f"| `{n}`" not in page]


RULES = [ROOT / "AGENTS.md", *sorted(ROOT.glob("*/AGENTS.md"))]


@pytest.mark.parametrize("folder", [p.parent for p in RULES], ids=lambda p: p.name)
def test_the_files_for_coding_agents_are_found_and_name_real_files(folder: Path) -> None:
    about, rules = (folder / "CLAUDE.md").read_text(), (folder / "AGENTS.md").read_text()
    assert about.endswith("\n@AGENTS.md\n"), "CLAUDE.md loads the rules at its end"
    assert "## Layout" in about and "](CLAUDE.md)" in rules, "the layout is in CLAUDE.md, and AGENTS.md says so"
    if folder == ROOT:
        for name in ("AGENTS.md", "CLAUDE.md"):
            missing = [p.parent.name for p in RULES[1:] if f"]({p.parent.name}/{name})" not in (ROOT / name).read_text()]
            assert not missing, f"{name} doesn't name the file in {missing}"
        tracked = subprocess.run(["git", "ls-tree", "-d", "--name-only", "HEAD"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.split()
        assert not [d for d in tracked if f"`{d}/`" not in about], "every folder is explained"
    named = set(re.findall(r"`([\w./-]*(?:/|\.(?:py|md|tsx?|css|mjs|toml|sh)))`", about + rules)) - {".unpack.yml"}
    inside = {"unpack_core": ("ai", "checks"), "cli": ("kiro",), "server": ("app", "app/analysis", "app/routers", "app/jobs"),
              "web": ("src", "src/pages", "src/styles", "tests"), "docs": ("images",), "tests": ("server", "e2e")}
    here = [folder, ROOT, *(folder / d for d in inside.get(folder.name, ()))]
    assert not {n for n in named if not any((h / n).exists() for h in here)}
