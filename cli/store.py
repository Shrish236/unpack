"""The local database: what was analysed, what waits to be sent, and what the AI has cost."""

from __future__ import annotations

import gzip
import json
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from . import paths

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
  id TEXT PRIMARY KEY,           -- the agent's own session id
  dir TEXT NOT NULL,
  size INTEGER NOT NULL DEFAULT 0,        -- log bytes read at the last look
  mtime REAL NOT NULL DEFAULT 0,
  turns INTEGER NOT NULL DEFAULT 0,       -- finished turns analysed
  state TEXT NOT NULL DEFAULT 'new',      -- new | open | finished | skipped | failed
  why TEXT NOT NULL DEFAULT '',
  repo TEXT NOT NULL DEFAULT '',
  also TEXT NOT NULL DEFAULT '',          -- other repositories it has to do with, in small letters, each between two spaces
  imported INTEGER NOT NULL DEFAULT 0,
  ai TEXT NOT NULL DEFAULT '',            -- '' | waiting | done | off
  priority REAL NOT NULL DEFAULT 0,
  revision INTEGER NOT NULL DEFAULT 0,
  snapshot BLOB,
  updated REAL NOT NULL DEFAULT 0,
  harness TEXT NOT NULL DEFAULT 'kiro'    -- which wrote it; `id` is made from both, see session_key
);
CREATE TABLE IF NOT EXISTS uploads (
  session_id TEXT PRIMARY KEY,   -- only the newest result of a session is worth sending
  server TEXT NOT NULL,
  body BLOB NOT NULL,
  imported INTEGER NOT NULL DEFAULT 0,
  tries INTEGER NOT NULL DEFAULT 0,
  next_try REAL NOT NULL DEFAULT 0,
  error TEXT NOT NULL DEFAULT '',
  dead INTEGER NOT NULL DEFAULT 0,
  created REAL NOT NULL,
  harness TEXT NOT NULL DEFAULT 'kiro'
);
CREATE TABLE IF NOT EXISTS ai_spend (id INTEGER PRIMARY KEY, day TEXT NOT NULL, credits REAL NOT NULL, open INTEGER NOT NULL, at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS ai_answers (key TEXT PRIMARY KEY, answer TEXT NOT NULL, at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS notes (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""
MAX_WAITING_BYTES = 500_000_000  # of results that wait to be sent. Then no more sessions are checked until the server has taken some
OF_REPO = "(lower(repo) = lower(?) OR instr(also, ' ' || lower(?) || ' '))"  # the sessions that a repository has a part in
FIRST_HARNESS = "kiro"  # everything noted before there were several is from this one


def session_key(harness: str, sid: str) -> str:
    """What a session is stored under. Two harnesses may use the same id. Those of the first one stay as they are, so that
    an older version of Unpack, which an update can go back to, still finds them."""
    return sid if harness == FIRST_HARNESS else f"{harness}:{sid}"


def session_id(harness: str, key: str) -> str:
    """The harness's own id, which the server knows the session by."""
    return key if harness == FIRST_HARNESS else key.removeprefix(f"{harness}:")


class Store:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or paths.state_dir() / "unpack.db"
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with self.tx() as db:
            db.executescript(SCHEMA)
            if "also" not in {r["name"] for r in db.execute("PRAGMA table_info(sessions)")}:  # made by a version before 0.4.0
                db.execute("ALTER TABLE sessions ADD COLUMN also TEXT NOT NULL DEFAULT ''")
            for table in ("sessions", "uploads"):
                if "harness" not in {r["name"] for r in db.execute(f"PRAGMA table_info({table})")}:
                    db.execute(f"ALTER TABLE {table} ADD COLUMN harness TEXT NOT NULL DEFAULT 'kiro'")
        self.path.chmod(0o600)

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        """One transaction. It takes the write lock at once, so read-then-write steps are safe."""
        db = sqlite3.connect(self.path, timeout=20, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=NORMAL")
            db.execute("BEGIN IMMEDIATE")
            yield db
            if db.in_transaction:
                db.execute("COMMIT")
        except BaseException:
            if db.in_transaction:
                db.execute("ROLLBACK")
            raise
        finally:
            db.close()

    def rows(self, sql: str, *args: Any) -> list[sqlite3.Row]:
        with self.tx() as db:
            return db.execute(sql, args).fetchall()

    # sessions

    def session(self, sid: str) -> sqlite3.Row | None:
        return next(iter(self.rows("SELECT * FROM sessions WHERE id = ?", sid)), None)

    def save_session(self, sid: str, **values: Any) -> None:
        values["updated"] = time.time()
        cols = list(values)
        with self.tx() as db:
            db.execute(
                f"INSERT INTO sessions (id, {', '.join(cols)}) VALUES (?{', ?' * len(cols)}) "
                f"ON CONFLICT(id) DO UPDATE SET {', '.join(f'{c}=excluded.{c}' for c in cols)}",
                [sid, *values.values()],
            )

    # notes: small remembered facts

    def note(self, key: str, default: str = "") -> str:
        r = self.rows("SELECT value FROM notes WHERE key = ?", key)
        return r[0]["value"] if r else default

    def set_note(self, key: str, value: str) -> None:
        with self.tx() as db:
            db.execute("INSERT INTO notes VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))

    # AI spending. Credits are reserved before a call, so parallel calls can't pass the limit.

    def reserve(self, limit: float, estimate: float) -> int | None:
        today = date.today().isoformat()
        with self.tx() as db:
            db.execute("UPDATE ai_spend SET open = 0 WHERE open = 1 AND at < ?", (time.time() - 900,))
            spent = db.execute("SELECT coalesce(sum(credits), 0) FROM ai_spend WHERE day = ?", (today,)).fetchone()[0]
            if spent + estimate > limit:
                return None
            return db.execute("INSERT INTO ai_spend (day, credits, open, at) VALUES (?, ?, 1, ?)", (today, estimate, time.time())).lastrowid

    def settle(self, reservation: int, credits: float) -> None:
        with self.tx() as db:
            db.execute("UPDATE ai_spend SET credits = ?, open = 0 WHERE id = ?", (credits, reservation))

    def spent_today(self) -> float:
        return float(self.rows("SELECT coalesce(sum(credits), 0) AS c FROM ai_spend WHERE day = ?", date.today().isoformat())[0]["c"])

    def spent_by_day(self, days: int = 30) -> dict[str, float]:
        since = (date.today() - timedelta(days=days - 1)).isoformat()
        rows = self.rows("SELECT day, sum(credits) AS c FROM ai_spend WHERE day >= ? GROUP BY day ORDER BY day", since)
        return {r["day"]: round(r["c"], 4) for r in rows}

    def answer(self, key: str) -> str | None:
        r = self.rows("SELECT answer FROM ai_answers WHERE key = ?", key)
        return r[0]["answer"] if r else None

    def keep_answer(self, key: str, answer: str) -> None:
        with self.tx() as db:
            db.execute("INSERT OR REPLACE INTO ai_answers VALUES (?, ?, ?)", (key, answer, time.time()))
            db.execute("DELETE FROM ai_answers WHERE at < ?", (time.time() - 30 * 86400,))

    def answers(self) -> int:
        """Changes whenever the AI has answered something new."""
        return int(self.rows("SELECT coalesce(max(rowid), 0) AS n FROM ai_answers")[0]["n"])

    # uploads

    def queue_upload(self, sid: str, server: str, payload: dict[str, Any]) -> None:
        body = gzip.compress(json.dumps(payload).encode(), 6)
        with self.tx() as db:
            db.execute(
                "INSERT INTO uploads (session_id, server, body, imported, created, harness) VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(session_id) DO UPDATE "
                "SET server = excluded.server, body = excluded.body, tries = 0, next_try = 0, error = '', dead = 0, created = excluded.created",
                (sid, server, body, int(payload["imported"]), time.time(), payload.get("agent", FIRST_HARNESS)),
            )

    def queue_full(self) -> bool:
        return bool(self.rows("SELECT coalesce(sum(length(body)), 0) >= ? AS full FROM uploads", MAX_WAITING_BYTES)[0]["full"])

    def prune(self, dead_days: int = 14) -> None:
        with self.tx() as db:
            db.execute("DELETE FROM uploads WHERE dead = 1 AND created < ?", (time.time() - dead_days * 86400,))
            db.execute("DELETE FROM ai_spend WHERE at < ?", (time.time() - 60 * 86400,))
