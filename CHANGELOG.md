# Changelog

What changed for people who use Unpack. For everything else, see the [commits](https://github.com/unpack-labs/unpack/commits/main).

## 0.6.0

- Finds skills that the agent should have used: by their description and commands, and with the AI review, no longer by their name alone.
- The AI review always sees the start and the end of a tool's output, and is told what Unpack left out. It no longer blames the agent for that.
- The server stores a change before it says so. A page that loaded again at once could still show the old state.
- Unpack is open source, under AGPL-3.0-only. For Apache-2.0 exceptions, see [LICENSING.md](LICENSING.md).
