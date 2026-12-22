"""Connects this server to GitHub: creates the GitHub App, installs it, and shows what is still missing.

GitHub's "app manifest" flow does the work. The browser sends GitHub a description of the app, the person
confirms it there with one click, and GitHub hands us the new app's keys. Nobody copies a key by hand.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets
from typing import Any
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import settings
from ..db import get_db
from ..deps import audit, client_ip, github_identity, rate_limit, signed_in
from ..errors import ApiError
from ..github import pulls
from ..github.service import GitHubError, GitHubService
from ..models import Member, Repo, ServerSetting, User
from ..services import APP_KEY, get_github, github_app
from .auth import STATE_COOKIE, begin, finish, safe_next, set_cookie

log = logging.getLogger("unpack.github")
router = APIRouter()
NEXT_COOKIE = "unpack_next"
PERMISSIONS = {"contents": "write", "pull_requests": "write", "metadata": "read"}


def _base() -> str:
    return settings.UNPACK_BASE_URL.rstrip("/")


def manifest(public: bool) -> dict[str, Any]:
    """What the app may do: read the code, add a branch, open a pull request. Nothing else."""
    out: dict[str, Any] = {
        "name": f"Unpack {secrets.token_hex(3)}",  # app names are unique across GitHub; the person can change it there
        "url": _base(), "description": "Opens pull requests with small fixes for your AI rules. It never merges.",
        "redirect_url": f"{_base()}/auth/github/created", "callback_urls": [f"{_base()}/auth/callback"],
        "setup_url": f"{_base()}/auth/github/installed", "setup_on_update": True, "public": public, "default_permissions": PERMISSIONS,
    }
    if not settings.is_local:  # GitHub can't reach a computer at home, so there the worker asks GitHub instead
        out |= {"hook_attributes": {"url": f"{_base()}/api/v1/github/webhook", "active": True}, "default_events": ["pull_request"]}
    return out


class Create(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str = Field(default="", max_length=200)
    organization: str = Field(default="", max_length=39, pattern=r"^([A-Za-z0-9][A-Za-z0-9-]*)?$")
    next: str = Field(default="/settings", max_length=500)


@router.post("/api/setup/github")
async def create(body: Create, request: Request, response: Response, db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    """The first half: a form for GitHub. Only the server's owner gets one."""
    if request.headers.get("x-unpack") != "1":
        raise ApiError(403, "missing_header", "the X-Unpack header is required")
    await rate_limit(f"setup:{client_ip(request)}", 10, 60)
    if not settings.is_local and not (settings.SETUP_CODE and secrets.compare_digest(body.code.encode(), settings.SETUP_CODE.encode())):
        raise ApiError(403, "wrong_code", "that is not this server's setup code")
    app = await github_app(db)
    if app.id or app.client_id:
        raise ApiError(409, "already_set_up", "this server already has a GitHub App")
    state, nonce = await begin(safe_next(body.next), "app")
    set_cookie(response, STATE_COOKIE, nonce, 3600, "/auth")
    where = f"organizations/{body.organization}/settings/apps/new" if body.organization else "settings/apps/new"
    return {"action": f"{settings.GITHUB_WEB_URL}/{where}?{urlencode({'state': state})}", "manifest": json.dumps(manifest(not settings.is_local))}


@router.get("/auth/github/created")
async def created(request: Request, code: str = "", state: str = "", db: AsyncSession = Depends(get_db)) -> Response:
    """The second half: GitHub sends the person back with a code that can be exchanged once for the app's keys."""
    target = await finish(db, request, state, "app")
    if target is None or not re.fullmatch(r"[\w-]{8,200}", code):
        return RedirectResponse("/setup?problem=expired", 302)
    app = await github_app(db)
    if app.id or app.client_id:
        return RedirectResponse("/setup?problem=exists", 302)
    try:
        made, _ = await (await get_github(db)).request_json("POST", f"/app-manifests/{code}/conversions")
        value = {"id": str(made["id"]), "slug": str(made["slug"]), "name": str(made.get("name") or made["slug"]), "pem": str(made["pem"]),
                 "client_id": str(made["client_id"]), "client_secret": str(made["client_secret"]), "webhook_secret": str(made.get("webhook_secret") or "")}
    except (GitHubError, KeyError, TypeError) as exc:
        log.warning("the GitHub App could not be created: %s", type(exc).__name__)
        return RedirectResponse("/setup?problem=github", 302)
    done = await db.execute(pg_insert(ServerSetting).values(key=APP_KEY, value=value).on_conflict_do_nothing())
    if done.rowcount != 1:
        return RedirectResponse("/setup?problem=exists", 302)
    audit(db, "github_app_created", target=value["slug"])
    await db.commit()
    out = RedirectResponse(f"/auth/github/install?{urlencode({'next': target})}", 302)
    out.delete_cookie(STATE_COOKIE, path="/auth")
    return out


