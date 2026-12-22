"""The AI that writes suggested fixes: a service with an API key and a monthly limit per team, or the agent on this computer."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

import httpx
from sqlalchemy import text

from ..config import settings
from ..db import session_scope
from . import local_ai

MAX_OUTPUT = 6000  # some models think first, and that counts too
_transport: Any = None


class NoAI(Exception):
    """AI is off, over its limit or failing. The issue stays without a suggested fix."""


def set_transport(transport: Any) -> None:
    global _transport
    _transport = transport


def who() -> str | None:
    """Which AI writes the fixes, in words for people. None when there is no AI."""
    if settings.LLM_API_KEY:
        return f"{settings.LLM_PROVIDER} ({settings.LLM_MODEL})"
    found = local_ai.agents()
    return f"{local_ai.NAMES[found[0][0]]} on this computer" if found else None


def _usd(tokens_in: float, tokens_out: float) -> float:
    return (tokens_in * settings.LLM_USD_PER_M_INPUT + tokens_out * settings.LLM_USD_PER_M_OUTPUT) / 1_000_000


async def _spend(team_id: int, usd: float, *, check: bool) -> bool:
    """Add to the month's spending. With `check`, only if the limit allows it: one statement, so calls can't race."""
    async with session_scope() as db:
        month = datetime.now(UTC).strftime("%Y-%m")
        await db.execute(text("INSERT INTO ai_spend (team_id, month, usd) VALUES (:t, :m, 0) ON CONFLICT DO NOTHING"), {"t": team_id, "m": month})
        res = await db.execute(
            text("UPDATE ai_spend SET usd = greatest(0, usd + :c) WHERE team_id = :t AND month = :m AND (:free OR usd + :c <= :lim)"),
            {"c": usd, "t": team_id, "m": month, "free": not check, "lim": settings.LLM_MONTHLY_USD_PER_TEAM},
        )
        return bool(res.rowcount)


async def ask(team_id: int, prompt: str) -> str:
    """One question, one JSON answer. No database transaction is open while the AI works."""
    if not settings.LLM_API_KEY:
        answer, problem = await asyncio.to_thread(local_ai.ask, prompt)
        if problem:
            raise NoAI(problem)
        return answer
    held = _usd(len(prompt) / 3, MAX_OUTPUT)
    if not await _spend(team_id, held, check=True):
        raise NoAI("the team's monthly limit is reached")
    spent = held
    try:
        async with httpx.AsyncClient(timeout=settings.LLM_TIMEOUT_S, transport=_transport) as http:
            res = await http.post(
                f"{settings.LLM_BASE_URL.rstrip('/')}/chat/completions",
                headers={"Authorization": f"Bearer {settings.LLM_API_KEY}"},
                json={"model": settings.LLM_MODEL, "messages": [{"role": "user", "content": prompt}], "max_tokens": MAX_OUTPUT} | settings.LLM_EXTRA,
            )
        if res.status_code != 200:
            spent = 0
            raise NoAI(f"the AI service answered {res.status_code}")
        data = res.json()
        used = data.get("usage") or {}
        if used:
            spent = _usd(used.get("prompt_tokens") or 0, used.get("completion_tokens") or 0)
        answer = str(data["choices"][0]["message"]["content"] or "")
        if not answer.strip():
            raise NoAI("the AI service gave an empty answer")
        return answer
    except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as exc:
        raise NoAI(f"the AI service failed: {type(exc).__name__}") from exc
    finally:
        await _spend(team_id, spent - held, check=False)
