"""Incremental repo-level suggestion generator from verified TurnFinding rows.

Groups:
- Friction findings deterministically by `entity_key` (e.g. `mcp:jira`, `host:...`, `test:...`).
- Skill findings by `rule_ref` / skill name.
- Behaviour findings (steering rules) by normalized statement overlap (Jaccard token similarity).

Preserves any suggestion the developer already marked `accepted` or `dismissed`.
"""

from __future__ import annotations

import hashlib
import re
from collections import Counter, defaultdict
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import AgentSession, RepoSuggestion, Turn, TurnFinding

_STOP = {
    "a", "an", "the", "to", "of", "for", "in", "on", "and", "or", "do", "not", "no", "never",
    "without", "use", "new", "add", "is", "be", "it", "that", "this", "don", "dont", "should",
    "must", "always", "with", "when", "before", "after", "agent",
}
_JACCARD_MIN = 0.4


def _stem(word: str) -> str:
    if word.endswith("ies") and len(word) > 4:
        return word[:-3] + "y"
    if word.endswith("s") and not word.endswith("ss") and len(word) > 3:
        return word[:-1]
    return word


def _tokens(statement: str) -> frozenset[str]:
    words = re.findall(r"[a-z0-9_]+", (statement or "").lower())
    return frozenset(_stem(w) for w in words if w not in _STOP and len(w) > 2)


