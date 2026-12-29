# Unpack

**Find what goes wrong in your AI coding sessions, and fix it for good.**

Unpack reads the sessions of your coding agent and shows where it went wrong and why. When a problem keeps coming back, it suggests one small change to
your rules or skills, and then checks whether the change helped. It works with [Kiro](https://kiro.dev) today.

Unpack is **open source** and free to run yourself. A **hosted version is coming soon**.

![Repeated problems of a repository in Unpack](docs/images/repository.png)

## How it works

| | Where | What it does |
| --- | --- | --- |
| **Fixed checks** | Your computer | Code finds facts: broken rules, unused skills, repeated failures, failing tests |
| **Tier 1** | Your computer | AI reads every turn, judges those findings and looks for more, such as false claims and unfinished work |
| **Tier 2** | Your computer | AI compares the whole session with what you asked for |
| **Tier 3** | Your server, which can be the same computer | AI finds what repeats across sessions, why, and what to change |

You review each change as a pull request. Unpack never merges. [More on the analysis](docs/how-it-works.md)

## Run it yourself

You need macOS or Linux, git, curl, Kiro, and Docker running.

```bash
git clone https://github.com/Shrish236/unpack.git && cd unpack
```

```bash
./install.sh --server local
```

Open http://localhost:8000. You need no account and no API key; the AI review uses your own Kiro credits, at most 100 a day unless you change it.

## Learn more

- [Run it yourself](docs/self-hosting.md): settings, pull requests, a server for your team, removing it
- [Commands](cli/README.md) of the laptop program
- [Privacy](docs/privacy.md): what is stored, and who can see it
- [Contributing](CONTRIBUTING.md)

## License

[AGPL-3.0](LICENSE). The laptop program and the analysis are [Apache-2.0](LICENSING.md).
