# cli: rules

Layout and commands: [CLAUDE.md](CLAUDE.md).

The CLI may use `unpack_core/`, but never `server/` or a library of the server.

## Behaviour

- **Never write to a harness's sessions or to a person's repository.** Both are only read.
- **Respect the choices.** `unpack ignore`, `unpack only` and `.unpack.yml` count before anything is stored, asked or sent. If a session opened or changed a
  repository that has opted out, the whole session is left out.
- **Remove secrets first,** before a text is stored, sent or put into a question.
- **Credits belong to the person.** Every AI call goes through the harness's `asker`, which keeps the person's limit; for Kiro that is `kiro/ai.py`. Raise
  `ANSWERS` there only if old answers must not be used again.
- **The runner names no harness.** What is special to one goes behind `adapter.py`.
- **One bad session never stops the others.** Note why it failed, so that `unpack status` can show it.
- Files with private content are written with `paths.write_private`. Folders come from `paths.py`, never from a fixed path.
- `store.py` meets databases of older versions. A new column needs its own `ALTER TABLE`, as `also` has. Sessions are stored under
  `session_key`, and an older version, which an update can go back to, must still be able to write.
- Only `updater.py` may install code, and only with a valid signature.

## Commands

A new command or option goes into `build_parser()` in `main.py` and into `docs/commands.md`; `tests/test_docs.py` compares the two. The help text is one
plain sentence. A wrong use ends with status 2 and says what to do, a failure with 1.

## Tests

`tests/test_cli.py`, `tests/test_commands.py` and `tests/test_mock_sessions.py`. Use the fixtures `home` and `repo` from `tests/laptop.py`, so that no test
touches your own sign-in or sessions. For a change to `packaging/`, also run `make cli-wheel`.
