# docs

Documentation for people who use or run Unpack. The main [README](../README.md) stays short and links here.

## Layout

| File | What it covers |
| --- | --- |
| `how-it-works.md` | The analysis: fixed checks and the three tiers |
| `commands.md` | Every command and option of the CLI |
| `configuration.md` | Every setting: what it does and how to change it |
| `harnesses.md` | Which harnesses work, and what is special to each |
| `self-hosting.md` | Installing, updating and removing |
| `privacy.md` | What is stored, and who can see it |
| `images/` | Screenshot and diagram. `diagram.py` draws the two SVG files, for light and dark. |

Elsewhere: [CONTRIBUTING.md](../CONTRIBUTING.md) for development, [deploy/README.md](../deploy/README.md) for running a server,
[CHANGELOG.md](../CHANGELOG.md) for releases.

## Commands

```bash
python docs/images/diagram.py    # draw the diagram again
pytest tests/test_docs.py        # links, commands and file names
```


## Rules

@AGENTS.md
