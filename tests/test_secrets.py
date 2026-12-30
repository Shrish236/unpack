"""Tests for unpack_core.secrets."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pytest

from unpack_core.secrets import SecretScanner


class TestSecretScanner(unittest.TestCase):
    def test_regex_patterns_and_full_pem_block(self) -> None:
        pem = (
            "-----BEGIN RSA PRIVATE KEY-----\n"
            "MIIEpAIBAAKCAQEA0123456789abcdef\n"
            "secretBodyLineThatMustNeverLeak99\n"
            "-----END RSA PRIVATE KEY-----"
        )
        gh_tok = "ghp_" + "A" * 36
        google_key = "AIza" + "B" * 35
        aws_key = "AKIA" + "C" * 16
        anth_key = "sk-ant-" + "D" * 28
        openai_key = "sk-" + "E" * 36
        slack_tok = "xoxb-1234567890-abcdef123456"
        stripe_key = "sk_live_" + "F" * 26
        jwt_tok = (
            "eyJhbGciOiJIUzI1NiJ9."
            "eyJzdWIiOiIxMjM0NTY3ODkwIn0."
            "SflKxwRJSMeKKF2QT4fwpMeJf36POk6y"
        )
        conn = "postgresql://admin:Sup3rS3cret!@db.example.com:5432/prod"
        assign = 'password = "my_plaintext_pw_123"'

        sample = f"{pem}\n{gh_tok}\n{google_key}\n{aws_key}\n{anth_key}\n{openai_key}\n{slack_tok}\n{stripe_key}\n{jwt_tok}\n{conn}\n{assign}"

        scanner = SecretScanner(repo_dir=None, include_process_env=False)
        redacted, counts = scanner.redact(sample)

        for leaked in (
            "secretBodyLineThatMustNeverLeak99",
            gh_tok,
            google_key,
            aws_key,
            anth_key,
            openai_key,
            slack_tok,
            stripe_key,
            jwt_tok,
            "Sup3rS3cret!",
            "my_plaintext_pw_123",
        ):
            self.assertNotIn(leaked, redacted)

        self.assertEqual(counts["private_key"], 1)
        self.assertEqual(counts["github_token"], 1)
        self.assertEqual(counts["google_api_key"], 1)
        self.assertEqual(counts["aws_access_key"], 1)
        self.assertEqual(counts["anthropic_key"], 1)
        self.assertEqual(counts["openai_key"], 1)
        self.assertEqual(counts["slack_token"], 1)
        self.assertEqual(counts["stripe_key"], 1)
        self.assertEqual(counts["jwt"], 1)
        self.assertEqual(counts["connection_string"], 1)
        self.assertEqual(counts["secret_assignment"], 1)

    def test_env_files_and_process_env_and_recursive_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / ".env").write_text(
                "CUSTOM_DB_PASS=ultra_secret_db_value\nSHORT=abc\nFLAG=true\n",
                encoding="utf-8",
            )
            (repo / ".env.example").write_text(
                "EXAMPLE_VAL=do_not_load_from_example\n",
                encoding="utf-8",
            )

            with mock.patch.dict(
                os.environ,
                {
                    "MY_CUSTOM_API_TOKEN": "proc_secret_token_987654",
                    "SSH_KEY_PATH": "/Users/dev/.ssh/id_rsa",
                },
                clear=False,
            ):
                scanner = SecretScanner(repo_dir=repo, include_process_env=True)
                obj = {
                    "lines": [
                        {
                            "content": "Using ultra_secret_db_value and proc_secret_token_987654",
                            "path": "/Users/dev/.ssh/id_rsa",
                            "example": "do_not_load_from_example",
                        }
                    ]
                }
                scrubbed, counts = scanner.redact_value(obj)

            entry = scrubbed["lines"][0]
            self.assertNotIn("ultra_secret_db_value", entry["content"])
            self.assertNotIn("proc_secret_token_987654", entry["content"])
            self.assertIn("[REDACTED:env_value]", entry["content"])
            self.assertIn("[REDACTED:env_var]", entry["content"])
            # Process env file paths and .env.example placeholders are NOT redacted
            self.assertEqual(entry["path"], "/Users/dev/.ssh/id_rsa")
            self.assertEqual(entry["example"], "do_not_load_from_example")
            self.assertEqual(counts.get("env_value"), 1)
            self.assertEqual(counts.get("env_var"), 1)

    def test_high_entropy_redacts_secrets_but_ignores_shas_and_uuids(self) -> None:
        scanner = SecretScanner(repo_dir=None, include_process_env=False)
        high_ent = "aB3dE6fG9hI2jK5lM8nO1pQ4rS7tU0vW3xY6zA9bC2dE"
        git_sha = "808199f1234567890abcdef1234567890abcdef1"
        uuid_val = "60f88577-c514-40f4-8a96-718010ef608e"

        text = (
            f'signing_material = "{high_ent}"\n'
            f'commit_sha = "{git_sha}"\n'
            f'session_id = "{uuid_val}"\n'
        )
        scrubbed, counts = scanner.redact(text)
        self.assertNotIn(high_ent, scrubbed)
        self.assertIn("[REDACTED:high_entropy]", scrubbed)
        self.assertIn(git_sha, scrubbed)
        self.assertIn(uuid_val, scrubbed)
        self.assertEqual(counts.get("high_entropy"), 1)


if __name__ == "__main__":
    unittest.main()


def _scan(text: str) -> str:
    return SecretScanner(repo_dir=None, include_process_env=False).redact(text)[0]


@pytest.mark.parametrize(
    "text",
    [
        "DB_PASSWORD={s}",
        "export MYSQL_PWD={s}",
        'config = {{"password": "{s}"}}',
        "{{'client-secret': '{s}'}}",
        '{{\\"password\\": \\"{s}\\"}}',
        '{{\\\\\\"apiKey\\\\\\": \\\\\\"{s}\\\\\\"}}',
        "Authorization: Bearer {s}",
        "curl -H 'authorization: Basic {s}' https://x.test",
        "curl -u admin:{s} https://x.test",
        "git clone https://bot:{s}@github.com/acme/app.git",
        "redis://:{s}@cache:6379/0",
        "mysql --password={s} -h db",
        "deploy --api-key {s}",
        "aws_secret_access_key = {s}",
        "password: {s}",
        "Bearer {s}{s}",
    ],
)
def test_named_secrets_are_removed(text: str) -> None:
    secret = "Hunter2correctH0rse"
    assert secret not in _scan(text.format(s=secret))


@pytest.mark.parametrize(
    "text",
    [
        "max_tokens: 4096",
        "def login(user: str, password: str) -> bool:",
        "token = get_token(request)",
        "self.password = password",
        "secret = os.environ['X']",
        "password=$DB_PASSWORD",
        "commit 3801e20c1d2e3f405162738495a6b7c8d9e0f1a2",
        "src/auth/token_store.py:14: token = settings.token",
        "git@github.com:acme/app.git",
        "https://github.com/acme/app/pull/3",
        "the password must be at least 8 characters",
    ],
)
def test_normal_code_is_left_alone(text: str) -> None:
    assert _scan(text) == text


def test_json_lines_stay_valid_and_clean() -> None:
    inner = json.dumps({"env": 'PASSWORD="ab\\"cd1234"', "token": "s3cretvalue"})
    line = json.dumps({"payload": {"arguments": inner, "content": 'pw: "x"\nDB_PASSWORD=zzTop99!'}})
    scanner = SecretScanner(repo_dir=None, include_process_env=False)
    out, counts = scanner.redact_json_line(line)
    assert out is not None
    text = json.dumps(json.loads(out))
    assert "s3cretvalue" not in text and "zzTop99" not in text and "cd1234" not in text
    assert sum(counts.values()) >= 3
    assert scanner.redact_json_line('{"half": ')[0] is None


_BEGIN, _END = "-----BEGIN RSA " + "PRIVATE KEY-----", "-----END RSA " + "PRIVATE KEY-----"
_KEY = [f"{n:02}Ab+/" * 10 + "wxYZ" for n in range(20)]  # 64 characters a line, like a real one


@pytest.mark.parametrize("shown", [
    [_BEGIN, *_KEY[:9]],
    [f"{n}\t{x}" for n, x in enumerate([_BEGIN, *_KEY[:9]], 1)],
    [f"  {n} | {x}" for n, x in enumerate([_BEGIN, *_KEY[:9]], 1)],
    [_BEGIN, "Proc-Type: 4,ENCRYPTED", "DEK-Info: AES-128-CBC,00FF", "", *_KEY[:9]],
    [_BEGIN, *_KEY[:4], _KEY[4][:30]],
    [*_KEY[11:], _END],
    [f"{n}\t{x}" for n, x in enumerate([*_KEY[11:], _END], 12)],
])
def test_a_private_key_that_is_only_partly_shown_is_removed(shown: list[str]) -> None:
    for text in ("\n".join(["$ show key", *shown, "done"]), "KEY=\"" + "\\n".join(shown)):
        out = _scan(text)
        assert not [x for x in _KEY if x[:30] in out] and "[REDACTED:private_key]" in out
    assert _scan("\n".join(["$ show key", *shown, "done"])).startswith("$ show key\n") and _scan("\n".join([*shown, "done"])).endswith("done")


def test_text_around_a_key_marker_stays() -> None:
    assert _scan(f"The file starts with {_BEGIN}, then come the lines.\nNothing else.") == "The file starts with [REDACTED:private_key], then come the lines.\nNothing else."
    long = "\n".join(_KEY * 2000)  # no marker, so it is not a key; and it must not take long
    assert _scan(long) == long


@pytest.mark.parametrize("text", [
    "pypi-" + "AgEIcHlwaS5vcmc{s}{s}{s}", "dop_v1_" + "0a1b2c3d" * 8, "xapp-" + "1-A012-345-{s}", "xoxe-" + "1-{s}", "mysql -u root -p{s} shop", "mysqldump -h db -p'{s}' shop",
    "curl -H 'Cookie: session={s}; theme=dark' https://x.test", "Set-Cookie: sid={s}; Path=/", '{{"auths": {{"x.test": {{"auth": "{s}{s}=="}}}}}}', "machine x.test login me password {s}",
])
def test_more_kinds_of_secrets_are_removed(text: str) -> None:
    secret = "Hunter2correctH0rse"
    out = _scan(text.format(s=secret))
    assert secret not in out and "0a1b2c3d" not in out and "[REDACTED:" in out


@pytest.mark.parametrize("text", [
    "mysql -u root -P 3306 shop", "Cookie: the banner asks for consent", "a login page and a password field", '"auth": "required"', "pypi-publish", "mkdir -parents; mysql -p",
])
def test_words_that_only_look_like_those_stay(text: str) -> None:
    assert _scan(text) == text


@pytest.mark.parametrize("word", ["mysql a ", "curl a ", "login ", "cookie: "])
def test_a_long_line_does_not_hold_up_the_scan(word: str) -> None:
    import time

    start = time.monotonic()
    _scan(word * 8000)
    assert time.monotonic() - start < 5
