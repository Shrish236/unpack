"""Minimal GitHub OAuth viewer helpers (user profile and repo access checks)."""

from __future__ import annotations

from typing import Any

from .service import GitHubError, GitHubService


async def get_viewer_repo(svc: GitHubService, user_token: str, owner: str, repo: str) -> int:
    """Return HTTP status for the viewer's access check (200 allowed, 404/403 denied, 401 revoked)."""
    _, response = await svc.request_json(
        "GET", f"/repos/{owner}/{repo}", token=user_token, allow=(401, 403, 404)
    )
    return response.status_code


async def get_viewer_user(svc: GitHubService, user_token: str) -> dict[str, Any]:
    data, _ = await svc.request_json("GET", "/user", token=user_token)
    return data


__all__ = [
    "GitHubError",
    "get_viewer_repo",
    "get_viewer_user",
]
