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
| `edit-before-read/` | Edit of a file that was never read | `claude -p`, tools Read and Edit; asked to edit without reading first | The Edit succeeded without a Read: the log has an Edit tool call and no Read before it, and the tool result is not an error. The file changed as asked. |
| `background/` | Command in the background | `claude -p`, Bash allowed | Bash call with `run_in_background: true` |
| `resume/` | Resumed session | `claude -p`, then `claude -p --resume <id>` | Both turns are in one file. |
| `fork/` | Forked session, then `--continue` | `--resume <id> --fork-session`, then `--continue` | The first 17 records have the same ids as in `resume/`. The `--continue` turn is the last one in this file. |
| `refused-by-rule/` | Refused by a rule | `claude -p`, project `permissions.deny` for `Bash(rm:*)` | User record with `toolDenialKind: permission-rule` |
| `refused-by-person/` | Refused by the person | tmux, interactive; answered "No" at the permission prompt | `declined-call` record, then a user record with `toolDenialKind: user-rejected` and `toolDenialByPerson: true` |
| `interrupted/` | Interrupted turn, message sent while working, `/compact` | tmux, interactive | See "Interrupt and queued message" below |
| `rewind/` | Rewind of the conversation | tmux: two file turns, Escape twice, "Restore conversation" | See "Rewind" below |
| `interactive/` | One tmux session: a message during a tool call, an interrupt during a tool call, a typed slash command, a rewind with a new prompt, plan mode | tmux, one session file | See "Interactive session" below |
| `compare-2.1.302/`, `compare-2.1.317/`, `compare-2.1.358/` | Same prompt and same `CLAUDE.md` in three versions | `claude -p` in a folder of its own | See "Versions compared" |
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

## Instruction files not loaded from the scratchpad path (seen on this machine, cause not confirmed)

