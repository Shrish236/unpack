# cli

The `unpack` CLI and its background service, for macOS and Linux. It watches the harness's session logs, analyses them on the user's machine and uploads
the results. Apache-2.0.

## Flow

`unpack run` (started by launchd or systemd) calls `Runner.tick` again and again. For each new or changed session it finds the repository, converts the
log, removes secrets, runs the checks and, once the session is finished, the AI review. The result goes into the `uploads` table of a local SQLite
database, and `uploader.py` sends it when the server can be reached.

## Layout

| File | What it does |
| --- | --- |
| `main.py` | Commands and options: `build_parser()` and one `cmd_*` function each |
| `runner.py` | `Runner`: which sessions to look at, the analysis, the queue |
| `store.py` | `Store`: SQLite with sessions, uploads, AI answers and AI costs |
| `uploader.py`, `api.py` | Sends results, with retries; HTTP client |
| `auth.py` | Device sign-in and token storage (key store, or a private file) |
| `harness.py` | The questions of the first install: harness and AI models. The install scripts run it on its own, so it needs Python alone |
| `service.py` | Installs the background service |
| `updater.py` | Signed updates, with a way back to the last version |
| `local_server.py` | The server on this machine, for `./install.sh --server local` |
| `git_info.py`, `paths.py` | Which repository a folder belongs to; where Unpack keeps its files |

| `kiro/` | What it does |
| --- | --- |
| `sessions.py`, `formats.py` | Finds Kiro's logs, also those of older versions |
| `where.py`, `worktrees.py` | Which repositories a session worked in |
| `given.py`, `origins.py` | Which guidance the agent was given; who or what started the session |
| `program.py` | Finds `kiro-cli` and the models it offers. Needs Python alone, like `harness.py` |
| `ai.py` | Asks questions through the user's Kiro sign-in, within the daily credit limit |

State is in `~/.local/state/unpack`, settings in `~/.config/unpack/config.json`. `UNPACK_STATE_DIR` and `UNPACK_CONFIG_PATH` move them.

## Commands

```bash
python -m cli --help                                 # run it from the source
pytest tests/test_cli.py tests/test_commands.py
make cli-wheel                                       # build the wheel into dist/cli
```

Every command is described in [docs/commands.md](../docs/commands.md).


## Rules

@AGENTS.md
