"""Encrypted files with the full text of sessions. Local disk for now; a cloud bucket needs only this class."""

from __future__ import annotations

import gzip
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from ..config import settings
from ..security import decrypt, encrypt, new_id


class BlobStore:
    """Files live under one folder per team."""

    @property
    def root(self) -> Path:
        return Path(settings.DATA_DIR) / "sessions"

    def _path(self, name: str) -> Path:
        if not re.fullmatch(r"\d+/[\w-]{10,60}", name):
            raise ValueError("not a stored file name")
        return self.root / name

    def write(self, team_id: int, value: Any) -> str:
        """Always a new name, so a reader never sees half of an old and a new version."""
        name = f"{team_id}/{new_id()}"
        path = self._path(name)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        data = encrypt(gzip.compress(json.dumps(value).encode(), 6))
        fd, tmp = tempfile.mkstemp(dir=path.parent)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
        return name

    def read(self, name: str) -> Any:
        return json.loads(gzip.decompress(decrypt(self._path(name).read_bytes())))

    def delete(self, name: str | None) -> None:
        if name:
            self._path(name).unlink(missing_ok=True)


blobs = BlobStore()
