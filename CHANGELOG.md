# Changelog

What changed for people who use Unpack. For everything else, see the [commits](https://github.com/unpack-labs/unpack/commits/main).

## 0.6.0

- Finds skills that the agent should have used: by their description and commands, and with the AI review, no longer by their name alone.
- The AI review always sees the start and the end of a tool's output, and is told what Unpack left out. It no longer blames the agent for that.
- The server stores a change before it says so. A page that loaded again at once could still show the old state.
- Removes a private key also when only a part of it was shown, and more kinds of secrets: tokens of PyPI, DigitalOcean and Slack apps, cookies, and logins for
  MySQL, Docker and `.netrc`. After the update, your sessions are read and sent once more, so that what was sent before is cleaned too.
- Knows many more ways to run tests, such as `docker compose exec api pytest`, `just test` and `node --test`. An agent that ran tests in a way
  that Unpack doesn't know is no longer accused of not having run any.
- "Did the fix help?" leaves out sessions that AI has not read, if only AI can see the problem. Before, it took them for sessions without the problem.
- "Download my results" also holds the problems that were found.
- The first install asks which agentic harness you use and which AI models Unpack should use, from the list that Kiro offers you. With a harness that isn't
  supported yet, it stops and says so.
- The background program also runs where Linux has no systemd, as in some containers and WSL. Before, the installer said "ready" although nothing ran.
- The website shows how many credits Unpack used on each of your machines, today and in the last 30 days.
- When the server is away for long, results that wait to be sent take up at most about 500 MB. Then checking pauses until some of them are sent.
- The CLI can update itself from the server it is connected to. It installs only what is signed with the release key of Unpack.
- The installer ends with what Unpack looks at, and how to choose repositories, pause it and remove it.
- AI reviews and fixes now use the default model of your harness; before, it was always Claude Haiku 4.5. In Kiro the default can cost more credits.
- You can choose the AI models: `unpack model analysis NAME` for reviewing sessions, `unpack model suggestions NAME` for the suggested fixes.
- [All settings](docs/configuration.md) are described on one page. `UNPACK_CLOUD` and `RECONCILE_INTERVAL_SECONDS`, which nobody needed, are gone.
- Unpack is open source, under AGPL-3.0-only. For Apache-2.0 exceptions, see [LICENSING.md](LICENSING.md).
