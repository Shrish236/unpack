"""Sign-in on this machine: device login, safe token storage and refresh."""

from __future__ import annotations

import fcntl
import json
import logging
import platform
import socket
import subprocess
import time
import webbrowser
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

from . import api, paths

log = logging.getLogger("unpack.auth")
KEYRING_SERVICE = "unpack"


class SignedOut(Exception):
    """There is no working sign-in. The user must run `unpack login`."""


def _keyring() -> Any | None:
    """The system key store, or None where there is no safe one (then a 0600 file is used)."""
    if paths.load_config().get("token_store") == "file":
        return None
    try:
        import keyring
        from keyring.backends import fail, null

        backend = keyring.get_keyring()
        if isinstance(backend, (fail.Keyring, null.Keyring)) or "plaintext" in type(backend).__name__.lower():
            return None
        return keyring
    except Exception:  # a broken key store must not stop sign-in
        return None


class TokenStore:
    def __init__(self, server: str) -> None:
        self.server = server
        self.file = paths.state_dir() / "sign-in.json"

    def load(self) -> dict[str, Any] | None:
        raw = None
        if ring := _keyring():
            try:
                raw = ring.get_password(KEYRING_SERVICE, self.server)
            except Exception:
                log.warning("the system key store could not be read")
        if raw is None:
            try:
                raw = json.loads(self.file.read_text(encoding="utf-8")).get(self.server)
            except (OSError, ValueError, AttributeError):
                return None
        try:
            data = json.loads(raw) if raw else None
        except ValueError:
            return None
        return data if isinstance(data, dict) else None

    def save(self, tokens: dict[str, Any]) -> str:
        """Returns where it was stored: "key store" or "file"."""
        raw = json.dumps(tokens)
        if ring := _keyring():
            try:
                ring.set_password(KEYRING_SERVICE, self.server, raw)
                if ring.get_password(KEYRING_SERVICE, self.server) == raw:
                    self._drop_file()
                    return "key store"
            except Exception:
                log.warning("the system key store refused the sign-in; using a private file")
        paths.write_private(self.file, json.dumps({self.server: raw}))
        return "file"

    def _drop_file(self) -> None:
        self.file.unlink(missing_ok=True)

    def clear(self) -> None:
        if ring := _keyring():
            try:
                ring.delete_password(KEYRING_SERVICE, self.server)
            except Exception:
                log.debug("nothing was stored in the key store")
        self._drop_file()


@contextmanager
def _refresh_lock() -> Iterator[None]:
    """Only one process refreshes at a time, because each refresh token works once."""
    path = paths.state_dir() / "refresh.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        yield


def _with_expiry(answer: dict[str, Any]) -> dict[str, Any]:
    return {
        "access_token": answer["access_token"], "refresh_token": answer["refresh_token"],
        "expires_at": time.time() + float(answer["expires_in"]),
    }


def access_token(server: str, *, rejected: str | None = None) -> str:
    """A working access token. `rejected` is one the server just refused."""
    store = TokenStore(server)

    def _usable() -> str | None:
        tokens = store.load()
        if tokens is None:
            raise SignedOut
        good = tokens["expires_at"] > time.time() + 60 and tokens["access_token"] != rejected
        return tokens["access_token"] if good else None

    if token := _usable():
        return token
    with _refresh_lock():
        if token := _usable():  # another process refreshed while we waited
            return token
        tokens = store.load()
        assert tokens is not None
        try:
            answer = api.call(server, "POST", "/api/v1/token/refresh", {"refresh_token": tokens["refresh_token"]})
        except api.ApiError as exc:
            if exc.status in (400, 401, 403):
                store.clear()
                raise SignedOut from exc
            raise
        fresh = _with_expiry(answer)
        store.save(fresh)
        return fresh["access_token"]


def authed(server: str, method: str, path: str, body: Any = None, **kwargs: Any) -> Any:
    """A signed-in call that refreshes once if the token was refused."""
    token = access_token(server)
    try:
        return api.call(server, method, path, body, token=token, **kwargs)
    except api.ApiError as exc:
        if exc.status != 401:
            raise
    return api.call(server, method, path, body, token=access_token(server, rejected=token), **kwargs)


def login(server: str, invite: str | None = None, *, say: Callable[[str], None] = print, open_browser: bool = True, here: bool = False,
          sleep: Callable[[float], None] = time.sleep) -> str:
    """Sign in by approving a short code in the browser. Returns where the sign-in was stored.

    `here`: the server runs on this computer, where everyone who can open its page is signed in anyway, so nobody is asked."""
    start = api.call(server, "POST", "/api/v1/device/code", {
        "device_name": socket.gethostname()[:80], "os": f"{platform.system()} {platform.release()}"[:80], "invite": invite,
    })
    link = start["verification_uri_complete"]
    if here:
        api.approve_here(server, start["user_code"])
        open_browser = False
    else:
        say(f"\nOpen this page to sign in and approve this machine:\n\n  {link}\n\nCheck that the page shows this code: {start['user_code']}\n")
    if open_browser:
        try:
            webbrowser.open(link)
        except Exception:
            log.debug("no browser could be opened")
    wait = 0.0 if here else float(start["interval"])
    deadline = time.monotonic() + float(start["expires_in"])
    while time.monotonic() < deadline:
        sleep(wait)
        try:
            answer = api.call(server, "POST", "/api/v1/device/token", {"device_code": start["device_code"]})
            return TokenStore(server).save(_with_expiry(answer))
        except api.Unreachable:
            continue
        except api.ApiError as exc:
            if here and exc.code == "authorization_pending":
                raise SignedOut("The server on this computer did not accept the sign-in.") from exc
            if exc.code == "slow_down":
                wait += 5
            elif exc.code == "access_denied":
                raise SignedOut("The request was turned down in the browser.") from exc
            elif exc.code != "authorization_pending":
                raise SignedOut(str(exc)) from exc
    raise SignedOut("The code expired before it was approved. Run `unpack login` again.")


def logout(server: str) -> bool:
    """Forget the sign-in here and end it on the server. True when the server confirmed it."""
    done = False
    try:
        authed(server, "POST", "/api/v1/device/logout")
        done = True
    except (SignedOut, api.ApiError, api.Unreachable):
        pass
    TokenStore(server).clear()
    return done


def notify(title: str, text: str) -> None:
    """A desktop notification, if this system can show one."""
    try:
        if platform.system() == "Darwin":
            script = "on run a\ndisplay notification (item 2 of a) with title (item 1 of a)\nend run"
            subprocess.run(["osascript", "-e", script, title, text], capture_output=True, timeout=10, check=False)
        else:
            subprocess.run(["notify-send", title, text], capture_output=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        pass
