# Unpack

**Find what goes wrong in your AI coding sessions, and fix it for good.**

[![CI](https://github.com/unpack-labs/unpack/actions/workflows/ci.yml/badge.svg)](https://github.com/unpack-labs/unpack/actions/workflows/ci.yml)
[![License: AGPL-3.0](https://img.shields.io/badge/license-AGPL--3.0-blue)](LICENSE)
[![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-3776AB)](pyproject.toml)
[![TypeScript](https://img.shields.io/badge/website-TypeScript-3178C6)](web/)

Unpack silently reads the sessions of your coding agent and shows where it went wrong and why. When a problem keeps coming back, it suggests one small
change to your rules or skills, and then checks whether the change helped. Install it once: it runs in the background, and starts with the sessions you
already have.

Unpack is **open source** and free to run yourself. A **hosted version is coming soon**.

![Repeated problems of a repository in Unpack](docs/images/repository.png)

[Why Unpack](#why-unpack) · [For large projects](#for-large-projects) · [How it works](#how-it-works) · [Supported harnesses](#supported-agentic-harnesses) ·
[Run it yourself](#run-it-yourself) · [Commands](#commands) · [Documentation](#documentation)

## Why Unpack

Coding agents do a lot of the work now, but hardly anyone reads back what they did. A session ends with "all tests pass", and the next one starts.
So the same mistakes return, and they cost time, credits and trust:

| What happens today | What Unpack does |
| --- | --- |
| The agent breaks a rule you wrote down, and nobody notices | Checks your rules against every session, and shows the exact step |
| "All tests pass" is not true | Compares what the agent said with what really ran |
| The same failing command is run again and again | Counts how often it happens, in how many sessions, and what it cost where that is known |
| A skill exists, but the agent does the work by hand | Names the skill that should have been loaded |
| Rules files grow, and nobody knows which rules help | Shows which files are loaded without need, and which can never load |
| Someone changes a rule and hopes | Compares the sessions before and after the change |

## For large projects

With many people, repositories and agents, one person sees only their own sessions. Unpack puts the results together:

- **One fix helps everyone.** A problem that three people each met once looks like chance to each of them. Unpack shows it as one repeated problem, and the
  fix goes into the rules that all of them share.
- **Changes go through your normal review.** Each fix is a pull request that you can edit. Unpack never merges.
- **Decisions rest on evidence.** Every finding links to the step in the session. After a merge, Unpack compares before and after, and says so when
  there is not enough data.
- **Shared agents and rules stay in view.** For agents that live in one repository and work in others, you see how they do everywhere.
- **People stay private.** Only you can open your sessions. The team sees counts and short evidence without names.
- **Your data can stay with you.** Run the server in your own network, and choose the AI provider for the work across sessions.

## How it works

### Once it is installed

You install Unpack once and keep working as before. There is nothing to start, tag or upload.

1. **It goes through your past sessions.** Unpack finds the sessions of the last 90 days that your harness kept on your computer, so you don't start
   with an empty page. `unpack days all` goes back further.
2. **It follows new sessions by itself.** A session counts as finished after 15 minutes without activity, and then gets its full review. The background
   service starts again whenever you sign in to your computer.
3. **Results arrive bit by bit.** The fixed checks are quick, and their results come first. The AI review takes its time: it reads every turn, up to four
   sessions at once, and new sessions go before old ones.
4. **It stays within your credit limit.** When the day's credits are used up, the remaining sessions wait and go on the next day. With many past
   sessions, the first round can take days.
5. **You look when you want to.** Open the website for the results, or run `unpack status` to see how far it is. The one thing left to you is to decide
   which suggested changes to open as a pull request and merge.

### What happens to each session

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/how-it-works-dark.svg">
  <img alt="Unpack reads the logs of your agentic harness on your computer: a clean log, fixed checks, Tier 1 and Tier 2. The Unpack server finds what repeats and suggests a change, which becomes a pull request with one click." src="docs/images/how-it-works-light.svg">
</picture>

| | Where | What it does |
| --- | --- | --- |
| **Fixed checks** | Your computer | Code finds facts: broken rules, unused skills, repeated failures, failing tests |
| **Tier 1** | Your computer | AI reads every turn, judges those findings and looks for more, such as false claims and unfinished work |
| **Tier 2** | Your computer | AI compares the whole session with what you asked for |
| **Tier 3** | Unpack server | AI finds what repeats across sessions, why, and what to change |

What an AI finds needs a step in the session as proof, and is marked as an AI result. It can still be wrong, and the checks are new: one click on
"Not a problem" takes a result out of every count. [More on the analysis](docs/how-it-works.md)

## Supported agentic harnesses

Unpack turns the logs of each harness into one common format, so every check works the same for all of them.

| Agentic harness | Status |
| --- | --- |
| [Kiro](https://kiro.dev) | ✅ Supported |
| [Claude Code](https://code.claude.com) | 🚧 In progress |
| Others | Planned |

[More on harnesses](docs/harnesses.md)

## Run it yourself

You need macOS or Linux, git, curl, a supported harness, and Docker running.

```bash
git clone https://github.com/unpack-labs/unpack.git && cd unpack
```

```bash
./install.sh --server local
```

The installer asks which agentic harness you use, and which AI models. Then open http://localhost:8000. You need no account and no API key: the AI review uses the sign-in and credits of your harness, at most 100 credits a day
unless you change it. [Settings, team servers and removing it](docs/self-hosting.md)

### What it looks at

Unpack looks at **every repository you use Kiro in**. To begin with one, add `--only owner/name` to the install command, or choose at any time with
`unpack only owner/name`. In the folder of a repository, `.` stands for its name. What is already on the website stays there. With a team server, the
results of every repository go to that server, so narrow it down first if you also have private projects on this computer.

## Commands

| Command | What it does |
| --- | --- |
| `unpack status` | Show what Unpack is doing, and what waits to be sent |
| `unpack sync` | Check and send new sessions now |
| `unpack check` | Show how each rule and skill file loads, and which can't |
| `unpack only owner/name` | Look at this repository and no other; several names are fine |
| `unpack only --all` | Look at every repository again |
| `unpack ignore owner/name` | Look at every repository but this one |
| `unpack stop` | Pause; `unpack start` goes on, also with the sessions from in between |
| `unpack ai off` | Turn the AI review off; `on` or a number of credits a day also work |
| `unpack model` | Show or change the AI models that review sessions and write fixes |
| `unpack server start` | Start the server on this computer; also `stop`, `restart` and `status` |
| `unpack uninstall` | Remove everything Unpack made here |

[All commands and options](docs/commands.md)

## Documentation

- [How the analysis works](docs/how-it-works.md)
- [Run it yourself](docs/self-hosting.md), and [set up a server for a team](deploy/README.md)
- [Commands](docs/commands.md)
- [Settings](docs/configuration.md): what each value does, and how to change it
- [Supported harnesses](docs/harnesses.md)
- [Privacy](docs/privacy.md): what is stored, and who can see it

## Contributing

Bug reports, ideas and pull requests are welcome: start with [CONTRIBUTING.md](CONTRIBUTING.md). Found a security problem? See [SECURITY.md](SECURITY.md).

## License

Unpack is distributed under [AGPL-3.0-only](LICENSE). For Apache-2.0 exceptions, see [LICENSING.md](LICENSING.md).
