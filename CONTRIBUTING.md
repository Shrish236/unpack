# Contributing

Bug reports and pull requests are welcome. Please keep to the [code of conduct](CODE_OF_CONDUCT.md). For a larger change, open an issue first. [CLAUDE.md](CLAUDE.md) shows the layout and commands, and [AGENTS.md](AGENTS.md) has the rules, for coding agents
and people alike. Each main folder has both files too.

By sending a change you agree that it is published under the licence of the files it touches, see [LICENSING.md](LICENSING.md).

## Run your changes

To see a change, run `./install.sh --server local` again. Or run the parts by hand, with reload; this needs Python 3.12, Node 22 and
[uv](https://docs.astral.sh/uv/):

```bash
make install && cp .env.example .env
```

Fill in the two secrets in `.env`, stop an installed server with `unpack server stop`, then:

```bash
docker compose up -d postgres && alembic -c server/alembic.ini upgrade head && make build-ui cli-wheel
```

```bash
make dev-server
```

```bash
make dev-worker
```

## The parts

| Folder | What it is |
| --- | --- |
| `unpack_core/` | Session format, converters for harness logs (Kiro today), checks, AI questions, secret removal. No server code. |
| `cli/` | The [CLI](cli/README.md) |
| `server/` | API and worker (FastAPI, Postgres) |
| `web/` | The website |
| `install.sh`, `uninstall.sh` | Installing and removing Unpack |
| `packaging/` | CLI installer that each server hands out, and signed releases |
| `deploy/` | [Running it on a server](deploy/README.md) |

## Tests and scores

```bash
make test lint
```

The tests need Postgres, but no account of any harness and no credits: sessions and AI answers are stored files. [How they work](tests/README.md), and
how to change behaviour on purpose. Real sessions are private and never belong in this repository; examples in tests are made up.

To judge how often the checks are right, make a review page from labelled sessions, press Right or Wrong in the browser, and score the answers:

```bash
python scripts/score.py /private/folder --page review.html
```

```bash
python scripts/score.py /private/folder --answers unpack-answers.json
```
