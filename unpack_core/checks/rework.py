"""Work that was rewritten later, and moments where the person had to step in."""

from __future__ import annotations

import re
from collections import Counter, defaultdict

from ..schema import Cost, Finding
from ..shell import as_run
from ..timeline import Event, Timeline
from ..workspace import Workspace
from . import check

MIN_LINES = 3
MIN_SHARE = 0.5

CORRECTION = re.compile(
    r"^\s*(?:(?:hmm+|actually|wait|sorry|ok(?:ay)?|well)[,.!]*\s+)*"
    r"(?:no\b(?!\s+(?:problem|worries|need|rush|other|more|changes?|tests?))[,.!\s]"
    r"|(?:that|this|it)(?:'s| is| was)?\s+(?:not (?:right|what|correct|it)\b|wrong\b|incorrect\b|n't\b)"
    r"|(?:that|this) (?:isn'?t|wasn'?t|doesn'?t|didn'?t) (?:what|right|work|correct|it)"
    r"|wrong\b|incorrect\b|undo (?:that|this|it|the|your)\b|revert (?:that|this|it|the|your)\b|stop\b[,.!]"
    r"|not what I\b|I (?:said|told you|asked (?:you )?(?:for|not))\b|you (?:broke|missed|forgot|ignored)\b"
    r"|why did you\b|(?:please )?don'?t do that\b)",
    re.IGNORECASE,
)


def _norm(line: str) -> str:
    """A line without its spacing, quotes style or trailing comma, so reformatting isn't a rewrite."""
    return re.sub(r"[\s,;]+", "", line).replace('"', "'")


def _lines(text: str) -> list[str]:
    # Bare punctuation, such as a closing bracket, says nothing about who wrote what.
    return [n for ln in text.splitlines() if len(n := _norm(ln)) > 3]


@check("rewritten_later")
def rewritten_later(tl: Timeline, _ws: Workspace) -> list[Finding]:
    """Follow each added line and report the turns whose lines were mostly replaced by a later turn."""
    live: dict[str, Counter[tuple[str, int]]] = defaultdict(Counter)
    body: dict[str, str] = {}
    made: Counter[int] = Counter()
    lost: dict[int, Counter[int]] = defaultdict(Counter)
    steps: dict[int, list[int]] = defaultdict(list)
    files: dict[int, set[str]] = defaultdict(set)
    unknown = False
    for e in tl.events:
        if e.shell and not e.shell.understood and not e.failed:
            unknown = True
        for c in e.changes:
            if c.deleted or (c.new is None and c.old is None):
                gone = live.pop(c.path, Counter())
                if c.deleted:
                    for (_ln, t), n in gone.items():
                        if t != e.turn:
                            lost[t][e.turn] += n
                body.pop(c.path, None)
                continue
            new = Counter(_lines(c.new or ""))
            if c.whole_file:
                old = Counter(_lines(body[c.path])) if c.path in body else Counter(
                    ln for (ln, _t), n in live[c.path].items() for _ in range(n))
                body[c.path] = c.new or ""
            else:
                old = Counter(_lines(c.old or ""))
                if c.path in body and c.old:
                    body[c.path] = body[c.path].replace(c.old, c.new or "", 1)
            for ln, n in (old - new).items():
                for _ in range(n):
                    owner = max((t for (x, t), k in live[c.path].items() if x == ln and k > 0), default=None)
                    if owner is None:
                        break
                    live[c.path][(ln, owner)] -= 1
                    if owner != e.turn:
                        lost[owner][e.turn] += 1
            added = new - old
            for ln, n in added.items():
                live[c.path][(ln, e.turn)] += n
                made[e.turn] += n
            if added:
                steps[e.turn].append(e.step)
                files[e.turn].add(c.path)
    out = []
    credits = {t["turn"]: t.get("credits") for t in tl.turns}
    for turn, by in sorted(lost.items()):
        total = sum(by.values())
        if total < MIN_LINES or total < made[turn] * MIN_SHARE:
            continue
        later = by.most_common(1)[0][0]
        said = [e.text[:300] for e in tl.users() if turn < e.turn <= later]
        out.append(Finding(
            type="rewritten_later", check="rewritten_later", check_version=1,
            title=f"{total} of the {made[turn]} lines written in turn {turn} were rewritten later",
            detail=f"Mostly replaced in turn {later}." + (f" In between, the person said: “{said[0]}”" if said else ""),
            target=", ".join(sorted(files[turn]))[:500], steps=steps[turn][:200], turn=turn, severity="info",
            cost=Cost(credits=credits.get(turn), basis="upper_limit" if credits.get(turn) is not None else "unknown"),
            data={"lines_made": made[turn], "lines_replaced": total, "replaced_in_turn": later,
                  "user_said": said[:3], "some_changes_unknown": unknown},
        ))
    return out


@check("human_correction")
def human_correction(tl: Timeline, _ws: Workspace) -> list[Finding]:
    """Denied actions, rollbacks, cancelled turns and plain words such as "No, that's wrong"."""
    out: list[Finding] = []

    def _add(e: Event, how: str, title: str, detail: str, steps: list[int]) -> None:
        out.append(Finding(
            type="human_correction", check="human_correction", check_version=1, title=title,
            detail=detail[:600], target=how, steps=steps, turn=e.turn, data={"how": how},
        ))

    users = tl.users()
    first = users[0].step if users else 0
    denied: dict[tuple[int, str], list[Event]] = defaultdict(list)
    for e in tl.events:
        if e.denied:
            denied[(e.turn, e.denied_by)].append(e)
        elif e.note == "rollback" or e.ext.get("after_rewind"):
            _add(e, "rollback", "The person went back to an earlier point", "", [e.step])
        elif e.kind == "user" and not e.by_program and e.step != first and CORRECTION.search(e.text):
            _add(e, "words", "The person corrected the agent", e.text, [e.step])
    for (_turn, by), evs in denied.items():
        what = "; ".join(dict.fromkeys(as_run(e.command) or f"{e.name} {e.path}".strip() for e in evs))
        n = len(evs)
        if by == "user":
            title = "The person denied an action" if n == 1 else f"The person denied {n} actions"
            _add(evs[0], "denied", title, what, [e.step for e in evs])
        else:
            out.append(Finding(
                type="blocked_by_settings", check="human_correction", check_version=1,
                title=f"{n} action{'s were' if n > 1 else ' was'} blocked by the agent's settings", detail=what[:600],
                target="settings", steps=[e.step for e in evs][:200], turn=evs[0].turn, severity="info", data={"count": n},
            ))
    for t in [] if tl.automatic else tl.turns:  # a workflow stops its steps by itself
        if str(t.get("stop_reason") or "").lower() in ("cancelled", "canceled", "aborted", "interrupted", "user_cancelled"):
            last = int(t.get("last_step") or t.get("first_step") or 1)
            e = next((x for x in reversed(tl.events) if x.turn == t["turn"]), None)
            if e:
                _add(e, "cancelled", "The person stopped the agent", "", [last])
    return out
