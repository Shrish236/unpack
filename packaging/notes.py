"""Prints the release notes of a version: its part of CHANGELOG.md, ready for a GitHub release.

    python packaging/notes.py 0.6.0

GitHub's own notes list every pull request, which says little to people who only use Unpack.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPO = "https://github.com/unpack-labs/unpack"


def notes(version: str, changelog: str) -> str:
    part = re.search(rf"^## {re.escape(version)}\n(.*?)(?=^## |\Z)", changelog, re.MULTILINE | re.DOTALL)
    if not part or not part[1].strip():
        raise SystemExit(f"CHANGELOG.md says nothing about {version}")
    text = re.sub(r"\n +(?=\S)", " ", part[1].strip())  # a release page would show each line break
    text = re.sub(r"\]\((?!https?://|#)", f"]({REPO}/blob/v{version}/", text)  # and it is not in the folder of the file
    return f"{text}\n\n[How to install or update]({REPO}/blob/v{version}/README.md)\n"


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: notes.py VERSION")
    print(notes(sys.argv[1], (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")), end="")
