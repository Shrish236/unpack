# unpack_core

Shared library of the CLI and the server. It has no network, database or UI code: it turns a session log into findings, and asks an AI only through a
function that the caller passes in. Apache-2.0.

## Pipeline

```
Kiro log -> kiro_atif.py -> ATIF -> timeline.py -> Timeline -> checks/ -> Finding[]
                                                            -> ai/     -> verdicts, more findings, summary
```

## Layout

| File | What it does |
| --- | --- |
| `kiro_transcript.py` | Reads the records of a Kiro log |
| `kiro_atif.py` | Converts them to ATIF 2.0. What ATIF has no place for goes under `dev.unpack`. |
| `timeline.py` | `build_timeline`: the flat list of events that every check works on |
| `shell.py` | Reads what a shell command did (files read or changed, tests run) from its text and output. Never runs anything. |
| `schema.py` | Pydantic models: `Finding`, `Cost`, `SessionSummary` |
| `usage.py` | The common format for usage, plan limits and harness names, described in [usage.md](usage.md). The server and website don't use it yet. |
| `guidance.py` | How a steering or skill file loads, and why it can't |
| `rules.py` | Splits steering files into rules and turns the checkable ones into tests |
| `snapshot.py`, `workspace.py` | The repository's guidance, make targets and scripts at the time of the session |
| `secrets.py` | Finds and removes passwords and keys |
| `strip.py` | Removes all text from a session, for `capture: metadata` |

| `checks/` | Finds |
| --- | --- |
| `failures.py` | Repeated failures and reads, untested edits, failing tests at the end |
| `rules.py` | Written rules that were broken |
| `limits.py` | Changes outside what the person allowed |
| `loading.py`, `skills.py` | Guidance that can't load, or wasn't loaded, used or followed |
| `rework.py` | Work that was rewritten, and corrections by the person |
| `suggestions.py` | Suggested commands and files that don't exist |

| `ai/` | Tier | Asks |
| --- | --- | --- |
| `turns.py` | 1 | What happened in each turn, and what went wrong |
| `claims.py` | 1 | What the agent claimed; code compares it with the log |
| `problems.py`, `review.py` | 1 | Whether a named problem is real, in a second reading |
| `summary.py` | 2 | Goal, outcome and main cause of the session |
| `needed.py`, `unused.py` | 2 | Guidance that was loaded without need, or should have been loaded |

## Tests

```bash
pytest tests/test_checks.py tests/test_kiro_atif.py tests/test_turns.py
pytest tests/test_mock_sessions.py    # whole stored sessions, through the real CLI
```


## Rules

@AGENTS.md
