# The laptop program

Watches Kiro sessions, checks them on this machine and sends the results to an Unpack server. Installed with the command shown on
your server's website.

| Command | What it does |
| --- | --- |
| `unpack status` | What it is doing, and what waits to be sent |
| `unpack ai off`, `unpack ai 200` | Turn AI review off, or set the daily limit in Kiro credits (100 at first). This wins over the website |
| `unpack only owner/name` | Look at this repository and no other (several names are fine). `--all` ends it; no name shows the choice |
| `unpack ignore owner/name` | Never look at a repository |
| `unpack sync`, `unpack sync --repo owner/name` | Check and send now, everything or one repository |
| `unpack login`, `logout`, `start`, `stop` | As they say |
| `unpack days 365`, `unpack days all` | How far back to look for sessions; 90 days if you set nothing |
| `unpack server` | The Unpack server on this computer, if there is one: `start`, `stop`, `restart` |
| `unpack uninstall` | Removes everything Unpack made here, with a local server and its database. `--keep-data` keeps results and settings. |

In all of these, `.` stands for the repository of the current folder.

A repository can decide for everyone with a file `.unpack.yml`: `capture: off` sends nothing, `capture: metadata` sends numbers and
results without any text.

The AI review reads up to four sessions at the same time, also of the same repository. The turns of one session are read in order.

`unpack uninstall` lists what goes and asks first.

Results wait on this machine while the server can't be reached. Passwords and keys are removed before anything is stored or sent.
