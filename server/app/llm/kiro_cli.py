"""Kiro CLI headless LLM backend (reuses the developer's existing `kiro-cli login` subscription).

Invokes:
    kiro-cli chat --v3 --no-interactive --output-format stream-json --trust-tools= --effort low

Safety & anti-recursion guarantees:
- Always runs inside an empty scratch folder (`~/.local/state/unpack/eval-stage/`), which the
  passive watcher (`cli/kiro/sessions.py`) unconditionally skips.
- Passes `--trust-tools=` so Kiro cannot read/write files or run shell commands during evaluation.
- Deletes the temporary evaluator session (`kiro-cli chat --delete-session <sessionId>`) after
  reading the response so it never clutters the user's Kiro session history.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from ..config import settings
from .client import LLMBackendError, LLMQuotaError, RawLLMResponse

log = logging.getLogger("unpack.llm.kiro_cli")

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def resolve_kiro_binary(override: str | None = None) -> str | None:
    """Locate the `kiro-cli` binary from explicit config, PATH, or `~/.local/bin/kiro-cli`."""
    candidates = [
        override or settings.HARNESS_BIN,
        shutil.which("kiro-cli"),
        str(Path.home() / ".local" / "bin" / "kiro-cli"),
    ]
    for cand in candidates:
        if not cand:
            continue
        p = Path(cand).expanduser()
        if p.is_file() and os.access(p, os.X_OK):
            return str(p)
        resolved = shutil.which(cand)
        if resolved:
            return resolved
    return None


def get_eval_stage_dir(override: Path | None = None) -> Path:
    """Empty scratch directory inside UNPACK_STATE_DIR so the watcher ignores evaluator runs."""
    if override is not None:
        stage = override.expanduser()
    else:
        state_root = Path(os.environ.get("UNPACK_STATE_DIR") or (Path.home() / ".local" / "state" / "unpack")).expanduser()
        stage = state_root / "eval-stage"
    stage.mkdir(parents=True, exist_ok=True)
    return stage


def _strip_ansi(text: str) -> str:
    return _ANSI_RE.sub("", text or "")


def _extract_text_from_event(event: dict[str, Any]) -> str:
    """Extract assistant text from a Kiro V3 `--output-format stream-json` ACP event."""
    ev_type = str(event.get("type") or event.get("event") or "").lower()
    data = event.get("data") if isinstance(event.get("data"), dict) else event

    # Skip tool/thought/metadata events
    if ev_type in ("reasoning", "thinking", "thought", "tool_call", "tool_result", "usage", "usage_summary", "metadata"):
        return ""

    # ACP update envelope in either `event["data"]["update"]` (kiro-cli 3.10.3) or `event["params"]["update"]`
    upd = None
    if isinstance(data.get("update"), dict):
        upd = data["update"]
    else:
        params = event.get("params") if isinstance(event.get("params"), dict) else None
        if params and isinstance(params.get("update"), dict):
            upd = params["update"]
    if upd is not None:
        su = str(upd.get("sessionUpdate") or "").lower()
        if "message" in su and "thought" not in su:
            content = upd.get("content")
            if isinstance(content, dict) and isinstance(content.get("text"), str):
                return content["text"]
            if isinstance(content, str):
                return content

    # Common direct stream-json shapes
    if ev_type in ("assistant", "assistant_message", "message", "text", "text_delta", "agent_message_chunk", "content", "result"):
        for key in ("delta", "text", "content", "message"):
            val = data.get(key)
            if isinstance(val, str):
                return val
            if isinstance(val, dict) and isinstance(val.get("text"), str):
                return val["text"]
            if isinstance(val, list):
                parts = [
                    b.get("text", "")
                    for b in val
                    if isinstance(b, dict) and isinstance(b.get("text"), str)
                ]
                if parts:
                    return "".join(parts)
    return ""


@dataclass
class StreamJsonResult:
    text: str
    session_id: str | None = None
    run_error: dict[str, Any] | None = None
    credits_used: float | None = None
    mcp_tool_calls: int = 0


def _extract_credits_from_event(obj: dict[str, Any]) -> float | None:
    """Extract numeric credits from Kiro V3 `metadata.meteringUsage` or `usage_summary` events."""
    data = obj.get("data") if isinstance(obj.get("data"), dict) else obj
    metering = data.get("meteringUsage") or data.get("metering_usage")
    if isinstance(metering, list):
        total = 0.0
        found = False
        for item in metering:
            if not isinstance(item, dict):
                continue
            unit = str(item.get("unit") or "").lower()
            val = item.get("value")
            if isinstance(val, (int, float)) and (not unit or "credit" in unit):
                total += float(val)
                found = True
        if found:
            return total
    val = data.get("credits")
    if isinstance(val, (int, float)):
        return float(val)
    return None


def parse_stream_json_events(stdout: str) -> StreamJsonResult:
    """Parse Kiro CLI `--output-format stream-json` stdout including metering credits & tool calls."""
    cleaned = _strip_ansi(stdout).strip()
    if not cleaned:
        return StreamJsonResult(text="")

    # Fast path: single plain JSON response (e.g. a non-stream JSON payload)
    if cleaned.startswith("{") and "\n" not in cleaned:
        try:
            obj = json.loads(cleaned)
            if isinstance(obj, dict) and obj.get("type") == "runError":
                err_data = obj.get("data") if isinstance(obj.get("data"), dict) else {"message": cleaned}
                return StreamJsonResult(text="", session_id=err_data.get("sessionId"), run_error=err_data)
            if isinstance(obj, dict) and "type" not in obj and "params" not in obj:
                return StreamJsonResult(text=cleaned)
        except json.JSONDecodeError:
            pass

    session_id: str | None = None
    run_error: dict[str, Any] | None = None
    final_text: str | None = None
    chunks: list[str] = []
    parsed_any_event = False
    credits_total = 0.0
    saw_credits = False
    seen_tool_call_ids: set[str] = set()
    unnamed_tool_calls = 0

    for line in cleaned.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue
        parsed_any_event = True

        # Track sessionId for post-run cleanup
        for candidate in (
            obj.get("sessionId"),
            obj.get("session_id"),
            (obj.get("data") or {}).get("sessionId") if isinstance(obj.get("data"), dict) else None,
            (obj.get("params") or {}).get("sessionId") if isinstance(obj.get("params"), dict) else None,
        ):
            if isinstance(candidate, str) and candidate:
                session_id = candidate

        cr = _extract_credits_from_event(obj)
        if cr is not None:
            credits_total += cr
            saw_credits = True

        # Count MCP / tool calls executed during headless session
        ev_type = str(obj.get("type") or obj.get("event") or "").lower()
        data = obj.get("data") if isinstance(obj.get("data"), dict) else obj
        upd = data.get("update") if isinstance(data.get("update"), dict) else None
        if upd is None and isinstance(obj.get("params"), dict) and isinstance(obj["params"].get("update"), dict):
            upd = obj["params"]["update"]
        su = str(upd.get("sessionUpdate") or "").lower() if isinstance(upd, dict) else ""
        if ev_type == "tool_call" or su == "tool_call":
            src = upd if isinstance(upd, dict) else data
            tc_id = src.get("toolCallId") or src.get("tool_call_id") or src.get("id")
            if isinstance(tc_id, str) and tc_id:
                seen_tool_call_ids.add(tc_id)
            else:
                unnamed_tool_calls += 1

        if obj.get("type") == "runError":
            run_error = obj.get("data") if isinstance(obj.get("data"), dict) else {"message": str(obj)}
            continue

        if obj.get("type") == "runFinished":
            fdata = obj.get("data") if isinstance(obj.get("data"), dict) else {}
            ft = fdata.get("finalText")
            if isinstance(ft, str) and ft.strip() and not fdata.get("finalTextTruncated"):
                final_text = ft.strip()
            continue

        piece = _extract_text_from_event(obj)
        if piece:
            chunks.append(piece)

    mcp_calls = len(seen_tool_call_ids) + unnamed_tool_calls
    credits_out = round(credits_total, 6) if saw_credits else None

    if final_text:
        return StreamJsonResult(
            text=final_text,
            session_id=session_id,
            run_error=run_error,
            credits_used=credits_out,
            mcp_tool_calls=mcp_calls,
        )
    if chunks:
        return StreamJsonResult(
            text="".join(chunks).strip(),
            session_id=session_id,
            run_error=run_error,
            credits_used=credits_out,
            mcp_tool_calls=mcp_calls,
        )
    if parsed_any_event and run_error is not None:
        return StreamJsonResult(
            text="",
            session_id=session_id,
            run_error=run_error,
            credits_used=credits_out,
            mcp_tool_calls=mcp_calls,
        )
    return StreamJsonResult(
        text=cleaned,
        session_id=session_id,
        run_error=run_error,
        credits_used=credits_out,
        mcp_tool_calls=mcp_calls,
    )


def parse_stream_json_output(stdout: str) -> tuple[str, str | None, dict[str, Any] | None]:
    """Parse Kiro CLI `--output-format stream-json` stdout.

    Returns `(assistant_text, session_id, run_error)`.
    """
    res = parse_stream_json_events(stdout)
    return res.text, res.session_id, res.run_error


_FENCED_JSON_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)


def _scan_json_objects(text: str) -> list[str]:
    """Return every syntactically valid top-level JSON object substring found in `text`."""
    decoder = json.JSONDecoder()
    found: list[str] = []
    idx = 0
    length = len(text)
    while idx < length:
        brace = text.find("{", idx)
        if brace == -1:
            break
        try:
            obj, end = decoder.raw_decode(text, brace)
        except json.JSONDecodeError:
            idx = brace + 1
            continue
        if isinstance(obj, dict):
            found.append(text[brace:end])
        idx = max(end, brace + 1)
    return found


def extract_json_object(text: str) -> str:
    """Pull a valid JSON object out of markdown fences or surrounding prose."""
    stripped = _strip_ansi(text).strip()
    if not stripped:
        return stripped
    # Fast path: the entire response is already one valid JSON object.
    if stripped.startswith("{") and stripped.endswith("}"):
        try:
            if isinstance(json.loads(stripped), dict):
                return stripped
        except json.JSONDecodeError:
            pass
    # Prefer the last valid JSON object inside a markdown code fence.
    fenced_blocks = _FENCED_JSON_RE.findall(stripped)
    for block in reversed(fenced_blocks):
        cand = block.strip()
        if cand.startswith("{") and cand.endswith("}"):
            try:
                if isinstance(json.loads(cand), dict):
                    return cand
            except json.JSONDecodeError:
                pass
        nested = _scan_json_objects(cand)
        if nested:
            return nested[-1]
    # Scan the full text for valid balanced JSON objects (handles prose before/after/between).
    scanned = _scan_json_objects(stripped)
    if scanned:
        return scanned[-1]
    start = stripped.find("{")
    end = stripped.rfind("}")
    if start != -1 and end > start:
        return stripped[start : end + 1]
    return stripped


class KiroCLIClient:
    """Implements the server `LLMClient` protocol using local headless `kiro-cli`."""

    def __init__(
        self,
        *,
        binary: str | None = None,
        effort: str | None = None,
        model: str | None = None,
        stage_dir: Path | None = None,
        delete_session: bool = True,
    ) -> None:
        self._binary = binary
        self._effort = effort
        self._model = model
        self._stage_dir = stage_dir
        self._delete_session = delete_session

    async def _cleanup_session(self, kiro_bin: str, session_id: str, cwd: Path) -> None:
        if not self._delete_session or not session_id:
            return
        try:
            proc = await asyncio.create_subprocess_exec(
                kiro_bin,
                "chat",
                "--v3",
                "--delete-session",
                session_id,
                cwd=str(cwd),
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await asyncio.wait_for(proc.wait(), timeout=10)
        except (OSError, TimeoutError) as exc:
            log.debug("failed to delete temp kiro eval session %s: %s", session_id, exc)

    async def generate_json(
        self,
        *,
        model: str,
        system_prompt: str,
        user_prompt: str,
        response_schema: type[BaseModel],
        temperature: float | None,
        max_output_tokens: int,
        timeout_s: int,
        mcp_scope: Any | None = None,
    ) -> RawLLMResponse:
        import uuid

        from .agent_config import (
            KIRO_ANALYZER_AGENT_NAME,
            MCP_SERVER_NAME,
            MCPScope,
            write_kiro_agent_config,
        )

        _ = (temperature, max_output_tokens)
        kiro_bin = resolve_kiro_binary(self._binary)
        if not kiro_bin:
            raise LLMBackendError(
                "kiro-cli binary not found on PATH or ~/.local/bin/kiro-cli. "
                "Install Kiro CLI and run `kiro-cli login`."
            )

        base_stage = get_eval_stage_dir(self._stage_dir)
        ephemeral_stage: Path | None = None
        if isinstance(mcp_scope, MCPScope):
            ephemeral_stage = base_stage / f"run-{uuid.uuid4().hex[:12]}"
            ephemeral_stage.mkdir(parents=True, exist_ok=True)
            write_kiro_agent_config(ephemeral_stage, mcp_scope)
            stage = ephemeral_stage
            tool_constraint = (
                f"- You have optional read-only MCP tools under `@{MCP_SERVER_NAME}` "
                f"(budget: at most {mcp_scope.max_calls} tool call(s)). Only call them when you need "
                "underlying turn details, tool outputs, or workspace files not already summarized below.\n"
                "- Do NOT attempt shell commands or file writes."
            )
        else:
            stage = base_stage
            tool_constraint = "- Do NOT invoke any tools, read files, or run commands."

        schema_json = json.dumps(response_schema.model_json_schema(), indent=2)
        combined_prompt = (
            f"{system_prompt.strip()}\n\n"
            "IMPORTANT EXECUTION CONSTRAINTS:\n"
            f"{tool_constraint}\n"
            "- Reply with ONE valid JSON object matching this exact JSON Schema and nothing else:\n"
            f"```json\n{schema_json}\n```\n\n"
            f"{user_prompt.strip()}\n"
        )

        effective_model = (
            self._model if self._model is not None else (model or settings.LLM_MODEL or "")
        ).strip()
        effective_effort = (
            self._effort if self._effort is not None else (settings.LLM_EFFORT or "")
        ).strip() or "low"

        cmd = [
            kiro_bin,
            "chat",
            "--v3",
            "--no-interactive",
            "--trust-workspace",
            "--output-format",
            "stream-json",
        ]
        if isinstance(mcp_scope, MCPScope):
            cmd.extend(["--agent", KIRO_ANALYZER_AGENT_NAME, f"--trust-tools=@{MCP_SERVER_NAME}"])
        else:
            cmd.append("--trust-tools=")
        cmd.extend(["--effort", effective_effort])
        if effective_model:
            cmd.extend(["--model", effective_model])

        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                cwd=str(stage),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            try:
                stdout_b, stderr_b = await asyncio.wait_for(
                    proc.communicate(combined_prompt.encode("utf-8")),
                    timeout=timeout_s,
                )
            except TimeoutError as exc:
                proc.kill()
                await proc.wait()
                raise LLMBackendError(f"kiro-cli timed out after {timeout_s}s") from exc

            stdout = stdout_b.decode("utf-8", errors="replace")
            stderr = _strip_ansi(stderr_b.decode("utf-8", errors="replace")).strip()
            parsed_ev = parse_stream_json_events(stdout)
            text = parsed_ev.text
            session_id = parsed_ev.session_id
            run_error = parsed_ev.run_error

            if session_id:
                await self._cleanup_session(kiro_bin, session_id, stage)
        finally:
            if ephemeral_stage is not None:
                shutil.rmtree(ephemeral_stage, ignore_errors=True)

        if run_error is not None:
            err_type = str(run_error.get("errorType") or run_error.get("retryErrorType") or "")
            msg = str(run_error.get("message") or run_error)
            full_err = f"kiro-cli runError ({err_type}): {msg}" if err_type else f"kiro-cli runError: {msg}"
            if "throttl" in full_err.lower() or "quota" in full_err.lower() or "credit" in full_err.lower():
                raise LLMQuotaError(full_err)
            raise LLMBackendError(full_err)

        if proc.returncode != 0 and not text:
            detail = stderr[:400] or f"exit code {proc.returncode}"
            if "not logged in" in detail.lower() or "login" in detail.lower() or "auth" in detail.lower():
                raise LLMBackendError(f"kiro-cli is not authenticated: run `kiro-cli login` ({detail})")
            if "throttl" in detail.lower() or "quota" in detail.lower() or "credit" in detail.lower():
                raise LLMQuotaError(f"kiro-cli quota/rate error: {detail}")
            raise LLMBackendError(f"kiro-cli failed (exit {proc.returncode}): {detail}")

        json_text = extract_json_object(text)
        return RawLLMResponse(
            text=json_text,
            model=effective_model or "kiro-cli-default",
            input_tokens=0,
            output_tokens=0,
            credits_used=parsed_ev.credits_used,
            billing_unit="credit",
            mcp_tool_calls=parsed_ev.mcp_tool_calls,
            external_run_id=session_id,
            backend="kiro",
            execution_mode="harness_cli",
            effort=effective_effort,
            finish_reason="stop",
        )
