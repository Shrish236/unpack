"""The GitHub App and the clients that use it. Tests replace the network."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from .config import settings
from .db import session_scope
from .github.service import GitHubService
from .models import ServerSetting

APP_KEY = "github_app"


@dataclass(frozen=True)
class GitHubApp:
    """What is known of the app. Parts can be missing: an app made by hand may do only sign-in."""

    id: str = ""
    slug: str = ""
    pem: str = ""
    client_id: str = ""
    client_secret: str = ""
    webhook_secret: str = ""
    by_hand: bool = False

    @property
    def can_open_pulls(self) -> bool:
        return bool(self.id and self.pem)

    @property
    def can_sign_in(self) -> bool:
        return bool(self.client_id and self.client_secret)


def _pem_file() -> str:
    path = settings.GITHUB_APP_PRIVATE_KEY_PATH
    if path and os.path.isfile(path):
        with open(path, encoding="utf-8") as fh:
            return fh.read()
    return ""


async def github_app(db: AsyncSession | None = None) -> GitHubApp:
    """Read on every use, so the API and the worker both see a new app at once.

    Pass the open database session if there is one: a second connection per request could use up the pool."""
    if db is None:
        async with session_scope() as own:
            return await github_app(own)
    row = await db.get(ServerSetting, APP_KEY)
    made: dict[str, Any] = dict(row.value) if row else {}
    app = {k: str(made.get(k) or "") for k in ("id", "slug", "pem", "client_id", "client_secret", "webhook_secret")}
    by_hand = bool(settings.GITHUB_APP_ID or settings.GITHUB_CLIENT_ID)
    if settings.GITHUB_APP_ID:
        app |= {"id": settings.GITHUB_APP_ID, "slug": settings.GITHUB_APP_SLUG, "pem": _pem_file(), "webhook_secret": settings.GITHUB_WEBHOOK_SECRET}
    if settings.GITHUB_CLIENT_ID:
        app |= {"client_id": settings.GITHUB_CLIENT_ID, "client_secret": settings.GITHUB_CLIENT_SECRET or ""}
    return GitHubApp(**app, by_hand=by_hand)


_github: GitHubService | None = None
_fixed = False
_transport: httpx.AsyncBaseTransport | None = None


async def get_github(db: AsyncSession | None = None) -> GitHubService:
    """One client per app, because it keeps the short-lived tokens."""
    global _github
    if _fixed and _github is not None:
        return _github
    app = await github_app(db)
    if _github is None or (_github.app_id or "", _github.private_key_pem or "") != (app.id, app.pem):
        _github = GitHubService(settings.GITHUB_API_URL, app.id or None, app.pem or None, _transport)
    return _github


def set_github(service: GitHubService | None) -> None:
    """Tests: use exactly this client."""
    global _github, _fixed
    _github, _fixed = service, service is not None


def set_transport(transport: httpx.AsyncBaseTransport | None) -> None:
    """Tests: a made-up GitHub for sign-in and for the API."""
    global _transport, _github, _fixed
    _transport, _github, _fixed = transport, None, False


def get_oauth_http() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=20.0, transport=_transport)
