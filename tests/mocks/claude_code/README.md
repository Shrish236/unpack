# Recorded Claude Code sessions

Small sessions recorded in an invented demo repository (`acme/shop`, git user `ana`), one folder per case. They show how
Claude Code writes its logs, for the converter (PU-52) and the checks (PU-54, PU-55). `tests/test_claude_code_mocks.py` checks that nothing
private is left in them.

## Which file shows which case

Each session is a `<case>/<session id>.jsonl` file. Its subagent files, model-call records and long-output files sit in a folder
with the same id, the way Claude Code writes them.

| Folder | Case | How it was recorded | What to look at |
| --- | --- | --- | --- |
| `normal/` | Normal task: edit, test, a failing command | `claude -p`, Bash allowed | Bash calls. The run used Bash for the edits, not the Edit or Write tools. |
| `bash-failure/` | A Bash call that fails on its own | `claude -p`, one command `python3 -c 'sys.exit(3)'`, nothing chained | The tool result has `is_error: true` and starts with `Exit code 3` |
| `edit-and-write-tools/` | Write, then Read, then Edit | `claude -p`, tools Read, Write, Edit | Write creates the file; Read comes before the Edit; the Edit result has no error |
| `edit-before-read/` | Edit of a file that was never read | `claude -p`, tools Read and Edit; asked to edit without reading first | The Edit tool result; see the file for what Claude Code did |
| `background/` | Command in the background | `claude -p`, Bash allowed | Bash call with `run_in_background: true` |
| `resume/` | Resumed session | `claude -p`, then `claude -p --resume <id>` | Both turns are in one file. |
| `fork/` | Forked session, then `--continue` | `--resume <id> --fork-session`, then `--continue` | The first 17 records have the same ids as in `resume/`. The `--continue` turn is the last one in this file. |
| `refused-by-rule/` | Refused by a rule | `claude -p`, project `permissions.deny` for `Bash(rm:*)` | User record with `toolDenialKind: permission-rule` |
| `refused-by-person/` | Refused by the person | tmux, interactive; answered "No" at the permission prompt | `declined-call` record, then a user record with `toolDenialKind: user-rejected` and `toolDenialByPerson: true` |
| `interrupted/` | Interrupted turn, message sent while working, `/compact` | tmux, interactive | See "Interrupt and queued message" below |
| `rewind/` | Rewind of the conversation | tmux: two file turns, Escape twice, "Restore conversation" | See "Rewind" below |
| `subagent/` | Subagent | `claude -p`, `Agent` tool | `subagents/`: agent log, `.meta.json`, `.prefix.json` |
| `skill/` | Skill | `claude -p`, project skill `shout` | `Skill` tool call; `invokedSkill` on the user record |
| `slash-command/` | Slash command | `claude -p "/count-tests"`, project command file | `invokedSkill` with `projectSettings` |
| `mcp/` | MCP tool | `claude -p`, local stdio server `demo-math` | `mcp__demo-math__add_numbers`; `attributionMcpServer` on the assistant record |
| `long-output/` | Long output kept in a separate file | `claude -p`, Bash prints about 90 KB | `tool-results/` file next to the session |
| `claude-md-parent/` | `CLAUDE.md` in a folder above the repository | `claude -p`, run in the repository | `instructions` attachment: Project `../CLAUDE.md` and User `~/.claude/CLAUDE.md`. The answer ends with `PARENT-1`. |
| `claude-md-subfolder/` | `CLAUDE.md` in the repository, and one in a subfolder the model reads | `claude -p`, Read of `web/index.html` | `instructions` at the start: the root file. `nested_memory` for `web/CLAUDE.md` after the Read. The answer ends with `ROOT-1` and `WEB-1`. |
| `claude-md-home/` | `CLAUDE.md` in the home folder | `claude -p`, with a temporary `~/.claude/CLAUDE.md` (removed afterwards) | `instructions` attachment: User `~/.claude/CLAUDE.md` only. The answer ends with `HOME-1`. |
| `rules-and-import/` | `@import` in `CLAUDE.md` | `claude -p` | `instructions` attachment: Project `CLAUDE.md` and `docs/style.md`. The answer ends with `IMPORT-1`. |
| `rules-path-scoped/` | `.claude/rules/general.md` without `paths`, and `.claude/rules/web.md` with `paths: web/**`; Read of `web/index.html` | `claude -p` | `instructions` at the start: `general.md`. `nested_memory` for `.claude/rules/web.md` after the Read (it has `globs` and `isRule`). The answer ends with `RULE-WEB-1` and `RULE-GEN-1`. |
| `agents-md-only/` | Only `AGENTS.md` | `claude -p` | `instructions` attachment: Project `AGENTS.md`. The answer ends with `AGENTS-1`. |
| `claude-md-beside-agents-md/` | `CLAUDE.md` and `AGENTS.md` in the same folder | `claude -p` | `instructions` attachment: only Project `CLAUDE.md`. `AGENTS.md` is not loaded. The answer ends with `CLAUDE-1`. |
| `version-2.1.317/` | Normal session | `claude -p` with Claude Code 2.1.317 | Same as `normal/`, older version |
| `version-2.1.302/` | Normal session | `claude -p` with Claude Code 2.1.302 | Same as `normal/`, older version |

The instruction files hold invented rule words (`ROOT-1`, `HOME-1`, `RULE-WEB-1` and so on), and each asks that the answer end with its word.
The model is not asked to list its instructions. It answers an ordinary question, and the last word shows that the file was read.

