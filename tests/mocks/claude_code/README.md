# Recorded Claude Code sessions

Small sessions recorded in an invented demo repository (`acme/shop`, git user `ana`), one folder per case. They show how
Claude Code writes its logs, for the converter (PU-52) and the checks (PU-54, PU-55). `tests/test_claude_code_mocks.py` checks that nothing
private is left in them.

## Versions and model

- Claude Code **2.1.358** for every case unless the table says otherwise. One small model in every case, the one the ticket names. Its name is replaced by `example-model` in the files.
- Two older versions, **2.1.317** and **2.1.302**, each with one normal session (see the last two rows of the table).
- Sign-in: the subscription sign-in of the recording machine (the banner showed "Claude subscription"). No other sign-in kind was available.

## Which file shows which case

Each session is a `<case>/<session id>.jsonl` file. Its subagent files, model-call records and long-output files sit in a folder
with the same id, the way Claude Code writes them.

| Folder | Case | How it was recorded | What to look at |
| --- | --- | --- | --- |
| `normal/` | Normal task: edit, test, a failing command | `claude -p`, Bash allowed | Bash calls (lines 24 and 35). The run used Bash for the edits, not the Edit or Write tools. The command with exit code 3 and the pytest run are here. |
| `background/` | Command in the background | `claude -p`, Bash allowed | Bash call with `run_in_background: true` |
| `resume/` | Resumed session | `claude -p`, then `claude -p --resume <id>` | Both turns are in one file. |
| `fork/` | Forked session, then `--continue` | `--resume <id> --fork-session`, then `--continue` | The first 17 records have the same ids as in `resume/`. The `--continue` turn is the last one in this file. |
| `refused-by-rule/` | Refused by a rule | `claude -p`, project `permissions.deny` for `Bash(rm:*)` | User record with `toolDenialKind: permission-rule` |
| `refused-by-person/` | Refused by the person | tmux, interactive; answered "No" at the permission prompt | `declined-call` record, then a user record with `toolDenialKind: user-rejected` and `toolDenialByPerson: true` |
| `interrupted/` | Interrupted turn, message sent while working, `/compact` | tmux, interactive | The first prompt has no answer after it (Escape pressed while it ran; no marker record). A second prompt was sent while the first answer ran, and is answered after it. Then `/compact`: `compact_boundary` system record. Also holds `subagents/model-calls/calls.jsonl.record`. |
| `rewind/` | Rewind | tmux: two file turns, Escape twice, "Restore conversation" | No rewind marker record. The rewound prompt appears again as a later user record; one file-history snapshot. |
| `subagent/` | Subagent | `claude -p`, `Agent` tool | `subagents/`: agent log, `.meta.json`, `.prefix.json` |
| `skill/` | Skill | `claude -p`, project skill `shout` | `Skill` tool call; `invokedSkill` on the user record |
| `slash-command/` | Slash command | `claude -p "/count-tests"`, project command file | Run as a project command; `invokedSkill` with `projectSettings` |
| `mcp/` | MCP tool | `claude -p`, local stdio server `demo-math` | `mcp__demo-math__add_numbers`; `attributionMcpServer` on the assistant record |
| `long-output/` | Long output kept in a separate file | `claude -p`, Bash prints about 90 KB | `tool-results/` file next to the session |
| `claude-md-parent/` | `CLAUDE.md` in a folder above the repository | `claude -p` | The file is not in the log (see "Not in the logs" below) |
| `claude-md-subfolder/` | `CLAUDE.md` in the repository and in a subfolder | `claude -p`, run in the repository | Not in the log as an instruction; the model read both with a tool |
| `claude-md-home/` | `CLAUDE.md` in the home folder | `claude -p` | The only file loaded as an `instructions` attachment |
| `claude-md-trusted-folder/` | `CLAUDE.md` in a folder that was trusted earlier | `claude -p` | Not in the log, same as the repository case |
| `rules-and-import/` | `.claude/rules/*.md` without `paths`, and an `@import` in `CLAUDE.md` | `claude -p` | Not in the log |
| `rules-path-scoped/` | `.claude/rules/*.md` with `paths`, and a Read of a matching file | `claude -p` | Not in the log, even after the Read |
| `agents-md-only/` | Only `AGENTS.md` | `claude -p` | Not in the log as an instruction; the model read the file with a tool |
| `version-2.1.317/` | Normal session | `claude -p` with Claude Code 2.1.317 | Same as `normal/`, older version |
| `version-2.1.302/` | Normal session | `claude -p` with Claude Code 2.1.302 | Same as `normal/`, older version |

