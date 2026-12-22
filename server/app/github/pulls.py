"""Opens a pull request with a suggested fix, and follows its state. Never merges and never writes to an existing branch."""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
from typing import Any
from urllib.parse import quote

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from ..analysis import fix as fixes
from ..config import settings
from ..deps import IssueAccess, audit, now
from ..errors import ApiError
from ..models import Fix, Issue, PullRequest, Repo
from ..security import new_id
from ..services import get_github
from .service import GitHubError, GitHubService

log = logging.getLogger("unpack.github")


def install_link() -> str | None:
    return f"https://github.com/apps/{settings.GITHUB_APP_SLUG}/installations/new" if settings.GITHUB_APP_SLUG else None


async def _installation(gh: GitHubService, repo: Repo) -> int:
    data, res = await gh.request_json("GET", f"/repos/{repo.owner}/{repo.name}/installation", token=gh.app_jwt(), allow=(404,))
    if res.status_code == 404:
        raise ApiError(409, "app_not_installed", "the Unpack GitHub App is not installed on this repository yet", {"install": install_link()})
    repo.installation_id = data["id"]
    return int(data["id"])


async def open_pull(db: AsyncSession, access: IssueAccess, fix: Fix, text: str | None) -> PullRequest:
    issue, repo = access.issue, access.repo
    if not settings.GITHUB_APP_ID:
        raise ApiError(409, "app_not_set_up", "this server has no GitHub App, so it can't open pull requests. Copy the change instead.")
    if not fixes.ALLOWED.fullmatch(fix.path) or ".." in fix.path:
        raise ApiError(400, "not_guidance", "only guidance files can be changed")
    op = dict(fix.body)
    if text is not None and op["op"] != "always_load":
        if not text.strip():
            raise ApiError(400, "empty_text", "the new text is empty")
        op["text"] = text
    # One row per fix. The unique key makes a second press find the first one.
    branch = f"unpack/{issue.type.replace('_', '-')}-{fix.public_id[:8].lower().strip('-_')}"
    fresh = (await db.execute(pg_insert(PullRequest).values(
        public_id=new_id(), issue_id=issue.id, fix_id=fix.id, opened_by=access.user.id, branch=branch, path=fix.path, new_hash="", state="opening",
    ).on_conflict_do_nothing().returning(PullRequest.id))).scalar_one_or_none()
    row = (await db.execute(select(PullRequest).where(PullRequest.fix_id == fix.id).with_for_update())).scalar_one()
    if row.state != "opening":
        return row  # pressed twice
    _ = fresh
    try:
        await _create(db, access, repo, issue, op, row, fix)
    except GitHubError as exc:
        await db.rollback()
        log.warning("a pull request could not be opened: GitHub answered %s", exc.status)
        if exc.status == 0:
            raise ApiError(409, "app_not_set_up", "the GitHub App of this server is not set up") from exc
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


async def _create(db: AsyncSession, access: IssueAccess, repo: Repo, issue: Issue, op: dict[str, Any], row: PullRequest, fix: Fix) -> None:
    gh = get_github()
    token = await gh.installation_token(await _installation(gh, repo))
    base = f"/repos/{repo.owner}/{repo.name}"

    async def _call(method: str, path: str, allow: tuple[int, ...] = (), **kw: Any) -> tuple[Any, int]:
        data, res = await gh.request_json(method, base + path, token=token, allow=allow, **kw)
        return data, res.status_code

    perm, code = await _call("GET", f"/collaborators/{quote(access.user.login)}/permission", allow=(404,))
    # GitHub accounts can be renamed, and an old name can be taken by someone else: the number decides.
    if code == 404 or perm.get("permission") not in ("admin", "write", "maintain") or (perm.get("user") or {}).get("id") != access.user.github_id:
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
        "title": f"{issue.title}: update {row.path.rsplit('/', 1)[-1]}", "head": row.branch, "base": main, "body": describe(issue, row.path), "draft": False,
    }, allow=(422,))
    if code == 422:
        found, _ = await _call("GET", "/pulls", params={"head": f"{repo.owner}:{row.branch}", "state": "open"})
        if not found:
            raise GitHubError(422, "no pull request was made")
        pull = found[0]
    row.number, row.url, row.state, row.new_hash = pull["number"], pull["html_url"], "open", fixes.file_hash(changed)


def describe(issue: Issue, path: str) -> str:
    """The text of the pull request. It holds counts and the kind of problem, never words from a session: the repo may be public."""
    return (
        f"**Problem:** {issue.title}.\n\n"
        f"**Evidence:** seen in {issue.sessions} AI coding sessions in this repository.\n\n"
        f"**Change:** one small edit to `{path}`, which tells the coding agent how to work here.\n\n"
        "**Expected effect:** the problem should be seen less often in sessions that use the new version. "
        "Unpack compares sessions before and after the merge and shows the result.\n\n"
        "Please review the wording before merging. Unpack never merges by itself.\n"
    )


def signature_ok(body: bytes, header: str | None) -> bool:
    if not settings.GITHUB_WEBHOOK_SECRET or not header:
        return False
    good = "sha256=" + hmac.new(settings.GITHUB_WEBHOOK_SECRET.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(good, header)


async def on_pull_event(db: AsyncSession, event: dict[str, Any]) -> None:
    pull, info = event.get("pull_request") or {}, event.get("repository") or {}
    row = (await db.execute(
        select(PullRequest).join(Issue, Issue.id == PullRequest.issue_id).join(Repo, Repo.id == Issue.repo_id)
        .where(PullRequest.url == str(pull.get("html_url", "")), PullRequest.number == pull.get("number"),
               Repo.installation_id == (event.get("installation") or {}).get("id")).with_for_update(of=PullRequest)
    )).scalar_one_or_none()
    if row is None or row.state == "merged":
        return
    issue = await db.get(Issue, row.issue_id)
    assert issue is not None
    if pull.get("merged"):
        row.state, row.merged_at, issue.status = "merged", now(), "fixed"
        # People may edit the change before merging, so the merged file decides what counts as the new version.
        try:
            gh = get_github()
            token = await gh.installation_token(int(event["installation"]["id"]))
            data, _ = await gh.request_json("GET", f"/repos/{info['full_name']}/contents/{quote(row.path)}", token=token,
                                            params={"ref": pull["merge_commit_sha"]})
            row.new_hash = fixes.file_hash(base64.b64decode(data["content"]).decode("utf-8"))
        except (GitHubError, KeyError, ValueError):
            log.warning("the merged file could not be read; using the version that was proposed")
    else:
        row.state = "closed" if pull.get("state") == "closed" else "open"
