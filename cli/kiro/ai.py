"""Asks questions through the user's own Kiro sign-in, inside a daily credit limit."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import threading
from pathlib import Path

from cli import paths
from cli.store import Store
from unpack_core.ai import AIUnavailable

log = logging.getLogger("unpack.ai")
DEFAULT = ""  # the default model of the person's Kiro
FIRST_MODEL = "claude-haiku-4.5"  # the fixed model of versions before 0.6.0. Its stored answers still count, so an update costs nothing
DAILY_CREDITS = 100.0
ANSWERS = 9  # a stored answer is used again for the very same question. A higher number asks everything anew, and costs credits
AT_ONCE = 4  # questions to Kiro at the same time; with more, Kiro refuses some of them
ESTIMATE = 0.03  # credits reserved for one call; the real figure replaces it
_calls = threading.BoundedSemaphore(AT_ONCE)
_PASSES = re.compile(r"(?i)rate limit|too many requests|timed out|temporar")  # a used-up month doesn't pass
STOPPING = "Unpack is stopping"
WAITS = (5.0, 20.0, 60.0)  # seconds before asking again
AGENT = {
    "name": "unpack-review",
    "description": "Answers one question about recorded data",
    "prompt": "You answer one question about recorded data. Reply with one JSON object and nothing else.",
    "tools": [], "allowedTools": [], "resources": [], "includeMcpJson": False,
}


def daily_limit(store: Store, default: float = DAILY_CREDITS) -> float:
    """Kiro credits all of Unpack may use on this machine in a day. This machine's own choice wins over the account's."""
    for source in (paths.load_config(), json.loads(store.note("settings", "{}"))):
        if source.get("daily_credits") is not None:
            return float(source["daily_credits"])
    return default


def analysis_model(store: Store) -> str:
    """The model that reviews sessions, or DEFAULT. This machine's own choice wins over the server's."""
    known = json.loads(store.note("settings", "{}"))
    return str(paths.load_config().get("analysis_model") or known.get("analysis_model") or DEFAULT)


def offered_models() -> dict[str, float | None]:
    """The models of this Kiro account with their price, as a multiple of a credit. Empty if Kiro doesn't say."""
    if (binary := kiro_binary()) is None:
        return {}
    try:
        res = subprocess.run([binary, "chat", "--list-models", "--format", "json"], capture_output=True, text=True, timeout=30, check=False)
        return {str(m["model_id"]): m.get("rate_multiplier") for m in json.loads(res.stdout)["models"]}
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        return {}


def kiro_binary() -> str | None:
    for cand in (os.environ.get("UNPACK_KIRO_BIN"), shutil.which("kiro-cli"), str(Path.home() / ".local" / "bin" / "kiro-cli")):
        if cand and os.access(cand, os.X_OK):
            return cand
    return None


def stage_dir() -> Path:
    """An otherwise empty folder. The runner skips every session started inside our state folder."""
    stage = paths.state_dir() / "eval-stage"
    agent = stage / ".kiro" / "agents" / "unpack-review.json"
    try:
        same = json.loads(agent.read_text(encoding="utf-8")).items() >= AGENT.items()  # Kiro adds its own keys
    except (OSError, ValueError):
        same = False
    if not same:
        paths.write_private(agent, json.dumps(AGENT, indent=2))
    return stage


def read_events(stdout: str) -> tuple[str, float, str, str]:
    """(final text, credits, session id, error) from Kiro's stream-json output."""
    text = session = error = ""
    credits = 0.0
    for line in stdout.splitlines():
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if not isinstance(ev, dict):
            continue
        data = ev.get("data") if isinstance(ev.get("data"), dict) else {}
        session = str(data.get("sessionId") or ev.get("sessionId") or session)
        for m in data.get("meteringUsage") or []:
            if isinstance(m, dict) and isinstance(m.get("value"), (int, float)):
                credits += m["value"]
        if ev.get("type") == "runFinished":
            text = str(data.get("finalText") or "")
        elif ev.get("type") == "runError":
            error = str(data.get("message") or data)[:300]
    return text, credits, session, error


def run_kiro(binary: str, prompt: str, model: str, timeout: float) -> tuple[str, float, str, bool]:
    """One question in a new session, which is deleted afterwards. Returns (answer, credits, error, whether it started)."""
    stage = stage_dir()
    cmd = [binary, "chat", "--v3", "--no-interactive", "--trust-workspace", "--output-format", "stream-json",
           "--agent", AGENT["name"], "--trust-tools=", "--effort", "low", *(["--model", model] if model else [])]
    try:
        res = subprocess.run(cmd, input=prompt.encode(errors="replace").decode(), cwd=stage, capture_output=True, text=True, timeout=timeout, check=False)
        out, err = res.stdout, res.stderr
    except subprocess.TimeoutExpired as exc:
        out, err = (exc.stdout or b"").decode(errors="replace") if isinstance(exc.stdout, bytes) else exc.stdout or "", "timed out"
    except OSError as exc:
        return "", 0.0, f"kiro-cli could not start: {exc}", False
    text, credits, session, error = read_events(out)
    if re.fullmatch(r"[\w-]{8,80}", session):
        try:
            subprocess.run([binary, "chat", "--v3", "--delete-session", session], cwd=stage, capture_output=True, timeout=15, check=False)
        except (OSError, subprocess.SubprocessError):
            log.warning("a temporary review session could not be deleted")
    if not text and not error:
        error = re.sub(r"\x1b\[[0-9;]*m", "", err).strip()[-200:] or "Kiro gave no answer"
    return text, credits, error, bool(session)


class KiroAI:
    """`ask(prompt)` for unpack_core.ai. Raises AIUnavailable when no call may or can be made."""

    def __init__(self, store: Store, *, limit: float = DAILY_CREDITS, model: str = DEFAULT, timeout: float = 150,
                 at_limit: str = "today's credit limit is reached", stop: threading.Event | None = None) -> None:
        self.at_limit = at_limit
        self.stop = stop or threading.Event()
        self.store, self.limit, self.model, self.timeout = store, limit, model, timeout

    def __call__(self, prompt: str) -> str:
        key, before = (hashlib.sha256(f"{ANSWERS}|{model}|{prompt}".encode(errors="replace")).hexdigest() for model in (self.model, FIRST_MODEL))
        if (known := self.store.answer(key)) is not None or (self.model == DEFAULT and (known := self.store.answer(before)) is not None):
            return known
        binary = kiro_binary()
        if binary is None:
            raise AIUnavailable("kiro-cli was not found")
        error = ""
        for wait in (0.0, *WAITS):
            if self.stop.wait(wait):
                raise AIUnavailable(STOPPING)
            with _calls:
                if self.stop.is_set():
                    raise AIUnavailable(STOPPING)
                reservation = self.store.reserve(self.limit, ESTIMATE)
                if reservation is None:
                    raise AIUnavailable(self.at_limit)
                text, credits, error, started = run_kiro(binary, prompt, self.model, self.timeout)
                # A failed call may still have cost something, so without a figure the estimate stays.
                self.store.settle(reservation, credits if credits else (ESTIMATE if started else 0))
            if text and not error:
                self.store.keep_answer(key, text)
                return text
            if not _PASSES.search(error) or (wait and "timed out" in error):  # one more try is enough for a question that takes too long
                break
        raise AIUnavailable(error)
