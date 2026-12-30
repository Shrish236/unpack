"""Finds and removes secrets from text and JSON. Runs in the CLI, and again on the server."""

from __future__ import annotations

import json
import math
import os
import re
from pathlib import Path
from typing import Any

# A key can be cut off by `head` or by the agent itself, so its lines are also known by what stands next to them: a line of
# base64, maybe with a line number or an escaped line break before it. Nothing here goes back (`*+`), so long texts stay quick.
_KEY_GAP = r"(?:\\+[rn]|[\s\"',|:>→]|\d{1,6}(?=\s*[\t|:→]))"
_KEY_START = r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"
_KEY_HEADER = r"(?:Proc-Type|DEK-Info): (?:[^\n\\])*+"
_KEY_LINE = r"[A-Za-z0-9+/]{16,}+=*+"
# The same, read backwards from the END line.
_KEY_BEFORE_END = re.compile(r"(?:(?:[rn]\\+|[\s\"',|:>→]|(?<=[\t|:→ ])\d{1,6}(?=[rn]\\|[^A-Za-z0-9+/]|$))*+=*+(?:(?![rn]\\)[A-Za-z0-9+/]){16,}+)++")
_KEY_END = re.compile(r"-----END [A-Z0-9 ]*PRIVATE KEY-----")

# Specific secret patterns checked before generic assignments/entropy.
SECRET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "private_key",
        re.compile(
            r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"
        ),
    ),
    ("private_key", re.compile(rf"{_KEY_START}(?:{_KEY_GAP}*+(?:{_KEY_HEADER}|{_KEY_LINE}))*+")),
    (
        "connection_string",
        re.compile(
            r"\b(?:postgres(?:ql)?|mysql|mongodb(?:\+srv)?|rediss?|amqps?)://"
            r"[^\s:/@'\"`]*:[^\s@'\"`]+@"
        ),
    ),
    ("aws_access_key", re.compile(r"\b(?:AKIA|ABIA|ACCA|ASIA)[0-9A-Z]{16}\b")),
    (
        "github_token",
        re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9_]{36,}|github_pat_[A-Za-z0-9_]{22,})\b"),
    ),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z\-_]{35}\b")),
    ("anthropic_key", re.compile(r"\bsk-ant-[A-Za-z0-9\-_]{20,}\b")),
    ("openai_key", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9\-_]{32,}\b")),
    ("gitlab_token", re.compile(r"\bglpat-[A-Za-z0-9_\-]{20,}")),
    ("npm_token", re.compile(r"\bnpm_[A-Za-z0-9]{36}\b")),
    ("huggingface_token", re.compile(r"\bhf_[A-Za-z0-9]{30,}\b")),
    ("sendgrid_key", re.compile(r"\bSG\.[A-Za-z0-9_\-]{16,}\.[A-Za-z0-9_\-]{16,}")),
    ("google_oauth", re.compile(r"\b(?:GOCSPX-[A-Za-z0-9_\-]{20,}|ya29\.[A-Za-z0-9_\-]{20,})")),
    ("slack_webhook", re.compile(r"https://hooks\.slack\.com/services/[A-Za-z0-9/]{20,}")),
    ("slack_token", re.compile(r"\b(?:xox[abeoprs]|xapp)-[0-9A-Za-z.\-]{10,}")),
    ("pypi_token", re.compile(r"\bpypi-[A-Za-z0-9_\-]{32,}")),
    ("digitalocean_token", re.compile(r"\bdo[opr]_v1_[a-f0-9]{64}\b")),
    ("stripe_key", re.compile(r"\b(?:sk|pk|rk)_(?:test|live)_[0-9A-Za-z]{24,}\b")),
    (
        "jwt",
        re.compile(
            r"\beyJ[A-Za-z0-9\-_=]{10,}\.eyJ[A-Za-z0-9\-_=]{10,}\.[A-Za-z0-9\-_.+/=]{10,}\b"
        ),
    ),
]