def _slug(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    return s[:40] or "general"


def _fingerprint(kind: str, key: str) -> str:
    return f"{kind}:{hashlib.sha1(key.lower().strip().encode('utf-8')).hexdigest()[:16]}"


def _draft_steering_markdown(statement: str, files: list[str]) -> tuple[str, str]:
    slug = _slug(statement)
    target = f".kiro/steering/{slug}.md"
    if files:
        # Derive a clean glob prefix when edits cluster in a folder
        prefixes = sorted({f.split("/")[0] + "/**" for f in files if "/" in f})
        pattern = prefixes[0] if prefixes else "**"
        draft = (
            f"---\n"
            f"inclusion: fileMatch\n"
            f"fileMatchPattern: \"{pattern}\"\n"
            f"---\n\n"
            f"# {statement[:80]}\n\n"
            f"- {statement}\n"
        )
    else:
        draft = f"# {statement[:80]}\n\n- {statement}\n"
    return target, draft


def _draft_skill_suggestion(skill_name: str, statement: str) -> tuple[str, str]:
    clean_name = skill_name.removeprefix("skill:").strip() or _slug(statement)
    target = f".kiro/skills/{clean_name}/SKILL.md"
    draft = (
        f"---\n"
        f"name: {clean_name}\n"
        f"description: \"{statement[:140]}\"\n"
        f"---\n\n"
        f"# {clean_name}\n\n"
        f"{statement}\n"
    )
    return target, draft


def _draft_friction_suggestion(entity_key: str, statement: str, total_credits: float, sessions: int) -> str:
    return (
        f"Investigate recurring friction on `{entity_key}` "
        f"({sessions} session{'s' if sessions != 1 else ''}, ~{total_credits:.2f} Kiro credits affected).\n\n"
        f"Summary: {statement}"
    )


async def refresh_repo_suggestions(db: AsyncSession, repo_id: int) -> int:
    """Recompute open RepoSuggestion rows for `repo_id` from all its `TurnFinding` rows."""
    rows = (
        await db.execute(
            select(TurnFinding, Turn, AgentSession)
            .join(Turn, Turn.id == TurnFinding.turn_id)
            .join(AgentSession, AgentSession.id == TurnFinding.session_id)
            .where(TurnFinding.repo_id == repo_id)
            .order_by(TurnFinding.id)
        )
    ).all()

    existing_rows = (
        await db.execute(select(RepoSuggestion).where(RepoSuggestion.repo_id == repo_id))
    ).scalars().all()
    existing_by_fp = {s.fingerprint: s for s in existing_rows}

    # 1. Group friction/tool by entity_key, skill findings by rule_ref, context findings, and behaviour by token similarity
    friction_groups: dict[str, list[tuple[TurnFinding, Turn, AgentSession]]] = defaultdict(list)
    skill_groups: dict[str, list[tuple[TurnFinding, Turn, AgentSession]]] = defaultdict(list)
    context_clusters: list[tuple[frozenset[str], list[tuple[TurnFinding, Turn, AgentSession]]]] = []
    behaviour_clusters: list[tuple[frozenset[str], list[tuple[TurnFinding, Turn, AgentSession]]]] = []

    def _cluster_into(
        clusters: list[tuple[frozenset[str], list[tuple[TurnFinding, Turn, AgentSession]]]],
        finding: TurnFinding,
        turn: Turn,
        sess: AgentSession,
    ) -> None:
        toks = _tokens(finding.statement)
        if not toks:
            return
        for idx, (gtoks, members) in enumerate(clusters):
            union = len(toks | gtoks)
            if union and len(toks & gtoks) / union >= _JACCARD_MIN:
                members.append((finding, turn, sess))
                clusters[idx] = (gtoks | toks, members)
                return
        clusters.append((toks, [(finding, turn, sess)]))

    for finding, turn, sess in rows:
        if finding.kind in ("friction", "tool") and finding.entity_key:
            friction_groups[finding.entity_key].append((finding, turn, sess))
        elif finding.kind == "skill" or finding.type in ("skill_unused", "skill_not_followed", "missing_skill"):
            key = finding.rule_ref or finding.statement
            skill_groups[key].append((finding, turn, sess))
        elif finding.kind == "context" and finding.statement:
            _cluster_into(context_clusters, finding, turn, sess)
        elif finding.statement:
            _cluster_into(behaviour_clusters, finding, turn, sess)

    candidates: list[dict[str, Any]] = []

    def _build_evidence(members: list[tuple[TurnFinding, Turn, AgentSession]]) -> list[dict[str, Any]]:
        ev = []
        for f, t, s in members[-6:]:
            ev.append({
                "session_id": s.id,
                "external_session_id": s.external_session_id,
                "session_title": s.title,
                "turn_id": t.id,
                "turn_index": t.turn_index,
                "type": f.type,
                "quote": f.quote[:300],
            })
        return ev

    def _cost_totals(members: list[tuple[TurnFinding, Turn, AgentSession]]) -> tuple[int, int, float, int]:
        # Count distinct turns for credit/duration sums so multiple findings on one turn don't double-count cost
        seen_turns: dict[int, tuple[float, int]] = {}
        sessions: set[int] = set()
        for f, t, s in members:
            sessions.add(s.id)
            seen_turns[t.id] = (float(f.cost_credits or 0.0), int(f.cost_ms or 0))
        total_credits = round(sum(c for c, _ in seen_turns.values()), 4)
        total_ms = sum(ms for _, ms in seen_turns.values())
        return len(sessions), len(members), total_credits, total_ms

    # Friction / tool suggestions: require repetition (>= 2 occurrences/sessions) or a retry_loop/provider_error/wrong_tool
    for entity_key, members in friction_groups.items():
        sess_n, occ_n, tot_credits, tot_ms = _cost_totals(members)
        is_severe = any(f.type in ("retry_loop", "provider_error", "wrong_tool") for f, _, _ in members)
        if occ_n < 2 and sess_n < 2 and not is_severe:
            continue
        stmt = Counter(f.statement for f, _, _ in members).most_common(1)[0][0]
        candidates.append({
            "fingerprint": _fingerprint("friction", entity_key),
            "kind": "friction",
            "title": f"Fix recurring friction: {entity_key}",
            "statement": stmt[:300],
            "target_path": None,
            "draft_content": _draft_friction_suggestion(entity_key, stmt, tot_credits, sess_n),
            "entity_key": entity_key,
            "session_count": sess_n,
            "occurrence_count": occ_n,
            "total_credits": tot_credits,
            "total_duration_ms": tot_ms,
            "evidence": _build_evidence(members),
        })

    # Skill suggestions
    for key, members in skill_groups.items():
        sess_n, occ_n, tot_credits, tot_ms = _cost_totals(members)
        stmt = Counter(f.statement for f, _, _ in members).most_common(1)[0][0]
        target, draft = _draft_skill_suggestion(key, stmt)
        candidates.append({
            "fingerprint": _fingerprint("skill", key),
            "kind": "skill",
            "title": f"Improve Kiro skill: {key.removeprefix('skill:')[:56]}",
            "statement": stmt[:300],
            "target_path": target,
            "draft_content": draft,
            "entity_key": None,
            "session_count": sess_n,
            "occurrence_count": occ_n,
            "total_credits": tot_credits,
            "total_duration_ms": tot_ms,
            "evidence": _build_evidence(members),
        })

    # Context optimization suggestions (context_overload / unhelpful steering / missing context)
    for _, members in context_clusters:
        sess_n, occ_n, tot_credits, tot_ms = _cost_totals(members)
        stmt = Counter(f.statement for f, _, _ in members).most_common(1)[0][0]
        rule_ref = next((f.rule_ref for f, _, _ in members if f.rule_ref), None)
        target = rule_ref or ".kiro/steering/context-scope.md"
        draft = (
            f"# Context hygiene recommendation\n\n"
            f"- {stmt}\n"
            f"- Scope broad `inclusion: always` steering files to `inclusion: fileMatch` where possible.\n"
        )
        candidates.append({
            "fingerprint": _fingerprint("context", " ".join(sorted(_tokens(stmt)))),
            "kind": "steering",
            "title": f"Optimize context: {stmt[:64]}",
            "statement": stmt[:300],
            "target_path": target,
            "draft_content": draft,
            "entity_key": None,
            "session_count": sess_n,
            "occurrence_count": occ_n,
            "total_credits": tot_credits,
            "total_duration_ms": tot_ms,
            "evidence": _build_evidence(members),
        })

    # Steering suggestions
    for _, members in behaviour_clusters:
        sess_n, occ_n, tot_credits, tot_ms = _cost_totals(members)
        stmt = Counter(f.statement for f, _, _ in members).most_common(1)[0][0]
        edited_files: list[str] = []
        for _, t, _ in members:
            for p in (t.tier0_signals or {}).get("edited_files", []):
                if p not in edited_files:
                    edited_files.append(p)
        target, draft = _draft_steering_markdown(stmt, edited_files)
        candidates.append({
            "fingerprint": _fingerprint("steering", " ".join(sorted(_tokens(stmt)))),
            "kind": "steering",
            "title": f"Add steering rule: {stmt[:64]}",
            "statement": stmt[:300],
            "target_path": target,
            "draft_content": draft,
            "entity_key": None,
            "session_count": sess_n,
            "occurrence_count": occ_n,
            "total_credits": tot_credits,
            "total_duration_ms": tot_ms,
            "evidence": _build_evidence(members),
        })

    now = datetime.now(UTC)
    for cand in candidates:
        row = existing_by_fp.get(cand["fingerprint"])
        if row is None:
            db.add(
                RepoSuggestion(
                    repo_id=repo_id,
                    fingerprint=cand["fingerprint"],
                    kind=cand["kind"],
                    title=cand["title"],
                    statement=cand["statement"],
                    target_path=cand["target_path"],
                    draft_content=cand["draft_content"],
                    entity_key=cand["entity_key"],
                    session_count=cand["session_count"],
                    occurrence_count=cand["occurrence_count"],
                    total_credits=cand["total_credits"],
                    total_duration_ms=cand["total_duration_ms"],
                    evidence=cand["evidence"],
                    status="open",
                    first_seen_at=now,
                    last_seen_at=now,
                )
            )
        else:
            row.title = cand["title"]
            row.statement = cand["statement"]
            row.target_path = cand["target_path"]
            row.draft_content = cand["draft_content"]
            row.session_count = cand["session_count"]
            row.occurrence_count = cand["occurrence_count"]
            row.total_credits = cand["total_credits"]
            row.total_duration_ms = cand["total_duration_ms"]
            row.evidence = cand["evidence"]
            row.last_seen_at = now

    await db.flush()
    return len(candidates)
