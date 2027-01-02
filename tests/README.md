# Tests

They need Postgres on `localhost:5432` (user `unpack`, password `unpackpass`), but no account of any harness, no credits, no GitHub and no internet.

| Command | What it runs | Takes about |
| --- | --- | --- |
| `make test` | CLI, server and website, each alone | 2 minutes |
| `make test-all` | The same, and whole stories with the real programs and a real browser | 4 minutes |

| Folder | What it tests |
| --- | --- |
| `tests/test_*.py` | The CLI and the shared core |
| `tests/two_repos.py` | Two made-up repositories, one with an agent and one where it works, for all `test_two_repositories.py` |
| `tests/server` | The server's API, worker, AI calls and GitHub, with a real database |
| `tests/e2e` | Real server, worker, database and CLI. Only Kiro and GitHub are made up. `test_browser.py` clicks through the website |
| `web/tests` | Every page of the website, with stored server answers |
| `tests/mocks` | The stored JSON files |

## The stored files

- **`mocks/sessions`**: one session each. It holds what Kiro wrote, the files of the repository, and what the AI answered. Most AI answers were
  recorded from real models, with their slips. The sessions themselves are made up; never store a real one, this repository is public.
- **`mocks/expected`**: everything that Unpack must make of that session: events, problems, reasons, summary.
- **`mocks/recordings/claude_code`**: real Claude Code logs recorded on a cloud machine, cleaned and checked by `test_claude_code_mocks.py`. See its README for which case each file shows.
- **`mocks/api`**: what the server answers to the website. `server/test_website_data.py` checks that the server still says this, and `web/tests` checks that the
  website understands it. So neither side can change alone.

### Adding a session

Copy a file in `mocks/sessions`, change it, and run `make update-mocks`. If the program asks the AI something that the file has no answer for, the test
names the question. Read the new file in `mocks/expected`: from now on this is what "right" means.

### When an expected file no longer fits

The test shows the lines that differ. Decide first which of the two it is:

1. **You did not mean to change this.** Then the change has a bug. Fix the code and leave the file.
2. **You did mean to.** Run `make update-mocks`, read every line of `git diff tests/mocks`, and say in the pull request what changed for the user and why.

Never run `make update-mocks` only to make the tests pass.

## Rules

- A bug gets a test that fails without the fix.
- Use dates relative to today (`days_ago`), because the server looks at recent weeks only.
- Don't skip, loosen or delete a test to get a change through. The coverage limits in `pyproject.toml` and `web/vitest.config.ts` may only go up.
