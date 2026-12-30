# server

API and worker of Unpack: FastAPI, async SQLAlchemy, Postgres. Two processes share this code: `app/main.py` serves the API and the built website, and
`app/jobs/worker.py` runs the jobs. AGPL-3.0-only.

## Flow

The CLI uploads a session to `PUT /api/v1/sessions/{id}`. `ingest.py` checks and stores it and queues `group_repo`. The worker groups findings into
issues, then queues `suggest_fix` and `repo_overview`. When a person opens a fix as a pull request, a webhook or the `follow_pulls` job notices the merge,
and `compare.py` compares the sessions before and after.

## Layout

| In `app/` | What it does |
| --- | --- |
| `routers/` | Routes: `ingest.py` and `devices.py` for the CLI; `sessions.py`, `repos.py`, `teams.py` for the website; `auth.py`, `setup.py` for GitHub sign-in and the GitHub App; `public.py` for the webhook and install files |
| `deps.py` | Access rules (`GUARDS`), sessions and rate limits |
| `db.py`, `models.py` | Engine and sessions; the tables |
| `security.py` | Ids, token hashes, and the encrypted column type `Private` |
| `config.py` | Settings from environment variables, see `.env.example` in the root |
| `services.py`, `github/` | GitHub App client, and pull requests |
| `jobs/` | Job queue in Postgres (`queue.py`), job types (`handlers.py`), worker loop (`worker.py`) |
| `storage/` | Encrypted session files on disk |

| In `app/analysis/` | What it does |
| --- | --- |
| `ingest.py` | Validates and stores an upload |
| `group.py` | Findings to issues, by counting |
| `overview.py`, `underneath.py` | Tier 3: patterns in the repository, and causes behind one issue |
| `fix.py` | One suggested change to a guidance file |
| `compare.py` | Before and after a merged fix |
| `scope.py` | Which sessions and files belong to a repository |
| `reanalyse.py`, `retention.py` | "Analyse again"; deleting old data |
| `llm.py`, `local_ai.py` | AI through an API key, or through Kiro or Claude Code on localhost |

`migrations/` holds the Alembic migrations.

## Commands

```bash
make dev-server
make dev-worker
alembic -c server/alembic.ini upgrade head
alembic -c server/alembic.ini check          # models and migrations agree
pytest tests/server
```


## Rules

@AGENTS.md
