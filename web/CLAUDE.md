# web

The website: React 19, Vite, TypeScript and TanStack Query. No router, state or component library; `lucide-react` has the icons. The server serves the
built files. AGPL-3.0-only.

## Layout

| In `src/` | What it does |
| --- | --- |
| `main.tsx` | Starts the app, with the query client |
| `App.tsx` | Header, navigation, and which page belongs to which address |
| `api.ts` | `api()`, the one request function, and the types of the server's answers |
| `ui.tsx` | Shared components, hooks (`useApi`, `useChange`) and number formats |
| `styles/` | `tokens.css` (colours, sizes, light and dark), `base.css` (elements), `app.css` (components) |

| In `src/pages/` | Page |
| --- | --- |
| `Sessions.tsx`, `Session.tsx` | List of sessions; one session, with `Findings.tsx` and `Turns.tsx` |
| `Repos.tsx` | Repositories, and one repository with its repeated problems |
| `Issue.tsx` | One repeated problem: evidence, fix, pull request, effect |
| `Account.tsx` | Teams, machines, settings, sign-in of the CLI |
| `GitHub.tsx` | Connecting GitHub |
| `How.tsx` | How the analysis works |

`tests/` has the tests: `server.tsx` is a made-up server with recorded answers, `journey.mjs` the browser test.

## Commands

```bash
npm install
npm run dev                          # :5173, needs the server on :8000 or UNPACK_API
npm test                             # types, tests and coverage
npx vitest run tests/words.test.ts   # one file
npm run build                        # into dist/
```


## Rules

@AGENTS.md
