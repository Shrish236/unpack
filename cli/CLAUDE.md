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
| `runner.py` | `Runner`: which sessions to look at, the analysis, the queue. It knows harnesses only through `adapter.py` |
| `adapter.py`, `registry.py` | `Harness`: what each harness fills in; the harnesses that are known and switched on |
| `where.py` | Which repositories a session worked in, as every harness says it; `.unpack.yml` |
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
| `harness.py` | `KiroHarness`: Kiro behind `adapter.py` |
| `sessions.py`, `formats.py` | Finds Kiro's logs, also those of older versions |
| `where.py`, `worktrees.py` | Which repositories a session worked in |
| `given.py`, `origins.py` | Which guidance the agent was given; who or what started the session |
| `program.py` | Finds `kiro-cli` and the models it offers. Needs Python alone, like `harness.py` |
| `ai.py` | Asks questions through the user's Kiro sign-in, within the daily credit limit |

## Adding a harness

1. Write its converter in `unpack_core/`, see [unpack_core/AGENTS.md](../unpack_core/AGENTS.md).
2. Make a folder `cli/<name>/` with a subclass of `Harness` from `adapter.py`. The methods there say what each one gives. `kiro/harness.py` is the example.
3. Add it to `KNOWN` in `registry.py`. `runner.py` needs no change; `tests/test_harnesses.py` proves that with an invented harness.

A harness is looked at when it is switched on: `harnesses` in the settings file, or else the one chosen at the install. Its id is also the `agent` that the
server gets. The local database keeps the harness of each session, so two of them may use the same session id. Each has its own converter version.

Not behind the interface yet: the questions of the install (`harness.py`), and the commands in `main.py` that speak of Kiro, its credits and its models.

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
