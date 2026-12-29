# tests

[README.md](README.md) says what each folder tests and how the stored files work. This file says how to write a test here.

## Which kind of test

Take the cheapest one that would have caught the bug.

| You changed | Test it in | With |
| --- | --- | --- |
| A fixed check | `test_checks.py` | `Log` from `kiro_log.py`: `Log().user("go").sh("make test", "3 passed").end()` |
| The converter | `test_kiro_atif.py` | Records as Kiro writes them |
| A question to an AI, or the check of its answer | `test_turns.py`, `test_problems.py`, `test_reports.py` | A function in place of the AI |
| What the laptop sends for a whole session | `mocks/sessions` | A stored session with stored answers, see `replay.py` |
| A command | `test_commands.py`, `test_cli.py` | The fixtures `home` and `repo` from `laptop.py` |
| A route, a job or a table | `server/` | `ana`, `ben`, `eve` and `anon` from `server/conftest.py`; `ai` and `github` from `server/stand_ins.py` |
| Several parts at once | `e2e/test_product.py` | The real programs; only Kiro and GitHub are made up |
| A page | `../web/tests` | See [web/AGENTS.md](../web/AGENTS.md) |

## Rules

- See the new test fail without your change before you trust it.
- Test what a person or another part would notice, not how the code does it inside.
- For everything that should be found, also test something similar that must stay quiet. A false alarm is as bad as a miss.
- Name a test after the behaviour, as a sentence: `test_a_failed_migration_is_shown`.
- Add to the file that is already about the subject. A new file needs a new subject.
- Made-up names only: `acme/shop`, `ana`, `ben`. Build a fake key from two parts, as `SECRET` in `laptop.py`, so that no scanner takes it for a real one.
- No fixed dates where the server looks at recent weeks: use `days_ago`. No `sleep` to wait for something: use `until` in the end-to-end tests.
- Tests run side by side in several processes. Use `tmp_path` and free ports, never a fixed file or port. Each process has its own database.
- Don't start the end-to-end tests and the server tests at the same time by hand; `make test-all` runs them safely.
- `mocks/expected` and `mocks/api` are written by the program, never by hand. Read [README.md](README.md#when-an-expected-file-no-longer-fits) before you
  renew them.
