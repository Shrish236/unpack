# Unpack

Unpack analyses the sessions of AI coding agents: it finds broken rules, false claims and wasted work, groups what repeats across a repository, suggests
one small change to the agent's rules or skills, and measures whether that change helped. Kiro is supported; other harnesses are planned.

## How it works

1. The **CLI** watches the harness's session logs, converts each to a common format ([ATIF](https://pypi.org/project/atif/)) and removes secrets.
2. It runs the **fixed checks** (code only), then **Tier 1** (AI reads each turn) and **Tier 2** (AI reads the whole session), through the user's own Kiro
   sign-in, and uploads the result.
3. The **API** stores it. The **worker** groups the same problem across sessions; **Tier 3** (AI) looks for patterns in the repository and writes a fix.
4. The **website** shows sessions, repeated problems and fixes. A person can open a fix as a pull request. After the merge, Unpack compares the sessions
   before and after.

More: [docs/how-it-works.md](docs/how-it-works.md).

## Layout

| Folder | What it is |
| --- | --- |
| [`unpack_core/`](unpack_core/CLAUDE.md) | Shared library: session format, Kiro converter, fixed checks, AI questions, secret removal. Used by `cli/` and `server/`. |
| [`cli/`](cli/CLAUDE.md) | The `unpack` CLI and its background service |
| [`server/`](server/CLAUDE.md) | API and worker: FastAPI, async SQLAlchemy, Postgres, Alembic |
| [`web/`](web/CLAUDE.md) | Website: React 19, Vite, TypeScript, TanStack Query |
| [`tests/`](tests/CLAUDE.md) | Tests of the CLI, the core and the server, and the end-to-end tests |
| [`docs/`](docs/CLAUDE.md) | User documentation |
| `packaging/` | The CLI wheel (`packaging/cli`), its installer, and the tool that signs releases |
| `deploy/` | Production setup: Docker Compose, front door, backups |
| `scripts/` | `scripts/score.py` scores the checks on labelled sessions |
| `.github/` | CI, the release workflow, templates for issues and pull requests |

Dependencies point one way: `cli/` and `server/` import `unpack_core/`, which imports neither. The one exception is `server/app/analysis/local_ai.py`,
which uses the CLI's Kiro client on a server that runs on localhost. `web/` talks to the server only over HTTP.

`install.sh` and `uninstall.sh` in the root install and remove everything. `cli/`, `unpack_core/` and `packaging/` are Apache-2.0, the rest is
AGPL-3.0-only ([LICENSING.md](LICENSING.md)).

## Commands

Needs Python 3.12+, Node and Postgres on `localhost:5432` ([setup](CONTRIBUTING.md)).

```bash
make install       # Python and website dependencies
make dev-server    # API on :8000
make dev-worker    # background worker
make dev-ui        # website on :5173, forwards to :8000

make lint          # ruff check
make test          # everything but the end-to-end tests
make test-all      # also the end-to-end and browser tests

pytest tests/test_checks.py -k repeated_read    # one test
```

CI runs lint, migrations, all tests on Python 3.12 and 3.13, the website, the CLI without the server's libraries, and the install commands of the README.
Coverage must stay at 92% or more for Python; the website's limits are in `web/vitest.config.ts`.

## Terms

| Term | Meaning |
| --- | --- |
| Harness | The program that runs a coding agent and keeps its log, such as Kiro |
| Guidance | Files that instruct the agent: steering files, skills, `AGENTS.md` |
| Finding | One problem in one session, with the steps that prove it |
| Issue | The same finding repeated across sessions of a repository |
| Credits | What Kiro charges for AI work. The CLI has a daily limit. |


## Rules

@AGENTS.md
