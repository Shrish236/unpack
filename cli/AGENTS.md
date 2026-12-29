# cli: the laptop program

`unpack` runs in the background on people's own computers, on macOS and Linux. It is small on purpose: it may use `unpack_core/`, but never `server/` or
a library of the server. The license is Apache-2.0.

| File | What it does |
| --- | --- |
| `main.py` | The commands |
| `runner.py` | Finds sessions, checks them, asks the AI and queues the results |
| `store.py` | Local SQLite database: sessions, uploads, AI costs |
| `uploader.py`, `api.py`, `auth.py` | Sending, HTTP and sign-in |
| `service.py`, `updater.py`, `local_server.py` | Background service, signed updates, the server on this computer |
| `kiro/` | Everything about Kiro on this computer: where its sessions are, which repository they belong to, and asking its AI |

## Rules

- **Never write to a harness's sessions or to a person's repository.** Both are only read.
- **Respect the choices.** `unpack ignore`, `unpack only` and `.unpack.yml` count before anything is stored, asked or sent. If a session opened or changed a
  repository that has opted out, the whole session is left out.
- **Remove secrets first,** before a text is stored, sent or put into a question.
- **Credits belong to the person.** Every AI call goes through `kiro/ai.py`, which keeps the daily limit. Raise `ANSWERS` there only if old answers must not
  be used again.
- **One bad session never stops the others.** Note why it failed, so that `unpack status` can show it.
- Files with private content are written with `paths.write_private`. Folders come from `paths.py`, never from a fixed path.
- `store.py` meets databases of older versions. A new column needs its own `ALTER TABLE`, as `also` has.
- Only `updater.py` may install code, and only with a valid signature.

## Commands

A new command or option goes into `build_parser()` in `main.py` and into `docs/commands.md`; `tests/test_docs.py` compares the two. The help text is one
plain sentence. A wrong use ends with status 2 and says what to do, a failure with 1.

## Tests

`tests/test_cli.py`, `tests/test_commands.py` and `tests/test_mock_sessions.py`. Use the fixtures `home` and `repo` from `tests/laptop.py`, so that no test
touches your own sign-in or sessions. For a change to `packaging/`, also run `make cli-wheel`.
