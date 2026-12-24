"""Fixtures for all tests."""

import os

from tests.laptop import home, repo, server  # noqa: F401

# Nothing here may reach a person's own settings, sign-in or Kiro account by accident.
for name in ("UNPACK_STATE_DIR", "UNPACK_CONFIG_PATH", "UNPACK_KIRO_DIR", "UNPACK_KIRO_BIN", "UNPACK_HOME", "UNPACK_SERVER", "UNPACK_CLAUDE_BIN"):
    os.environ.pop(name, None)
