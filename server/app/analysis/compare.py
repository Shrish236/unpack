"""Did a merged change help? Compares sessions that had the old version of the file with those that had the new one."""

from __future__ import annotations

import math
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from unpack_core.rules import split_rules
from unpack_core.schema import Finding

from ..config import settings
from ..models import GuidanceFile, Issue, PullRequest, Repo, Session, SessionFinding
from .ingest import belongs
from .scope import full_name, guidance_of, local, root, root_of, touching, whole

Z = 1.96
DONE = ("verified", "likely_done")


def wilson(hits: int, n: int) -> tuple[float, float]:
    """The likely range (95%) of a share."""
    if n == 0:
        return 0.0, 1.0
    p = hits / n
    mid = (p + Z * Z / (2 * n)) / (1 + Z * Z / n)
    half = Z * math.sqrt(p * (1 - p) / n + Z * Z / (4 * n * n)) / (1 + Z * Z / n)
    return max(0.0, mid - half), min(1.0, mid + half)


def change_range(h1: int, n1: int, h2: int, n2: int) -> tuple[float, float]:
    """The likely range of the difference between two shares, after minus before (Newcombe's method)."""
    p1, p2 = h1 / n1, h2 / n2
    l1, u1 = wilson(h1, n1)
    l2, u2 = wilson(h2, n2)
    d = p2 - p1
    return d - math.sqrt((p2 - l2) ** 2 + (u1 - p1) ** 2), d + math.sqrt((u2 - p2) ** 2 + (p1 - l1) ** 2)


