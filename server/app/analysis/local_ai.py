"""Writes fixes with the Kiro or Claude Code that is signed in on this computer. Only for a server on localhost.

Each question gets a new session in an empty folder, without tools, rules, skills or connected servers, and nothing of
the session is kept. So no API key is needed, and the AI sees nothing but the question.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
from pathlib import Path

from cli import harness, paths
from cli.kiro.ai import AGENT, daily_limit, kiro_binary, run_kiro
from cli.store import Store

from ..config import settings

log = logging.getLogger("unpack.ai")
NAMES = {"kiro": "Kiro", "claude": "Claude Code"}
ESTIMATE = {"kiro": 0.05, "claude": 0.05}


def claude_binary() -> str | None:
    for cand in (os.environ.get("UNPACK_CLAUDE_BIN"), shutil.which("claude"), str(Path.home() / ".local" / "bin" / "claude"),
                 str(Path.home() / ".claude" / "local" / "claude")):
        if cand and os.access(cand, os.X_OK):
            return cand
    return None


def _wanted() -> tuple[str, ...]:
    """With `auto`, the harness that the person uses comes first."""
    if settings.LOCAL_AI != "auto":
        return (settings.LOCAL_AI,)
    return ("kiro", "claude") if "kiro" in harness.chosen() or "claude-code" not in harness.chosen() else ("claude", "kiro")


def agents() -> list[tuple[str, str]]:
    """(name, program) for each agent that may be asked here, best first."""
    if not settings.is_local or settings.LOCAL_AI == "off":
        return []
    found = {"kiro": kiro_binary, "claude": claude_binary}
    return [(a, path) for a in _wanted() if (path := found[a]())]


def model_of(name: str) -> str:
    """The chosen model, or "" for the agent's own default. A choice is for the first agent only, because each has names of its own."""
    chosen = paths.load_config().get("suggestion_model") or settings.SUGGESTION_MODEL
    return str(chosen) if chosen and name == _wanted()[0] else ""


def _claude(binary: str, prompt: str, model: str) -> tuple[str, float, str]:
    """(answer, cost in US dollars, error)"""
    folder = paths.state_dir() / "claude-stage"
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    cmd = [binary, "-p", "--output-format", "json", "--tools", "", "--strict-mcp-config", "--setting-sources", "", "--no-session-persistence",
           "--disable-slash-commands", *(["--model", model] if model else []), "--system-prompt", AGENT["prompt"]]
    # Started from inside Claude Code, the new session must not take itself for a part of that one.
    env = {k: v for k, v in os.environ.items() if k not in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_SESSION_ID")}
    try:
        res = subprocess.run(cmd, input=prompt.encode(errors="replace").decode(), cwd=folder, env=env, capture_output=True, text=True,
                             timeout=settings.LOCAL_AI_TIMEOUT_S, check=False)
    except subprocess.TimeoutExpired:
        return "", ESTIMATE["claude"], "timed out"
    except OSError as exc:
        return "", 0, f"could not start: {exc}"
    try:
        data = json.loads(res.stdout)
        text, cost = str(data.get("result") or ""), float(data.get("total_cost_usd") or 0)
    except (ValueError, AttributeError):
        return "", 0, (res.stderr or res.stdout).strip()[-200:] or "no answer"
    return ("", cost, text[:200]) if data.get("is_error") else (text, cost, "" if text else "empty answer")


def ask(prompt: str) -> tuple[str, str]:
    """(answer, "") or ("", what went wrong). Blocks, so call it in a thread."""
    problems = []
    for name, binary in agents():
        # Kiro credits are counted together with the reviews of the CLI, so one limit holds for both.
        store = Store() if name == "kiro" else Store(Path(settings.DATA_DIR) / "local-ai-claude.db")
        held = store.reserve(daily_limit(store, settings.DAILY_CREDITS) if name == "kiro" else settings.LOCAL_AI_DAILY_USD, ESTIMATE[name])
        if held is None:
            problems.append(f"{NAMES[name]}: today's limit is reached")
            continue
        model = model_of(name)
        if name == "kiro":
            text, cost, error, started = run_kiro(binary, prompt, model, settings.LOCAL_AI_TIMEOUT_S)
            cost = cost or (ESTIMATE[name] if started else 0)
        else:
            text, cost, error = _claude(binary, prompt, model)
        store.settle(held, cost)
        if text and not error:
            return text, ""
        log.warning("%s gave no answer: %s", NAMES[name], error or "empty")
        problems.append(f"{NAMES[name]}: {error or 'no answer'}")
    return "", "; ".join(problems) or "neither Kiro nor Claude Code was found on this computer"
