"""HTTP calls to the Unpack server, with errors sorted by what the caller should do."""

from __future__ import annotations

import gzip
import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from . import __version__

LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


class ApiError(Exception):
    """The server answered, and said no."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message or f"the server answered {status}")
        self.status, self.code = status, code


class Unreachable(Exception):
    """No useful answer: no network, slow, or a server fault. Try again later."""

    def __init__(self, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect could carry the sign-in to another host, so none is followed."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def check_url(url: str) -> None:
    parts = urllib.parse.urlparse(url)
    if parts.scheme != "https" and not (parts.scheme == "http" and parts.hostname in LOCAL_HOSTS):
        raise ValueError(f"{url} is not safe to use: the server address must start with https://")


def call(
    server: str, method: str, path: str, body: Any = None, *, token: str | None = None, timeout: float = 20.0, zip_body: bool = False,
    website: bool = False,
) -> Any:
    check_url(server)
    headers = {"Accept": "application/json", "User-Agent": f"unpack-cli/{__version__}"}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
        if zip_body:
            data = gzip.compress(data, 6)
            headers["Content-Encoding"] = "gzip"
    if website:
        headers["X-Unpack"] = "1"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    host = urllib.parse.urlparse(server).hostname
    handlers: list[Any] = [_NoRedirect()]
    if host in LOCAL_HOSTS:
        handlers.append(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(server.rstrip("/") + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.build_opener(*handlers).open(req, timeout=timeout) as resp:
            raw = resp.read()
            return json.loads(raw) if raw else None
    except urllib.error.HTTPError as exc:
        code = message = ""
        try:
            err = json.loads(exc.read())["error"]
            code, message = str(err["code"]), str(err["message"])
        except (ValueError, KeyError, TypeError, OSError):
            pass
        if exc.code >= 500 or exc.code in (408, 429):
            after = exc.headers.get("Retry-After") or ""
            raise Unreachable(message or f"the server answered {exc.code}", float(after) if after.isdigit() else None) from exc
        raise ApiError(exc.code, code, message) from exc
    except (OSError, ValueError) as exc:  # URLError, timeouts, resets, broken JSON
        raise Unreachable(f"could not reach {server}: {getattr(exc, 'reason', exc)}") from exc


def approve_here(server: str, code: str) -> None:
    """Approve a sign-in on the server of this computer, as its website would."""
    if urllib.parse.urlparse(server).hostname not in LOCAL_HOSTS:
        raise ValueError("only a server on this computer can be approved without a browser")
    call(server, "POST", f"/api/device-requests/{urllib.parse.quote(code)}", {"approve": True}, website=True)
