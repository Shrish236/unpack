"""Routes without sign-in: GitHub's webhook, the install script and the wheels it fetches."""

from __future__ import annotations

import json
import re
from pathlib import Path

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse, PlainTextResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import settings
from ..db import get_db
from ..errors import ApiError
from ..github import pulls
from ..services import github_app

router = APIRouter()
SCRIPT = Path(__file__).resolve().parents[3] / "packaging" / "install.sh"


@router.post("/api/v1/github/webhook", status_code=204)
async def webhook(request: Request, db: AsyncSession = Depends(get_db)) -> None:
    body = await request.body()
    if len(body) > 5_000_000 or not pulls.signature_ok(body, request.headers.get("x-hub-signature-256"), (await github_app(db)).webhook_secret):
        raise ApiError(401, "bad_signature", "this message is not from GitHub")
    if request.headers.get("x-github-event") == "pull_request":
        await pulls.on_pull_event(db, json.loads(body))


def _wheel() -> Path | None:
    found = [p for p in Path(settings.CLI_DIR).glob("unpack_cli-*-py3-none-any.whl")]
    return max(found, key=lambda p: [int(x) for x in re.findall(r"\d+", p.name)[:3]], default=None)


@router.get("/install.sh")
async def install_script() -> Response:
    import hashlib

    wheel = _wheel()
    if wheel is None:
        return PlainTextResponse("echo 'Unpack: this server has no install package yet.' >&2; exit 1\n", 503)
    version = wheel.name.split("-")[1]
    text = SCRIPT.read_text(encoding="utf-8")
    for key, value in (("@SERVER@", settings.UNPACK_BASE_URL.rstrip("/")), ("@VERSION@", version),
                       ("@SHA256@", hashlib.sha256(wheel.read_bytes()).hexdigest())):
        text = text.replace(key, value)
    return PlainTextResponse(text, headers={"Cache-Control": "no-store"})


@router.get("/cli/{name}")
async def wheel(name: str) -> Response:
    if not re.fullmatch(r"unpack_cli-\d+\.\d+\.\d+-py3-none-any\.whl", name) or not (path := Path(settings.CLI_DIR) / name).is_file():
        raise ApiError(404, "not_found", "no such file")
    return FileResponse(path, media_type="application/octet-stream")
