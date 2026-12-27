"""Removes everything a person or program wrote from a session, for repositories set to `capture: metadata`."""

from __future__ import annotations

import json
from typing import Any

from .schema import EXT

HIDDEN = "[not collected]"
_TURN = ("turn", "started_at", "ended_at", "complete", "first_step", "last_step", "context_pct", "credits", "duration_ms", "stop_reason",
         "copied", "model")
_STEP_EXT = ("turn", "kind", "credits_so_far", "after_rewind")
_RUN = ("kind", "run_id", "iteration", "started_by", "tool", "same_instructions", "right_after", "at_once")
_ACTION_EXT = ("finished", "cancelled", "approved_by")


def _keep(d: dict[str, Any] | None, keys: tuple[str, ...]) -> dict[str, Any]:
    return {k: d[k] for k in keys if d and k in d}


def _ext(d: dict[str, Any], keys: tuple[str, ...]) -> dict[str, Any]:
    return {EXT: _keep((d.get("extensions") or {}).get(EXT), keys)}


def _step(s: dict[str, Any]) -> dict[str, Any]:
    out = _keep(s, ("step_id", "source", "start_time", "end_time", "model")) | {"extensions": _ext(s, _STEP_EXT)}
    if s.get("content"):
        out["content"] = [
            _keep(p, ("type", "action_id")) if p.get("type") == "action" else {"type": "text", "text": HIDDEN} for p in s["content"]
        ]
    if s.get("actions"):
        out["actions"] = [
            _keep(a, ("action_id", "type", "name", "start_time", "end_time", "errored")) | {"arguments": {}, "extensions": _ext(a, _ACTION_EXT)}
            for a in s["actions"]
        ]
    return out


def without_text(atif_text: str) -> str:
    """The same session with only its shape: steps, times, tool names, success and credits. Built from a list of
    what may stay, so a new field in the format is left out until someone adds it here."""
    out: list[dict[str, Any]] = []
    for line in atif_text.rstrip("\n").split("\n"):  # not splitlines(): text may hold other line separators
        r = json.loads(line)
        if r["type"] == "trajectory":
            t = r["trajectory"]
            e = (t.get("extensions") or {}).get(EXT, {})
            head = _keep(t, ("status", "start_time", "end_time", "parent_trajectory_id", "parent_reason", "parent_step_id"))
            head["agent"] = _keep(t.get("agent"), ("name", "model"))
            head["extensions"] = {EXT: _keep(e, ("converter", "credits", "log_found", "went_well", "own_session")) | {
                "capture_mode": "metadata", "guidance_available": "unknown", "turns": [_keep(x, _TURN) for x in e.get("turns", [])],
            } | ({"run": _keep(e["run"], _RUN)} if e.get("run") else {})}
            r = _keep(r, ("type", "trajectory_id")) | {"trajectory": head}
        elif r["type"] == "step":
            r = _keep(r, ("type", "trajectory_id")) | {"step": _step(r["step"])}
        out.append(r)
    return "\n".join(json.dumps(r) for r in out) + "\n"
