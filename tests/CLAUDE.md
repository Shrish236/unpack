# tests

Tests of the CLI, `unpack_core/` and the server, and the end-to-end tests. The website's own tests are in `web/tests`. No test needs an account, credits
or the internet: AI answers are stored files, and GitHub is made up.

## Layout

| Path | What it is |
| --- | --- |
| `test_*.py` | CLI and core |
| `server/` | API, worker and GitHub against a real Postgres. `conftest.py` has people and CLIs, `stand_ins.py` the made-up AI and GitHub, `payload.py` makes uploads. |
| `e2e/` | Server, worker, database and CLI as real processes; `test_browser.py` adds a browser |
| `mocks/sessions` | Made-up sessions, with recorded AI answers |
| `mocks/expected` | What the CLI must send for each of them |
| `mocks/api` | Server answers that the website is tested with |
| `kiro_log.py` | `Log`: builds a Kiro log in code |
| `laptop.py` | Fixtures: a home folder, a repository, a server that only listens |
| `replay.py` | Plays a stored session through the real CLI |

## Commands

Postgres has to run on `localhost:5432`, user `unpack`, password `unpackpass`.

```bash
make test                                      # all but e2e
make test-all                                  # everything
pytest tests/test_checks.py -k repeated_read   # one test
pytest tests/server -n 4                       # one folder, in parallel
make update-mocks                              # writes mocks/expected and mocks/api again; read the diff
```


## Rules

@AGENTS.md
