"""Scores the checks against sessions that a person has labelled.

    python scripts/score.py FOLDER                         show the score of every check
    python scripts/score.py FOLDER --add KIRO_SESSION [--repo DIR] [--name NAME]
                                                           add a session
    python scripts/score.py FOLDER --page review.html      make a page on which a person judges every result
    python scripts/score.py FOLDER --answers FILE          take over the answers saved on that page

FOLDER has one folder per example: session.ndjson (ATIF), workspace.json (rules, skills, commands) and
labels.json: {"expected": ["rule_broken", ...], "unsure": [...], "reviewed": true}. One entry in "expected" per
real problem. Types in "unsure" are not scored. Examples nobody reviewed are left out.

Real sessions are private: keep FOLDER outside this public repository.
A check is released when at least 90% of what it reports is right, over at least 10 reports. Add it to
RELEASED in unpack_core/checks/__init__.py. All others are shown as experimental.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from unpack_core.checks import CHECKS, RELEASED, run_checks
from unpack_core.kiro_atif import convert_kiro_session
from unpack_core.secrets import SecretScanner
from unpack_core.snapshot import capture_workspace_snapshot
from unpack_core.timeline import build_timeline
from unpack_core.workspace import Workspace, read_repo_facts

MIN_REPORTS, MIN_RIGHT = 10, 0.9
# What a check reports, where that is not simply the name of the check. Every kind of result is scored by itself.
REPORTS = {"skill_followed": ("skill_loaded_late", "skill_partly_followed"), "guidance_setup": ("guidance_never_loads", "guidance_wrong_mode"),
           "guidance_not_given": ("guidance_not_given", "guidance_pattern_too_narrow"), "human_correction": ("human_correction", "blocked_by_settings")}
TYPES = {t: name for name in CHECKS for t in REPORTS.get(name, (name,))}


def add(folder: Path, session: Path, repo: Path | None, name: str | None) -> Path:
    from cli.kiro.sessions import read_session

    read = read_session(session)
    if read is None:
        raise SystemExit("that is not a Kiro session folder")
    meta, lines, subs = read
    root = repo or Path(meta["workspacePaths"][0])
    clean = SecretScanner(root)
    meta, lines, subs = (clean.redact_value(x, {})[0] for x in (meta, lines, subs))
    snapshot = clean.redact_value(capture_workspace_snapshot(root), {})[0]
    out = folder / (name or session.name)
    out.mkdir(parents=True)
    text = convert_kiro_session(session_meta=meta, lines=lines, sub_executions=subs, guidance=snapshot)
    (out / "session.ndjson").write_text(text, encoding="utf-8")
    (out / "workspace.json").write_text(json.dumps({"guidance": snapshot, "facts": read_repo_facts(root)}), encoding="utf-8")
    found = [f.type for f in _run(out)]
    (out / "labels.json").write_text(json.dumps({"expected": found, "unsure": [], "reviewed": False}, indent=2) + "\n")
    return out


def _run(example: Path) -> list[Any]:
    ws = json.loads((example / "workspace.json").read_text(encoding="utf-8"))
    tl = build_timeline((example / "session.ndjson").read_text(encoding="utf-8"))
    found, errors = run_checks(tl, Workspace.from_snapshot(ws["guidance"], ws["facts"]))
    if errors:
        raise SystemExit(f"{example.name}: a check failed: {errors}")
    return found


def score(folder: Path) -> dict[str, dict[str, int]]:
    out = {name: {"right": 0, "wrong": 0, "missed": 0} for name in TYPES}
    for labels in sorted(folder.glob("*/labels.json")):
        want = json.loads(labels.read_text(encoding="utf-8"))
        if not want.get("reviewed"):
            print(f"not reviewed, left out: {labels.parent.name}", file=sys.stderr)
            continue
        expected = Counter(want["expected"])
        found = Counter(f.type for f in _run(labels.parent))
        for name, s in out.items():
            if name in want.get("unsure", []):
                continue
            right = min(expected[name], found[name])
            s["right"] += right
            s["wrong"] += found[name] - right
            s["missed"] += expected[name] - right
            if expected[name] != found[name]:
                print(f"{labels.parent.name}: {name} expected {expected[name]}, found {found[name]}", file=sys.stderr)
    return out


def page(folder: Path) -> str:
    """Everything needed to judge the results, in one file that works without a server."""
    who = {"user": "Person", "say": "Agent", "shell": "Command", "read": "Read", "edit": "Edit", "search": "Search", "skill": "Skill"}
    sessions = []
    for labels in sorted(folder.glob("*/labels.json")):
        example = labels.parent
        ws = json.loads((example / "workspace.json").read_text(encoding="utf-8"))
        tl = build_timeline((example / "session.ndjson").read_text(encoding="utf-8"))
        events = [{"step": e.step, "who": who.get(e.kind, e.name or e.kind), "text": (e.command or e.path or e.text)[:1500], "out": e.output[:1500],
                   "state": "refused" if e.denied else "unfinished" if not e.finished else "failed" if e.failed else "ok"}
                  for e in tl.events if e.kind not in ("thinking", "note") or e.text]
        rules = "\n\n".join(f"{g['path']}\n{g.get('text', '')}" for k in ("steering", "skills") for g in ws["guidance"].get(k, []))
        found = [{"type": f.type, "title": f.title, "detail": f.detail[:600], "steps": f.steps[:12]} for f in _run(example)]
        sessions.append({"name": example.name, "events": events, "rules": rules, "found": found})
    data = json.dumps({"sessions": sessions, "types": sorted(TYPES)}).replace("<", "\\u003c")  # no text can end the script element
    return (Path(__file__).parent / "review.html").read_text(encoding="utf-8").replace("@DATA@", data)


def take(folder: Path, answers: dict[str, Any]) -> int:
    done = 0
    for name, a in answers.items():
        target = folder / name / "labels.json"
        if target.parent.parent != folder or not target.is_file():
            raise SystemExit(f"there is no example named {name!r}")
        target.write_text(json.dumps({"expected": a["expected"], "unsure": a["unsure"], "reviewed": True}, indent=2) + "\n")
        done += 1
    return done


def ready(s: dict[str, int]) -> bool:
    reports = s["right"] + s["wrong"]
    return reports >= MIN_REPORTS and s["right"] / reports >= MIN_RIGHT


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("folder", type=Path)
    p.add_argument("--add", type=Path, metavar="KIRO_SESSION")
    p.add_argument("--repo", type=Path)
    p.add_argument("--name")
    p.add_argument("--page", type=Path, metavar="FILE")
    p.add_argument("--answers", type=Path, metavar="FILE")
    a = p.parse_args()
    if a.add:
        print("Now check", add(a.folder, a.add, a.repo, a.name) / "labels.json")
        return 0
    if a.page:
        a.page.write_text(page(a.folder), encoding="utf-8")
        print("Open", a.page, "in a browser. It holds the sessions, so treat it as private.")
        return 0
    if a.answers:
        print("Took over the answers for", take(a.folder, json.loads(a.answers.read_text(encoding="utf-8"))), "sessions.")
    result = score(a.folder)
    print(f"{'result':<26}{'right':>6}{'wrong':>6}{'missed':>7}  status")
    bad = False
    for name, s in sorted(result.items()):
        ok = ready(s)
        released = TYPES[name] in RELEASED
        fell = released and not ok
        bad |= fell
        status = "RELEASED BUT BELOW THE BAR" if fell else "released" if released else "can be released" if ok else "experimental"
        print(f"{name:<26}{s['right']:>6}{s['wrong']:>6}{s['missed']:>7}  {status}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
