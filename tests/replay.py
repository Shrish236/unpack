"""Plays stored sessions with stored AI answers, so that tests need no Kiro account and no credits.

One file in tests/mocks/sessions holds what Kiro wrote (`session`, `messages`), the files of the repository (`files`) and what the AI
answered (`answers`). Most answers were recorded from real models, with their slips. An answer belongs to a kind of question, and `about` is
a piece of text that the question must hold. So a new wording of a prompt doesn't break a mock, but a question nobody recorded does.
"""

from __future__ import annotations

import gzip
import json
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any

from cli.runner import Runner
from cli.store import Store

SECRET = "sk_live_" + "4eC39HqLyjWDarjtT1zdp7dc"
MOCKS = Path(__file__).parent / "mocks"
ROOT = "/work/shop"  # where the repository lies in the stored sessions
BEFORE = "2026-11-01T00:00:00Z"  # the files were there when the sessions began
UPDATE = bool(os.environ.get("UPDATE_MOCKS"))

# Kind of question -> a part of the answer's form that only this question asks for. test_mock_sessions.py checks that they are distinct.
KINDS = {
    "claims": '{"claims": [',
    "turns": '{"notes": [',
    "summary": '"match_why":',
    "second_reading": '"harm":',
    "second_look": '"did_it_happen":',
    "review": '"not_enough_evidence"',
    "overview": '"patterns": [',
    "underneath": '"cases": [',
    "fix": '"kind": "edit_rule"',
    "load_less": "Reply with only this JSON object, in ",
    "description": '{"description": "..."}',
}


class NoAnswer(Exception):
    """The program asked something that no mock answers."""


def kind_of(prompt: str) -> str:
    asked = prompt.split("<evidence>\n", 1)[0]  # the recorded text could hold anything
    for kind, sign in KINDS.items():
        if sign in asked:
            return kind
    raise NoAnswer(f"a question of an unknown kind: {prompt[:200]}")


def load(name: str) -> dict[str, Any]:
    return json.loads((MOCKS / "sessions" / f"{name}.json").read_text())


def names() -> list[str]:
    return sorted(p.stem for p in (MOCKS / "sessions").glob("*.json"))


def _texts(mock: dict[str, Any]) -> list[str]:
    return [" ".join(m["payload"]["content"].split())[:60] for m in mock["messages"] if m["payload"]["type"] in ("user", "assistant")]


def answer(prompt: str, mocks: list[dict[str, Any]]) -> str:
    """The stored answer to this question, whichever of the sessions it is about."""
    kind, flat = kind_of(prompt), " ".join(prompt.split())
    ranked = sorted(mocks, key=lambda m: -sum(t in flat for t in _texts(m)))
    for mock in ranked:
        if mock["messages"] and not any(t in flat for t in _texts(mock)):
            continue
        fits = [a for a in mock["answers"] if a["question"] == kind and a.get("about", "") in flat]
        again = bool(re.search(r"Your last (?:reply|answer) was rejected|What you looked up:", flat))  # `again` marks what was said on the second try, or after a look-up
        for a in sorted(fits, key=lambda a: a.get("again", False) != again):
            return a["answer"] if isinstance(a["answer"], str) else json.dumps(a["answer"])
    raise NoAnswer(f"no stored answer to a question of the kind {kind!r}: {flat[-600:]}")


def make_repo(root: Path, files: dict[str, str]) -> Path:
    """A repository with these files, as if cloned from GitHub."""
    root.mkdir(parents=True)
    for path, text in {"Makefile": "test:\n\tpytest\n", **files}.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text)
    for args in (["init", "-q", "-b", "main"], ["remote", "add", "origin", "https://github.com/acme/shop.git"], ["add", "-f", "."],
                 ["-c", "user.name=a", "-c", "user.email=a@b.c", "commit", "-qm", "x"]):
        subprocess.run(["git", *args], cwd=root, check=True, env=os.environ | {"GIT_AUTHOR_DATE": BEFORE, "GIT_COMMITTER_DATE": BEFORE})
    return root


def write_session(kiro: Path, repo: Path, mock: dict[str, Any], age: float = 1000, **meta: Any) -> Path:
    """Puts the session where Kiro keeps it."""
    def _here(value: Any) -> str:
        return json.dumps(value).replace(ROOT, str(repo))

    folder = kiro / "sessions" / "k1" / (meta.get("id") or mock["session"]["id"])
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "session.json").write_text(_here(mock["session"] | meta))
    (folder / "messages.jsonl").write_text("".join(_here(m) + "\n" for m in mock["messages"]))
    when = time.time() - age
    for f in folder.iterdir():
        os.utime(f, (when, when))
    return folder


def run(home: Path, mock: dict[str, Any], **settings: Any) -> tuple[dict[str, Any], list[str], Path]:
    """The real laptop program reads the session, with the stored answers in place of an AI. Returns what it would send,
    the kinds of questions it asked, and the repository."""
    mock = json.loads(json.dumps(mock).replace("{SECRET}", SECRET))
    repo = make_repo(home / "shop", mock["files"])
    folder = write_session(home / "kiro", repo, mock)
    asked: list[str] = []
    missing: list[str] = []

    def _ask(prompt: str) -> str:
        assert SECRET not in prompt
        asked.append(kind_of(prompt))
        try:
            return answer(prompt, [mock])
        except NoAnswer as exc:  # the program would only note that the review failed
            missing.append(str(exc))
            raise

    store = Store()
    Runner(store, server="http://localhost:1", settings=settings, ask=_ask).tick(budget_s=30)
    assert not missing, missing[0]
    [row] = store.rows("SELECT state, ai, why FROM sessions WHERE id = ?", folder.name)
    assert row["state"] == "finished", row["why"]
    body = json.loads(gzip.decompress(store.rows("SELECT body FROM uploads")[0]["body"]))
    assert SECRET not in json.dumps(body)
    return body, asked, repo


def compare(name: str, got: Any, folder: str = "expected") -> None:
    """Fails if the result is not the stored one. UPDATE_MOCKS=1 stores it instead; then read the difference before you commit it."""
    path = MOCKS / folder / f"{name}.json"
    text = json.dumps(got, indent=1, sort_keys=True, ensure_ascii=False) + "\n"
    if UPDATE:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return
    assert path.exists(), f"{path} is missing. Make it with: UPDATE_MOCKS=1 pytest {os.environ.get('PYTEST_CURRENT_TEST', '').split('::')[0]}"
    want = json.loads(path.read_text())
    assert json.loads(text) == want, (
        f"{name}: the result changed. If you did not mean to change it, this is a bug. If you did, run the test with UPDATE_MOCKS=1 "
        f"and review the change in {path.relative_to(MOCKS.parent.parent)}")