def _side(rows: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(rows)
    hits = sum(r["hit"] for r in rows)
    low, high = wilson(hits, n)

    def _mean(key: str) -> float | None:
        vals = [r[key] for r in rows if r[key] is not None]
        return round(sum(vals) / len(vals), 3) if vals else None

    done = [r for r in rows if r["outcome"] in DONE]
    paid = [r["credits"] for r in rows if r["credits"] is not None]
    known = all(r["credits"] is not None for r in rows)
    return {
        "sessions": n, "with_problem": hits, "share": round(hits / n, 3) if n else None, "likely_range": [round(low, 3), round(high, 3)] if n else None,
        "credits_per_completed": round(sum(paid) / len(done), 3) if done and known else None, "completed": len(done),
        "turns": _mean("turns"), "corrections": _mean("corrections"), "failed_calls": _mean("failed_calls"),
    }


def compare(before: list[dict[str, Any]], after: list[dict[str, Any]]) -> dict[str, Any]:
    """Rows have: hit, model, agent, kind, others (versions of other guidance files) and the figures."""
    notes = []

    def _like(r: dict[str, Any]) -> tuple[str, str, str]:
        return r["agent"], ", ".join(sorted(r["model"].split(", "))), r["kind"]  # the order of a session's models doesn't matter

    need = settings.ISSUE_MIN_SESSIONS
    shared = {_like(r) for r in before} & {_like(r) for r in after}
    left_out = [r for r in before + after if _like(r) not in shared]
    if left_out and min(len(before), len(after)) >= need > min(sum(_like(r) in shared for r in rows) for rows in (before, after)):
        # Too few are alike. An answer from all of them, with its doubt named, is worth more than none.
        notes.append("The sessions before and after used different models or were different kinds of task, which may explain part of the change.")
        shared, left_out = {_like(r) for r in before + after}, []
    if left_out:
        notes.append(f"{len(left_out)} sessions were left out, because the other side has none with the same agent, model and kind of task.")
    before = [r for r in before if _like(r) in shared]
    after = [r for r in after if _like(r) in shared]
    # Inside the shared kinds the mix may still differ, which can move the result by itself.
    for i, what in ((1, "models"), (2, "kinds of task")):
        for value in {x[i] for x in shared}:
            a = sum(_like(r)[i] == value for r in before) / max(1, len(before))
            b = sum(_like(r)[i] == value for r in after) / max(1, len(after))
            if abs(a - b) > 0.25:
                notes.append(f"The mix of {what} is not the same before and after, which may explain part of the change.")
                break
    if before and after:
        old = {k: {r["others"].get(k) for r in before} for r0 in before + after for k in r0["others"]}
        new = {k: {r["others"].get(k) for r in after} for k in old}
        changed = sorted(k for k in old if old[k] != new[k])
        if changed:
            notes.append("Other guidance changed too: " + ", ".join(changed[:5]) + ("…" if len(changed) > 5 else "") + ".")
    out = {"before": _side(before), "after": _side(after), "notes": notes, "change": None}
    if min(len(before), len(after)) < need:
        out["result"] = "not_enough_data"
        return out
    low, high = change_range(sum(r["hit"] for r in before), len(before), sum(r["hit"] for r in after), len(after))
    out["change"] = [round(low, 3), round(high, 3)]
    old, new = out["before"], out["after"]
    if new["with_problem"]:
        out["result"] = "improved" if high < 0 else "got_worse" if low > 0 else "still_happens"
    elif old["with_problem"]:
        out["result"] = "fixed"
        if high >= 0:
            notes.append(f"This is an early answer: before the change, only {old['with_problem']} of {old['sessions']} sessions had the problem, "
                         f"so {new['sessions']} without it can still be chance.")
    else:
        out["result"] = "not_enough_data"  # none of the comparable sessions ever had it
    return out


async def _rule_still_checked(db: AsyncSession, issue: Issue, pr: PullRequest) -> bool:
    body = (await db.execute(select(GuidanceFile.body).where(
        GuidanceFile.repo_id == issue.repo_id, GuidanceFile.path == pr.path, GuidanceFile.content_hash == pr.new_hash))).scalar_one_or_none()
    found = (await db.execute(select(SessionFinding.body).where(SessionFinding.group_key == issue.group_key).limit(1))).scalar_one_or_none()
    repo = await db.get(Repo, issue.repo_id)
    rule = (local(Finding.model_validate(found), full_name(repo)).data.get("rule") if found and repo else None) or {}
    if body is None or rule.get("path") != pr.path:
        return True  # the rule stands in another file, which this change left alone
    return any((r.kind, r.value) == (rule.get("kind"), rule.get("value")) for r in split_rules(body))


async def effect(db: AsyncSession, pr: PullRequest) -> dict[str, Any]:
    """Computed on every look, so it is always up to date."""
    issue = await db.get(Issue, pr.issue_id)
    repo = await db.get(Repo, issue.repo_id) if issue is not None else None
    assert issue is not None and repo is not None
    sessions = whole((await db.execute(select(Session).where(touching(issue.repo_id), Session.finished.is_(True)))).scalars())
    cases = [f for f in (await db.execute(
        select(root.label("id"), SessionFinding.type, SessionFinding.severity, SessionFinding.verdict, SessionFinding.confidence).join(Session, Session.id == SessionFinding.session_id)
        .where(SessionFinding.repo_id == issue.repo_id, SessionFinding.group_key == issue.group_key, SessionFinding.marked_wrong.is_(False))
    )) if belongs(issue.level, f.type, f.severity, f.verdict)]
    hits = {f.id for f in cases}
    # Where AI had a part in finding the problem, a session that it didn't read says nothing about it.
    needs_ai = any(f.confidence == "ai_review" or (f.severity != "problem" and f.verdict == "real_problem") for f in cases)
    versions = {h: at for h, at in (await db.execute(select(GuidanceFile.content_hash, GuidanceFile.seen_at).where(
        GuidanceFile.repo_id == issue.repo_id, GuidanceFile.path == pr.path)))}
    new_seen = versions.get(pr.new_hash)
    before, after = [], []
    unknown = later = unread = 0
    for s in sessions:
        if s.guidance is None:
            unknown += 1
            continue
        its = guidance_of(s.guidance, s.repo_id, repo).get(pr.path) or {}
        if its.get("not_opened") or (not its and s.repo_id != repo.id):
            unknown += 1  # the agent didn't get this file, so a change of it says nothing about this session
            continue
        if needs_ai and s.ai != "done":
            unread += 1
            continue
        has = its.get("hash")
        row = {
            "hit": root_of(s) in hits, "agent": s.agent, "model": s.model, "outcome": s.outcome, "credits": s.credits, "turns": s.turns,
            "corrections": s.corrections, "failed_calls": s.failed_calls, "kind": "changes files" if s.summary.get("files_changed") else "questions",
            "others": {p: g["hash"] for p, g in s.guidance.items() if g is not its and g.get("scope") == "workspace"},
        }
        if has == pr.new_hash:
            after.append(row)
        elif has is not None and new_seen is not None and versions.get(has) is not None and versions[has] > new_seen:
            later += 1  # the file was changed again
        else:
            before.append(row)
    out = compare(before, after)
    if out["result"] in ("fixed", "improved") and issue.type == "rule_broken" and not await _rule_still_checked(db, issue, pr):
        out["result"] = "not_enough_data"
        out["notes"].append("The rule now says it in words that code can't check, so a session without the problem proves nothing.")
    if unread:
        out["notes"].append(f"{unread} session{'' if unread == 1 else 's'} {'was' if unread == 1 else 'were'} left out, because AI has not read {'it' if unread == 1 else 'them'}, and this problem can't be seen without it.")
    out["left_out"] = {"version_unknown": unknown, "newer_version": later}
    return out