@router.delete("/api/setup/github", status_code=204)
async def forget(user: User = Depends(signed_in), db: AsyncSession = Depends(get_db)) -> None:
    """Start again, for example after the app was deleted on GitHub. Only on a server that runs on the person's own computer."""
    if not settings.is_local:
        raise ApiError(403, "local_only", "on a public server, change the settings of the server instead")
    row = await db.get(ServerSetting, APP_KEY)
    if row is not None:
        await db.delete(row)
        audit(db, "github_app_forgotten", user=user)


@router.get("/auth/github/install")
async def install(next: str | None = None, db: AsyncSession = Depends(get_db)) -> Response:
    """To GitHub's page where the person picks the repositories."""
    target = safe_next(next)
    app = await github_app(db)
    if not app.slug:
        return RedirectResponse("/setup", 302)
    out = RedirectResponse(f"{settings.GITHUB_WEB_URL}/apps/{app.slug}/installations/new", 302)
    set_cookie(out, NEXT_COOKIE, target, 3600, "/auth")
    return out


@router.get("/auth/github/installed")
async def installed(request: Request, db: AsyncSession = Depends(get_db)) -> Response:
    """GitHub sends people here after installing. What it says in the address can be forged, so none of it is used."""
    try:
        target = safe_next(request.cookies.get(NEXT_COOKIE))
    except ApiError:
        target = "/"
    try:
        known = await github_identity(db, await signed_in(request, db)) is not None
    except ApiError:
        known = False
    out = RedirectResponse(target if known else f"/auth/login?{urlencode({'next': target})}", 302)
    out.delete_cookie(NEXT_COOKIE, path="/auth")
    return out


@router.get("/api/github")
async def status(user: User = Depends(signed_in), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    """What is connected, and on which of the person's repositories the app is installed."""
    app = await github_app(db)
    who = await github_identity(db, user)
    rows = (await db.execute(select(Repo).join(Member, Member.team_id == Repo.team_id).where(Member.user_id == user.id)
                             .order_by(Repo.id.desc()).limit(40))).scalars().all()
    repos = {f"{r.owner}/{r.name}": r for r in rows if pulls.on_github(r)}
    found: list[bool | None] = [None] * len(repos)
    problem = ""
    if app.can_open_pulls and repos:
        gh = await get_github(db)
        results = await asyncio.gather(*(_has(gh, name) for name in repos), return_exceptions=True)
        found = [r if isinstance(r, bool) else None for r in results]
        if any(isinstance(r, GitHubError) and r.status == 401 for r in results):
            problem = "GitHub no longer knows this app. Was it deleted there?"
        elif all(r is None for r in found):
            problem = "GitHub can't be reached now."
    return {
        "app": {"name": app.slug, "url": f"{settings.GITHUB_WEB_URL}/apps/{app.slug}" if app.slug else None} if app.can_open_pulls else None,
        "can_create": settings.is_local and not app.id and not app.client_id, "can_forget": settings.is_local and not app.by_hand and bool(app.id),
        "account": who[1] if who else None, "problem": problem,
        "repos": [{"name": n, "installed": i} for n, i in zip(repos, found, strict=True)],
    }


async def _has(gh: GitHubService, name: str) -> bool:
    _, res = await gh.request_json("GET", f"/repos/{name}/installation", token=gh.app_jwt(), allow=(404,))
    return res.status_code != 404
