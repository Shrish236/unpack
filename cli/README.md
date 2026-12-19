# Unpack CLI

Developer-side session watcher, server bootstrap, and read-only MCP server CLI.

See the root [README.md](../README.md) for full setup and usage instructions.

## Key Commands

- `unpack server setup --harness kiro` — generate `.env`, pick an open Postgres port, start Postgres, run migrations, build the UI.
- `unpack server up` — start the local API server and 3-tier session analysis worker.
- `unpack install --harness kiro` — install and start the read-only background Kiro session watcher.
- `unpack kiro sync | status | inspect | refresh | collate | synthesize | usage` — inspect or trigger session capture and 3-tier analysis.
- `unpack mcp --readonly` — run the scoped read-only Postgres stdio MCP server used by Tier 2 & Tier 3 analyzer agents.