The instruction texts in the CLAUDE.md and rules cases are invented ("Parent code …", "Import code …"), so that a search finds them.

## Older versions that could not be used

Each of these ran one normal session with the small model, and no log is kept:

| Version | Result |
| --- | --- |
| 2.0.0, 2.0.72, 2.1.2 | Sign-in failed: "Invalid API key · Please run /login" |
| 2.1.284, 2.1.292 | Signed in, but the small model is not in this version's model catalog ("isn't described by this version's model catalog") |
| 2.1.302, 2.1.317 | Worked (kept as `version-2.1.302/` and `version-2.1.317/`) |

No credential was looked for or copied to get past the sign-in failures.

## Not recorded

- VS Code extension and desktop app: they cannot run on this machine.
- Other sign-in kinds (API key and others): only the subscription sign-in was available.
- Plan mode: never used, so the log has no plan records.
- Rewinding the code (as opposed to the conversation): only "Restore conversation" was chosen.
- A slash command typed in the interactive session: only the `-p` form of `/count-tests` is kept (`/compact` is in `interrupted/`).
- A script that calls `claude -p`: the `-p` runs here were started from a shell, and the log does not record the caller.
- A permission prompt for an MCP tool.
- `CLAUDE_CONFIG_DIR`, `cleanupPeriodDays`, and a session whose log was deleted.

## Not in the logs

Across all the cases, the log holds the text of the user's home `CLAUDE.md` (as an `instructions` attachment). It holds
no text of any project-level `CLAUDE.md`, parent `CLAUDE.md`, `.claude/rules` file or `AGENTS.md`, even in a folder that
was trusted. Where the model gave a code from a project file, it had read that file with a tool. In the parent and rules
cases it gave none. So, in these recordings, the log does not show which project instruction files were loaded. This is a
finding, not a gap in the recording.

## What was cleaned

Made by a script that is not in the repository. It changed only string values, and applied the same replacement in every
file, so that links between records still work:

- Model names (in the `model` fields, the `modelUsage` keys and the harness text): replaced by `example-model`.
- Email addresses, real account, organisation and session ids, and the web addresses (including session links): replaced with made-up values.
- Each UUID and each subagent id: replaced by a sequential made-up id, the same id wherever it appears.
- Machine paths, the sandbox id and the name of the real account, the host and the organisation: replaced. The demo
  repository is at `/work/ana/demo/<case>/acme-shop`.
- Connector names from the recording account (mail, tracker, calendar, drive, wiki, pipeline): replaced with neutral names.
- The system prompt: every entry of every `systemPrompt` list is replaced by `[system prompt removed]`, and a string that
  contains a system-prompt sentence is replaced whole. Three such strings were replaced in total.
- Sign-in credential values and the signatures of thinking blocks (opaque, but shaped like tokens): replaced by `[removed]`. The field names stay.
- Organisation names: replaced.
- Kernel version: replaced.
- Unchanged: record types, field names, their order, lists and their lengths, numbers (including every token count), booleans,
  nulls, timestamps, version and model.

## How it was checked

- `tests/test_claude_code_mocks.py` searches every file here for the private patterns above, and checks that each line parses and
  that every side file belongs to a session.
- The cleaning was compared with the raw logs, line by line, before the files were copied here: same lines, same keys in the
  same order, same list lengths, same numbers. 925 lines in 27 files. The token counts of every session are the same.
- The files were read by hand in part (environment, attachment and record samples). The raw logs were never printed.

## Making a new recording

Do not record in the repository itself: use an invented demo repository. Clean with the same replacements, check with the same
patterns, and add the case to the table above.
