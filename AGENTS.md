# For coding agents (and people)

Unpack finds what goes wrong in sessions of AI coding agents and helps to fix it. `cli/` runs on laptops, `server/` and `web/` show the results, and
`unpack_core/` is used by both. The laptop program must work without the server's libraries.

These rules hold everywhere. Read the file of each folder you work in as well:

| Folder | What it is | Its rules |
| --- | --- | --- |
| `unpack_core/` | Session format, converters, fixed checks, AI questions, secret removal | [unpack_core/AGENTS.md](unpack_core/AGENTS.md) |
| `cli/` | The laptop program `unpack` | [cli/AGENTS.md](cli/AGENTS.md) |
| `server/` | API and worker: FastAPI, SQLAlchemy, Postgres | [server/AGENTS.md](server/AGENTS.md) |
| `web/` | The website: React, Vite, TypeScript | [web/AGENTS.md](web/AGENTS.md) |
| `tests/` | All tests except those of the website | [tests/AGENTS.md](tests/AGENTS.md) |
| `docs/` | Documents for users | [docs/AGENTS.md](docs/AGENTS.md) |

## Commands

| Command | What it does |
| --- | --- |
| `make install` | Install everything for development |
| `make lint` | Ruff. There is no formatter: don't run `ruff format`, it would rewrite most files. |
| `make test` | All tests but the end-to-end ones. Needs Postgres, see [tests/README.md](tests/README.md). |
| `pytest tests/test_checks.py -k repeated_read` | One test, while you work |
| `make test-all` | Also whole stories with the real programs and a browser |

[CONTRIBUTING.md](CONTRIBUTING.md) says how to run Unpack from the source.

## The tests describe what Unpack does today. Keep it that way.

- Before you change something, find its tests. `tests/README.md` says where they are.
- Run `make lint test` before each commit, and `make test-all` when more than one part is involved.
- When a test fails after your change, the change is wrong until you can say why the old behaviour should go. Don't edit, skip or delete a test,
  lower a coverage limit, or run `make update-mocks` to get rid of a failure.
- If the behaviour is meant to change, change the test in the same commit and name the old and the new behaviour in the pull request.
- Every bug fix and every new feature comes with a test that fails without it.
- Tests never call a real AI, Kiro or GitHub. Real sessions, names and keys never go into this repository; it is public.

## Rules that hold for the whole product

- **Code decides facts, AI adds judgement.** Code checks each AI answer. Without AI, the results of the code stand on their own.
- **Unknown is not zero.** What the log doesn't say is stored and shown as unknown, never guessed.
- **Session text is private.** Secrets are removed on the laptop before anything is stored or sent. Session text never goes into a log line or an error
  message.
- **Unpack never merges.** It opens a pull request on a new branch, and a person decides.
- **Harnesses differ only in their converter.** Checks and the website work on the common format, whichever harness wrote the session.

## Style

- Do what the code around you does. Python uses type hints and `from __future__ import annotations`, and each file starts with a sentence that says what
  it is for.
- Comments say why, not what. Names and messages use plain words.
- Before you add a helper or a library, look for one that is already here. A library that `cli/` or `unpack_core/` needs goes into both `pyproject.toml`
  and `packaging/cli/pyproject.toml`.
- Keep a change to its purpose. Leave out unrelated clean-up.

## Commits and pull requests

- The first line says what is different for the user, in plain words.
- Fill in the [pull request template](.github/PULL_REQUEST_TEMPLATE.md).
- A new version number goes into `pyproject.toml`, `cli/__init__.py` and `server/app/main.py` together, with its changes in `CHANGELOG.md`.

## Keep these files true

`AGENTS.md` holds the rules; `CLAUDE.md` next to it only points there. When a change makes a line here wrong, correct the line in the same commit. Add a
rule only if an agent would get it wrong without it, and put it in the folder it is about.
