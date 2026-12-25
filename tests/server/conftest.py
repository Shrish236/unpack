"""Shared fixtures: test settings, Postgres schema, and signed-in people and laptops."""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta

# Settings are read at import time, so the test environment is set before any server module loads.
# Each pytest-xdist worker gets its own database, so workers can truncate tables without touching each other.
_WORKER = os.environ.get("PYTEST_XDIST_WORKER", "main")
_TEST_DB = f"unpack_test_{_WORKER}".replace("-", "_")


def _ensure_database(name: str) -> None:
    import psycopg2

    conn = psycopg2.connect(host="localhost", port=5432, user="unpack", password="unpackpass", dbname="postgres")
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,))
        if cur.fetchone() is None:
            cur.execute(f'CREATE DATABASE "{name}" OWNER unpack')
    conn.close()


_ensure_database(_TEST_DB)
# Forced, not defaulted: a shell that exports these must not send tests to a shared database or a real server.
os.environ["UNPACK_BASE_URL"] = "https://unpack.test"
os.environ["DATABASE_URL"] = f"postgresql://unpack:unpackpass@localhost:5432/{_TEST_DB}"
os.environ.setdefault("SESSION_SECRET", "test_session_secret_value_that_is_long_enough_32")
os.environ.setdefault("TOKEN_ENCRYPTION_KEY", "Yx4bq7Pn1hjVQ1xq0mD3xV0aXlYl7vHk1m3Pz0cQe6U=")
os.environ["DATA_DIR"] = f"/tmp/unpack-test-data-{_WORKER}"
os.environ |= {"LLM_API_KEY": "", "LLM_BASE_URL": "https://ai.test/v1", "LLM_PROVIDER": "Test", "LLM_MODEL": "m"}
os.environ["DEV_VIEWER_LOGIN"] = ""
os.environ |= {"GITHUB_APP_ID": "", "GITHUB_CLIENT_ID": "", "GITHUB_CLIENT_SECRET": "", "SETUP_CODE": "", "LOCAL_AI": "auto"}

import httpx
import pytest
from sqlalchemy import select, text

from server.app.config import settings
from server.app.db import Base, get_engine, reset_engine, session_scope
from server.app.deps import SESSION_COOKIE, personal_team
from server.app.main import app
from server.app.models import Device, Member, Team, User, WebSession
from server.app.security import hash_token, new_id

from .stand_ins import ai, github  # noqa: F401  (fixtures)


@pytest.fixture(autouse=True)
def _isolated_data_dir(tmp_path, monkeypatch):
    """Every test gets its own isolated DATA_DIR for stored transcripts."""
    monkeypatch.setattr(settings, "DATA_DIR", str(tmp_path / "data"))
    yield


_schema_built = False


@pytest.fixture
async def db_ready():
    """Fresh schema on the test database for every test (tables are truncated, not dropped).

    The schema is rebuilt once per worker: create_all never alters an existing table, so a database built
    from older models would keep dropped columns and miss new ones.
    """
    global _schema_built
    reset_engine()
    async with get_engine().begin() as conn:
        if not _schema_built:
            await conn.execute(text("DROP SCHEMA IF EXISTS public CASCADE"))
            await conn.execute(text("CREATE SCHEMA public"))
            _schema_built = True
        await conn.run_sync(Base.metadata.create_all)
        names = ", ".join(f'"{t.name}"' for t in Base.metadata.sorted_tables)
        await conn.execute(text(f"TRUNCATE {names} RESTART IDENTITY CASCADE"))
    yield
    await get_engine().dispose()
    reset_engine()


class Person:
    """A user with a browser and, if asked, a laptop."""

    def __init__(self, user_id: int, login: str, cookie: str) -> None:
        self.id, self.login = user_id, login
        self.web = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://unpack.test", headers={"X-Unpack": "1"},
                                     cookies={SESSION_COOKIE: cookie})

    async def laptop(self, team: str | None = None) -> httpx.AsyncClient:
        token = f"upa_{new_id()}"
        async with session_scope() as db:
            team_id = (await db.execute(select(Team.id).where(Team.public_id == team))).scalar_one() if team else None
            db.add(Device(public_id=new_id(), user_id=self.id, team_id=team_id, name="laptop", access_hash=hash_token(token),
                          access_expires_at=datetime.now(UTC) + timedelta(hours=1)))
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://unpack.test",
                                 headers={"Authorization": f"Bearer {token}", "User-Agent": "unpack-cli/0.2.0"})


async def make_person(login: str, github_id: int) -> Person:
    cookie = f"web_{new_id()}"
    async with session_scope() as db:
        user = User(github_id=github_id, login=login)
        db.add(user)
        await db.flush()
        await personal_team(db, user)
        db.add(WebSession(id=hash_token(cookie), user_id=user.id, expires_at=datetime.now(UTC) + timedelta(days=1)))
        return Person(user.id, login, cookie)


async def make_team(name: str, admin: Person, *members: Person) -> str:
    async with session_scope() as db:
        team = Team(public_id=new_id(), name=name)
        db.add(team)
        await db.flush()
        db.add(Member(team_id=team.id, user_id=admin.id, role="admin"))
        db.add_all([Member(team_id=team.id, user_id=m.id, role="member") for m in members])
        return team.public_id


@pytest.fixture
async def ana(db_ready):
    return await make_person("ana", 101)


@pytest.fixture
async def ben(db_ready):
    return await make_person("ben", 102)


@pytest.fixture
async def eve(db_ready):
    return await make_person("eve", 103)


@pytest.fixture
async def anon(db_ready):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://unpack.test", headers={"X-Unpack": "1"}) as c:
        yield c
