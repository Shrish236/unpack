# Unpack

Finds what goes wrong in AI coding sessions, writes a fix for your rules, and shows whether it helped.

Works with [Kiro](https://kiro.dev) today. Other agents need only a converter to the shared session format
([ATIF](unpack_core/schema.py)); the checks stay the same.

## What it does

1. **Checks each session on your machine.** Fixed code measures facts: rules that were broken, skills that were not loaded, commands that
   failed again and again, work that ended with failing tests, corrections you had to make.
2. **Lets a small AI review the results**, through your own Kiro sign-in and inside a daily credit limit. It judges whether a problem had a
   good reason, and finds claims that are not true ("all tests pass") and work that drifted from the request. Code checks its answers.
3. **Finds what keeps coming back** across the sessions of a repository, on the server.
4. **Suggests one small change** to your steering or skill files. You edit it and open a pull request; Unpack never merges.
5. **Compares sessions before and after** the change, and says so when there is not enough data.

What was measured and what an AI judged is always marked. What is not known is shown as unknown, never as zero.
All checks are marked experimental until they are at least 90% right on a labelled set (`scripts/score.py`).

## Privacy

- Passwords and keys are removed on your machine, before anything is stored or sent.
- Only you can open your sessions. Your team sees counts and short evidence without names.
- Session texts are encrypted on the server and deleted after 90 days, results after a year. Both can be changed.
- You can leave out repositories, send no text at all, turn AI off, or delete everything.

## Run it locally

You need Python 3.12, Node 22, Docker (for Postgres) and [uv](https://docs.astral.sh/uv/).

```bash
make install && cp .env.example .env
```

Fill in the two secrets in `.env`, then:

```bash
docker compose up -d postgres && alembic -c server/alembic.ini upgrade head && make build-ui cli-wheel
```

```bash
make dev-server
```

```bash
make dev-worker
```

Then open http://localhost:8000 and paste the command it shows into a terminal.

> The migration to version 0.4 deletes the tables of the earlier, server-side analysis.

## The parts

| Folder | What it is |
| --- | --- |
| `unpack_core/` | Session format, Kiro converter, checks, AI questions, secret removal. No server code. |
| `cli/` | The [laptop program](cli/README.md) |
| `server/` | API and worker (FastAPI, Postgres) |
| `web/` | The website |
| `packaging/` | Install script and signed releases |
| `deploy/` | [Running it on a server](deploy/README.md) |

## Tests

```bash
make test lint
```

The tests need Postgres. Real sessions are private and never belong in this repository; examples in tests are made up.
