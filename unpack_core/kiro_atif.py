"""Converts a Kiro CLI V3 session log to ATIF v2.0.

Records are kept in the order Kiro wrote them. Step ids are counted in that order, so converting a
session that is still growing gives every earlier step the same id again.
"""

from __future__ import annotations

import json
import math
import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from .guidance import DEFAULT_AGENTS
from .kiro_transcript import (
    DENIED_STATUSES,
    KiroSessionMeta,
    _apply_tool_result,
    _extract_steering_paths,
    _flatten_text,
    _make_tool_call,
    _normalize_steering_ref,
    _parse_iso_ms,
    _unwrap_record,
    record_dedupe_key,
    sanitize_pg_text,
)
from .schema import ATIF_VERSION, EXT, UNKNOWN

CONVERTER_VERSION = 12  # 12: more secrets are removed, so what was sent before is cleaned too
MAX_TEXT = 200_000  # characters kept per message or tool output; longer ones are marked as cut

# Kiro tool name -> ATIF shared action name. Names from CLI 2.x, 3.x and the desktop app.
_ACTIONS: dict[str, str] = {}
for _kind, _names in {
    "file_read": "read read_file fs_read read_files read_multiple_files read_code read_media",
    "file_write": "write write_file fs_write create_file fs_append str_replace edit edit_file "
    "edit_code apply_patch replace insert multi_edit append_file",
    "file_delete": "delete_file delete remove_file",
    "file_move": "move_file rename_file smart_relocate semantic_rename",
    "shell_command": "shell run_command execute_bash execute_cmd execute_pwsh run_shell_command bash "
    "start_process control_bash_process control_process",
    "file_search": "grep grep_search search_files",
    "file_list": "glob file_search list_directory list_files ls list_dir",
    "web_fetch": "web_fetch webfetch fetch",
    "search": "web_search remote_web_search code code_search",
    "skill_activate": "skill activate_skill use_skill disclose_context load_skill",
    "subagent": "subagent use_subagent invoke_sub_agent invoke_subagent delegate",
}.items():
    _ACTIONS.update(dict.fromkeys(_names.split(), _kind))

_REQUIRED = {
    "file_read": ("path",), "file_write": ("path",), "file_delete": ("path",),
    "file_move": ("source", "destination"), "shell_command": ("command",),
    "file_search": ("query",), "web_fetch": ("url",), "search": ("query",),
    "skill_activate": ("skill_name",),
}
_EXIT_CODE = re.compile(r"\bExit Code: (-?\d+)\s*$", re.IGNORECASE)  # Kiro 3.x ends shell output with this

_QUIET = {
    "turn_start", "session_event", "pending_interaction", "session_start", "agent_note",
    "ContextualHookInvoked", "hook_execution", "checkpoint",
}


def rfc3339(value: Any) -> str:
    """A time as ATIF wants it. Kiro versions also write milliseconds, or leave the time zone out (UTC). Empty if it is no time."""
    text = str(value or "").strip()
    try:
        if re.fullmatch(r"\d{9,16}(\.\d+)?", text):
            number = float(text)
            when = datetime.fromtimestamp(number / 1000 if number > 1e11 else number, UTC)
        else:
            when = datetime.fromisoformat(text)
            if re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?(Z|[+-]\d\d:\d\d)", text):
                return text
    except (ValueError, OverflowError, OSError):
        return ""
    return (when if when.tzinfo else when.replace(tzinfo=UTC)).isoformat().replace("+00:00", "Z")


def _clean(value: Any) -> Any:
    """Values that strict JSON has no place for: broken characters, NaN and Infinity."""
    if isinstance(value, str):
        return sanitize_pg_text(value)
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, list):
        return [_clean(v) for v in value]
    if isinstance(value, dict):
        return {_clean(k): _clean(v) for k, v in value.items()}
    return value


