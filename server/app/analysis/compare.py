"""Did a merged change help? Compares sessions that had the old version of the file with those that had the new one."""

from __future__ import annotations

import math
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import GuidanceFile, Issue, PullRequest, Session, SessionFinding

MIN_SESSIONS = 10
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
        return r["agent"], r["model"], r["kind"]

    shared = {_like(r) for r in before} & {_like(r) for r in after}
    left_out = [r for r in before + after if _like(r) not in shared]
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
    if min(len(before), len(after)) < MIN_SESSIONS:
        out["result"] = "not_enough_data"
        return out
    low, high = change_range(sum(r["hit"] for r in before), len(before), sum(r["hit"] for r in after), len(after))
    out["change"] = [round(low, 3), round(high, 3)]
    out["result"] = "improved" if high < 0 else "got_worse" if low > 0 else "no_clear_change"
    return out


async def effect(db: AsyncSession, pr: PullRequest) -> dict[str, Any]:
    """Computed on every look, so it is always up to date."""
    issue = await db.get(Issue, pr.issue_id)
    assert issue is not None
    sessions = (await db.execute(select(Session).where(Session.repo_id == issue.repo_id, Session.finished.is_(True)))).scalars().all()
    hits = set((await db.execute(
        select(SessionFinding.session_id).join(Session, Session.id == SessionFinding.session_id)
        .where(Session.repo_id == issue.repo_id, SessionFinding.group_key == issue.group_key, SessionFinding.marked_wrong.is_(False),
               SessionFinding.severity == "problem", SessionFinding.verdict.not_in(("justified", "not_enough_evidence")))
    )).scalars())
    versions = {h: at for h, at in (await db.execute(select(GuidanceFile.content_hash, GuidanceFile.seen_at).where(
        GuidanceFile.repo_id == issue.repo_id, GuidanceFile.path == pr.path)))}
    new_seen = versions.get(pr.new_hash)
    before, after = [], []
    unknown = later = 0
    for s in sessions:
        if s.guidance is None:
            unknown += 1
            continue
        has = (s.guidance.get(pr.path) or {}).get("hash")
        row = {
            "hit": s.id in hits, "agent": s.agent, "model": s.model, "outcome": s.outcome, "credits": s.credits, "turns": s.turns,
            "corrections": s.corrections, "failed_calls": s.failed_calls, "kind": "changes files" if s.summary.get("files_changed") else "questions",
            "others": {p: g["hash"] for p, g in s.guidance.items() if p != pr.path and g.get("scope") == "workspace"},
        }
        if has == pr.new_hash:
            after.append(row)
        elif has is not None and new_seen is not None and versions.get(has) is not None and versions[has] > new_seen:
            later += 1  # the file was changed again
        else:
            before.append(row)
    out = compare(before, after)
    out["left_out"] = {"version_unknown": unknown, "newer_version": later}
    return out
