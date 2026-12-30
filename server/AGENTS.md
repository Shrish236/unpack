# server: API and worker

FastAPI, async SQLAlchemy and Postgres. Two programs share the code: the API (`app/main.py`) and the worker (`app/jobs/worker.py`). The license is AGPL-3.0.

| Folder | What it holds |
| --- | --- |
| `app/routers/` | The routes, by subject |
| `app/analysis/` | What happens with results: `ingest.py` stores them, `group.py` counts repeats, `overview.py` and `underneath.py` are Tier 3, `fix.py` suggests, `compare.py` compares before and after |
| `app/jobs/` | The job queue in Postgres and the worker |
| `app/github/` | GitHub access and pull requests |
| `app/deps.py` | Who may see what |
| `migrations/` | Alembic |

## Access

- Every route uses one of the `GUARDS` in `app/deps.py`, or is named in `PUBLIC_ROUTES` with a reason. Add it also to the lists in
  `tests/server/test_access.py`, which tries each route as owner, member, stranger and signed out.
- What a person may not see answers `not_found()`, exactly like something that doesn't exist.
- Only the owner opens a session. A team sees counts and short evidence without names; keep that in every new answer.
- Use the `public_id` in addresses and answers, never the number of the row.
- Raise `ApiError(status, code, message)`. The message is a plain sentence for people.

## Data

- A column with text from a session has the type `Private`, which encrypts it. It can't be searched or sorted in SQL.
- Never log the text of an error from a job or an AI call, only its type. It could hold private data.
- Secrets are removed again on arrival, although the laptop has already done it.
- A change to `app/models.py` needs a migration in the same commit, with `downgrade()`. Make it with
  `alembic -c server/alembic.ini revision --autogenerate -m "what changes"`, read it, and run `alembic -c server/alembic.ini upgrade head` and
  `alembic -c server/alembic.ini check`. Never change a migration that is on `main`.
- A route gets its session with `db: AsyncSession = DB`, never with `Depends(get_db)`: only `DB` commits before the answer is sent. Other code uses
  `session_scope`. Both commit at the end; don't commit in between without a reason.

## Jobs

- A slow task is a job. Add its function to `app/jobs/handlers.py` and queue it with `enqueue`, in the same transaction as the change it follows.
- A job may run twice, and several workers may run at once. Give it a `dedupe_key` where one waiting job is enough.

## AI and GitHub

- `app/analysis/llm.py` is the only way to an AI. It keeps the monthly limit per team, or uses the harness on this computer for a server on localhost.
- Code counts, AI describes. A pattern that names too few sessions is dropped.
- `app/github/pulls.py` only makes new branches and pull requests. It never merges and never writes to a branch that exists.

## Answers that the website reads

When an answer changes, `tests/server/test_website_data.py` fails. If the change is meant, follow "When an expected file no longer fits" in
[tests/README.md](../tests/README.md#when-an-expected-file-no-longer-fits), and change the types in `web/src/api.ts` and the page in the same commit.
