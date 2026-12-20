"""Read-only Unpack MCP server (stdio JSON-RPC 2.0) for on-demand session & repo queries.

Used by Tier 2 (session collation) and Tier 3 (repo synthesis) analyzer agents so prompts stay
compact while the analyzer can inspect specific turns, tool outputs, findings, or `.kiro/` files
on demand — strictly read-only, scoped to one `repo_id` (and optional `session_id`), and bounded
by `UNPACK_MCP_MAX_CALLS` to prevent runaway credit consumption.

Run via:
    python -m server.app.mcp_server --readonly
    unpack mcp --readonly
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any

from sqlalchemy import create_engine, desc, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from .models import (
    AgentSession,
    Repo,
    RepoInsight,
    RepoSuggestion,
    SessionInsight,
    Turn,
    TurnFinding,
)


def _sync_db_url(url: str) -> str:
    if url.startswith("postgresql+asyncpg://"):
        return "postgresql+psycopg2://" + url[len("postgresql+asyncpg://") :]
    if url.startswith("postgresql://"):
        return "postgresql+psycopg2://" + url[len("postgresql://") :]
    return url


TOOLS_SCHEMA: list[dict[str, Any]] = [
    {
        "name": "list_repo_sessions",
        "description": (
            "List recent captured Kiro sessions for the scoped repository with turn count, credits, "
            "peak context usage, and collated session insight summary (if available)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 20},
            },
        },
    },
    {
        "name": "get_session_overview",
        "description": (
            "Get metadata, rolling running_state, workspace config summary, collated insight, and a "
            "compact turn-by-turn timeline for one session. Pass `session_id` (numeric DB id or "
            "external_session_id); may be omitted when scoped to a single session."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string", "description": "Numeric session_id or external_session_id"},
                "session_ref": {"type": "string", "description": "Alias for session_id"},
            },
        },
    },
    {
        "name": "get_turn_detail",
        "description": (
            "Inspect one specific turn in detail: user prompt, mid-turn steers, tool calls, flags, "
            "assistant replies, context usage, and verified findings. Pass `turn_id` OR (`session_id` + `turn_index`). "
            "Optionally include truncated tool outputs."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "turn_id": {"type": "integer", "description": "Numeric turn ID from the digest or get_session_overview"},
                "session_id": {"type": "string", "description": "Numeric session_id or external_session_id (when querying by turn_index)"},
                "session_ref": {"type": "string", "description": "Alias for session_id"},
                "turn_index": {"type": "integer", "description": "1-based turn_index within the session (alternative to turn_id)"},
                "include_tool_outputs": {"type": "boolean", "default": False},
            },
        },
    },
    {
        "name": "search_repo_findings",
        "description": (
            "Search verified TurnFinding rows across the scoped repository (or session) by kind, "
            "entity_key, or text query."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "kind": {
                    "type": "string",
                    "description": "Filter by finding kind: behaviour | skill | tool | context | friction",
                },
                "entity_key": {"type": "string", "description": "Filter by canonical entity_key (e.g. cmd:pytest, mcp:jira)"},
                "query": {"type": "string", "description": "Case-insensitive substring match against statement or quote"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 40, "default": 20},
            },
        },
    },
    {
        "name": "get_workspace_config",
        "description": (
            "Read `.kiro/steering/*.md`, `.kiro/skills/*/SKILL.md`, and MCP server names captured in "
            "the repository's latest workspace snapshot. Pass `path` or `name` to read one full item."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Optional steering path or skill name to inspect in detail"},
            },
        },
    },
    {
        "name": "get_existing_suggestions",
        "description": (
            "Return current RepoSuggestion rows (open, accepted, dismissed) and recent RepoInsights so "
            "synthesis avoids repeating dismissed rules or contradicting accepted ones."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 25},
            },
        },
    },
]


class ReadOnlyUnpackMCP:
    """Strictly read-only query handler scoped to one repo (and optional session) with a hard call budget."""

    def __init__(
        self,
        *,
        database_url: str,
        repo_id: int,
        session_id: int | None = None,
        max_calls: int = 6,
    ) -> None:
        self.repo_id = int(repo_id)
        self.session_id = int(session_id) if session_id is not None else None
        self.max_calls = max(1, int(max_calls))
        self.calls_made = 0
        self._engine: Engine = create_engine(_sync_db_url(database_url), pool_pre_ping=True)

    def close(self) -> None:
        self._engine.dispose()

    def _resolve_session(self, db: Session, session_ref: str) -> AgentSession | None:
        ref = str(session_ref or "").strip()
        sess: AgentSession | None = None
        if ref.isdigit():
            sess = db.get(AgentSession, int(ref))
        if sess is None and ref:
            sess = (
                db.execute(
                    select(AgentSession)
                    .where(AgentSession.repo_id == self.repo_id, AgentSession.external_session_id == ref)
                    .order_by(desc(AgentSession.id))
                    .limit(1)
                )
            ).scalar_one_or_none()
        if sess is None or int(sess.repo_id) != self.repo_id:
            return None
        if self.session_id is not None and int(sess.id) != self.session_id:
            return None
        return sess

    def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> tuple[dict[str, Any], bool]:
        """Execute one read-only tool call. Returns `(payload, is_error)`."""
        args = arguments if isinstance(arguments, dict) else {}
        if self.calls_made >= self.max_calls:
            return (
                {
                    "error": "mcp_call_budget_exhausted",
                    "calls_made": self.calls_made,
                    "max_calls": self.max_calls,
                    "message": (
                        "Reached the read-only MCP query budget for this analysis pass. "
                        "Produce your final JSON response using the evidence gathered so far."
                    ),
                },
                True,
            )
        self.calls_made += 1

        with Session(self._engine) as db:
            if name == "list_repo_sessions":
                return self._tool_list_repo_sessions(db, args), False
            if name == "get_session_overview":
                res = self._tool_get_session_overview(db, args)
                return res, ("error" in res)
            if name == "get_turn_detail":
                res = self._tool_get_turn_detail(db, args)
                return res, ("error" in res)
            if name == "search_repo_findings":
                return self._tool_search_repo_findings(db, args), False
            if name == "get_workspace_config":
                return self._tool_get_workspace_config(db, args), False
            if name == "get_existing_suggestions":
                return self._tool_get_existing_suggestions(db, args), False
            return {"error": f"unknown tool: {name}"}, True

    def _tool_list_repo_sessions(self, db: Session, args: dict[str, Any]) -> dict[str, Any]:
        limit = max(1, min(int(args.get("limit") or 20), 50))
        stmt = (
            select(AgentSession)
            .where(AgentSession.repo_id == self.repo_id)
            .order_by(desc(AgentSession.last_activity_at), desc(AgentSession.id))
            .limit(limit)
        )
        if self.session_id is not None:
            stmt = stmt.where(AgentSession.id == self.session_id)
        sessions = list(db.execute(stmt).scalars().all())
        sids = [int(s.id) for s in sessions]

        insights_by_sid: dict[int, SessionInsight] = {}
        turns_count: dict[int, int] = {}
        credits_by_sid: dict[int, float] = {}
        if sids:
            for si in db.execute(select(SessionInsight).where(SessionInsight.session_id.in_(sids))).scalars().all():
                insights_by_sid[int(si.session_id)] = si
            for t in db.execute(select(Turn).where(Turn.session_id.in_(sids))).scalars().all():
                sid = int(t.session_id)
                turns_count[sid] = turns_count.get(sid, 0) + 1
                credits_by_sid[sid] = credits_by_sid.get(sid, 0.0) + float(t.credits or 0.0)

        items = []
        for s in sessions:
            sid = int(s.id)
            si = insights_by_sid.get(sid)
            items.append(
                {
                    "session_id": sid,
                    "external_session_id": s.external_session_id,
                    "title": (s.title or s.external_session_id)[:120],
                    "model_id": s.model_id,
                    "turns_count": turns_count.get(sid, 0),
                    "total_credits": round(credits_by_sid.get(sid, 0.0), 4),
                    "outcome": si.outcome if si else None,
                    "human_interventions": int(si.human_interventions) if si else None,
                    "peak_context_pct": si.peak_context_pct if si else None,
                    "session_summary": (si.session_summary[:280] if si and si.session_summary else None),
                }
            )
        return {"repo_id": self.repo_id, "sessions": items}

    def _tool_get_session_overview(self, db: Session, args: dict[str, Any]) -> dict[str, Any]:
        raw_ref = args.get("session_id")
        if raw_ref is None or str(raw_ref).strip() == "":
            raw_ref = args.get("session_ref")
        if (raw_ref is None or str(raw_ref).strip() == "") and self.session_id is not None:
            raw_ref = str(self.session_id)
        sess = self._resolve_session(db, str(raw_ref or ""))
        if sess is None:
            return {"error": "session not found within allowed scope"}
        turns = list(
            db.execute(select(Turn).where(Turn.session_id == sess.id).order_by(Turn.turn_index)).scalars().all()
        )
        findings = list(
            db.execute(select(TurnFinding).where(TurnFinding.session_id == sess.id).order_by(TurnFinding.id))
            .scalars()
            .all()
        )
        findings_by_tid: dict[int, list[dict[str, Any]]] = {}
        for f in findings:
            findings_by_tid.setdefault(int(f.turn_id), []).append(
                {
                    "finding_id": int(f.id),
                    "kind": f.kind,
                    "type": f.type,
                    "statement": f.statement[:200],
                    "entity_key": f.entity_key,
                    "quote": f.quote[:160],
                }
            )
        si = db.execute(select(SessionInsight).where(SessionInsight.session_id == sess.id)).scalar_one_or_none()
        timeline = []
        for t in turns[:60]:
            t0 = t.tier0_signals if isinstance(t.tier0_signals, dict) else {}
            timeline.append(
                {
                    "turn_id": int(t.id),
                    "turn_index": int(t.turn_index),
                    "prompt": (t.prompt or "")[:220],
                    "stop_reason": t.stop_reason,
                    "credits": round(float(t.credits or 0.0), 4),
                    "tool_calls": int(t.tool_calls_count or 0),
                    "failed_tools": int(t.failed_tool_calls or 0),
                    "context_usage_pct": t0.get("context_usage_pct"),
                    "flags": [fl.get("flag") for fl in (t0.get("flags") or []) if isinstance(fl, dict)],
                    "edited_files": (t0.get("edited_files") or [])[:8],
                    "findings": findings_by_tid.get(int(t.id), []),
                }
            )
        return {
            "session_id": int(sess.id),
            "external_session_id": sess.external_session_id,
            "title": sess.title,
            "model_id": sess.model_id,
            "running_state": sess.running_state or {},
            "session_insight": (
                {
                    "outcome": si.outcome,
                    "session_summary": si.session_summary,
                    "path_assessment": si.path_assessment,
                    "human_interventions": si.human_interventions,
                }
                if si
                else None
            ),
            "turns": timeline,
        }

    def _tool_get_turn_detail(self, db: Session, args: dict[str, Any]) -> dict[str, Any]:
        turn: Turn | None = None
        if args.get("turn_id") is not None:
            try:
                turn_id = int(args["turn_id"])
            except (TypeError, ValueError):
                return {"error": "invalid turn_id"}
            turn = db.get(Turn, turn_id)
        elif args.get("turn_index") is not None:
            try:
                turn_index = int(args["turn_index"])
            except (TypeError, ValueError):
                return {"error": "invalid turn_index"}
            raw_ref = args.get("session_id")
            if raw_ref is None or str(raw_ref).strip() == "":
                raw_ref = args.get("session_ref")
            if (raw_ref is None or str(raw_ref).strip() == "") and self.session_id is not None:
                raw_ref = str(self.session_id)
            sess = self._resolve_session(db, str(raw_ref or ""))
            if sess is None:
                return {"error": "session not found within allowed scope"}
            turn = db.execute(
                select(Turn).where(Turn.session_id == sess.id, Turn.turn_index == turn_index).limit(1)
            ).scalar_one_or_none()
        else:
            return {"error": "provide turn_id or (session_id + turn_index)"}

        if turn is None or int(turn.repo_id) != self.repo_id:
            return {"error": "turn not found within allowed scope"}
        if self.session_id is not None and int(turn.session_id) != self.session_id:
            return {"error": "turn outside scoped session"}

        include_outputs = bool(args.get("include_tool_outputs", False))
        parsed = turn.parsed if isinstance(turn.parsed, dict) else {}
        t0 = turn.tier0_signals if isinstance(turn.tier0_signals, dict) else {}
        tool_calls_out = []
        for tc in (parsed.get("tool_calls") or [])[:25]:
            if not isinstance(tc, dict):
                continue
            item: dict[str, Any] = {
                "tool_name": tc.get("tool_name") or tc.get("name"),
                "status": tc.get("status"),
                "is_error": bool(tc.get("is_error")),
                "denied": bool(tc.get("denied")),
                "command": str(tc.get("command") or "")[:200] or None,
                "path": str(tc.get("path") or "")[:200] or None,
            }
            if include_outputs or item["is_error"] or item["denied"]:
                preview = str(tc.get("output_preview") or "")[:500]
                if preview:
                    item["output_preview"] = preview
            tool_calls_out.append(item)

        findings = list(
            db.execute(select(TurnFinding).where(TurnFinding.turn_id == turn.id).order_by(TurnFinding.id))
            .scalars()
            .all()
        )
        return {
            "turn_id": int(turn.id),
            "session_id": int(turn.session_id),
            "turn_index": int(turn.turn_index),
            "prompt": (turn.prompt or "")[:1800],
            "mid_turn_steers": [str(s)[:400] for s in (parsed.get("mid_turn_steers") or [])[:4]],
            "assistant_messages": [str(m)[:1000] for m in (parsed.get("assistant_messages") or [])[:4]],
            "steering_loaded": list(turn.steering_loaded or []),
            "credits": round(float(turn.credits or 0.0), 4),
            "duration_ms": turn.duration_ms,
            "context_usage_pct": t0.get("context_usage_pct"),
            "context_delta_pct": t0.get("context_delta_pct"),
            "context_assessment": t0.get("context_assessment"),
            "flags": t0.get("flags") or [],
            "tool_calls": tool_calls_out,
            "findings": [
                {
                    "finding_id": int(f.id),
                    "kind": f.kind,
                    "type": f.type,
                    "statement": f.statement,
                    "entity_key": f.entity_key,
                    "rule_ref": f.rule_ref,
                    "quote": f.quote,
                    "source": f.source,
                }
                for f in findings
            ],
        }

    def _tool_search_repo_findings(self, db: Session, args: dict[str, Any]) -> dict[str, Any]:
        limit = max(1, min(int(args.get("limit") or 20), 40))
        stmt = select(TurnFinding).where(TurnFinding.repo_id == self.repo_id)
        if self.session_id is not None:
            stmt = stmt.where(TurnFinding.session_id == self.session_id)
        if args.get("kind"):
            stmt = stmt.where(TurnFinding.kind == str(args["kind"]).strip().lower())
        if args.get("entity_key"):
            stmt = stmt.where(TurnFinding.entity_key == str(args["entity_key"]).strip().lower())
        rows = list(db.execute(stmt.order_by(desc(TurnFinding.id)).limit(200)).scalars().all())
        query = str(args.get("query") or "").strip().lower()
        if query:
            rows = [r for r in rows if query in (r.statement or "").lower() or query in (r.quote or "").lower()]
        return {
            "findings": [
                {
                    "finding_id": int(r.id),
                    "session_id": int(r.session_id),
                    "turn_id": int(r.turn_id),
                    "kind": r.kind,
                    "type": r.type,
                    "statement": r.statement[:260],
                    "entity_key": r.entity_key,
                    "rule_ref": r.rule_ref,
                    "quote": r.quote[:240],
                    "cost_credits": round(float(r.cost_credits or 0.0), 4),
                }
                for r in rows[:limit]
            ]
        }

    def _tool_get_workspace_config(self, db: Session, args: dict[str, Any]) -> dict[str, Any]:
        stmt = (
            select(AgentSession)
            .where(AgentSession.repo_id == self.repo_id, AgentSession.workspace_snapshot.is_not(None))
            .order_by(desc(AgentSession.last_activity_at), desc(AgentSession.id))
            .limit(1)
        )
        if self.session_id is not None:
            stmt = stmt.where(AgentSession.id == self.session_id)
        sess = db.execute(stmt).scalar_one_or_none()
        snap = sess.workspace_snapshot if sess and isinstance(sess.workspace_snapshot, dict) else {}
        target = str(args.get("path") or "").strip().lower()
        steering = snap.get("steering") or []
        skills = snap.get("skills") or []
        repo_docs = snap.get("repo_docs") or []
        mcps = snap.get("mcp_servers") or []

        # Compute real usage stats across the scoped session or repo so analyzers validate existing files.
        turn_stmt = select(Turn).where(Turn.repo_id == self.repo_id)
        if self.session_id is not None:
            turn_stmt = turn_stmt.where(Turn.session_id == self.session_id)
        turns = list(db.execute(turn_stmt).scalars().all())
        total_turns = len(turns)
        session_ids_seen = {int(t.session_id) for t in turns}
        total_sessions = len(session_ids_seen)
        steering_turns: dict[str, int] = {}
        steering_sessions: dict[str, set[int]] = {}
        mcp_calls: dict[str, int] = {}
        for t in turns:
            for sp in (t.steering_loaded or []):
                p = str(sp)
                steering_turns[p] = steering_turns.get(p, 0) + 1
                steering_sessions.setdefault(p, set()).add(int(t.session_id))
            parsed = t.parsed if isinstance(t.parsed, dict) else {}
            for tc in (parsed.get("tool_calls") or []):
                if not isinstance(tc, dict):
                    continue
                if tc.get("is_mcp") and tc.get("mcp_server"):
                    srv = str(tc["mcp_server"]).lower()
                    mcp_calls[srv] = mcp_calls.get(srv, 0) + 1

        if target:
            for item in steering:
                if isinstance(item, dict) and target in str(item.get("path") or "").lower():
                    p = str(item.get("path") or "")
                    return {
                        "kind": "steering",
                        "path": p,
                        "inclusion": item.get("inclusion"),
                        "file_match_pattern": item.get("file_match_pattern") or "",
                        "loaded_in_turns": steering_turns.get(p, 0),
                        "total_turns": total_turns,
                        "loaded_in_sessions": len(steering_sessions.get(p, set())),
                        "total_sessions": total_sessions,
                        "text": str(item.get("text") or "")[:12000],
                    }
            for sk in skills:
                if isinstance(sk, dict) and (
                    target in str(sk.get("name") or "").lower() or target in str(sk.get("path") or "").lower()
                ):
                    return {
                        "kind": "skill",
                        "name": sk.get("name"),
                        "path": sk.get("path"),
                        "description": sk.get("description"),
                        "text": str(sk.get("text") or "")[:12000],
                    }
            for doc in repo_docs:
                if isinstance(doc, dict) and target in str(doc.get("path") or "").lower():
                    return {
                        "kind": "repo_doc",
                        "path": doc.get("path"),
                        "text": str(doc.get("text") or "")[:12000],
                    }
            return {"error": f"workspace config item matching '{target}' not found"}

        mcp_items = []
        unused_mcps = []
        for m in mcps[:20]:
            if not isinstance(m, dict):
                continue
            mname = str(m.get("name") or "")
            calls_n = mcp_calls.get(mname.lower(), 0)
            mcp_items.append({"name": mname, "disabled": bool(m.get("disabled")), "calls_observed": calls_n})
            if mname and not m.get("disabled") and calls_n == 0:
                unused_mcps.append(mname)

        return {
            "total_sessions": total_sessions,
            "total_turns": total_turns,
            "steering": [
                {
                    "path": s.get("path"),
                    "inclusion": s.get("inclusion"),
                    "file_match_pattern": s.get("file_match_pattern") or "",
                    "loaded_in_turns": steering_turns.get(str(s.get("path") or ""), 0),
                    "loaded_in_sessions": len(steering_sessions.get(str(s.get("path") or ""), set())),
                    "preview": str(s.get("text") or "")[:320],
                }
                for s in steering[:25]
                if isinstance(s, dict)
            ],
            "skills": [
                {"name": sk.get("name"), "path": sk.get("path"), "description": str(sk.get("description") or "")[:240]}
                for sk in skills[:25]
                if isinstance(sk, dict)
            ],
            "repo_docs": [
                {"path": d.get("path"), "preview": str(d.get("text") or "")[:320]}
                for d in repo_docs[:10]
                if isinstance(d, dict)
            ],
            "mcp_servers": mcp_items,
            "unused_mcp_servers": unused_mcps,
        }

    def _tool_get_existing_suggestions(self, db: Session, args: dict[str, Any]) -> dict[str, Any]:
        limit = max(1, min(int(args.get("limit") or 25), 50))
        suggs = list(
            db.execute(
                select(RepoSuggestion)
                .where(RepoSuggestion.repo_id == self.repo_id)
                .order_by(desc(RepoSuggestion.updated_at), desc(RepoSuggestion.id))
                .limit(limit)
            )
            .scalars()
            .all()
        )
        repo = db.get(Repo, self.repo_id)
        latest_ins = db.execute(
            select(RepoInsight)
            .where(RepoInsight.repo_id == self.repo_id, RepoInsight.status == "done")
            .order_by(desc(RepoInsight.created_at), desc(RepoInsight.id))
            .limit(1)
        ).scalar_one_or_none()
        return {
            "repo": f"{repo.owner}/{repo.name}" if repo else str(self.repo_id),
            "suggestions": [
                {
                    "id": int(s.id),
                    "kind": s.kind,
                    "status": s.status,
                    "title": s.title,
                    "statement": s.statement[:220],
                    "target_path": s.target_path,
                    "entity_key": s.entity_key,
                }
                for s in suggs
            ],
            "latest_insight_summary": latest_ins.executive_summary[:400] if latest_ins else None,
        }

    def handle_jsonrpc(self, msg: dict[str, Any]) -> dict[str, Any] | None:
        """Process one JSON-RPC 2.0 request and return a response dict (or None for notifications)."""
        req_id = msg.get("id")
        method = str(msg.get("method") or "")
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}

        # Notifications have no id
        if req_id is None and method.startswith("notifications/"):
            return None

        if method == "initialize":
            proto = str(params.get("protocolVersion") or "2024-11-05")
            scope_desc = (
                f"repo_id={self.repo_id}, session_id={self.session_id}"
                if self.session_id is not None
                else f"repo_id={self.repo_id} (all sessions in repo)"
            )
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": proto,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "unpack_db", "version": "0.1.0"},
                    "instructions": (
                        f"Read-only Unpack Postgres MCP scoped to {scope_desc} "
                        f"(budget: {self.max_calls} tool calls)."
                    ),
                },
            }

        if method == "ping":
            return {"jsonrpc": "2.0", "id": req_id, "result": {}}

        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS_SCHEMA}}

        if method == "tools/call":
            tname = str(params.get("name") or "")
            targs = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
            payload, is_err = self.call_tool(tname, targs)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}],
                    "isError": is_err,
                },
            }

        if req_id is None:
            return None
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }


def serve_stdio(server: ReadOnlyUnpackMCP) -> int:
    """Run newline-delimited JSON-RPC 2.0 MCP loop on stdin/stdout."""
    try:
        for raw_line in sys.stdin:
            line = raw_line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(msg, dict):
                continue
            resp = server.handle_jsonrpc(msg)
            if resp is not None:
                sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
                sys.stdout.flush()
    finally:
        server.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Unpack read-only stdio MCP server for analyzer agents")
    parser.add_argument("--readonly", action="store_true", default=True, help="Enforce strictly read-only queries")
    parser.add_argument("--repo-id", type=int, default=None, help="Scoped repository ID (or UNPACK_MCP_REPO_ID)")
    parser.add_argument("--session-id", type=int, default=None, help="Optional scoped session ID")
    parser.add_argument("--max-calls", type=int, default=None, help="Max MCP tool calls allowed per run")
    parser.add_argument("--database-url", default=None, help="Postgres DATABASE_URL override")
    args = parser.parse_args(argv)

    db_url = args.database_url or os.environ.get("DATABASE_URL") or ""
    if not db_url:
        from .config import settings

        db_url = settings.DATABASE_URL
    repo_id_raw = args.repo_id if args.repo_id is not None else os.environ.get("UNPACK_MCP_REPO_ID")
    if not repo_id_raw or not db_url:
        sys.stderr.write("unpack mcp requires DATABASE_URL and --repo-id (or UNPACK_MCP_REPO_ID)\n")
        return 2

    sess_raw = args.session_id if args.session_id is not None else os.environ.get("UNPACK_MCP_SESSION_ID")
    max_calls_raw = args.max_calls if args.max_calls is not None else os.environ.get("UNPACK_MCP_MAX_CALLS", "6")
    server = ReadOnlyUnpackMCP(
        database_url=db_url,
        repo_id=int(repo_id_raw),
        session_id=int(sess_raw) if sess_raw else None,
        max_calls=int(max_calls_raw),
    )
    return serve_stdio(server)


if __name__ == "__main__":
    raise SystemExit(main())
