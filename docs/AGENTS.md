# docs: rules

Which page is about what: [CLAUDE.md](CLAUDE.md).

- Write short sentences with everyday words. Say what the reader can do, and leave out how the code does it.
- Promise only what works today. Mark the rest as planned or in progress, and give no numbers that nobody measured.
- Say "agentic harness", and name Kiro only where something is true of Kiro alone.
- `tests/test_docs.py` compares `commands.md` with the CLI, and `configuration.md` with the settings in the code. Change the diagram in `docs/images/diagram.py`, not in the SVG files.
- A command that people should copy gets its own block, without a `$`.
- Pictures show made-up data only, such as `acme/shop`.
- Say each thing in one place and link to it. When behaviour changes, change its page in the same commit.
