# Supported agentic harnesses

An agentic harness is the program that runs a coding agent, gives it tools and keeps a log of what it did. Unpack is made for all of them.

| Agentic harness | Reading its sessions | AI review of each session | Writing suggested fixes |
| --- | --- | --- | --- |
| [Kiro](https://kiro.dev) | ✅ Supported | ✅ Supported | ✅ Supported |
| [Claude Code](https://code.claude.com) | 🚧 In progress | 🚧 In progress | ✅ Supported on a local server |
| Others | Planned | Planned | With an API key on the server |

The installer asks which harness you use, and `unpack harness` changes it later. You can choose one that isn't supported yet: Unpack keeps the choice, and
analyses nothing until an update can read its sessions.

## How a harness is added

A converter turns the log of the harness into one common format. Everything after that works on this format: the fixed checks, the three tiers, the
website and the pull requests. To help with a harness, [open an issue](https://github.com/unpack-labs/unpack/issues) first.
[The parts of the code](../CONTRIBUTING.md#the-parts)

## Kiro

**Custom agents.** Unpack notes which agent ran a session. What the agent's own file lists as `file://` is given to it in full, although the log doesn't
say so, and counts as loaded. Of `skill://` files the agent gets the name and the description, and loads the rest when it needs it. Kiro stores only the
agent chosen last, so after a switch inside an older session the first one isn't known.

**Where an agent comes from.** Unpack finds the home of an agent in the opened folders, in `~/.kiro/agents` and the files listed there, or through the
session that started the workflow.

**Workflows, scripts and Kiro Crew.** Steps of a workflow, sessions started by another agent and runs from a script are analysed too, and marked as such.
Where Kiro notes nothing, for example when your own script starts sessions one by one, the AI summary judges who ran the session. It sees how many
messages there were, how long the waits were, and how many other sessions began with the same instructions. The website marks that as a guess.
