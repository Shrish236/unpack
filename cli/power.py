"""Whether this machine runs on battery now."""

from __future__ import annotations

import platform
import subprocess
import time
from pathlib import Path

SUPPLIES = Path("/sys/class/power_supply")
_known: tuple[float, bool] = (-1e9, False)


def on_battery() -> bool:
    """Asked at most once a minute. False when the system can't tell, and on machines without a battery."""
    global _known
    if time.monotonic() - _known[0] > 60:
        _known = (time.monotonic(), _look())
    return _known[1]


def _look() -> bool:
    try:
        if platform.system() == "Darwin":
            res = subprocess.run(["pmset", "-g", "batt"], capture_output=True, text=True, timeout=5, check=False)
            return "'Battery Power'" in res.stdout
        return any((p / "type").read_text().strip() == "Battery" and (p / "status").read_text().strip() == "Discharging"
                   and _own_battery(p) for p in SUPPLIES.iterdir())
    except (OSError, subprocess.SubprocessError):
        return False


def _own_battery(supply: Path) -> bool:
    """A wireless mouse has a battery too."""
    scope = supply / "scope"
    return not scope.is_file() or scope.read_text().strip() != "Device"
