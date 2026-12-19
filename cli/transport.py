"""HTTP transport helpers shared by Unpack session watchers."""

from __future__ import annotations

import urllib.parse


class IngestError(RuntimeError):
    """Raised when sending session data to the Unpack server fails."""


def is_local_url(server_url: str) -> bool:
    """Return True if server_url points to localhost / loopback."""
    parsed = urllib.parse.urlparse(server_url)
    host = (parsed.hostname or "").lower()
    return host in {"localhost", "127.0.0.1", "::1"}