# A key that names a secret: password, DB_PASSWORD, apiKey, "client-secret", GITHUB_TOKEN ...
_SECRET_KEY = (
    r"[A-Za-z0-9_.\-]*(?:password|passwd|passphrase|pwd|secret|api[_\-]?key|access[_\-]?key|"
    r"auth[_\-]?key|private[_\-]?key|token|[_\-]pass)"
)
SECRET_KEY_NAME_RE = re.compile(rf"(?i)^{_SECRET_KEY}$")
_Q = r"\\*[\"']"  # a quote, possibly escaped once or more because it sits inside a JSON string
_NAMED = rf"(?i)(?<![A-Za-z0-9_.\-])((?:{_Q})?{_SECRET_KEY}(?:{_Q})?\s*(?::=|=>|[:=])\s*)"
QUOTED_SECRET_RE = re.compile(
    _NAMED + r"(?P<q>[\"'])(?P<val>(?:\\.|(?!(?P=q))[^\\\n]){4,}?)(?P=q)"
)
ESCAPED_SECRET_RE = re.compile(_NAMED + r"(?P<q>\\+[\"'])(?P<val>(?:(?!(?P=q)).){4,}?)(?P=q)")
PLAIN_SECRET_RE = re.compile(
    rf"(?i)(?<![A-Za-z0-9_.\-])(?P<pre>(?P<key>{_SECRET_KEY})(?:{_Q})?(?P<sep>\s*(?::=|=>|[:=])\s*))"
    r"(?P<val>[^\s\"'`,;}\])\\<]{4,})"
)
FLAG_SECRET_RE = re.compile(
    rf"(?i)((?<!\S)--?{_SECRET_KEY}[ =]+)(?P<q>{_Q})?(?P<val>[^\s\"'`\\]{{4,}})"
)
AUTH_HEADER_RE = re.compile(
    r"(?i)(authorization(?:\\*[\"'])?\s*[:=]\s*(?:\\*[\"'])?\s*(?:(?:bearer|basic|token|digest)\s+)?)"
    r"(?P<val>(?=[A-Za-z0-9._~+/=\-]*\d)[A-Za-z0-9._~+/=\-]{8,})"
)
BEARER_RE = re.compile(r"(?i)(\bbearer\s+)(?P<val>[A-Za-z0-9._~+/=\-]{16,})")
CURL_USER_RE = re.compile(r"(\bcurl\b[^\n|;&]{0,2000}?\s(?:-u|--user)[ =]*[\"']?[^\s:\"']+:)(?P<val>[^\s\"']+)")
MYSQL_PASSWORD_RE = re.compile(r"(\b(?:mysql|mysqldump|mysqladmin|mariadb)\b[^\n|;&]{0,300}?\s-p[\"']?)(?P<val>[^\s\"']{4,})")
NETRC_RE = re.compile(r"(\blogin\s+\S+\s+password\s+)(?P<val>\S{4,})")
COOKIE_RE = re.compile(r"(?i)(\bcookie:\s*)(?P<val>[\w.\-]+=[^\n\"'\\]{4,})")
DOCKER_LOGIN_RE = re.compile(r"(\\*\"auth\\*\"\s*:\s*\\*\")(?P<val>[A-Za-z0-9+/]{16,}={0,2})(?=\\*\")")
URL_LOGIN_RE = re.compile(r"(\b[a-z][a-z0-9+.\-]*://)(?P<val>[^\s/@'\"`<>]+)(?=@[A-Za-z0-9\[])", re.IGNORECASE)
_CODE_VALUE_RE = re.compile(
    r"^(?:\$|%|<|\{|\[|\*+$|x+$|\.{3})|[(\[]|^[A-Za-z_]\w*(?:\.\w+)+$|^(?:str|string|bool|int|bytes|any|optional)\b",
    re.IGNORECASE,
)

# High-entropy token (>= 32 chars) inside an assignment expression.
HIGH_ENTROPY_ASSIGNMENT_RE = re.compile(
    r"([A-Za-z_][A-Za-z0-9_.-]*\s*[:=]\s*[\"']?)([A-Za-z0-9+/=_\-]{32,})([\"']?)"
)

_HEX_SHA_RE = re.compile(r"^[0-9a-fA-F]{32,64}$")
_UUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)

_TRIVIAL_ENV_VALUES = frozenset(
    {
        "true",
        "false",
        "yes",
        "no",
        "none",
        "null",
        "default",
        "changeme",
        "localhost",
        "127.0.0.1",
        "development",
        "production",
        "test",
    }
)


def _shannon_entropy(value: str) -> float:
    if not value:
        return 0.0
    freq: dict[str, int] = {}
    for ch in value:
        freq[ch] = freq.get(ch, 0) + 1
    length = len(value)
    return -sum((count / length) * math.log2(count / length) for count in freq.values())


def _has_mixed_char_classes(value: str) -> bool:
    classes = sum(
        [
            any(c.islower() for c in value),
            any(c.isupper() for c in value),
            any(c.isdigit() for c in value),
            any(c in "+/=_-" for c in value),
        ]
    )
    return classes >= 3


def _is_ignored_env_value(value: str, *, is_process_env: bool) -> bool:
    lowered = value.strip().lower()
    if lowered in _TRIVIAL_ENV_VALUES:
        return True
    if lowered.startswith("[redacted:"):
        return True
    if is_process_env:
        # Skip local filesystem paths, PATH-like lists, and plain host URLs
        if value.startswith(("/", "~/", "./", "http://", "https://")):
            return True
        if os.pathsep in value and "/" in value:
            return True
    return False


