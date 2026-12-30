# Rules

These hold everywhere. What is where, how it fits together and the commands are in [CLAUDE.md](CLAUDE.md). Each folder adds rules of its own:
[unpack_core](unpack_core/AGENTS.md), [cli](cli/AGENTS.md), [server](server/AGENTS.md), [web](web/AGENTS.md), [tests](tests/AGENTS.md) and
[docs](docs/AGENTS.md).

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
- **Session text is private.** The CLI removes secrets before anything is stored or sent. Session text never goes into a log line or an error
  message.
- **Unpack never merges.** It opens a pull request on a new branch, and a person decides.
- **Harnesses differ only in their converter.** Checks and the website work on the common format, whichever harness wrote the session.

## Style

- There is no formatter. Don't run `ruff format`, it would rewrite most files.
- Do what the code around you does. Python uses type hints and `from __future__ import annotations`, and each file starts with a sentence that says what
  it is for.
- Comments say why, not what. Names and messages use plain words.
- Before you add a helper or a library, look for one that is already here. A library that `cli/` or `unpack_core/` needs goes into both `pyproject.toml`
  and `packaging/cli/pyproject.toml`.
- Keep a change to its purpose. Leave out unrelated clean-up.

## Commits and pull requests

- The first line says what is different for the user, in plain words.
- Fill in the [pull request template](.github/PULL_REQUEST_TEMPLATE.md).
- Never put a link to an agent session (such as `https://claude.ai/code/session_...`) in a commit message or a pull request description, even if
  your tool adds one by default. That includes a `Claude-Session:` line.
- A new version number goes into `pyproject.toml`, `cli/__init__.py` and `server/app/main.py` together, with its changes in `CHANGELOG.md`.

## Keep these files true

`CLAUDE.md` says what is there: layout, commands, how it works. `AGENTS.md` says what to do and what not to do. Write each thing in one of them. When a change makes a line here wrong, correct the line in the same commit. Add a
rule only if an agent would get it wrong without it, and put it in the folder it is about.
