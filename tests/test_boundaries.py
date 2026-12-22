"""The laptop side must never need a server library."""

from __future__ import annotations

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SERVER_ONLY = {
    "server", "fastapi", "sqlalchemy", "asyncpg", "psycopg2", "alembic", "uvicorn",
    "google", "httpx", "cryptography", "jwt",
}


def _imports(path: Path) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            found |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            found.add(node.module.split(".")[0])
    return found


def test_cli_and_core_import_no_server_code() -> None:
    allowed_local_server_tools = {ROOT / "cli" / "server_setup.py"}
    bad = {
        str(p.relative_to(ROOT)): sorted(_imports(p) & SERVER_ONLY)
        for folder in ("cli", "unpack_core")
        for p in (ROOT / folder).rglob("*.py")
        if p not in allowed_local_server_tools and _imports(p) & SERVER_ONLY
    }
    assert not bad
    core = {str(p) for p in (ROOT / "unpack_core").rglob("*.py") if "cli" in _imports(p)}
    assert not core, "core must not depend on the CLI"


def test_checks_know_nothing_about_a_specific_agent() -> None:
    checks = ROOT / "unpack_core" / "checks"
    for path in checks.rglob("*.py"):
        assert not re.search(r"(?i)\b(kiro|claude|codex|antigravity)\w*\b", path.read_text()), path
