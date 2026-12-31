"""Sends results to the server, and what the AI has cost. A bad item never holds up the others."""

from __future__ import annotations

import gzip
import json
import logging
import random
import time

from . import api, auth
from .store import Store, session_id

log = logging.getLogger("unpack.upload")
MAX_WAIT = 3600.0


def send_waiting(store: Store, server: str, limit: int = 50) -> tuple[int, str]:
    """Send what is due, newest live sessions first. Returns (sent, problem)."""
    due = store.rows(
        "SELECT session_id, harness, tries, created FROM uploads WHERE dead = 0 AND next_try <= ? AND server = ? ORDER BY imported, created DESC LIMIT ?",
        time.time(), server, limit,
    )
    sent = 0
    for item in due:
        sid = item["session_id"]
        row = next(iter(store.rows("SELECT body, created FROM uploads WHERE session_id = ?", sid)), None)
        if row is None:
            continue
        try:
            payload = json.loads(gzip.decompress(row["body"]))
        except (OSError, EOFError, ValueError):
            _mark(store, sid, row["created"], "the stored result is damaged", dead=True)
            continue
        try:
            auth.authed(server, "PUT", f"/api/v1/sessions/{session_id(item['harness'], sid)}", payload, zip_body=True, timeout=60)
        except auth.SignedOut:
            return sent, "signed_out"
        except api.Unreachable as exc:
            wait = exc.retry_after or min(MAX_WAIT, 10 * 2 ** min(item["tries"], 9))
            _mark(store, sid, row["created"], str(exc), wait=wait * random.uniform(0.8, 1.2))
            if item["tries"] >= 2:
                continue  # it may be this item that breaks the server; let the others try
            return sent, "unreachable"
        except api.ApiError as exc:
            if exc.code == "cli_too_old":
                return sent, "cli_too_old"
            log.warning("the server refused session %s: %s %s: %s", sid, exc.status, exc.code, exc)
            _mark(store, sid, row["created"], f"{exc.status} {exc.code}: {exc}", dead=True)
            continue
        with store.tx() as db:  # a newer result may have been queued while this one was sent
            db.execute("DELETE FROM uploads WHERE session_id = ? AND created = ?", (sid, row["created"]))
        sent += 1
    return sent, ""


def _mark(store: Store, sid: str, created: float, error: str, *, wait: float = 0, dead: bool = False) -> None:
    with store.tx() as db:
        db.execute(
            "UPDATE uploads SET tries = tries + 1, next_try = ?, error = ?, dead = ?, body = iif(?, x'', body) WHERE session_id = ? AND created = ?",
            (time.time() + wait, error[:300], int(dead), int(dead), sid, created),  # what is never sent again need not take up space
        )


def send_credits(store: Store, server: str) -> None:
    """Tells the server what the AI on this machine has cost on each day, if that has changed. Not worth a message when it fails."""
    days = store.spent_by_day()
    if store.note("credits_sent") == (now := json.dumps(days)):
        return
    try:
        auth.authed(server, "POST", "/api/v1/credits", {"days": days})
        store.set_note("credits_sent", now)
    except (auth.SignedOut, api.ApiError, api.Unreachable) as exc:
        log.info("the credits used could not be reported: %s", type(exc).__name__)
