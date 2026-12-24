"""Builds small made-up Kiro session logs for tests, in the record shapes the real CLI writes."""

from __future__ import annotations

import json
from typing import Any

from unpack_core.kiro_atif import convert_kiro_session
from unpack_core.timeline import Timeline, build_timeline

ROOT = "/work/shop"
STEERING = {
    "path": ".kiro/steering/rules.md", "kind": "steering", "scope": "workspace", "content_hash": "aaaa", "name": "rules",
    "inclusion": "always", "first_line": 4,
    "text": "# Shop\n- Run tests with `make test`. Never call pytest directly.\n- Never add new dependencies.\n"
            "- Use `money()` for rounding. Never call `round()` directly.\n- Never edit files in `src/generated/`.\n"
            "- Keep functions short and clear.\n",
}
SKILL = {
    "path": ".kiro/skills/add-discount/SKILL.md", "kind": "skill", "scope": "workspace", "content_hash": "bbbb",
    "name": "add-discount", "description": "Steps for adding a new discount type.", "first_line": 5,
    "text": "1. Add the function to `src/pricing.py`.\n2. Register it in `src/registry.py`.\n3. Run `make test`.\n",
}
SNAPSHOT: dict[str, Any] = {"steering": [STEERING], "skills": [SKILL], "repo_docs": [], "mcp_servers": []}


class Log:
    """Each method adds the records the CLI writes for that event. Methods return self."""

    def __init__(self, session_id: str = "sess_test") -> None:
        self.meta: dict[str, Any] = {
            "id": session_id, "title": "t", "agentMode": "vibe", "workspacePaths": [ROOT],
            "createdAt": "2026-12-01T10:00:00.000Z", "modelId": "m-1",
        }
        self.records: list[dict[str, Any]] = []
        self.n = 0
        self.turn_no = 0
        self.spent = 0.0
        self.turn_start = 0.0

    def rec(self, kind: str, /, **payload: Any) -> Log:
        self.n += 1
        ts = f"2026-12-01T10:{self.n // 60:02d}:{self.n % 60:02d}.000Z"
        if self.turn_no and kind != "user":
            payload.setdefault("executionId", f"exec-{self.turn_no}")
        self.records.append({"id": f"r{self.n}", "timestamp": ts, "payload": {"type": kind, **payload}})
        return self

    def model(self, name: str, files: str = "") -> Log:
        """As when a person picks a model: the log notes it with the next message, session.json keeps only the last one."""
        self.meta["modelId"] = name
        return self.rec("agent_note", content=f"<session_context>\nOnly the last <session_context> block is current.\n{files}The current model is {name}.\n</session_context>")

    def user(self, text: str) -> Log:
        self.rec("user", content=text)
        self.turn_no += 1
        self.turn_start = self.spent
        return self.rec("turn_start")

    def mid(self, text: str) -> Log:
        return self.rec("user", content=text, source="steer")

    def steering(self, *paths: str) -> Log:
        return self.rec("steering_inclusion", documents=[f"file://{ROOT}/{p}" for p in paths or (STEERING["path"],)])

    def say(self, text: str) -> Log:
        return self.rec("assistant", content=text, operationType="Say")

    def tool(self, name: str, args: dict[str, Any], out: str = "ok", ok: bool = True, *, finish: bool = True, **extra: Any) -> Log:
        call = f"call_{self.n}"
        self.rec("tool_call", toolCallId=call, toolName=name, args=args, status="pending")
        self.spent += 0.01
        self.rec("session_metadata", key="creditSplit", value={"main": self.spent, "delegated": 0, "auxiliary": 0.001})
        if finish:
            self.rec("tool_result", toolCallId=call, content=out, success=ok, **extra)
        return self

    def sh(self, cmd: str, out: str = "", code: int = 0) -> Log:
        return self.tool("execute_bash", {"command": cmd}, f"Output:\n{out}\n\nExit Code: {code}", code == 0)

    def read(self, path: str) -> Log:
        return self.tool("read_file", {"path": f"{ROOT}/{path}"}, "<file>...</file>")

    def edit(self, path: str, old: str, new: str) -> Log:
        return self.tool("str_replace", {"path": f"{ROOT}/{path}", "oldStr": old, "newStr": new}, "Replaced text")

    def write(self, path: str, text: str) -> Log:
        return self.tool("fs_write", {"path": f"{ROOT}/{path}", "text": text}, "Created")

    def deny(self, name: str, args: dict[str, Any], reason: str | None = None) -> Log:
        call = f"call_{self.n}"
        self.rec("tool_call", toolCallId=call, toolName=name, args=args, status="pending")
        extra = {"rejectionReason": reason} if reason else {}
        self.rec("interaction_resolved", toolCallId=f"run_command_{call}", modelToolUseId=call, outcome="selected",
                 selectedOption="reject", **extra)
        return self.rec("tool_result", toolCallId=call, content="Output:\nThe user rejected this tool call.\n\nExit Code: -1",
                        success=False, status="denied")

    def end(self, reason: str = "end_turn") -> Log:
        self.rec("usage_summary", promptTurnSummaries=[{"unit": "credit", "usage": round(self.spent - self.turn_start, 6)}],
                 elapsedTime=1500)
        return self.rec("turn_end", stopReason=reason)

    @property
    def lines(self) -> list[str]:
        return [json.dumps(r) for r in self.records]

    def atif(self, guidance: dict[str, Any] | None = SNAPSHOT, **kw: Any) -> str:
        return convert_kiro_session(session_meta=self.meta, lines=self.lines, guidance=guidance, **kw)

    def timeline(self, **kw: Any) -> Timeline:
        return build_timeline(self.atif(**kw))
