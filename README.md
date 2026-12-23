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
4. **Suggests one small change** to your steering or skill files. You can edit it and open a pull request from the website; Unpack never merges.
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

Then open http://localhost:8000 and paste the command it shows into a terminal. It starts with every repository you used Kiro in during the last
90 days. To begin with one, put ` -s -- --only owner/name` after the command, or run `unpack only owner/name` later.

`unpack check` in a repository shows how each steering and skill file loads, and which can never load. It needs no session, server or AI.

**Fixes need no API key.** For each one, the worker starts a new Kiro session (or Claude Code, if there is no Kiro) with your own sign-in: no
tools, no files, deleted afterwards. So start the worker as yourself, as above, not in Docker. `LOCAL_AI` in `.env` chooses the agent.

**Pull requests:** press *Connect GitHub* in the settings or on a suggested fix. GitHub then asks you to create a small app (everything is
filled in), to choose repositories, and to sign in. The app belongs to you, can only add branches and pull requests, and its key stays encrypted
in your database. After a merge, the page shows it within a minute.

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

## Tests and scores

```bash
make test lint
```

The tests need Postgres. Real sessions are private and never belong in this repository; examples in tests are made up.

To judge how often the checks are right, make a review page from labelled sessions, press Right or Wrong in the browser, and score the answers:

```bash
python scripts/score.py /private/folder --page review.html
```

```bash
python scripts/score.py /private/folder --answers unpack-answers.json
```
