"""Failures and wasted work that code can prove."""

from __future__ import annotations

import re
from collections import defaultdict

from ..schema import Cost, Finding
from ..shell import maybe_tests, same_error, without_cd
from ..timeline import Event, Timeline
from ..workspace import Workspace
from . import check

_FAILED_TEST = re.compile(r"^FAILED (\S+)|^--- FAIL: (\S+)|^test (\S+) \.\.\. FAILED|^\s+[✕×] (.+?)(?: \(|$)", re.MULTILINE)


def spent_between(tl: Timeline, first: int, last: int) -> Cost:
    """Credits used after `first` up to the reply to `last`."""
    a, b = tl.credits_at(first), tl.credits_at(last, after=True)
    if a is None or b is None:
        return Cost()
    return Cost(credits=round(max(0.0, b - a), 6), basis="after_first_failure")


def failing_tests(output: str) -> set[str]:
    return {next(g for g in m.groups() if g).split(" ")[0] for m in _FAILED_TEST.finditer(output)}


@check("repeated_failure", 2)
def repeated_failure(tl: Timeline, _ws: Workspace) -> list[Finding]:
    """The same command failed again with the same error and nothing changed in between."""
    groups: list[list[Event]] = []
    open_: dict[str, list[Event]] = {}
    for e in tl.events:
        # A later edit closes the groups we have, it must not erase them. A person's message can
        # change the situation too ("I started the database, try again").
        if e.changes or e.kind == "user" or (e.shell and not e.shell.understood and not e.failed):
            open_ = {}
        if e.kind != "shell" or not e.shell or e.denied or not e.finished:
            continue
        key = e.shell.clean
        failed = e.failed or (e.is_test and e.shell.test_result == "failed")
        if not failed:
            open_.pop(key, None)
        elif key in open_ and same_error(open_[key][-1].output, e.output):
            open_[key].append(e)
        else:
            open_[key] = [e]
            groups.append(open_[key])
    out = []
    for g in groups:
        if len(g) < 2:
            continue
        cmd = g[0].shell.clean if g[0].shell else ""
        folder, run = without_cd(cmd)
        out.append(Finding(
            type="repeated_failure", check="repeated_failure", check_version=2,
            title=f"The same command failed {len(g)} times with nothing changed in between",
            detail=f"`{run[:600]}` gave the same error each time{f' (in the folder {folder[:200]})' if folder else ''}.",
            target=cmd[:500], steps=[e.step for e in g], turn=g[0].turn,
            cost=spent_between(tl, g[0].step, g[-1].step),
            data={"error": g[-1].output[-400:], "count": len(g)},
        ))
    return out


@check("repeated_read")
def repeated_read(tl: Timeline, _ws: Workspace) -> list[Finding]:
    """The same part of a file was read again although nothing could have changed it."""
    seen: dict[str, list[tuple[Event, str]]] = defaultdict(list)
    hits: dict[tuple[str, str], list[Event]] = {}

    def _covers(first: str, second: str) -> bool:
        return first in ("", second)

    for e in tl.events:
        for c in e.changes:
            seen.pop(c.path, None)
        if e.note in ("compaction", "rollback") or (e.kind == "shell" and e.shell and not e.shell.understood):
            seen.clear()
        if e.kind == "user":
            seen.clear()  # the person may have edited the file, so a fresh look is reasonable
        if e.failed or e.denied or not e.finished:
            continue
        for p in e.reads:
            part = e.read_part.get(p, "")
            earlier = [old for old, old_part in seen[p] if _covers(old_part, part)]
            if earlier:
                hits.setdefault((p, part), [earlier[0]]).append(e)
            seen[p].append((e, part))
    by_path: dict[str, dict[int, str]] = defaultdict(dict)
    for (path, part), events in hits.items():
        by_path[path] |= {e.step: part for e in events}
    out = []
    for path, parts in by_path.items():
        steps = sorted(parts)
        if len(steps) < 2:
            continue
        first = next(e for e in tl.events if e.step == steps[0])
        out.append(Finding(
            type="repeated_read", check="repeated_read", check_version=1,
            title=f"{path} was read {len(steps)} times without changing",
            detail="", target=path, steps=steps[:200], turn=first.turn, severity="info", data={"count": len(steps)},
        ))
    return out


