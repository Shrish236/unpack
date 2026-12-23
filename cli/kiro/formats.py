"""Where older Kiro versions keep sessions, and how those files are built.

`unpack formats` prints field names and types so that a reader can be written for them. It never prints a value, apart from
short words in fields such as `type` or `role`.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from .sessions import get_kiro_home

LABELS = {"type", "kind", "role", "status", "version", "schemaVersion", "actionType", "actionState", "action_type"}
SAMPLES = 25
MAX_BYTES = 20_000_000


def _first(*places: str) -> Path | None:
    return next((p for x in places if (p := Path(x).expanduser()).exists()), None)


def ide_folder() -> Path | None:
    end = "Kiro/User/globalStorage/kiro.kiroagent"
    return _first(f"~/Library/Application Support/{end}", f"~/.config/{end}")


def cli_database() -> Path | None:
    return _first("~/Library/Application Support/kiro-cli/data.sqlite3", "~/.local/share/kiro-cli/data.sqlite3")


def found() -> str:
    """One line for `unpack status`. Cheap: nothing is opened."""
    out = []
    if n := sum(1 for _ in (get_kiro_home() / "sessions" / "cli").glob("*.jsonl")):
        out.append(f"{n} sessions of the older Kiro CLI")
    if (folder := ide_folder()) and any(folder.iterdir()):
        out.append("chats of the older Kiro IDE")
    return " and ".join(out)


def _key(name: str) -> str:
    """Ids and paths can be keys too, and are not shown."""
    plain = re.fullmatch(r"[A-Za-z_$][A-Za-z_$0-9]{0,40}", name) and sum(c.isdigit() for c in name) < 4
    return name if plain else "<id>"


def shape(value: Any, into: dict[str, Counter[str]], at: str = "", depth: int = 0) -> None:
    """Add the fields of one JSON value to `into`: path -> how often it had which type."""
    kind = {dict: "object", list: "list", str: "text", bool: "bool", int: "number", float: "number"}.get(type(value), "null")
    if isinstance(value, str) and at.rsplit(".", 1)[-1] in LABELS and re.fullmatch(r"[A-Za-z][A-Za-z_-]{0,30}|v?\d[\d.]{0,8}", value):
        kind = f"'{value}'"
    into.setdefault(at or "(top)", Counter())[kind] += 1
    if depth > 9:
        return
    if isinstance(value, dict):
        many = len(value) > 60
        for k, v in value.items():
            shape(v, into, f"{at}.{'<id>' if many else _key(str(k))}".lstrip("."), depth + 1)
    elif isinstance(value, list):
        for v in value[:200]:
            shape(v, into, f"{at}[]", depth + 1)


def _spread(files: list[Path]) -> list[Path]:
    """Some of the newest, and some from all along."""
    files = sorted((f for f in files if f.stat().st_size < MAX_BYTES), key=lambda f: -f.stat().st_mtime)
    return list(dict.fromkeys(files[:10] + files[:: max(1, len(files) // (SAMPLES - 10))]))[:SAMPLES]


def _values(path: Path) -> Iterator[Any]:
    text = path.read_text(encoding="utf-8", errors="replace")
    try:
        yield json.loads(text)
    except ValueError:
        for line in text.splitlines()[:3000]:
            try:
                yield json.loads(line)
            except ValueError:
                yield "not JSON"
                return


def _print(title: str, fields: dict[str, Counter[str]]) -> None:
    print(f"\n## {title}")
    for at, kinds in list(fields.items())[:400]:
        print(f"{at}: " + ", ".join(f"{k} x{n}" for k, n in kinds.most_common(25)))


def _pattern(path: Path, base: Path) -> str:
    """The place of a file with every name that could mean something replaced."""
    parts = path.relative_to(base).parts
    known = {"workspace-sessions", "index", "sessions.json", "workspace.json", "config.json", "profile.json", "dev_data", "default"}
    names = [p if p in known else "*" for p in parts[:-1]]
    return "/".join([*names, parts[-1] if parts[-1] in known else "*" + (path.suffix if re.fullmatch(r"\.[a-z]{2,8}", path.suffix) else "")])


def _files(title: str, base: Path, files: list[Path]) -> None:
    groups: dict[str, list[Path]] = {}
    for f in files:
        groups.setdefault(_pattern(f, base), []).append(f)
    for pattern, group in sorted(groups.items(), key=lambda x: -len(x[1]))[:12]:
        fields: dict[str, Counter[str]] = {}
        for f in _spread(group):
            try:
                for value in _values(f):
                    shape(value, fields)
            except OSError:
                continue
        _print(f"{title}: {pattern}, {len(group)} files", fields)


def show() -> int:
    print("# How older Kiro files are built. Field names and types only, none of your texts, paths or names.")
    if (cli := get_kiro_home() / "sessions" / "cli").is_dir():
        _files("CLI files", cli, [f for f in cli.rglob("*") if f.is_file()])
    if ide := ide_folder():
        _files("IDE files", ide, [Path(d) / n for d, _, names in os.walk(ide) for n in names])
    if db := cli_database():
        try:
            with sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True) as con:
                for (table,) in con.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name LIKE 'conversations%'").fetchall():
                    count = con.execute(f'SELECT count(*) FROM "{table}"').fetchone()[0]
                    rows = con.execute(f'SELECT * FROM "{table}" ORDER BY rowid DESC LIMIT 8')
                    columns = [c[0] for c in rows.description]
                    fields: dict[str, Counter[str]] = {}
                    for row in rows:
                        for column, value in zip(columns, row, strict=True):
                            try:
                                value = json.loads(value) if isinstance(value, str) and value[:1] in "{[" else value
                            except ValueError:
                                pass
                            shape(value, fields, column)
                    _print(f"CLI database: {table}, {count} rows", fields)
        except sqlite3.Error as exc:
            print(f"The database could not be read: {type(exc).__name__}")
    return 0
