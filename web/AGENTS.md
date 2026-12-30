# web: rules

Layout and commands: [CLAUDE.md](CLAUDE.md).

## Pages

- Load with `useApi` and show it inside `Gate`, which handles loading, errors and "not found". Change things with `useChange`; every page then loads anew.
- Call the server only through `api()`. It sends the `X-Unpack` header that each change needs.
- Links inside the website use `Link`. There is no router library, and none is needed.
- Show an unknown number with `num`, `pct` or `took`, which say "unknown". Never show 0 for something nobody measured.
- Mark who found something, a fixed check or an AI, with `FoundByChip`.
- What can't be undone asks once more with `Danger`.
- Colours and sizes come from `src/styles/tokens.css`, never as fixed values. Look at each page in light and dark, and on a narrow window.
- Yellow is the voice of the person, slate that of the agent. Read the top of `tokens.css` before you use the accent.
- Every control can be reached by keyboard and has a name, because the tests find it by that.
- Text is short and plain. Say what happened and what to do next; no blame, no exclamation marks.
- Explain how the analysis works on the page `src/pages/How.tsx`, not on the pages that show results.

## Tests

They open a page as a person would, with answers recorded from the real server: `openRecorded` in `tests/server.tsx` reads `tests/mocks/api` of the
repository. A request without an answer fails the test. Don't write an answer by hand where a recorded one exists. `tests/journey.mjs` runs in a real
browser, as a part of `make test-all`.
