"""Opens a pull request with a suggested fix, and follows its state. Never merges and never writes to an existing branch."""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import re
from datetime import timedelta
from typing import Any
from urllib.parse import quote

import httpx
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from ..analysis import fix as fixes
from ..config import settings
from ..db import session_scope
from ..deps import IssueAccess, audit, github_identity, now
from ..errors import ApiError
from ..models import Fix, Issue, PullRequest, Repo, Session, SessionFinding
from ..security import new_id
from ..services import get_github, github_app
from .service import GitHubError, GitHubService, RateLimited

log = logging.getLogger("unpack.github")


def on_github(repo: Repo) -> bool:
    """An unknown address counts as GitHub, because older sessions didn't send one."""
    url = repo.remote_url or ""
    return repo.owner != "local" and (not url or bool(re.search(r"(?:@|//)(?:www\.|ssh\.)?github\.com[:/]", url, re.IGNORECASE)))


async def _installation(gh: GitHubService, repo: Repo, back: str) -> int:
    data, res = await gh.request_json("GET", f"/repos/{repo.owner}/{repo.name}/installation", token=gh.app_jwt(), allow=(404,))
    if res.status_code == 404:
        raise ApiError(409, "app_not_installed", "the Unpack GitHub App is not installed on this repository yet",
                       {"link": f"/auth/github/install?next={back}", "label": "Install it on GitHub"})
    repo.installation_id = data["id"]
    return int(data["id"])


async def open_pull(db: AsyncSession, access: IssueAccess, fix: Fix, text: str | None) -> PullRequest:
    issue, repo = access.issue, access.repo
    back = f"/issues/{issue.public_id}"
    if not on_github(repo):
        raise ApiError(409, "not_on_github", "this repository is not on GitHub, so copy the change instead")
    if not (await github_app(db)).can_open_pulls:
        raise ApiError(409, "app_not_set_up", "Unpack is not connected to GitHub yet, so it can't open pull requests",
                       {"link": "/setup?next=" + back, "label": "Connect GitHub"} if settings.is_local else None)
    who = await github_identity(db, access.user)
    if who is None:
        raise ApiError(409, "account_not_connected", "sign in with GitHub once, so that Unpack can check that you may change this repository",
                       {"link": f"/auth/login?next={back}", "label": "Sign in with GitHub"})
    if not fixes.ALLOWED.fullmatch(fix.path) or ".." in fix.path:
        raise ApiError(400, "not_guidance", "only guidance files can be changed")
    op = dict(fix.body)
    if text is not None and fixes.editable(op):
        if not text.strip():
            raise ApiError(400, "empty_text", "the new text is empty")
        if op["op"] == "header" and len(text) > 1024:
            raise ApiError(400, "too_long", "a description may have at most 1024 characters")
        op["text"] = text
    # One row per fix. The unique key makes a second press find the first one.
    branch = f"unpack/{issue.type.replace('_', '-')}-{fix.public_id[:8].lower().strip('-_')}"
    fresh = (await db.execute(pg_insert(PullRequest).values(
        public_id=new_id(), issue_id=issue.id, fix_id=fix.id, opened_by=access.user.id, branch=branch, path=fix.path, new_hash="", state="opening",
    ).on_conflict_do_nothing().returning(PullRequest.id))).scalar_one_or_none()
    row = (await db.execute(select(PullRequest).where(PullRequest.fix_id == fix.id).with_for_update())).scalar_one()
    if row.state == "closed":
        raise ApiError(409, "closed_before", "this pull request was closed without merging. You can open it again on GitHub.",
                       {"link": row.url, "label": "See it on GitHub"})
    if row.state != "opening":
        return row  # pressed twice
    _ = fresh
    try:
        await _create(db, who, repo, issue, op, row, fix, back)
    except GitHubError as exc:
        await db.rollback()
        log.warning("a pull request could not be opened: GitHub answered %s", exc.status)
        if exc.status == 401:
            raise ApiError(409, "app_not_set_up", "GitHub no longer knows Unpack's app. Was it deleted there?",
                           {"link": "/settings", "label": "Open the settings"}) from exc
        if exc.status in (403, 404):
            raise ApiError(409, "no_permission", "GitHub doesn't allow the Unpack app to do this in the repository") from exc
        if exc.status == 422:
            raise ApiError(409, "refused", "GitHub refused the change. A branch rule may forbid new branches with this name.") from exc
        raise ApiError(503, "github_unavailable", "GitHub can't be reached now; try again") from exc
    except ApiError:
        await db.rollback()
        raise
    audit(db, "pull_opened", user=access.user, team_id=repo.team_id, target=row.url)
    await db.commit()
    return row