class SecretScanner:
    """Scans and redacts secrets from text and nested JSON structures."""

    def __init__(
        self,
        repo_dir: Path | None = None,
        *,
        include_process_env: bool = True,
    ) -> None:
        self.env_file_secrets: list[str] = []
        self.env_var_secrets: list[str] = []
        self._load_secrets(repo_dir, include_process_env=include_process_env)

    def _load_secrets(self, repo_dir: Path | None, *, include_process_env: bool) -> None:
        file_vals: set[str] = set()
        if repo_dir and repo_dir.exists():
            for env_path in sorted(repo_dir.glob(".env*")):
                if not env_path.is_file():
                    continue
                if env_path.name.endswith((".example", ".sample", ".template")):
                    continue
                try:
                    for raw_line in env_path.read_text(
                        encoding="utf-8", errors="ignore"
                    ).splitlines():
                        line = raw_line.strip()
                        if not line or line.startswith("#") or "=" not in line:
                            continue
                        if line.startswith("export "):
                            line = line[len("export ") :].strip()
                        key, _, val = line.partition("=")
                        val = val.strip()
                        # A comment may follow; inside quotes a "#" belongs to the value.
                        if quoted := re.match(r"""(['"])(.*?)(?<!\\)\1\s*(?:#.*)?$""", val):
                            val = quoted[2]
                        elif " #" in val:
                            val = val.split(" #", 1)[0].strip()
                        val = val.strip("'\"")
                        # NAME=payments-api is not a secret: hiding it would garble the session.
                        secret_like = bool(SECRET_KEY_NAME_RE.match(key.strip())) or (
                            len(val) >= 16 and _has_mixed_char_classes(val)
                        )
                        if (
                            secret_like
                            and len(val) >= 6
                            and not _is_ignored_env_value(val, is_process_env=False)
                        ):
                            file_vals.add(val)
                except OSError:
                    pass

        proc_vals: set[str] = set()
        if include_process_env:
            for key, val in os.environ.items():
                upper_key = key.upper()
                if (
                    any(term in upper_key for term in ("KEY", "TOKEN", "SECRET", "PASSWORD"))
                    and len(val) >= 8
                    and val not in file_vals
                    and not _is_ignored_env_value(val, is_process_env=True)
                ):
                    proc_vals.add(val)

        # Longest first so shorter substrings do not break longer secret matches.
        self.env_file_secrets = sorted(file_vals, key=len, reverse=True)
        self.env_var_secrets = sorted(proc_vals, key=len, reverse=True)

    def redact(self, text: str) -> tuple[str, dict[str, int]]:
        """Redact secrets from a string and return (scrubbed_text, redaction_counts)."""
        counts: dict[str, int] = {}
        if not text:
            return text, counts

        def _bump(kind: str, n: int = 1) -> None:
            if n > 0:
                counts[kind] = counts.get(kind, 0) + n

        # 1. Exact typed patterns (PEM blocks, connection strings, provider tokens, JWTs)
        for kind, pattern in SECRET_PATTERNS:
            text, n = pattern.subn(f"[REDACTED:{kind}]", text)
            _bump(kind, n)

        if end := _KEY_END.search(text):  # only the last part of a key was shown
            done, rest = "", text
            while end:
                body = _KEY_BEFORE_END.match(rest[: end.start()][::-1])
                done += rest[: end.start() - (len(body[0]) if body else 0)] + "[REDACTED:private_key]"
                rest = rest[end.end() :]
                _bump("private_key")
                end = _KEY_END.search(rest)
            text = done + rest

        # 2. Exact values from repo .env* files
        for secret in self.env_file_secrets:
            if secret in text:
                n = text.count(secret)
                text = text.replace(secret, "[REDACTED:env_value]")
                _bump("env_value", n)

        # 3. Exact values from secret-named process environment variables
        for secret in self.env_var_secrets:
            if secret in text:
                n = text.count(secret)
                text = text.replace(secret, "[REDACTED:env_var]")
                _bump("env_var", n)

        # 4. Logins in headers, URLs and command flags, then named secrets such as DB_PASSWORD=...
        def _hide(kind: str):
            def _sub(match: re.Match[str]) -> str:
                val = match.group("val")
                if val.startswith(("[REDACTED:", "$", "<")):
                    return match.group(0)
                _bump(kind)
                start = match.start("val") - match.start(0)
                end = match.end("val") - match.start(0)
                whole = match.group(0)
                return f"{whole[:start]}[REDACTED:{kind}]{whole[end:]}"

            return _sub

        text = AUTH_HEADER_RE.sub(_hide("auth_header"), text)
        text = BEARER_RE.sub(_hide("auth_header"), text)
        text = COOKIE_RE.sub(_hide("cookie"), text)
        for login in (CURL_USER_RE, MYSQL_PASSWORD_RE, NETRC_RE, DOCKER_LOGIN_RE):
            text = login.sub(_hide("login"), text)

        def _url_login(match: re.Match[str]) -> str:
            val = match.group("val")
            if "[REDACTED:" in val or (":" not in val and len(val) < 16):
                return match.group(0)  # a plain user name, such as git@host
            return _hide("url_login")(match)

        text = URL_LOGIN_RE.sub(_url_login, text)
        text = FLAG_SECRET_RE.sub(_hide("secret_assignment"), text)

        def _named(match: re.Match[str]) -> str:
            val = match.group("val")
            if val.lower() in _TRIVIAL_ENV_VALUES or val.count(" ") >= 3:
                return match.group(0)
            if "q" in match.groupdict():
                if _CODE_VALUE_RE.match(val) and val[0] in "$%<{*x.":
                    return match.group(0)
            else:
                env_style = match.group("key").isupper() and not match.group("sep").strip("=")
                if _CODE_VALUE_RE.search(val):
                    return match.group(0)
                # In code, `password: value` and `token = token` name a variable, not a secret.
                if not env_style and not any(c.isdigit() for c in val):
                    return match.group(0)
                if val.isdigit() and not env_style:
                    return match.group(0)
            return _hide("secret_assignment")(match)

        text = ESCAPED_SECRET_RE.sub(_named, text)
        text = QUOTED_SECRET_RE.sub(_named, text)
        text = PLAIN_SECRET_RE.sub(_named, text)

        # 5. High-entropy tokens (>= 32 chars) in assignments
        def _replace_entropy(match: re.Match[str]) -> str:
            prefix, val, suffix = match.group(1), match.group(2), match.group(3)
            if val.startswith("[REDACTED:"):
                return match.group(0)
            if _HEX_SHA_RE.match(val) or _UUID_RE.match(val):
                return match.group(0)
            if _has_mixed_char_classes(val) and _shannon_entropy(val) >= 4.3:
                _bump("high_entropy", 1)
                return f"{prefix}[REDACTED:high_entropy]{suffix}"
            return match.group(0)

        text = HIGH_ENTROPY_ASSIGNMENT_RE.sub(_replace_entropy, text)

        return text, counts

    def redact_value(
        self, obj: Any, counts: dict[str, int] | None = None
    ) -> tuple[Any, dict[str, int]]:
        """Recursively redact every string inside a JSON-compatible object."""
        totals = counts if counts is not None else {}

        if isinstance(obj, str):
            if obj[:1] in "{[" and obj[-1:] in "}]" and len(obj) > 2:
                try:
                    nested = json.loads(obj)
                except ValueError:
                    nested = None
                if isinstance(nested, dict | list):  # JSON kept as text, such as tool arguments
                    cleaned = self.redact_value(nested, totals)[0]
                    return (obj if cleaned == nested else json.dumps(cleaned, ensure_ascii=False)), totals
            scrubbed, c = self.redact(obj)
            for k, v in c.items():
                totals[k] = totals.get(k, 0) + v
            return scrubbed, totals
        if isinstance(obj, list):
            return [self.redact_value(item, totals)[0] for item in obj], totals
        if isinstance(obj, dict):
            out: dict[Any, Any] = {}
            for key, value in obj.items():
                name = self.redact(key)[0] if isinstance(key, str) else key
                if (
                    isinstance(key, str)
                    and isinstance(value, str)
                    and len(value) >= 4
                    and SECRET_KEY_NAME_RE.match(key)
                    and value.lower() not in _TRIVIAL_ENV_VALUES
                    and not value.startswith(("[REDACTED:", "$"))
                ):
                    totals["secret_assignment"] = totals.get("secret_assignment", 0) + 1
                    out[name] = "[REDACTED:secret_assignment]"
                else:
                    out[name] = self.redact_value(value, totals)[0]
            return out, totals
        return obj, totals

    def redact_json_line(
        self, line: str, counts: dict[str, int] | None = None
    ) -> tuple[str | None, dict[str, int]]:
        """Clean one JSONL line value by value, so the result is always valid JSON.

        A line that is not JSON is dropped (None): it can't be cleaned safely.
        """
        totals = counts if counts is not None else {}
        try:
            obj = json.loads(line)
        except ValueError:
            return None, totals
        cleaned, totals = self.redact_value(obj, totals)
        return json.dumps(cleaned, ensure_ascii=False, separators=(",", ":")), totals