def _count(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _first(args: dict[str, Any], *keys: str) -> str | None:
    for key in keys:
        val = args.get(key)
        if isinstance(val, str) and val:
            return val
    return None


def _canonical(name: str, args: dict[str, Any], exit_code: int | None) -> dict[str, Any] | None:
    kind = _ACTIONS.get(name.lower())
    if kind is None:
        return None
    body: dict[str, Any] = {}
    path = _first(args, "path", "file_path", "filePath", "target_path", "targetFile")
    if kind == "file_read":
        if path is None and isinstance(args.get("operations"), list) and args["operations"]:
            op = args["operations"][0]
            if isinstance(op, dict):
                args = op
                path = _first(op, "path", "file_path")
        start = args.get("start_line", args.get("offset"))
        end = args.get("end_line")
        if end is None and isinstance(args.get("limit"), int) and isinstance(start, int):
            end = start + args["limit"]
        body = {"path": path, "line_start": start, "line_end": end}
        # ATIF counts lines from 1, and Kiro may start at 0.
        body = {k: v if isinstance(v, str) else max(v, 1) for k, v in body.items() if isinstance(v, str) or _count(v)}
    elif kind == "file_write":
        command = str(args.get("command") or name).lower()
        op = "create" if "create" in command else "append" if "append" in command else "edit"
        body = {"path": path, "operation": op}
    elif kind == "file_delete":
        body = {"path": path}
    elif kind == "file_move":
        body = {
            "source": _first(args, "source", "sourcePath", "source_path", "path"),
            "destination": _first(args, "destination", "destinationPath", "destination_path"),
        }
    elif kind == "shell_command":
        body = {
            "command": _first(args, "command", "cmd"),
            "cwd": _first(args, "cwd", "working_dir", "workingDir"),
            "exit_code": exit_code,
        }
    elif kind == "file_search":
        body = {"query": _first(args, "pattern", "query", "regex"), "directory": path}
    elif kind == "file_list":
        body = {"glob_pattern": _first(args, "pattern", "query"), "directory": path}
    elif kind == "web_fetch":
        body = {"url": _first(args, "url")}
    elif kind == "search":
        body = {"query": _first(args, "query", "pattern", "symbol_name")}
    elif kind == "skill_activate":
        body = {"skill_name": _first(args, "name", "skill", "skill_name", "skillName")}
    elif kind == "subagent":
        return None  # linked through its own trajectory instead
    body = {k: v for k, v in body.items() if v is not None}
    if kind in ("file_search", "file_list"):
        body.setdefault("directory", ".")
    # A shared action with no subject says nothing, and the ATIF validator rejects it.
    if not all(body.get(k) for k in _REQUIRED.get(kind, ())):
        return None
    return {"type": kind, kind: body}


_MODEL_NOTE = re.compile(r"(?m)^The current model is (.{1,200}?)\.?\s*$")


def _cut(text: str) -> tuple[str, dict[str, Any] | None]:
    if len(text) <= MAX_TEXT:
        return text, None
    half = MAX_TEXT // 2
    info = {"original_bytes": len(text.encode("utf-8", "replace")), "strategy": "head_tail"}
    return f"{text[:half]}\n[... cut by Unpack ...]\n{text[-half:]}", {"truncation": info}


def _text_part(text: str) -> dict[str, Any]:
    kept, mark = _cut(text)
    part: dict[str, Any] = {"type": "text", "text": kept}
    if mark:
        part["modified_fields"] = {"text": mark}
    return part


@dataclass
class _Trajectory:
    """Builds one trajectory (the session itself, or one subagent)."""

    trajectory_id: str
    steps: list[dict[str, Any]] = field(default_factory=list)
    turns: list[dict[str, Any]] = field(default_factory=list)
    unknown: Counter[str] = field(default_factory=Counter)
    malformed: int = 0
    children: dict[str, dict[str, Any]] = field(default_factory=dict)
    workflows: dict[str, str] = field(default_factory=dict)  # started from here: id -> name
    _compaction: dict[str, Any] = field(default_factory=dict)
    credits: dict[str, float] = field(default_factory=dict)
    model: str = ""  # the one in use now, as far as the log says it
    _calls: dict[str, tuple[Any, dict[str, Any]]] = field(default_factory=dict)
    _exec_turn: dict[str, dict[str, Any]] = field(default_factory=dict)
    _asked: Counter[str] = field(default_factory=Counter)

    def turn(self) -> dict[str, Any]:
        if not self.turns:
            self.new_turn("")
        return self.turns[-1]

    def new_turn(self, ts: str) -> dict[str, Any]:
        self.turns.append({
            "turn": len(self.turns) + 1, "started_at": ts or None, "complete": False,
            "first_step": len(self.steps) + 1,
        } | ({"model": self.model} if self.model else {}))
        return self.turns[-1]

    def step(self, source: str, ts: str, rec_id: str, **body: Any) -> dict[str, Any]:
        ext = {"turn": self.turn()["turn"], **body.pop("ext", {})}
        step: dict[str, Any] = {"step_id": len(self.steps) + 1, "source": source}
        if ts:
            step["start_time"] = ts
        if rec_id:
            step["event_ids"] = [rec_id]
        step.update(body)
        step["extensions"] = {EXT: ext}
        self.steps.append(step)
        self.turn()["last_step"] = step["step_id"]
        return step

    def deny(self, tc_id: str, reason: str, by: str = "user") -> None:
        entry = self._calls.get(tc_id)
        if entry:
            action = entry[1]
            action["approval"] = {"decision": "rejected", "authority": by, "reason": reason[:2000]}
            action["errored"] = True

    def add(self, rec_type: str, ts: str, rec_id: str, p: dict[str, Any]) -> None:
        exec_id = str(p.get("executionId") or "")
        if rec_type == "user":
            self._user(ts, rec_id, p)
            return
        if exec_id and exec_id not in self._exec_turn and exec_id not in self.children:  # a subagent asks for leave under its own id
            # The prompt comes first and has no execution id: it belongs to the turn it opened.
            cur = self.turns[-1] if self.turns else None
            if cur is None or cur["complete"] or cur.get("execution_id"):
                cur = self.new_turn(ts)
            cur["execution_id"] = exec_id
            self._exec_turn[exec_id] = cur
        if rec_type == "assistant":
            self._assistant(ts, rec_id, p)
        elif rec_type == "tool_call":
            self._tool_call(ts, rec_id, p)
        elif rec_type == "tool_result":
            self._tool_result(ts, p)
        elif rec_type == "steering_inclusion":
            self._loaded(ts, rec_id, _extract_steering_paths(p), str(p.get("inclusionMode") or ""))
        elif rec_type == "session_start":
            self._loaded(ts, rec_id, _extract_steering_paths(p), "session_start")
        elif rec_type == "pending_interaction":
            self._asked[str(p.get("toolCallId") or "")] += 1
        elif rec_type == "interaction_resolved":
            self._resolved(p)
        elif rec_type in ("sub_agent_start", "sub_agent_complete"):
            self._subagent(rec_type, ts, rec_id, p)
        elif rec_type == "tombstone" and str(p.get("kind")) in ("summarization", "compaction"):
            # The summary itself follows as an assistant record; keep its size and reason for it.
            meta = p.get("metadata") if isinstance(p.get("metadata"), dict) else {}
            info = meta.get("compaction") if isinstance(meta.get("compaction"), dict) else {}
            self._compaction = {"trigger": "manual" if info.get("trigger") == "manual" else "limit"}
            if _count(info.get("tokensBefore")):
                self._compaction["tokens_before"] = info["tokensBefore"]
        elif rec_type == "tombstone":
            self.step("system", ts, rec_id, ext={
                "kind": "rollback",
                "reason": str(p.get("kind") or UNKNOWN),
                "back_to_event": p.get("effectiveFromMessageId"),
            })
        elif rec_type == "session_metadata":
            self._metadata(ts, rec_id, p)
        elif rec_type == "usage_summary":
            self._usage(p)
        elif rec_type == "agent_note":
            self._context_note(p)
        elif rec_type == "turn_end":
            t = self.turn()
            t["complete"] = True
            t["ended_at"] = ts or None
            t["stop_reason"] = str(p.get("stopReason") or p.get("stop_reason") or "end_turn")
            if t.get("duration_ms") is None and t.get("started_at"):
                t["duration_ms"] = _parse_iso_ms(t["started_at"], ts)
        elif rec_type not in _QUIET:
            self.unknown[rec_type or "no_type"] += 1

    def _context_note(self, p: dict[str, Any]) -> None:
        """Kiro tells the agent which model it is with the first message, and again with the first one after a switch."""
        text = _flatten_text(p.get("content"))
        said = _MODEL_NOTE.findall(text) if text.startswith("<session_context>") else []
        if not said:
            return
        self.model = "auto" if said[-1].startswith("Auto (") else said[-1]  # attached files come before it
        if self.turns and not self.turns[-1]["complete"] and not self.turns[-1].get("execution_id"):
            self.turns[-1]["model"] = self.model  # its message was written first

    def _user(self, ts: str, rec_id: str, p: dict[str, Any]) -> None:
        text = _flatten_text(p.get("content")).strip()
        if p.get("steeringClearedIds") or not text:
            return
        mid = str(p.get("source") or "").lower() == "steer"
        synthetic = p.get("syntheticUserMessageReason")
        kiro = (p.get("_meta") or {}).get("kiro") if isinstance(p.get("_meta"), dict) else None
        notice = kiro.get("notification") if isinstance(kiro, dict) else None
        if text.startswith("[JOB NOTIFICATION]") and any(info.get("own_session") and info.get("end_time") and sub_id in text for sub_id, info in self.children.items()):
            return  # tells the agent what the job's own record has said already
        if isinstance(notice, dict):  # Kiro telling the agent how a workflow goes, in the place of a person's message
            self._workflow_news(ts, rec_id, text, notice)
            return
        if isinstance(kiro, dict) and kiro.get("syntheticUserMessageReason"):
            synthetic = kiro["syntheticUserMessageReason"]
        open_turn = bool(self.turns) and not self.turns[-1]["complete"]
        if synthetic:
            self.step("system", ts, rec_id, content=[_text_part(text)],
                      ext={"kind": "added_context", "reason": str(synthetic)})
            return
        if not (mid and open_turn) and not (open_turn and not self.turns[-1].get("execution_id")):
            self.new_turn(ts)
        self.step("user", ts, rec_id, content=[_text_part(text)],
                  ext={"kind": "mid_turn_message" if mid else "prompt"})

    def _workflow_news(self, ts: str, rec_id: str, text: str, notice: dict[str, Any]) -> None:
        try:
            news = json.loads(text)
        except ValueError:
            news = None
        step = notice.get("nodeName")
        if isinstance(news, dict):
            what = str(notice.get("eventType") or "").replace("_", " ")
            step = news.get("nodeId")
            if news.get("workflowId") and what == "run start":
                self.workflows[str(news["workflowId"])] = str(news.get("workflowName") or "")
            text = f"{step or 'Workflow'}: {news.get('status') or what}"
            if news.get("capturedOutput"):
                text += f"\n{_flatten_text(news['capturedOutput'])}"
        elif step:
            text = f"{step}: {text}"
        self.step("system", ts, rec_id, content=[_text_part(text)], ext={"kind": "workflow_news"})

    def _assistant(self, ts: str, rec_id: str, p: dict[str, Any]) -> None:
        op = str(p.get("operationType") or "Say")
        text = _flatten_text(p.get("content")).strip()
        if not text:
            return
        if op == "Reasoning":
            if text != "...":  # Kiro writes "..." when it did not keep the thinking text
                kept, _ = _cut(text)
                self.step("agent", ts, rec_id, content=[{"type": "reasoning", "reasoning": {"text": kept}}])
        elif op == "Summary":
            self.step("system", ts, rec_id, compaction={"summary": _cut(text)[0], **self._compaction},
                      ext={"kind": "compaction"})
        else:
            self.step("agent", ts, rec_id, content=[_text_part(text)])

    def _tool_call(self, ts: str, rec_id: str, p: dict[str, Any]) -> None:
        tc = _make_tool_call(p, ts)
        action_id = call_id = tc.tool_call_id or f"call-{len(self.steps) + 1}"
        if (before := self._calls.get(call_id)) is not None:  # the format wants every id once
            if not before[1]["extensions"][EXT]["finished"] and (before[0].tool_name, before[0].arguments) == (tc.tool_name, tc.arguments):
                return  # the same call, written twice
            action_id = f"{call_id}~{len(self.steps) + 1}"
        action: dict[str, Any] = {
            "action_id": action_id, "type": "tool", "name": tc.tool_name or "unknown",
            "arguments": tc.arguments,
        }
        if ts:
            action["start_time"] = ts
        ext: dict[str, Any] = {"finished": False}
        canonical = _canonical(tc.tool_name, tc.arguments, None)
        # Kiro 3.x reaches MCP tools and skills through general tools whose argument names the target.
        target = str(tc.arguments.get("tool_id") or tc.arguments.get("id") or "").split("::")
        if tc.tool_name == "tool_call" and len(target) == 3 and target[0] == "tool":
            ext |= {"mcp_server": target[1], "mcp_tool": target[2]}
            action["name"] = target[2]
        elif tc.tool_name == "load_resource" and len(target) >= 2 and target[0] in ("skill", "steering"):
            ext["loads"] = target[0]  # steering with a description is offered and loaded in the same way as a skill
            canonical = {"type": "skill_activate", "skill_activate": {"skill_name": target[1]}}
        if canonical:
            action["canonical"] = canonical
        if tc.is_mcp:
            ext |= {"mcp_server": tc.mcp_server, "mcp_tool": tc.mcp_tool}
        action["extensions"] = {EXT: ext}
        self.step("agent", ts, rec_id, content=[{"type": "action", "action_id": action_id}],
                  actions=[action])
        self._calls[call_id] = (tc, action)

    def _tool_result(self, ts: str, p: dict[str, Any]) -> None:
        entry = self._calls.get(str(p.get("toolCallId") or p.get("tool_call_id") or ""))
        if entry is None:
            self.unknown["tool_result_without_call"] += 1
            return
        tc, action = entry
        if action["extensions"][EXT].get("cancelled"):
            return
        _apply_tool_result(tc, p)
        output = _flatten_text(p.get("content") if "content" in p else p.get("output"))
        action["output"] = [_text_part(output)] if output else []
        action["errored"] = tc.is_error
        action["extensions"][EXT]["finished"] = True
        kiro = (p.get("_meta") or {}).get("kiro") if isinstance(p.get("_meta"), dict) else None
        shown = kiro.get("disclosedContext") if isinstance(kiro, dict) else None
        if isinstance(shown, dict) and str(shown.get("uri") or "").startswith("file://") and not tc.is_error:
            action["extensions"][EXT]["loaded_path"] = _normalize_steering_ref(shown["uri"])
        if ts:
            action["end_time"] = ts
        if tc.exit_code is None and (m := _EXIT_CODE.search(output[-200:])):
            tc.exit_code = int(m[1])
            action["errored"] = tc.is_error or tc.exit_code != 0
        if tc.exit_code is not None and abs(tc.exit_code) < 2**31 and action.get("canonical", {}).get("type") == "shell_command":
            action["canonical"]["shell_command"]["exit_code"] = tc.exit_code
        if tc.denied and "approval" not in action:
            self.deny(tc.tool_call_id, output or "Denied by user")

    def _resolved(self, p: dict[str, Any]) -> None:
        decision = str(p.get("selectedOption") or p.get("decision") or p.get("outcome") or "").lower()
        tc_id = str(p.get("modelToolUseId") or p.get("toolCallId") or p.get("tool_call_id") or "")
        if decision in ("cancelled", "canceled") and tc_id in self._calls:
            self._calls[tc_id][1]["extensions"][EXT]["cancelled"] = True  # never ran; not a "no"
        elif decision in DENIED_STATUSES or decision == "deny" or "reject" in decision:
            reason = str(p.get("rejectionReason") or p.get("reason") or p.get("message") or "")
            # Kiro words every denial as the user's, also when its own settings decided.
            auto = re.search(r"(?i)non-interactive|\bpolicy\b|not allow", reason)
            self.deny(tc_id, reason or "Denied by user", "policy" if auto else "user")
        elif tc_id in self._calls and "accept" in decision:
            # Kiro records its own automatic approvals the same way as a person's, so who approved
            # is not known here.
            self._calls[tc_id][1]["extensions"][EXT]["approved_by"] = UNKNOWN

    def _loaded(self, ts: str, rec_id: str, paths: list[str], mode: str) -> None:
        if paths:
            self.step("system", ts, rec_id,
                      ext={"kind": "guidance_loaded", "paths": paths, "mode": mode or UNKNOWN})

    def _subagent(self, rec_type: str, ts: str, rec_id: str, p: dict[str, Any]) -> None:
        sub_id = str(p.get("subSessionId") or p.get("sub_session_id") or p.get("id") or "")
        if not sub_id or sub_id == self.trajectory_id:
            self.unknown["subagent_without_id"] += 1
            return
        info = self.children.setdefault(sub_id, {"parent_step_id": max(1, len(self.steps))})
        info["name"] = str(p.get("subAgentName") or p.get("agentName") or info.get("name") or UNKNOWN)
        if rec_type == "sub_agent_start":
            info["start_time"] = ts
            info["task"] = _flatten_text(p.get("prompt")).strip()[:4000]
            self.step("system", ts, rec_id,
                      ext={"kind": "subagent_started", "subagent": sub_id, "name": info["name"]})
            return
        info["end_time"] = ts
        text = _flatten_text(p.get("response") or p.get("content") or p.get("output")).strip()
        info["result"] = text[:4000]
        if p.get("status"):
            info["went_well"] = str(p["status"]) in ("success", "completed")
        self.step("system", ts, rec_id, content=[_text_part(text)] if text else [],
                  ext={"kind": "subagent_finished", "subagent": sub_id, "name": info["name"]})

    def _job(self, ts: str, rec_id: str, job: dict[str, Any]) -> None:
        """Kiro can let a subagent work in the background. It then gets a session of its own, and here only its start and end are noted."""
        details = job.get("details") if isinstance(job.get("details"), dict) else {}
        sub_id = str(job.get("jobId") or "")
        if not sub_id or (details.get("kind") != "subagent" and sub_id not in self.children):
            return
        if job.get("event") == "started":
            call = self._calls.get(str(job.get("cardToolCallId") or "").removeprefix("invoke_subagent_"))
            self._subagent("sub_agent_start", ts, rec_id, {
                "subSessionId": sub_id, "subAgentName": details.get("agentName"), "prompt": call[0].arguments.get("prompt") if call else job.get("description")})
            self.children[sub_id]["own_session"] = True
        elif job.get("event") == "ended":
            self._subagent("sub_agent_complete", ts, rec_id, {"subSessionId": sub_id, "response": job.get("result") or job.get("error"), "status": job.get("status")})

    def _metadata(self, ts: str, rec_id: str, p: dict[str, Any]) -> None:
        key = str(p.get("key") or "")
        val = p.get("value")
        if key == "contextUsage":
            pct = val.get("usagePercentage") if isinstance(val, dict) else val
            if isinstance(pct, int | float):
                t = self.turn()
                t["context_pct"] = max(round(float(pct), 2), t.get("context_pct") or 0.0)
        elif key == "job" and isinstance(val, dict):
            self._job(ts, rec_id, val)
        elif key == "creditSplit" and isinstance(val, dict):
            # A running total for the whole session, written after every AI step.
            nums = {k: float(v) for k, v in val.items() if isinstance(v, int | float)}
            self.credits = nums
            if self.steps:
                so_far = round(nums.get("main", 0.0) + nums.get("delegated", 0.0), 6)
                self.steps[-1]["extensions"][EXT]["credits_so_far"] = so_far
        elif key == "displayError" or "displayError" in p:
            err = val if key == "displayError" else p.get("displayError")
            is_map = isinstance(err, dict)
            code = str((err.get("errorType") or err.get("type")) if is_map else "api_error")
            message = str(err.get("message") or err) if is_map else str(err)
            self.step("system", ts, rec_id, error={"code": code, "message": message[:2000]},
                      ext={"kind": "error_shown"})

    def _usage(self, p: dict[str, Any]) -> None:
        t = self.turn()
        used = p.get("credits")
        if not isinstance(used, int | float):
            parts = [
                float(i["usage"]) for i in p.get("promptTurnSummaries") or []
                if isinstance(i, dict) and isinstance(i.get("usage"), int | float)
                and "credit" in str(i.get("unit") or i.get("unitPlural") or "credit").lower()
            ]
            used = sum(parts) if parts else None
        if used is not None:
            t["credits"] = round((t.get("credits") or 0.0) + float(used), 6)
        ms = p.get("elapsedTimeMs", p.get("durationMs"))
        if ms is None and isinstance(p.get("elapsedTime"), int | float):
            raw = p["elapsedTime"]
            ms = raw * 1000 if isinstance(raw, float) and raw < 1000 else raw
        if isinstance(ms, int | float):
            t["duration_ms"] = int(ms)
        for src, dst in (("inputTokens", "input_tokens"), ("outputTokens", "output_tokens")):
            if isinstance(p.get(src), int):
                t[dst] = p[src]


def _read(lines: Iterable[str], traj: _Trajectory) -> _Trajectory:
    seen: set[str] = set()
    for line in lines:
        if not line.strip():
            continue
        try:
            raw = _clean(json.loads(line))
        except ValueError:
            traj.malformed += 1
            continue
        if not isinstance(raw, dict):
            traj.malformed += 1
            continue
        key = record_dedupe_key(raw, line)
        if key in seen:
            continue
        seen.add(key)
        rec_type, ts, payload = _unwrap_record(raw)
        ts = rfc3339(ts)
        if "executionId" not in payload and raw.get("executionId"):
            payload = {**payload, "executionId": raw["executionId"]}
        traj.add(rec_type, ts, str(raw.get("id") or ""), payload)
    return traj


def _mark_copied(traj: _Trajectory, created_at: str) -> None:
    """A rewind copies the earlier turns into a new session. Keep them for context, count them once."""
    for t in traj.turns:
        if (t.get("started_at") or created_at) < created_at:
            t["copied"] = True
    fresh = next((t for t in traj.turns if not t.get("copied")), None)
    if fresh and any(t.get("copied") for t in traj.turns):
        for s in traj.steps:
            if s["step_id"] >= fresh["first_step"] and s["source"] == "user":
                s["extensions"][EXT]["after_rewind"] = True
                break
    # The running total also covers the copied turns.
    traj.credits = {}


def first_message(lines: Iterable[str]) -> str:
    """The first thing said to the agent, by whoever started it."""
    for line in lines:
        try:
            kind, _, p = _unwrap_record(json.loads(line))
        except (ValueError, AttributeError):
            continue
        if kind == "user" and (text := _flatten_text(p.get("content")).strip()):
            return text
    return ""


def _run(meta: dict[str, Any], lines: list[str], main: _Trajectory, worktree: str, origin: dict[str, Any]) -> dict[str, Any]:
    """Who started the session, and which workflow and worktree it is part of. Empty for a plain session of a person.

    `kind`: "workflow_step" (one step of a workflow), "subagent" (started by another agent), "automated" (Kiro ran without a
    window to answer in, as scripts do) or "person", which only means that Kiro noted nothing else. `origin` is what the machine shows
    besides (see cli/kiro/origins.py)."""
    kiro = (meta.get("_meta") or {}).get("kiro") if isinstance(meta.get("_meta"), dict) else None
    kiro = kiro if isinstance(kiro, dict) else {}
    server = kiro.get("serverSession") if isinstance(kiro.get("serverSession"), dict) else {}
    flow = next((w for w in (kiro.get("workflow"), meta.get("workflow")) if isinstance(w, dict) and w.get("workflowId")), None)
    out: dict[str, Any] = {"kind": "person"}
    if flow or server.get("role") == "workflow-step":
        flow = flow or {}
        out = {"kind": "workflow_step", "run_id": flow.get("workflowId"), "workflow": flow.get("workflowName"), "step": flow.get("nodeId"),
               "iteration": flow.get("iteration") if isinstance(flow.get("iteration"), int) else None}
    elif server.get("role") == "subagent" or meta.get("createdReason") == "subagent":
        out = {"kind": "subagent", "step": server.get("agentId")}
    elif kiro.get("nonInteractive") is True or origin.get("tool_run"):
        out = {"kind": "automated"}
    if out["kind"] in ("workflow_step", "subagent"):
        out["started_by"] = server.get("ownerSessionId") or meta.get("parentSessionId") or meta.get("rootConversationId")
        out["original_request"] = _original_request(lines)
    out |= {k: origin.get(k) for k in ("tool", "same_instructions", "right_after", "at_once")}
    if worktree:
        out["worktree"] = worktree
    if main.workflows:
        out["started"] = [{"run_id": k, "workflow": v} for k, v in main.workflows.items()][:50]
    out = {k: v[:4000] if isinstance(v, str) else v for k, v in out.items() if v not in (None, "")}
    return {} if out == {"kind": "person"} else out


def _original_request(lines: list[str]) -> str:
    """What the person asked for at the very start. Kiro gives it to every step."""
    for line in lines[:50]:
        if "contextItems" not in line:
            continue
        try:
            items = json.loads(line)["payload"]["contextItems"]
            for i in items:
                if i.get("name") == "Original user request":
                    said = re.findall(r"<message index=\"\d+\">\s*(.*?)\s*</message>", str(i.get("content")), re.DOTALL)
                    return "\n".join(said)
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
    return ""


def _agents(last: str, guidance: dict[str, Any] | None) -> dict[str, Any]:
    """Which agents ran the session, as far as seen: Kiro notes only the one chosen last. `agents_known`: what they were given is known too."""
    names = [str(n) for n in (guidance or {}).get("agents_seen") or ([last] if last else [])]
    files = (guidance or {}).get("agents") or {}
    return {"agents": names, "agents_known": not (guidance or {}).get("agents_unsure") and all(n in files or n in DEFAULT_AGENTS for n in names)}


def convert_kiro_session(
    *,
    session_meta: dict[str, Any] | None,
    lines: list[str],
    sub_executions: dict[str, list[str]] | None = None,
    guidance: dict[str, Any] | None = None,
    repo: dict[str, Any] | None = None,
    capture_mode: str = "full",
) -> str:
    """Return the session as ATIF v2.0 NDJSON text.

    `guidance` is a workspace snapshot (see snapshot.py): which steering files and skills existed.
    `repo` may hold remote_url, branch and commit. Both are optional; without them those facts are
    recorded as unknown. Its `places` is set when the session had to do with more than the folder that was opened:
    {root, home, agent_repo, repos: [{root, name}]}, see timeline.py.
    """
    session_meta, guidance, repo = _clean(session_meta), _clean(guidance), _clean(repo)
    meta = KiroSessionMeta.from_dict(session_meta)
    meta.created_at, meta.last_modified_at = rfc3339(meta.created_at), rfc3339(meta.last_modified_at)
    root_id = meta.session_id or "session"
    main = _read(lines, _Trajectory(root_id))
    subs = sub_executions or {}
    raw_meta = session_meta or {}
    parent = "" if raw_meta.get("createdReason") == "subagent" else str(raw_meta.get("parentSessionId") or "")  # only a rewind copies turns
    if parent and meta.created_at:
        _mark_copied(main, meta.created_at)
    shown = raw_meta.get("contextSnapshotModelDisplay")
    if isinstance(shown, dict) and shown.get("modelId"):  # the log may have its display name
        for t in main.turns:
            if t.get("model") == shown.get("display"):
                t["model"] = str(shown["modelId"])
    guidance_ext: Any = UNKNOWN
    agent: dict[str, Any] = {"name": "kiro-cli"}
    # session.json has only the model that was chosen last, perhaps after the last message.
    if model := next((t["model"] for t in reversed(main.turns) if t.get("model")), meta.model_id):
        agent["model"] = {"name": model}
        of = {t["turn"]: t.get("model") for t in main.turns}
        for s in main.steps:  # in this format, a step without a model used the one above
            if s["source"] == "agent" and (its := of.get(s["extensions"][EXT]["turn"])) and its != model:
                s["model"] = {"name": its}
    if guidance is not None:
        agent["skills"] = [
            {"name": s["name"], "version": s["content_hash"]} | ({"description": s["description"]} if s.get("description") else {})
            for s in guidance.get("skills", []) if s.get("name") and s.get("loads") != "never"
        ]
        agent["mcp_servers"] = [{"name": m["name"]} for m in guidance.get("mcp_servers", []) if m.get("name")]
        keep = ("path", "kind", "scope", "content_hash", "inclusion", "name", "description", "patterns", "loads", "problem", "problem_detail", "given_by", "repo", "not_opened", "everywhere")
        guidance_ext = [
            {k: g[k] for k in keep if k in g}
            for kind in ("steering", "skills", "repo_docs") for g in guidance.get(kind, [])
        ]
    vcs = {"system": "git"} | {
        dst: (repo or {})[src]
        for src, dst in (("remote_url", "repo_uri"), ("branch", "branch"), ("commit", "commit"))
        if (repo or {}).get(src)
    }
    env: dict[str, Any] = {"name": "laptop", "vcs": vcs}
    if meta.workspace_paths:
        env["cwd"] = meta.workspace_paths[0]

    out: list[dict[str, Any]] = [
        {"type": "meta", "meta": {"schema_version": ATIF_VERSION, "document_type": "trajectories"}}
    ]

    def _emit(traj: _Trajectory, head: dict[str, Any]) -> None:
        out.append({"type": "trajectory", "trajectory_id": traj.trajectory_id, "trajectory": head})
        out.extend(
            {"type": "step", "trajectory_id": traj.trajectory_id, "step": s} for s in traj.steps
        )

    def _times(head: dict[str, Any], start: str | None, end: str | None) -> dict[str, Any]:
        return head | {k: v for k, v in (("start_time", start), ("end_time", end)) if v}

    kids = {i: _read(subs.get(i, []), _Trajectory(i)) for i in main.children}
    if main.credits and (own := [sum(k.credits.values()) for i, k in kids.items() if main.children[i].get("own_session") and k.credits]):
        main.credits["subagents"] = sum(own)  # Kiro counts them only in their own sessions

    done = bool(main.turns) and main.turns[-1]["complete"]
    last = (main.turns[-1].get("ended_at") if main.turns else None) or meta.last_modified_at
    head = {
        "status": "completed" if done else "running",
        "agent": agent,
        "environments": [env],
        "extensions": {EXT: {
            "converter": f"kiro/{CONVERTER_VERSION}",
            "capture_mode": capture_mode,
            "agent_mode": meta.agent_mode or UNKNOWN,
            **_agents(meta.agent_mode, guidance),
            "forked_from": parent or None,
            **({"run": run} if (run := _run(raw_meta, lines, main, str((repo or {}).get("worktree") or ""), (repo or {}).get("origin") or {})) else {}),
            **({"places": repo["places"]} if repo and repo.get("places") else {}),
            "guidance_available": guidance_ext,
            "turns": main.turns,
            "credits": {k: round(v, 6) for k, v in main.credits.items()} or UNKNOWN,
            "unknown_records": dict(main.unknown),
            "malformed_lines": main.malformed,
        }},
    }
    if meta.title:
        head["title"] = meta.title
    _emit(main, _times(head, meta.created_at, last))
    for sub_id, info in main.children.items():
        sub = kids[sub_id]
        _emit(sub, _times({
            "parent_trajectory_id": root_id,
            "parent_reason": "subagent",
            "parent_step_id": info["parent_step_id"],
            "status": "completed" if info.get("end_time") else "running",
            "agent": {"name": info["name"]},
            "extensions": {EXT: {"log_found": sub_id in subs, "turns": sub.turns,
                                 **{k: info[k] for k in ("task", "result", "went_well", "own_session") if info.get(k) not in (None, "")},
                                 **({"credits": {k: round(v, 6) for k, v in sub.credits.items()}} if sub.credits else {})}},
        }, info.get("start_time"), info.get("end_time")))
    return "\n".join(json.dumps(r, ensure_ascii=False) for r in out) + "\n"