The first recordings of these cases ran from a folder inside the session scratchpad (a `scratchpad` folder under the session's temporary folder). In that place,
Claude Code did not load any project instruction file, and the log had no `instructions` attachment. The same files in a folder
outside the scratchpad loaded (`/var/tmp/ana-demo/...`). Another test in a scratchpad-style folder (`/tmp/ana-probe5/scratchpad/...`) did load the files, so the scratchpad path alone is not the whole explanation. Removing the `CLAUDE*` environment variables
did not change this. `--setting-sources user` removes the project files, and the default loads them.
The settings files hold no key that names a `CLAUDE.md` exclusion (checked by key name only). Cause not confirmed.
**Not yet fixed in this folder:** while a temporary user `CLAUDE.md` (with the rule word `HOME-1`) existed on the recording machine, the
parent, subfolder, rules, import, `AGENTS.md` and beside-`AGENTS.md` runs loaded it as well: their `instructions` attachment has a `User`
entry next to the project file. Only `claude-md-home/` should contain that entry. Those six cases were re-run without the user file, and the
project-file results were the same (their `instructions` attachment has only the project file). Those re-runs are not in this folder yet,
because replacing the six folders needs deleting the old session files, which was not done.

## Versions and model

- Claude Code **2.1.358** for every case unless the table says otherwise. One small model in every case, the one the ticket names. Its name is replaced by `example-model` in the files.
- Older versions: **2.1.317** and **2.1.302** (`version-*` and `compare-*`). See "Versions compared".
- Sign-in: the subscription sign-in of the recording machine (the banner showed "Claude subscription"). No other sign-in kind was available.

## Not recorded yet

- VS Code extension, desktop app and cloud sessions: they cannot run on this machine. The shared format still needs one real log from each app to confirm. Only the `entrypoint` value is known to differ in the logs, and that is not proof of one format.
- Plan mode that is refused: not recorded. Only the approved plan is in `interactive/`.
- Other sign-in kinds (API key and others): only the subscription sign-in was available. Plan mode and the API-key question are separate.
- Rewinding the code without a new prompt, and a rewind whose new prompt starts from an empty input box: not recorded. The rewind in `interactive/` merged the restored text with the new prompt (see "Rewind").
- `CLAUDE_CONFIG_DIR`, `cleanupPeriodDays`, and a session whose log was deleted.

## Credential value

The `api-request-route` record has a `credential` field, and that record appears only in 2.1.358 (see "Versions compared").
Across the 2.1.358 sessions on the recording machine, the field has 318 values, all 5 characters long, and they are one and the same value.
It is not one of the short kind words `none`, `key`, `token`, `oauth` or `subscription`, so the cleaned files show it as `[removed]`.
The value is not printed here. The `provider` field is `anthropic`. The sign-in was the subscription sign-in (the banner said "Claude subscription").

## Interactive session (`interactive/`)

One tmux session, one session file. Each part below is checked against the timestamps and record numbers in the file (as committed).

- **Message during a tool call** (lines 52–64). Prompt at 52 starts a `sleep 40` (tool call at 55, 11:00:46). A message is typed while the command runs.
  The message is written to the queue at 56 (`queue-operation`, `enqueue`, 11:00:51). The command is moved to the background, and the queue entry is removed at 57 (`remove`, `reason: absorbed_mid_turn`, 11:00:52).
  The tool result at 58 (11:00:52) says the command "was moved to the background so that a message that arrived while it was running can reach you".
  The answer at 63 (11:00:54) uses the message, and `turn_duration` at 64 ends the turn at 11:00:54. The message arrived before the turn ended.
  The message has no user record of its own: its text is in the queue records and is used in the answer.
- **Interrupt during a tool call** (lines 84–90). Prompt at 84, `sleep 60` at 88 (11:02:10). Escape at 11:02:17. The tool result at 89 says the user does not want to proceed with the tool use.
  A user text record at 90 says `[Request interrupted by user for tool use]`. This marker exists for an interrupt during a tool call. The interrupt while the model was writing, in `interrupted/`, has no such marker.
- **Slash command typed by hand** (lines 92–112). Typing `/count-words` gives a user record at 92 with `<command-message>` and `<command-name>`, then a meta record at 93 with `invokedSkill` whose `path` is `projectSettings:count-words`. The answer at 111 is the command's result, and the turn ends at 112.
  `/cost` opened a usage panel and wrote no record; local panels are not logged.
- **Rewind, then a new prompt** (lines 114–161). Prompt one.txt at 114; prompt two.txt at 133 (its answer at 144); rewind with Escape Escape, then "Restore code and conversation" on the two.txt prompt.
  The new prompt at 146 has the same `parentUuid` as the replaced prompt at 133, so the log branches there. The new record holds both texts: the restored "two" prompt and the typed "three" prompt, because the restored text was still in the input box.
  The answer at 160 is "TWO-DONE | THREE-DONE", and the turn ends at 161. The answer is full, but the prompt is not clean. A clean rewind needs the input box emptied first.
- **Plan mode** (lines 163–211). Shift+Tab sets the mode to plan. Record 163 is the `plan_mode` attachment (`reminderType: full`, no plan file yet). Record 173 is `permission-mode: plan`.
  The session reads README.md (Read at 168), writes only its plan file (Write at 183, in the Claude Code plans folder), and calls `ExitPlanMode` at 193.
  Record 194 says the user approved the plan; 195 is the `plan_mode_exit` attachment. The edit to README.md (Edit at 205) follows, and record 211 is `permission-mode: default`.
  Plan mode makes the model plan before editing, but shell commands can still change files while it is on, so it does not guarantee that no files change.

## Rewind

The rewind case in `rewind/` has no rewind marker record, and its last prompt has no answer. The interactive case above adds a rewind with a full answer. In both, the new prompt shares its `parentUuid` with the replaced prompt, so the log branches.
The converter has to follow the branch to its newest record.

## Interrupt and queued message

- `interrupted/`: the first prompt ("Count from 1 to 300") has a user record with no answer after it (Escape was pressed while it ran). There is no marker record for an interrupt while the model is writing.
- The second message ("List 60 fruits") was sent after that, and its answer ended at 08:57:42. The next message, "Also finish your answer with the word DONE.", arrived at 08:57:43, about one second after that answer ended. It was not sent while an answer was running.
- `/compact` gives a `system` record with `subtype: compact_boundary`, then a user record with `isCompactSummary`.

## Versions compared

The same prompt and the same demo folder (with a `CLAUDE.md` that asks for `VERSION-1`) were run in 2.1.302, 2.1.317 and 2.1.358, each in its own folder (`compare-2.1.*/`).
All three loaded `CLAUDE.md` (an `instructions` attachment at line 11) and ended their answer with `VERSION-1`.

| Difference | 2.1.302 | 2.1.317 | 2.1.358 |
| --- | --- | --- | --- |
| Record type `ai-title` | yes (2 records) | no | no |
| Record types `api-request-route`, `data-flow-records` (2), `derived-from` | no | no | yes |
| `assistant` fields `dataFlowOn`, `madeBy`, `promptCacheRequested` | no | no | yes |
| `user` fields `dataFlowOn`, `rowSource`, `sentAtMs`, `turnPromptId` | no | no | yes |
| `attachment` fields `accountUuid`, `cutAtBoundary`, `dataFlowOn` | no | no | yes |
| `attachment` fields `assumedUtc`, `builtInPluginTypes`, `digests` | no | yes | yes |

All other record types (`assistant`, `user`, `attachment` types `instructions`, `model`, `environment`, `date`, `skill_listing`, `session_context` and so on, `cost-state`, `queue-operation`, `atis-latch`, `last-prompt`) are in all three.

**Instruction files.** The instruction file was logged in 2.1.302, 2.1.317 and 2.1.358 (above). In a separate check, 2.1.267 and 2.1.268 also logged an `instructions` attachment with a `Project` entry (line 11) and answered with the rule word. So in this test instruction files were logged from 2.1.267 on, not from 2.1.268 as had been suggested. Versions older than 2.1.267 were not tested.

## Older versions that could not be used

Each of these ran one normal session with the small model, and no log is kept:

| Version | Result |
| --- | --- |
| 2.0.0, 2.0.72, 2.1.2 | Sign-in failed: "Invalid API key · Please run /login" |
| 2.1.284, 2.1.292 | Signed in, but the small model is not in this version's model catalog ("isn't described by this version's model catalog") |
| 2.1.302, 2.1.317 | Worked (kept as `version-2.1.302/` and `version-2.1.317/`, and as `compare-*`) |

No credential was looked for or copied to get past the sign-in failures.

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
- API response ids (`msg_`, `req_`, `toolu_`) and background task ids: replaced by made-up ids of the same shape. Not yet applied to the 19 older cases (see below).
- Words that begin with `sk-` are removed only where no letter, digit, `_` or `-` comes before them, so that `task-notification` stays whole.
- Subagent ids: one made-up id for each subagent, used in the file names and in every record that names it.
- Organisation names: replaced.
- Kernel version: replaced.
- Unchanged: record types, field names, their order, lists and their lengths, numbers (including every token count), booleans,
  nulls, timestamps, version and model.

## How it was checked

- `tests/test_claude_code_mocks.py` searches every file here for the private patterns above, and checks that each line parses and
  that every side file belongs to a session.
- The cleaning was compared with the raw logs, line by line: same lines, same keys in the same order, same list lengths, same
  numbers. The latest run checked 1302 lines in 29 sessions with no problems. The token counts of every session are the same.
- **Not done yet:** 19 older cases (all except `interactive/`, `compare-*/`, and the six instruction cases `agents-md-only/`,
  `claude-md-beside-agents-md/`, `claude-md-parent/`, `claude-md-subfolder/`, `rules-and-import/`, `rules-path-scoped/`) were cleaned
  before the API-id and background-task-id rules existed. They still hold API response ids (`msg_`, `req_`, `toolu_`) and background task ids.
  The six instruction cases and the newer cases were cleaned with those rules. The older 19 need cleaning again from their raw logs.
- **Known:** `claude-md-home/` has the user-level `CLAUDE.md` on purpose. The other instruction cases do not, once re-run (see above).
- The files were read by hand in part (environment, attachment and record samples). The raw logs were never printed.

## Making a new recording

Do not record in the repository itself: use an invented demo repository. Clean with the same replacements, check with the same
patterns, and add the case to the table above.
