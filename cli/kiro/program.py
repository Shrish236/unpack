"""Finds the Kiro program and the models that it offers. Uses Python alone, because the installer asks before anything is installed."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path


def kiro_binary() -> str | None:
    for cand in (os.environ.get("UNPACK_KIRO_BIN"), shutil.which("kiro-cli"), str(Path.home() / ".local" / "bin" / "kiro-cli")):
        if cand and os.access(cand, os.X_OK):
            return cand
    return None


def offered_models() -> dict[str, float | None]:
    """The models of this Kiro account with their price, as a multiple of a credit. Empty if Kiro doesn't say, as when nobody is signed in."""
    if (binary := kiro_binary()) is None:
        return {}
    try:
        res = subprocess.run([binary, "chat", "--list-models", "--format", "json"], capture_output=True, text=True, timeout=30, check=False,
                             stdin=subprocess.DEVNULL)
        return {str(m["model_id"]): m.get("rate_multiplier") for m in json.loads(res.stdout)["models"]}
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        return {}
