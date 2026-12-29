# docs

For people who use or run Unpack. The main `README.md` stays short and links here.

| File | What belongs there |
| --- | --- |
| `how-it-works.md` | The analysis |
| `commands.md` | Every command and option. `tests/test_docs.py` compares it with the program. |
| `harnesses.md` | Which harnesses work, and what is special to one |
| `self-hosting.md` | Installing, updating and removing |
| `privacy.md` | What is stored, and who can see it |
| `images/` | Pictures. `python docs/images/diagram.py` draws the diagram for light and dark; change it there, not in the SVG files. |

- Write short sentences with everyday words. Say what the reader can do, and leave out how the code does it.
- Promise only what works today. Mark the rest as planned or in progress, and give no numbers that nobody measured.
- Say "agentic harness", and name Kiro only where something is true of Kiro alone.
- A command that people should copy gets its own block, without a `$`.
- Pictures show made-up data only, such as `acme/shop`.
- Say each thing in one place and link to it. When behaviour changes, change its page in the same commit.