The instruction cases ran from `/var/tmp`, outside the session scratchpad. See "Why the first instruction cases did not load".

## Where the instruction files show up in the log

- A file that is present when the session starts is in one `attachment` record of type `instructions`, at about line 14 (after the first user record). Its `files` list gives the `type` (Project or User) and the `path`.
- A file that is loaded later, after a Read in its folder, is an `attachment` record of type `nested_memory` with a `path`. It appears after the tool result of that Read (line 28, after the Read at line 25, in the recordings). A rule file also has `globs` and `isRule`.
- The answer's last word shows whether the model followed the file.

## Why the first instruction cases did not load

The first recordings of these cases ran from a folder inside the session scratchpad (a `scratchpad` folder under the session's temporary folder). In that place,
Claude Code did not load any project instruction file, and the log had no `instructions` attachment. The same files in a folder
outside the scratchpad loaded (`/var/tmp/ana-demo/...`, and `/tmp/ana-probe2/...` in the checks). Removing the `CLAUDE*` environment variables
did not change this. `--setting-sources user` removes the project files, and the default loads them.
The settings files hold no key that names a `CLAUDE.md` exclusion (checked by key name only). **The exact reason the scratchpad path blocks loading is not known.**
**Not yet fixed in this folder:** while a temporary user `CLAUDE.md` (with the rule word `HOME-1`) existed on the recording machine, the
parent, subfolder, rules, import, `AGENTS.md` and beside-`AGENTS.md` runs loaded it as well: their `instructions` attachment has a `User`
entry next to the project file. Only `claude-md-home/` should contain that entry. Those six cases were re-run without the user file, and the
project-file results were the same (their `instructions` attachment has only the project file). Those re-runs are not in this folder yet,
because replacing the six folders needs deleting the old session files, which was not done.

## Versions and model

- Claude Code **2.1.358** for every case unless the table says otherwise. One small model in every case, the one the ticket names. Its name is replaced by `example-model` in the files.
- Two older versions, **2.1.317** and **2.1.302**, each with one normal session (see the last two rows of the table).
- Sign-in: the subscription sign-in of the recording machine (the banner showed "Claude subscription"). No other sign-in kind was available.

## Older versions that could not be used

Each of these ran one normal session with the small model, and no log is kept:

| Version | Result |
| --- | --- |
| 2.0.0, 2.0.72, 2.1.2 | Sign-in failed: "Invalid API key · Please run /login" |
| 2.1.284, 2.1.292 | Signed in, but the small model is not in this version's model catalog ("isn't described by this version's model catalog") |
| 2.1.302, 2.1.317 | Worked (kept as `version-2.1.302/` and `version-2.1.317/`) |

No credential was looked for or copied to get past the sign-in failures.

## Not recorded yet

- VS Code extension, desktop app and cloud sessions: they cannot run on this machine. Only the `entrypoint` value would differ here, and that does not prove one format.
- Plan mode: not recorded yet. The log has no plan records.
- A message sent while a long tool call runs, an interrupt during a tool call, and a slash command typed in the interactive session: not recorded yet.
- Rewinding the code (as opposed to the conversation): not recorded.
- Other sign-in kinds (API key and others): only the subscription sign-in was available.
- `CLAUDE_CONFIG_DIR`, `cleanupPeriodDays`, and a session whose log was deleted.

## Credential value

The `api-request-route` record has a `credential` field. Its raw value is not a short kind word (`key`, `token`, `none`, `oauth`
or `subscription`), so it is blanked to `[removed]`. The `provider` field is `anthropic`. The sign-in was the subscription sign-in.

## Interrupt and queued message

- `interrupted/`: the first prompt has a user record with no answer after it (Escape was pressed while it ran). There is no marker record.
  The next human prompt's `parentUuid` is the one the interrupted turn started from, so the chain shows the branch.
- A message sent while the first answer ran is a user record (queued) and is answered after the first answer.
- `/compact` gives a `system` record with `subtype: compact_boundary`, then a user record with `isCompactSummary`.

## Rewind

`rewind/`: no rewind marker record. Its `file-history-snapshot` records show the files. The replaced prompt and the new prompt have the same `parentUuid`,
so the log branches at that point. The converter has to follow the branch to its newest record. The file ends with a prompt after
the rewind that has no answer, so the answer is not shown.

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
- Words that begin with `sk-` are removed only where no letter, digit, `_` or `-` comes before them, so that `task-notification` stays whole.
- Subagent ids: one made-up id for each subagent, used in the file names and in every record that names it.
- Organisation names: replaced.
- Kernel version: replaced.
- Unchanged: record types, field names, their order, lists and their lengths, numbers (including every token count), booleans,
  nulls, timestamps, version and model.

## How it was checked

- `tests/test_claude_code_mocks.py` searches every file here for the private patterns above, and checks that each line parses and
  that every side file belongs to a session.
- The cleaning was compared with the raw logs, line by line, before the files were copied here: same lines, same keys in the
  same order, same list lengths, same numbers. 1007 lines in 25 sessions. The token counts of every session are the same.
- The files were read by hand in part (environment, attachment and record samples). The raw logs were never printed.

## Making a new recording

Do not record in the repository itself: use an invented demo repository. Clean with the same replacements, check with the same
patterns, and add the case to the table above.