async def _create(db: AsyncSession, who: tuple[int, str], repo: Repo, issue: Issue, op: dict[str, Any], row: PullRequest, fix: Fix, back: str) -> None:
    gh = await get_github(db)
    token = await gh.installation_token(await _installation(gh, repo, back))
    base = f"/repos/{repo.owner}/{repo.name}"

    async def _call(method: str, path: str, allow: tuple[int, ...] = (), **kw: Any) -> tuple[Any, int]:
        data, res = await gh.request_json(method, base + path, token=token, allow=allow, **kw)
        return data, res.status_code

    perm, code = await _call("GET", f"/collaborators/{quote(who[1])}/permission", allow=(404,))
    # GitHub accounts can be renamed, and an old name can be taken by someone else: the number decides.
    if code == 404 or perm.get("permission") not in ("admin", "write", "maintain") or (perm.get("user") or {}).get("id") != who[0]:
        raise ApiError(403, "no_write_access", "you need write access to this repository on GitHub")
    info, _ = await _call("GET", "")
    main = info["default_branch"]
    head, _ = await _call("GET", f"/git/ref/heads/{quote(main)}")
    current, code = await _call("GET", f"/contents/{quote(row.path)}", allow=(404,), params={"ref": head["object"]["sha"]})
    raw = base64.b64decode(current["content"]).decode("utf-8") if code == 200 else None
    if raw is None or fixes.file_hash(raw) != fix.base_hash:
        raise ApiError(409, "file_changed", "the file has changed since this was written. Ask for a new suggestion.")
    try:
        changed = fixes.apply(raw, op)
    except ValueError as exc:
        raise ApiError(409, "file_changed", "the text to replace is no longer there. Ask for a new suggestion.") from exc
    if changed == raw:
        raise ApiError(409, "no_change", "the file already says this")

    _, code = await _call("POST", "/git/refs", json={"ref": f"refs/heads/{row.branch}", "sha": head["object"]["sha"]}, allow=(422,))
    if code == 422:
        # Left by a try that stopped half-way? Only a branch of ours, with nothing on it or our own change, is used again.
        there, code = await _call("GET", f"/contents/{quote(row.path)}", allow=(404,), params={"ref": row.branch})
        if code == 404 or base64.b64decode(there["content"]).decode("utf-8") not in (raw, changed):
            raise GitHubError(422, "the branch exists and holds something else")
        written = base64.b64decode(there["content"]).decode("utf-8") == changed
    else:
        written = False
    if not written:
        await _call("PUT", f"/contents/{quote(row.path)}", json={
            "message": f"Update {row.path}", "content": base64.b64encode(changed.encode()).decode(), "sha": current["sha"], "branch": row.branch,
        })
    pull, code = await _call("POST", "/pulls", json={
        "title": f"{issue.title}: update {row.path.rsplit('/', 1)[-1]}", "head": row.branch, "base": main, "body": describe(issue, row.path, await _elsewhere(db, issue)), "draft": False,
    }, allow=(422,))
    if code == 422:
        found, _ = await _call("GET", "/pulls", params={"head": f"{repo.owner}:{row.branch}", "state": "open"})
        if not found:
            raise GitHubError(422, "no pull request was made")
        pull = found[0]
    row.number, row.url, row.state, row.new_hash = pull["number"], pull["html_url"], "open", fixes.file_hash(changed)


async def _elsewhere(db: AsyncSession, issue: Issue) -> bool:
    """Whether the problem was also seen in sessions that worked in other repositories."""
    return (await db.execute(select(SessionFinding.id).join(Session, Session.id == SessionFinding.session_id).where(
        SessionFinding.group_key == issue.group_key, SessionFinding.repo_id == issue.repo_id, Session.repo_id != issue.repo_id).limit(1))).first() is not None


