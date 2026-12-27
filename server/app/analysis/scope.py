"""Which sessions and guidance files are a repository's business.

A session is shown under the repository where the work happened. Its agent, rules and skills may come from another one, which wants to know
how they did. In the texts of a session, a path in such another repository begins with that one's name: "acme/agent-hub:.kiro/...". """

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.sql.elements import ColumnElement

from unpack_core.schema import Finding

from ..models import Repo, Session, SessionRepo


def full_name(repo: Repo) -> str:
    return f"{repo.owner}/{repo.name}"


def _linked(repo_id: int, *where: Any) -> ColumnElement[bool]:
    return select(SessionRepo.session_id).where(SessionRepo.session_id == Session.id, SessionRepo.repo_id == repo_id, *where).exists()


def touching(repo_id: int) -> ColumnElement[bool]:
    """Sessions that worked in the repository, changed something in it, or had its rules."""
    return or_(Session.repo_id == repo_id, _linked(repo_id))


def about(repo_id: int) -> ColumnElement[bool]:
    """Sessions that worked in the repository, or whose agent comes from it."""
    return or_(Session.repo_id == repo_id, _linked(repo_id, SessionRepo.agent.is_(True)))


# A session and its subagents count as one: what a subagent did, the session did.
root: ColumnElement[int] = func.coalesce(Session.part_of, Session.id)


def root_of(s: Session) -> int:
    return int(s.part_of or s.id)


def whole(rows: Iterable[Session]) -> list[Session]:
    """Each session once, without its subagents. A subagent stands for its session where that one isn't among them."""
    rows = list(rows)
    seen = {s.id for s in rows if s.part_of is None}
    out = []
    for s in rows:
        if s.part_of is not None:
            if s.part_of in seen:
                continue
            seen.add(s.part_of)
        out.append(s)
    return out


def strip(text: str, name: str) -> str:
    return re.sub(rf"(?<![\w./-]){re.escape(name)}:", "", text, flags=re.IGNORECASE)


def owner_of(f: Finding, others: dict[str, int | None], own: int) -> int | None:
    """The repository that holds the file a result is about. None: it is not kept here. `others`: names in small letters -> repository."""
    rule = f.data.get("rule")
    path = str(rule.get("path") or "") if isinstance(rule, dict) else str(f.data.get("file") or "")
    name = path.split(":", 1)[0].lower() if ":" in path else ""
    return others.get(name, own)


def local(f: Finding, name: str) -> Finding:
    """The result as the repository itself sees it, with its own paths."""
    if f"{name}:".lower() not in f.model_dump_json().lower():
        return f
    data = dict(f.data)
    if isinstance(data.get("rule"), dict):
        data["rule"] = data["rule"] | {"path": strip(str(data["rule"].get("path") or ""), name)}
    if data.get("file"):
        data["file"] = strip(str(data["file"]), name)
    return f.model_copy(update={"title": strip(f.title, name), "detail": strip(f.detail, name), "target": strip(f.target, name), "data": data})


def guidance_of(guidance: dict[str, Any] | None, session_repo: int, repo: Repo) -> dict[str, Any]:
    """The repository's own files among those that a session had: path -> what is known of it."""
    if session_repo == repo.id:
        return {p: g for p, g in (guidance or {}).items() if not g.get("repo")}
    name = full_name(repo).lower()
    return {strip(p, str(g["repo"])): g for p, g in (guidance or {}).items() if str(g.get("repo") or "").lower() == name}
