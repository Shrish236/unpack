# Unpack

Finds what goes wrong in AI coding sessions, writes a fix for your rules, and shows whether it helped.

Works with [Kiro](https://kiro.dev) today. Other agents need only a converter to the shared session format
([ATIF](unpack_core/schema.py)); the checks stay the same.

## What it does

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

**Custom agents.** Unpack notes which Kiro agent ran a session. What the agent's own file lists as `file://` is given to it in full, although the
log doesn't say so, and counts as loaded. Of `skill://` files the agent gets the name and the description, and loads the rest when it needs it. Kiro
stores only the agent chosen last, so after a switch inside an older session the first one isn't known.

**Agents kept in one repository that work in another.** A session is shown under the repository where the work happened: the one with the most changed
files, whichever folder was opened. The others are listed on its page. Unpack finds the agent's home in the opened folders, in `~/.kiro/agents` and the
files listed there, or through the session that started the workflow. The rules of both are checked, each against its own files, and a problem counts in
the repository that holds the rule, so its pull request goes there. The page of the agent's repository shows how each agent and rule does everywhere.
Rules of a repository that wasn't opened never reach the agent; Unpack says so and does not suggest a new wording for them. If any repository that was
opened or changed in a session has opted out, or sends no text, that holds for the whole session.

What was measured and what an AI judged is always marked. What is not known is shown as unknown, never as zero.
The page of a session starts with how it ended, what was asked and what happened, and a row of its turns that shows where the trouble was. Below come the
problems one by one, each with its reason and what to do next time, and then every turn with its events.

Subagents are shown inside the session that started them, and all together count as one session, also where Kiro gave them a session of their own.
The page "How it works" of the website explains the analysis; the page of a session shows only what is about that session.

The checks count as new, and that page says so, until they are at least 90% right on a labelled set (`scripts/score.py`).

Steps of a Kiro workflow, sessions started by another agent and runs from a script are analysed too, and marked as such. Their instructions don't count as a person's words. So are runs of Kiro Crew. Where Kiro notes nothing, for example when your own script starts sessions one by one, the AI summary judges who ran the session. It sees how many messages there were, how long the waits were, and how many other sessions began with the same instructions. The website marks that as a guess. A session in a git worktree belongs to the repository the worktree was made from, also after the worktree is deleted; where nothing tells which one it was, it is listed under `local/unknown-repository`.

## Privacy

- Sessions outside a git repository are listed under the name of their folder. `unpack ignore local/folder` leaves one out.
- Passwords and keys are removed on your machine, before anything is stored or sent.
- Only you can open your sessions. Your team sees counts and short evidence without names.
- Session texts are encrypted on the server and deleted after 90 days, results after a year. Both can be changed.
- You can leave out repositories, send no text at all, turn AI off, or delete everything.

## Install

You need macOS or Linux, git and curl. Unpack brings its own Python.

```bash
git clone https://github.com/Shrish236/unpack.git && cd unpack
```

```bash
./install.sh
```

This installs the laptop program, signs you in through the browser and starts it in the background. Your sessions of the last 90 days then appear
on the website. To begin with one repository, add `--only owner/name`.

> **The Unpack cloud is not open yet**, so for now this command only says so. Use `--server local` below, or `--server https://your-host` for
> [a server of your own](deploy/README.md).

**Update:** `git pull`, then the same install command again. Your sign-in, settings and data stay.

**Remove everything:**

```bash
unpack uninstall
```

It lists what goes, asks once, and removes the program, its settings, the sign-in and the results on this computer. With a local server, that goes
too, with its database. Then delete the folder. If the installation is broken, or you started things by hand, use `./uninstall.sh` in this folder.
Kiro's own sessions and your repositories are never touched.

## For developers: everything on your own computer

Docker has to be running, because the database lives in it. One command sets up the database, the server, the website and the laptop program:

```bash
./install.sh --server local
```

Then open http://localhost:8000. No sign-in and no API key are needed, and everything keeps running after a restart of the computer. If the port
is taken, add `--port 8010`.

| Command | What it does |
| --- | --- |
| `unpack status` | How many sessions were looked at, sent, and reviewed by AI |
| `unpack server` | Whether the local server runs, and where its settings and logs are. Also `start`, `stop` and `restart`. |
| `unpack only owner/name` | Look at this repository alone |
| `unpack days all` | Look at older sessions too, not only those of the last 90 days |
| `unpack check` | In a repository: how each steering and skill file loads, and which can never load. Needs no server. |

**Fixes need no API key.** For each one, Unpack starts a new Kiro session (or Claude Code, if there is no Kiro) with your own sign-in: no tools, no
files, deleted afterwards. `LOCAL_AI` in the server's settings chooses the agent.

**Pull requests:** press *Connect GitHub* in the settings or on a suggested fix. GitHub then asks you to create a small app (everything is
filled in), to choose repositories, and to sign in. The app belongs to you, can only add branches and pull requests, and its key stays encrypted
in your database. After a merge, the page shows it within a minute.

### Changing the code

To see a change, run the install command again. Or run the parts by hand, with reload; this needs Python 3.12, Node 22 and
[uv](https://docs.astral.sh/uv/):

```bash
make install && cp .env.example .env
```

Fill in the two secrets in `.env`, stop an installed server with `unpack server stop`, then:

```bash
docker compose up -d postgres && alembic -c server/alembic.ini upgrade head && make build-ui cli-wheel
```

```bash
make dev-server
```

```bash
make dev-worker
```

## The parts

| Folder | What it is |
| --- | --- |
| `unpack_core/` | Session format, Kiro converter, checks, AI questions, secret removal. No server code. |
| `cli/` | The [laptop program](cli/README.md) |
| `server/` | API and worker (FastAPI, Postgres) |
| `web/` | The website |
| `install.sh`, `uninstall.sh` | The two commands above |
| `packaging/` | Laptop installer that each server hands out, and signed releases |
| `deploy/` | [Running it on a server](deploy/README.md) |

## Tests and scores

```bash
make test lint
```

The tests need Postgres, but no Kiro account and no credits: sessions and AI answers are stored files. [How they work](tests/README.md), and
how to change behaviour on purpose. Real sessions are private and never belong in this repository; examples in tests are made up.

To judge how often the checks are right, make a review page from labelled sessions, press Right or Wrong in the browser, and score the answers:

```bash
python scripts/score.py /private/folder --page review.html
```

```bash
python scripts/score.py /private/folder --answers unpack-answers.json
```
