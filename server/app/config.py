"""Server configuration loaded from environment variables.

Secrets have no committed defaults. `required_problems()` lists anything missing
or too weak, and the API and worker refuse to start when that list is not empty.
"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_ignore_empty=True, env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # Public URL (localhost or remote server)
    UNPACK_BASE_URL: str = ""

    # Database
    DATABASE_URL: str = ""

    # Repeated problems across sessions
    # Sessions needed for a problem to count as repeated, to judge whether a fix worked, and for figures.
    ISSUE_MIN_SESSIONS: int = Field(default=3, ge=1)
    ISSUE_MIN_SESSIONS_COSTLY: int = 2
    ISSUE_COSTLY_CREDITS: float = 1.0
    GROUP_DELAY_SECONDS: int = 30  # wait for more uploads before grouping again

    # AI writes the suggested fixes. Everything else works without it.
    # With no key, a server on localhost asks the Kiro or Claude Code that is signed in on the same computer.
    LOCAL_AI: Literal["auto", "kiro", "claude", "off"] = "auto"  # auto: Kiro, then Claude Code
    SUGGESTION_MODEL: str = ""  # writes the fixes. Empty: the default model of the harness
    ANALYSIS_MODEL: str = ""  # reviews sessions, on each person's machine. Empty: the default model of their harness. A person can choose another
    # Kiro credits a day on each machine, for all AI work together. A person can choose their own limit.
    DAILY_CREDITS: float = Field(default=100.0, ge=0, le=1000)
    LOCAL_AI_DAILY_USD: float = 5.0  # the same for fixes written by Claude Code, as it counts its cost
    LOCAL_AI_TIMEOUT_S: int = 180
    # Any provider with an OpenAI-style "chat/completions" address works. Choose one that doesn't train on our data.
    LLM_API_KEY: str = ""
    LLM_BASE_URL: str = ""  # such as https://api.example.com/v1
    LLM_PROVIDER: str = ""  # its name, shown to people before they approve a sign-in
    LLM_MODEL: str = ""
    LLM_EXTRA: dict = {}  # more fields for the request, as JSON
    LLM_USD_PER_M_INPUT: float = 1.0  # set the real prices, so that the monthly limit is right
    LLM_USD_PER_M_OUTPUT: float = 5.0
    LLM_MONTHLY_USD_PER_TEAM: float = 2.0
    LLM_TIMEOUT_S: int = 60

    # GitHub. One GitHub App does sign-in and pull requests, and the website creates it with one click.
    # These settings are only for an app that was made by hand; they win over the created one.
    GITHUB_API_URL: str = "https://api.github.com"
    GITHUB_WEB_URL: str = "https://github.com"
    GITHUB_APP_ID: str | None = None
    GITHUB_APP_PRIVATE_KEY_PATH: str = "/secrets/app.pem"
    GITHUB_CLIENT_ID: str | None = None
    GITHUB_CLIENT_SECRET: str | None = None
    GITHUB_APP_SLUG: str = ""
    GITHUB_WEBHOOK_SECRET: str = ""

    # On a public server, only someone who has this code may create the GitHub App (open /setup). Not needed on localhost.
    SETUP_CODE: str = ""

    # Secrets (required, no defaults)
    SESSION_SECRET: str = ""
    TOKEN_ENCRYPTION_KEY: str = ""
    # Storage and worker limits
    DATA_DIR: str = "/data"
    WORKER_CONCURRENCY: int = 2
    MAX_PAYLOAD_COMPRESSED_BYTES: int = 25 * 1024 * 1024
    MAX_PAYLOAD_UNCOMPRESSED_BYTES: int = 150 * 1024 * 1024
    JOB_STUCK_SECONDS: int = 600

    # The CLI
    MIN_CLI_VERSION: str = "0.2.0"
    CLI_RELEASE_FILE: str = ""  # JSON made by packaging/release.py: version, url, sha256, signature
    CLI_DIR: str = "dist/cli"  # wheels served to the install command

    # Local development only: every visitor is signed in as this user.
    DEV_VIEWER_LOGIN: str = ""

    @property
    def is_local(self) -> bool:
        return bool(re.match(r"^https?://(localhost|127\.0\.0\.1)(:\d+)?(/|$)", self.UNPACK_BASE_URL))

    def required_problems(self) -> list[str]:
        """Return a human-readable line for each missing or weak required setting."""
        problems: list[str] = []
        if not self.UNPACK_BASE_URL:
            problems.append("UNPACK_BASE_URL is not set")
        if not self.DATABASE_URL:
            problems.append("DATABASE_URL is not set")
        if self.LLM_API_KEY and not (self.LLM_BASE_URL and self.LLM_PROVIDER and self.LLM_MODEL):
            problems.append("LLM_API_KEY also needs LLM_BASE_URL, LLM_PROVIDER and LLM_MODEL")
        for name in ("SESSION_SECRET",):
            value = getattr(self, name)
            if not value:
                problems.append(f"{name} is not set")
            elif len(value) < 32:
                problems.append(f"{name} must be at least 32 characters")
        local = self.is_local
        if self.DEV_VIEWER_LOGIN and not local:
            problems.append("DEV_VIEWER_LOGIN signs everyone in, so it is only allowed when UNPACK_BASE_URL is localhost")
        if not local and not self.UNPACK_BASE_URL.startswith("https://"):
            problems.append("UNPACK_BASE_URL must start with https:// on a public server")
        if not local and not self.SETUP_CODE and not (self.GITHUB_CLIENT_ID and self.GITHUB_CLIENT_SECRET):
            problems.append("sign-in needs a GitHub App: set SETUP_CODE and create it at /setup, or set GITHUB_CLIENT_ID and GITHUB_CLIENT_SECRET")
        if self.SETUP_CODE and len(self.SETUP_CODE) < 20:
            problems.append("SETUP_CODE must be at least 20 characters")
        if self.GITHUB_APP_ID and not self.GITHUB_WEBHOOK_SECRET:
            problems.append("GITHUB_WEBHOOK_SECRET is needed together with GITHUB_APP_ID")
        if not self.TOKEN_ENCRYPTION_KEY:
            problems.append("TOKEN_ENCRYPTION_KEY is not set")
        else:
            try:
                from cryptography.fernet import Fernet

                for key in self.TOKEN_ENCRYPTION_KEY.split(","):
                    Fernet(key.strip().encode())
            except Exception:
                problems.append("TOKEN_ENCRYPTION_KEY is not a valid Fernet key (or a comma-separated list of them)")
        return problems


settings = Settings()


def require_valid_settings() -> None:
    """Exit with a clear message if required settings are missing. Called at startup."""
    problems = settings.required_problems()
    if problems:
        raise SystemExit("Unpack refuses to start:\n  - " + "\n  - ".join(problems))
