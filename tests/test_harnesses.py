"""The runner reads every harness through one interface. "Parrot" is an invented harness: one file per session, in a form of its own."""

from __future__ import annotations

import ast
import gzip
import json
import os
import time
from pathlib import Path

import pytest

from cli import registry, uploader
from cli.adapter import Harness, Session
from cli.git_info import get_repo_ref
from cli.kiro.harness import KiroHarness
from cli.paths import save_config
from cli.runner import Runner
from cli.store import Store
from cli.where import Project, Where
from tests.laptop import session, write
from unpack_core.ai import AIUnavailable

OFF = {"ai": False}


class Parrot(Harness):
    """Its log: a first line with the folder, then one line for each command it ran."""

    id = "parrot"
    name = "Parrot"
    converter_version = 1
    usage_unit = "seeds"

    def __init__(self, log_dir: Path | None = None) -> None:
        self.folder = log_dir or Path(os.environ["HOME"]) / "parrot"
        self.asked: list[str] = []
        self.out_of_seeds = False

    def log_places(self):
        return [self.folder]

    def sessions(self):
        return [(p, p.stat().st_size, p.stat().st_mtime) for p in self.folder.glob("*.log")]

    def session_id(self, path):
        return path.stem

    def read(self, path):
        head, *lines = path.read_text().splitlines()
        return Session(path.stem, {}, lines, places=(json.loads(head)["folder"],), turns=1)

    def convert(self, session, guidance, repo):
        when = "2026-12-01T10:00:00.000Z"

        def _step(n, source, **more):
            return {"type": "step", "trajectory_id": session.id, "step": {
                "step_id": n, "source": source, "start_time": when, "event_ids": [f"e{n}"], "extensions": {"dev.unpack": {"turn": 1}}, **more}}

        records = [
            {"type": "meta", "meta": {"schema_version": "ATIF-v2.0", "document_type": "trajectories"}},
            {"type": "trajectory", "trajectory_id": session.id, "trajectory": {
                "status": "completed", "agent": {"name": "parrot"}, "environments": [{"name": "laptop", "cwd": session.places[0]}],
                "extensions": {"dev.unpack": {"turns": [{"turn": 1, "complete": True, "first_step": 1, "last_step": len(session.lines) + 1}]}}}},
            _step(1, "user", content=[{"type": "text", "text": "Run the tests"}]),
        ]
        for n, line in enumerate(session.lines, 2):
            command = json.loads(line)["command"]
            records.append(_step(n, "agent", content=[{"type": "action", "action_id": f"a{n}"}], actions=[{
                "action_id": f"a{n}", "type": "tool", "name": "peck", "arguments": {"command": command}, "start_time": when, "end_time": when,
                "canonical": {"type": "shell_command", "shell_command": {"command": command, "exit_code": 1}},
                "output": [{"type": "text", "text": "failed"}], "errored": True}]))
        return "".join(json.dumps(r) + "\n" for r in records)

    def locate(self, path, session, agents_seen):
        root = Path(session.places[0])
        return Where(Project(get_repo_ref(root), root, "repo"))

    def started_by(self, session):
        return {}

    def guidance(self, root, listed):
        return {"steering": [], "skills": []}

    def guidance_at(self, root, when, listed):
        return None

    def complete(self, snapshot):
        return True

    def combine(self, where, parts, agents_seen, cwd):
        return parts.get(where.name)

    def asker(self, store, settings, *, imported, stop):
        def _ask(prompt):
            self.asked.append(prompt)
            if self.out_of_seeds:
                raise AIUnavailable("out of seeds")
            return "{}"

        return _ask

    def limits(self, settings):
        return "a bag of seeds"

    def models(self):
        return {}


@pytest.fixture
def both(monkeypatch):
    """Kiro and the invented harness, both switched on. Only the list of known harnesses changes."""
    monkeypatch.setitem(registry.KNOWN, "parrot", Parrot)
    save_config(harnesses=["kiro", "parrot"])


def parrot_session(home: Path, repo: Path, sid: str, age: float = 1000) -> Path:
    path = home / "parrot" / f"{sid}.log"
    path.parent.mkdir(exist_ok=True)
    path.write_text("\n".join(json.dumps(x) for x in [{"folder": str(repo)}, *[{"command": "make test"}] * 3]) + "\n")
    when = time.time() - age
    os.utime(path, (when, when))
    return path


