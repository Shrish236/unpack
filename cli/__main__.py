"""Allow running the Unpack CLI via `python -m cli`."""

from __future__ import annotations

from .main import main

if __name__ == "__main__":
    raise SystemExit(main())