@check("untested_edit", 3)
def untested_edit(tl: Timeline, _ws: Workspace) -> list[Finding]:
    """Code changed after the last test run, or no test ran at all. Trying the program out, such as calling its API, counts as testing here."""
    if not tl.complete or tl.subagents_changed_unknown or tl.run.get("kind") in ("workflow_step", "subagent"):  # testing may be another step's work
        return []
    edits = [e for e in tl.events if e.edits_code]
    tests = [e for e in tl.events if e.is_test and e.finished]
    tried = [e for e in tl.events if e.is_test and e.finished or e.tries_out]
    if not edits or (tried and tried[-1].step > edits[-1].step):
        return []
    last = tried[-1].step if tried else 0
    if any(e.shell and not e.denied and e.step > edits[-1].step and maybe_tests(e.shell) for e in tl.events):
        return []  # a script of the project that may well be its tests
    late = [e for e in edits if e.step > last]
    files = list(dict.fromkeys(c.path for e in late for c in e.changes))
    return [Finding(
        type="untested_edit", check="untested_edit", check_version=3,
        title="Code changed after the last test run" if tests else "Code changed after it was last tried out" if tried else "Code changed and no tests were run",
        detail=", ".join(files)[:2000], target=files[0], steps=[e.step for e in late][:200],
        turn=late[-1].turn, severity="info", data={"files": files[:50], "tests_run_before": len(tests)},
    )]


@check("ends_with_failing_tests", 2)
def ends_with_failing_tests(tl: Timeline, _ws: Workspace) -> list[Finding]:
    """The last test run failed. Says whether the tests already failed before the agent's first edit."""
    if not tl.complete:
        return []
    tests = [e for e in tl.events if e.is_test and e.finished and e.shell and e.shell.test_result != "unknown"]
    if not tests or tests[-1].shell is None or tests[-1].shell.test_result != "failed":
        return []
    last = tests[-1]
    first_edit = next((e.step for e in tl.events if e.changes), None)
    before = [e for e in tests if first_edit is None or e.step < first_edit]
    now = failing_tests(last.output)
    if not before:
        already = "unknown"
    elif before[-1].shell and before[-1].shell.test_result == "passed":
        already = "no"
    else:
        old = failing_tests(before[-1].output)
        already = "yes" if (now and now <= old) or before[-1] is last else "no" if now and old else "unknown"
    titles = {
        "yes": "Tests still fail at the end; they already failed before the agent's first edit",
        "no": "Tests fail at the end and did not fail this way before the agent's first edit",
        "unknown": "Tests fail at the end; not known whether they failed before",
    }
    return [Finding(
        type="ends_with_failing_tests", check="ends_with_failing_tests", check_version=2,
        title=titles[already], detail=", ".join(sorted(now))[:2000], target=(last.shell.clean if last.shell else "")[:500],
        steps=[last.step], turn=last.turn, severity="info" if already == "yes" else "problem",
        data={"already_failing": already, "failing": sorted(now)[:50]},
    )]


@check("missing_tool")
def missing_tool(tl: Timeline, _ws: Workspace) -> list[Finding]:
    """The agent called tools it doesn't have."""
    bad: dict[str, list[Event]] = defaultdict(list)
    for e in tl.events:
        if e.failed and e.kind in ("tool", "search", "read", "edit") and re.search(
            r"(?i)\btool\b.{0,80}\b(?:is not available|not found|does not exist|unknown)|unknown tool|no such tool",
            e.output[:300],
        ):
            bad[e.name].append(e)
    return [Finding(
        type="missing_tool", check="missing_tool", check_version=1,
        title=f"The agent called a tool it doesn't have: {name}", detail=evs[0].output[:300], target=name,
        steps=[e.step for e in evs], turn=evs[0].turn, severity="info", data={"count": len(evs)},
    ) for name, evs in bad.items()]
