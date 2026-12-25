# For coding agents (and people)

Unpack finds what goes wrong in sessions of AI coding agents and helps to fix it. `cli/` runs on laptops, `server/` and `web/` show the results, and `unpack_core/`
is used by both. The laptop program must work without the server's libraries.

## The tests describe what Unpack does today. Keep it that way.

- Before you change something, find its tests. `tests/README.md` says where they are.
- Run `make lint test` before each commit, and `make test-all` when more than one part is involved.
- When a test fails after your change, the change is wrong until you can say why the old behaviour should go. Don't edit, skip or delete a test,
  lower a coverage limit, or run `make update-mocks` to get rid of a failure.
- If the behaviour is meant to change, change the test in the same commit and name the old and the new behaviour in the pull request.
- Every bug fix and every new feature comes with a test that fails without it.
- Tests never call a real AI, Kiro or GitHub. Real sessions, names and keys never go into this repository; it is public.
