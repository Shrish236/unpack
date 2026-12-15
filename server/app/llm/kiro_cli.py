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
        override or settings.KIRO_CLI_BIN,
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


def parse_stream_json_output(stdout: str) -> tuple[str, str | None, dict[str, Any] | None]:
    """Parse Kiro CLI `--output-format stream-json` stdout.

    Returns `(assistant_text, session_id, run_error)`.
    Falls back cleanly if stdout is plain JSON/text rather than NDJSON stream events.
    """
    cleaned = _strip_ansi(stdout).strip()
    if not cleaned:
        return "", None, None

    # Fast path: single plain JSON response (e.g. a non-stream JSON payload)
    if cleaned.startswith("{") and "\n" not in cleaned:
        try:
            obj = json.loads(cleaned)
            if isinstance(obj, dict) and obj.get("type") == "runError":
                err_data = obj.get("data") if isinstance(obj.get("data"), dict) else {"message": cleaned}
                return "", err_data.get("sessionId"), err_data
            if isinstance(obj, dict) and "type" not in obj and "params" not in obj:
                return cleaned, None, None
        except json.JSONDecodeError:
            pass

    session_id: str | None = None
    run_error: dict[str, Any] | None = None
    final_text: str | None = None
    chunks: list[str] = []
    parsed_any_event = False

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

    if final_text:
        return final_text, session_id, run_error
    if chunks:
        return "".join(chunks).strip(), session_id, run_error
    if parsed_any_event and run_error is not None:
        return "", session_id, run_error
    # Plain-text fallback
    return cleaned, session_id, run_error


def extract_json_object(text: str) -> str:
    """Pull a JSON object out of markdown fences or surrounding prose if Kiro added any wrapper text."""
    stripped = _strip_ansi(text).strip()
    if stripped.startswith("```"):
        lines = stripped.splitlines()
        if len(lines) >= 2 and lines[-1].strip() == "```":
            stripped = "\n".join(lines[1:-1]).strip()
    if stripped.startswith("{") and stripped.endswith("}"):
        return stripped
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
        self._effort = effort or settings.KIRO_CLI_EFFORT
        self._model = model if model is not None else settings.KIRO_CLI_MODEL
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
    ) -> RawLLMResponse:
        _ = (temperature, max_output_tokens)
        kiro_bin = resolve_kiro_binary(self._binary)
        if not kiro_bin:
            raise LLMBackendError(
                "kiro-cli binary not found on PATH or ~/.local/bin/kiro-cli. "
                "Install Kiro CLI and run `kiro-cli login`."
            )

        stage = get_eval_stage_dir(self._stage_dir)
        schema_json = json.dumps(response_schema.model_json_schema(), indent=2)
        combined_prompt = (
            f"{system_prompt.strip()}\n\n"
            "IMPORTANT EXECUTION CONSTRAINTS:\n"
            "- Do NOT invoke any tools, read files, or run commands.\n"
            "- Reply with ONE valid JSON object matching this exact JSON Schema and nothing else:\n"
            f"```json\n{schema_json}\n```\n\n"
            f"{user_prompt.strip()}\n"
        )

        effective_model = self._model.strip() if self._model else ""
        # Ignore Gemini model defaults if caller passed a Gemini model name from settings
        if not effective_model and model and not model.lower().startswith("gemini"):
            effective_model = model

        cmd = [
            kiro_bin,
            "chat",
            "--v3",
            "--no-interactive",
            "--trust-workspace",
            "--output-format",
            "stream-json",
            "--trust-tools=",
            "--effort",
            self._effort or "low",
        ]
        if effective_model:
            cmd.extend(["--model", effective_model])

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
        text, session_id, run_error = parse_stream_json_output(stdout)

        if session_id:
            await self._cleanup_session(kiro_bin, session_id, stage)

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
            finish_reason="stop",
        )
