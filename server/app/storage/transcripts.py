"""Local-disk TranscriptStore for gzipped scrubbed turn bundles (swappable to object storage later)."""

from __future__ import annotations

import gzip
import json
from pathlib import Path
from typing import Any

from ..config import settings


def _safe_segment(value: str) -> str:
    return "".join(ch if ch.isalnum() or ch in ("_", "-") else "_" for ch in value)[:80] or "unknown"


class TranscriptStore:
    """Stores one gzipped JSON bundle per ingested turn under `DATA_DIR/transcripts/`."""

    def __init__(self, root: Path | None = None) -> None:
        self._root = root

    @property
    def root(self) -> Path:
        return (self._root or Path(settings.DATA_DIR)) / "transcripts"

    def write_turn(
        self,
        *,
        repo_id: int,
        external_session_id: str,
        turn_index: int,
        payload: dict[str, Any],
    ) -> str:
        sess_dir = self.root / str(repo_id) / _safe_segment(external_session_id)
        sess_dir.mkdir(parents=True, exist_ok=True)
        path = sess_dir / f"t{turn_index:04d}.json.gz"
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        path.write_bytes(gzip.compress(raw))
        return str(path)

    def read_turn(self, uri: str) -> dict[str, Any]:
        raw = gzip.decompress(Path(uri).read_bytes())
        return json.loads(raw.decode("utf-8"))
