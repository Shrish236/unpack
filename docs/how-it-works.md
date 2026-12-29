# How Unpack works

1. **Checks each session on your machine.** Fixed code measures facts: rules that were broken, skills that were not loaded, commands that
   failed again and again, work that ended with failing tests, corrections you had to make.
2. **Lets a small AI review each session**, through your own Kiro sign-in and inside a daily credit limit.
   - *Tier 1* reads the session turn by turn and hands its notes on to the next turn. It also judges whether a problem had a good reason, and
     finds claims that are not true ("all tests pass"). Long tool output is shortened; no turn and no tool call is left out.
     After the notes on a turn it also judges what the fixed checks found there. It adds a one-line reason, or takes back a finding that a check got
     wrong. That needs an event in the log as proof and a second look; the session page then lists it only under "Taken back by the AI review".
     It looks for seven more kinds of problems in each turn: a broken condition, work left undone without a word, a shortcut, an error that was
     passed over, wasted work, a wrong assumption and a risky action. Code checks the proof of each, and a second reading must agree. What the person was told about is no problem.
   - *Tier 2* compares the whole session with the request, and looks for the same kinds of problems across turns. For a long session it starts from an overview of every turn.
     It also names longer steering files and skills that were loaded although the session had nothing to do with them, and skills that the agent
     should have loaded but did the work without.
   - Code checks the answers of both.
3. **Finds what keeps coming back** across the sessions of a repository, on the server. A clear problem is listed from 3 sessions on; small things
   and open questions also need a tenth of all sessions. *Tier 3* describes what the sessions have in common.
   - **What lies underneath.** "People have to correct the agent" may have another reason each time. Tier 3 says what each case was about and puts cases with the
     same cause together. The page shows which share was repeated, which happened once and which is unclear, or that nothing is in common.
   - **Loaded without need.** A file that wasn't needed in at least half of the sessions that loaded it is listed, with a new header that loads it for certain
     files or by its description. General rules and short files are left out.
4. **Suggests one small change** to your steering or skill files. You can edit it and open a pull request from the website; Unpack never merges.
5. **Compares sessions before and after** the change, and says so when there is not enough data.

## Custom agents

Unpack notes which Kiro agent ran a session. What the agent's own file lists as `file://` is given to it in full, although the
log doesn't say so, and counts as loaded. Of `skill://` files the agent gets the name and the description, and loads the rest when it needs it. Kiro
stores only the agent chosen last, so after a switch inside an older session the first one isn't known.

## Agents kept in one repository that work in another

A session is shown under the repository where the work happened: the one with the most changed
files, whichever folder was opened. The others are listed on its page. Unpack finds the agent's home in the opened folders, in `~/.kiro/agents` and the
files listed there, or through the session that started the workflow. The rules of both are checked, each against its own files, and a problem counts in
the repository that holds the rule, so its pull request goes there. The page of the agent's repository shows how each agent and rule does everywhere.
Rules of a repository that wasn't opened never reach the agent; Unpack says so and does not suggest a new wording for them. If any repository that was
opened or changed in a session has opted out, or sends no text, that holds for the whole session.

## What the pages show

What was measured and what an AI judged is always marked. What is not known is shown as unknown, never as zero.
The page of a session starts with how it ended, what was asked and what happened, and a row of its turns that shows where the trouble was. Below come the
problems one by one, each with its reason and what to do next time, and then every turn with its events.

Subagents are shown inside the session that started them, and all together count as one session, also where Kiro gave them a session of their own.
The page "How it works" of the website explains the analysis; the page of a session shows only what is about that session.

The checks count as new, and that page says so, until they are at least 90% right on a labelled set (`scripts/score.py`).

## Workflows and scripts

Steps of a Kiro workflow, sessions started by another agent and runs from a script are analysed too, and marked as such. Their instructions don't count as a person's words. So are runs of Kiro Crew. Where Kiro notes nothing, for example when your own script starts sessions one by one, the AI summary judges who ran the session. It sees how many messages there were, how long the waits were, and how many other sessions began with the same instructions. The website marks that as a guess. A session in a git worktree belongs to the repository the worktree was made from, also after the worktree is deleted; where nothing tells which one it was, it is listed under `local/unknown-repository`.
