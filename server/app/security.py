"""Random ids, token hashes and encryption."""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
from functools import lru_cache
from typing import Any

from cryptography.fernet import Fernet, MultiFernet
from sqlalchemy import LargeBinary
from sqlalchemy.types import TypeDecorator

from .config import settings

CODE_LETTERS = "BCDFGHJKLMNPQRSTVWXZ"  # no vowels and no look-alikes, so codes are easy to read and never words


def new_id() -> str:
    return secrets.token_urlsafe(16)


def new_token(prefix: str) -> str:
    return prefix + secrets.token_urlsafe(32)


def new_user_code() -> str:
    raw = "".join(secrets.choice(CODE_LETTERS) for _ in range(8))
    return f"{raw[:4]}-{raw[4:]}"


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def keyed_hash(*parts: str) -> str:
    """A hash that can't be guessed back without the server's key. For grouping private values."""
    return hmac.new(settings.SESSION_SECRET.encode(), "\0".join(parts).encode(errors="replace"), hashlib.sha256).hexdigest()[:32]


@lru_cache(maxsize=4)
def _keys(raw: str) -> MultiFernet:
    """The first key encrypts; all of them can decrypt, so a key can be replaced without downtime."""
    return MultiFernet([Fernet(k.strip().encode()) for k in raw.split(",") if k.strip()])


def encrypt(data: bytes) -> bytes:
    return _keys(settings.TOKEN_ENCRYPTION_KEY).encrypt(data)


def decrypt(data: bytes) -> bytes:
    return _keys(settings.TOKEN_ENCRYPTION_KEY).decrypt(data)


class Private(TypeDecorator):
    """A JSON value that is encrypted in the database. It can't be searched or sorted there."""

    impl = LargeBinary
    cache_ok = True

    def process_bind_param(self, value: Any, dialect: Any) -> bytes | None:
        return None if value is None else encrypt(json.dumps(value).encode())

    def process_result_value(self, value: bytes | None, dialect: Any) -> Any:
        return None if value is None else json.loads(decrypt(value))
