"""Sign-in with GitHub. Only the public profile is asked for, and GitHub's token is not kept."""

from __future__ import annotations

import secrets
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode

import jwt
from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import settings
from ..db import get_db, session_scope
from ..deps import DEV_KEY, SESSION_COOKIE, client_ip, personal_team, rate_limit
from ..errors import ApiError
from ..models import OAuthState, ServerSetting, User, WebSession
from ..security import hash_token, new_token
from ..services import get_github, get_oauth_http, github_app

router = APIRouter()
STATE_COOKIE = "unpack_oauth_state"
SESSION_DAYS = 14


def safe_next(value: str | None) -> str:
    """Where to send the viewer after login: a path on this site (default "/"), never another host."""
    if not value:
        return "/"
    # "//host" and "/\host" are other hosts to a browser, which also drops tabs and newlines first.
    if (not value.startswith("/") or value.startswith("//") or "\\" in value
            or any(ord(c) < 0x20 or ord(c) == 0x7F for c in value)):
        raise ApiError(400, "invalid_next", "next must be a relative path on this site")
    return value


def set_cookie(response: Response, name: str, value: str, seconds: int, path: str) -> None:
    # Safari drops "secure" cookies on http://localhost, so there they are not marked.
    response.set_cookie(name, value, max_age=seconds, httponly=True, secure=not settings.UNPACK_BASE_URL.startswith("http://"), samesite="lax", path=path)


async def begin(target: str, purpose: str) -> tuple[str, str]:
    """A signed one-time ticket for a trip to GitHub and back, and the secret half that stays in this browser's cookie."""
    nonce = secrets.token_urlsafe(16)
    until = datetime.now(UTC) + timedelta(hours=1)  # first-time users may have to sign up or find a second factor
    async with session_scope() as session:
        session.add(OAuthState(nonce=nonce, expires_at=until))
    return jwt.encode({"nonce": nonce, "next": target, "for": purpose, "exp": until}, settings.SESSION_SECRET, algorithm="HS256"), nonce


async def finish(db: AsyncSession, request: Request, state: str, purpose: str) -> str | None:
    """Checks the ticket and uses it up. Returns where to go next, or None."""
    try:
        claims = jwt.decode(state, settings.SESSION_SECRET, algorithms=["HS256"])
    except jwt.PyJWTError:
        return None
    if claims.get("for") != purpose or not secrets.compare_digest(claims.get("nonce", "").encode(), request.cookies.get(STATE_COOKIE, "").encode()):
        return None
    used = await db.execute(delete(OAuthState).where(OAuthState.nonce == claims["nonce"], OAuthState.expires_at > datetime.now(UTC)))
    return safe_next(claims.get("next")) if used.rowcount == 1 else None


def _callback_url() -> str:
    return f"{settings.UNPACK_BASE_URL.rstrip('/')}/auth/callback"


@router.get("/auth/login")
async def login(request: Request, next: str | None = None) -> Response:
    target = safe_next(next)
    await rate_limit(f"login:{client_ip(request)}", 30, 60)
    app = await github_app()
    if not app.can_sign_in:
        return RedirectResponse("/setup", status_code=302)
    state, nonce = await begin(target, "login")
    query = urlencode({
        "client_id": app.client_id,
        "redirect_uri": _callback_url(),
        "state": state,
    })
    response = RedirectResponse(f"{settings.GITHUB_WEB_URL}/login/oauth/authorize?{query}", status_code=302)
    set_cookie(response, STATE_COOKIE, nonce, 3600, "/auth")
    return response


def _login_failed() -> HTMLResponse:
    return HTMLResponse("<!doctype html><meta charset='utf-8'><p>The sign-in did not work. <a href='/'>Try again</a></p>", status_code=400)


@router.get("/auth/callback")
async def callback(request: Request, code: str | None = None, state: str | None = None,
                   db: AsyncSession = Depends(get_db)) -> Response:
    target = await finish(db, request, state, "login") if code and state else None
    if target is None:
        return _login_failed()
    app = await github_app(db)

    async with get_oauth_http() as http:
        token_response = await http.post(
            f"{settings.GITHUB_WEB_URL}/login/oauth/access_token",
            json={"client_id": app.client_id, "client_secret": app.client_secret,
                  "code": code, "redirect_uri": _callback_url()},
            headers={"Accept": "application/json"},
        )
    access_token = token_response.json().get("access_token") if token_response.status_code == 200 else None
    if not access_token:
        return _login_failed()
    try:
        profile, _ = await (await get_github(db)).request_json("GET", "/user", token=access_token)
    except Exception:
        return _login_failed()

    if settings.DEV_VIEWER_LOGIN:
        # The local user stays the same person, with all their sessions. Only the GitHub account is remembered.
        account = {"id": profile["id"], "login": profile["login"]}
        await db.execute(pg_insert(ServerSetting).values(key=DEV_KEY, value=account).on_conflict_do_update(index_elements=["key"], set_={"value": account}))
        await db.commit()
        response = RedirectResponse(target, status_code=302)
        response.delete_cookie(STATE_COOKIE, path="/auth")
        return response

    user = (await db.execute(select(User).where(User.github_id == profile["id"]))).scalar_one_or_none()
    if user is None:
        user = User(github_id=profile["id"], login=profile["login"], avatar_url=profile.get("avatar_url"))
        db.add(user)
        await db.flush()
        await personal_team(db, user)
    else:
        user.login = profile["login"]
        user.avatar_url = profile.get("avatar_url")

    session_id = new_token("web_")
    db.add(WebSession(id=hash_token(session_id), user_id=user.id, expires_at=datetime.now(UTC) + timedelta(days=SESSION_DAYS)))
    await db.execute(delete(WebSession).where(WebSession.expires_at < datetime.now(UTC)))
    await db.execute(delete(OAuthState).where(OAuthState.expires_at < datetime.now(UTC)))
    await db.commit()

    response = RedirectResponse(target, status_code=302)
    set_cookie(response, SESSION_COOKIE, session_id, SESSION_DAYS * 86400, "/")
    response.delete_cookie(STATE_COOKIE, path="/auth")
    return response


@router.post("/auth/logout", status_code=204)
async def logout(request: Request, db: AsyncSession = Depends(get_db)) -> Response:
    if request.headers.get("x-unpack") != "1":
        raise ApiError(403, "missing_header", "the X-Unpack header is required")
    if cookie := request.cookies.get(SESSION_COOKIE):
        await db.execute(delete(WebSession).where(WebSession.id == hash_token(cookie)))
    response = Response(status_code=204)
    response.delete_cookie(SESSION_COOKIE, path="/")
    return response
