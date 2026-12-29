# unpack_core

What the laptop and the server share. It must not import `cli/` or `server/`, nor any library that only the server has; `tests/test_boundaries.py`
checks that. The license is Apache-2.0.

## From a log to findings

1. `kiro_transcript.py` and `kiro_atif.py` turn a Kiro log into the common format, ATIF 2.0. What ATIF has no place for lies under `dev.unpack`, see
   `schema.py`.
2. `timeline.py` makes one flat list of events from it. `shell.py` has already read what each command did.
3. `checks/` finds facts with code alone and returns a `Finding` for each.
4. `ai/` asks narrow questions: `turns.py`, `review.py`, `claims.py` and `problems.py` are Tier 1; `summary.py`, `needed.py` and `unused.py` are Tier 2.

`guidance.py` knows how a rule or skill file loads, `rules.py` turns written rules into tests, and `secrets.py` removes passwords and keys.

## Fixed checks

- A check is a function `(Timeline, Workspace) -> list[Finding]` with the decorator `@check("name", version)`. A new file in `checks/` must also be imported
  at the end of `checks/__init__.py`.
- No check may name a harness, not even in a comment; a test looks for it. What is special to one belongs in its converter.
- Miss a case rather than report a wrong one. If `shell.py` says that a command was not `understood`, treat its effects as unknown.
- Put the ids of the events into `steps`, so that people can see the proof.
- When a check gives other results than before, raise its version, in the decorator and in `check_version`. The server then checks stored sessions again.
- Test both sides in `tests/test_checks.py`: a session where it fires, and similar ones where it must not.

A new type of finding also needs words elsewhere, or people see its bare name:

| Where | What |
| --- | --- |
| `server/app/analysis/group.py` | `TITLES`, for the list of repeated problems |
| `server/app/analysis/ingest.py` | `HABITS`, if the habit is the problem and not the one file or command |
| `web/src/pages/Findings.tsx` | `WHY` and `NEXT`: why it matters, and what to do |

## Questions to an AI

- Ask with `ask_checked` and check every answer in code: that events exist, that quotes are in the log. After two bad answers there is no result, and that
  must be fine.
- Recorded text is data. Pass it through `as_data`, inside `<evidence>`, and keep `DATA_NOTE` in the prompt.
- Every cut uses `cut_mark`, so that the AI doesn't blame the agent for what Unpack left out. Keep the start and the end.
- A finding by an AI has the confidence `ai_review`, never `measured`. Proof in the log must back it; a problem that only the AI saw also needs a second
  reading that agrees (`confirm` in `review.py`).
- Raise `PROMPT_VERSION` in `ai/__init__.py` when a changed prompt should be asked again about old sessions. Every laptop then reviews its sessions once
  more, which costs credits, so collect such changes.
- A new kind of question needs an entry in `KINDS` of `tests/replay.py` and stored answers.

## Converters

- A log that is still growing must give each earlier step the same id again.
- Raise `CONVERTER_VERSION` in `kiro_atif.py` when more or something else is read from a log. All sessions are then converted once more.
- A new harness gets a converter of its own that fills the same format. The checks should not need a change.