def describe(issue: Issue, path: str, elsewhere: bool = False) -> str:
    """The text of the pull request. It holds counts and the kind of problem, never words from a session: the repo may be public."""
    return (
        f"**Problem:** {issue.title}.\n\n"
        f"**Evidence:** seen in {issue.sessions} AI coding sessions {'that used the agents or rules of this repository' if elsewhere else 'in this repository'}.\n\n"
        f"**Change:** one small edit to `{path}`, which tells the coding agent how to work here.\n\n"
        "**Expected effect:** the problem should be seen less often in sessions that use the new version. "
        "Unpack compares sessions before and after the merge and shows the result.\n\n"
        "Please review the wording before merging. Unpack never merges by itself.\n"
    )


def signature_ok(body: bytes, header: str | None, secret: str) -> bool:
    if not secret or not header:
        return False
    good = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(good, header)


async def on_pull_event(db: AsyncSession, event: dict[str, Any]) -> None:
    pull, info = event.get("pull_request") or {}, event.get("repository") or {}
    row = (await db.execute(
        select(PullRequest).join(Issue, Issue.id == PullRequest.issue_id).join(Repo, Repo.id == Issue.repo_id)
        .where(PullRequest.url == str(pull.get("html_url", "")), PullRequest.number == pull.get("number"),
               Repo.installation_id == (event.get("installation") or {}).get("id")).with_for_update(of=PullRequest)
    )).scalar_one_or_none()
    if row is not None:
        await _follow(db, row, pull, str(info.get("full_name", "")), int(event["installation"]["id"]))


async def _follow(db: AsyncSession, row: PullRequest, pull: dict[str, Any], repo: str, installation: int) -> None:
    """Take over what GitHub says about a pull request, whether GitHub told us or we asked."""
    if row.state == "merged":
        return
    issue = await db.get(Issue, row.issue_id)
    assert issue is not None
    if pull.get("merged"):
        row.state, row.merged_at, issue.status = "merged", now(), "fixed"
        # People may edit the change before merging, so the merged file decides what counts as the new version.
        try:
            gh = await get_github(db)
            token = await gh.installation_token(installation)
            data, _ = await gh.request_json("GET", f"/repos/{repo}/contents/{quote(row.path)}", token=token,
                                            params={"ref": pull["merge_commit_sha"]})
            row.new_hash = fixes.file_hash(base64.b64decode(data["content"]).decode("utf-8"))
        except (GitHubError, KeyError, ValueError):
            log.warning("the merged file could not be read; using the version that was proposed")
    else:
        row.state = "closed" if pull.get("state") == "closed" else "open"


async def follow_pulls_job(payload: dict[str, Any]) -> None:
    """Ask GitHub about pull requests that are not merged yet. A server on localhost gets no messages from GitHub, and any can get lost."""
    async with session_scope() as db:
        ids = (await db.execute(select(PullRequest.id).where(
            PullRequest.number.is_not(None),
            (PullRequest.state == "open") | (PullRequest.state == "closed") & (PullRequest.created_at > now() - timedelta(days=14)),
        ).order_by(PullRequest.id.desc()).limit(200))).scalars().all()
    for pull_id in ids:
        async with session_scope() as db:
            found = (await db.execute(select(PullRequest, Repo).join(Issue, Issue.id == PullRequest.issue_id).join(Repo, Repo.id == Issue.repo_id)
                                      .where(PullRequest.id == pull_id).with_for_update(of=PullRequest, skip_locked=True))).first()
            if found is None or found[1].installation_id is None:
                continue
            row, repo = found
            try:
                gh = await get_github(db)
                token = await gh.installation_token(repo.installation_id)
                name = f"{repo.owner}/{repo.name}"
                pull, _ = await gh.request_json("GET", f"/repos/{name}/pulls/{row.number}", token=token)
                await _follow(db, row, pull, name, repo.installation_id)
            except RateLimited:
                return
            except (GitHubError, httpx.HTTPError) as exc:
                log.warning("a pull request could not be looked up: %s", type(exc).__name__)