def _bodies(store: Store) -> dict[str, dict]:
    return {r["session_id"]: json.loads(gzip.decompress(r["body"])) for r in store.rows("SELECT session_id, body FROM uploads")}


def test_an_invented_harness_goes_through_the_runner(home, repo, server, both) -> None:
    store = Store()
    parrot_session(home, repo, "sess_1")
    write(home, repo, session(), "sess_1", age=1000)
    assert Runner(store, server=server.url, settings=OFF).tick() == 2
    bodies = _bodies(store)
    assert {b["agent"] for b in bodies.values()} == {"kiro", "parrot"}, "the same id in two harnesses is two sessions"
    [parrot] = [b for b in bodies.values() if b["agent"] == "parrot"]
    assert parrot["repo"]["name"] == "shop" and parrot["versions"]["converter"] == 1
    assert [f["type"] for f in parrot["findings"]] == ["repeated_failure", "ends_with_failing_tests"], "the same checks work on it"
    uploader.send_waiting(store, server.url)
    assert sorted((p[1], p[3]["agent"]) for p in server.puts()) == [("/api/v1/sessions/sess_1", "kiro"), ("/api/v1/sessions/sess_1", "parrot")]
    assert not store.rows("SELECT 1 FROM uploads")
    assert Runner(store, server=server.url, settings=OFF).tick() == 0


def test_a_harness_that_is_switched_off_is_not_read(home, repo, server, both) -> None:
    save_config(harnesses=["kiro"])
    parrot_session(home, repo, "p1")
    write(home, repo, session(), age=1000)
    runner = Runner(Store(), server=server.url, settings=OFF)
    assert runner.to_do() == (1, 0) and runner.tick() == 1
    save_config(harnesses=["kiro", "parrot"])
    assert runner.tick() == 1, "switching it on counts at once"


def test_a_new_converter_of_one_harness_reads_only_its_sessions_again(home, repo, server, both, monkeypatch) -> None:
    store = Store()
    parrot_session(home, repo, "p1")
    write(home, repo, session(), age=1000)
    assert Runner(store, server=server.url, settings=OFF).tick() == 2
    for harness, key in ((Parrot, "parrot:p1"), (KiroHarness, "sess_1")):
        with store.tx() as db:
            db.execute("DELETE FROM uploads")
        monkeypatch.setattr(harness, "converter_version", harness.converter_version + 1)
        assert Runner(store, server=server.url, settings=OFF).tick() == 1
        assert list(_bodies(store)) == [key]


def test_one_harness_without_ai_does_not_hold_up_another(home, repo, server, both, monkeypatch) -> None:
    store = Store()
    parrot_session(home, repo, "p1")
    write(home, repo, session(), age=1000)
    monkeypatch.setattr(Parrot, "asker", lambda self, *a, **k: _raise)
    monkeypatch.setattr(KiroHarness, "asker", lambda self, *a, **k: lambda prompt: "{}")
    Runner(store, server=server.url, settings={}).tick()
    assert store.session("parrot:p1")["ai"] == "waiting" and store.session("sess_1")["ai"] == "done"


def _raise(prompt: str) -> str:
    raise AIUnavailable("out of seeds")


def test_an_update_analyses_nothing_again(home, repo, server) -> None:
    store = Store()
    write(home, repo, session(), age=1000)
    asked: list[str] = []

    def _ask(prompt: str) -> str:
        asked.append(prompt)
        return "{}"

    Runner(store, server=server.url, settings={}, ask=_ask).tick()
    uploader.send_waiting(store, server.url)
    assert asked and store.session("sess_1")["ai"] == "done"
    with store.tx() as db:  # the database as the version before harnesses left it
        for table in ("sessions", "uploads"):
            db.execute(f"ALTER TABLE {table} DROP COLUMN harness")
    asked.clear()

    updated = Store()
    assert Runner(updated, server=server.url, settings={}, ask=_ask).tick() == 0
    assert not asked and not updated.rows("SELECT 1 FROM uploads")
    assert updated.session("sess_1")["harness"] == "kiro"


def test_the_runner_imports_nothing_of_kiro() -> None:
    tree = ast.parse((Path(__file__).parents[1] / "cli/runner.py").read_text())
    names = [f"{n.module or ''}.{a.name}" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) for a in n.names]
    names += [a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names]
    assert not [n for n in names if "kiro" in n.lower()]
