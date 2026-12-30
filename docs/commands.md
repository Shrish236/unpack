# Commands

The installer puts the `unpack` CLI on your computer. `unpack --help` lists the commands, `unpack COMMAND --help` explains one, and
`unpack --version` prints the version. Where a command takes `owner/name`, `.` stands for the repository of the current folder.

## Every day

| Command | What it does |
| --- | --- |
| `unpack status` | How many sessions were looked at, sent and reviewed by AI, and what waits |
| `unpack sync` | Check and send new sessions now, without waiting for the background service |
| `unpack sync --repo owner/name` | The same for one repository |
| `unpack sync --finish` | Also treat sessions that are still open as finished |
| `unpack check` | How each rule and skill file of this repository loads, and which can never load. Needs no server. |
| `unpack check FOLDER` | The same for another folder |

## Choose what is looked at

| Command | What it does |
| --- | --- |
| `unpack only owner/name` | Look at this repository and no other; several names are fine |
| `unpack only` | Show the choice |
| `unpack only --all` | Look at every repository again |
| `unpack ignore owner/name` | Never look at a repository |
| `unpack ignore owner/name --undo` | Look at it again |
| `unpack days 365` | How far back to look for sessions; 90 days if you set nothing |
| `unpack days all` | Look at all sessions |

A repository can decide for everyone with a file `.unpack.yml`: `capture: off` sends nothing, `capture: metadata` sends numbers and results without
any text.

## AI review

| Command | What it does |
| --- | --- |
| `unpack ai on`, `unpack ai off` | Turn the AI review on or off |
| `unpack ai 200` | Set the daily limit in credits of your harness; 100 at first. This wins over the website. |
| `unpack harness` | Show which agentic harness you use |
| `unpack harness kiro` | Choose it: `kiro`, `claude-code` or `other`; several names are fine. Only Kiro's sessions can be read today. |
| `unpack model` | Show the two AI models in use, and which ones your account offers at what price |
| `unpack model analysis NAME` | Choose the model that reviews your sessions; `default` goes back |
| `unpack model suggestions NAME` | Choose the model that finds patterns and writes fixes, for a server on this computer; `default` goes back |

## The server on this computer

These work after `./install.sh --server local`.

| Command | What it does |
| --- | --- |
| `unpack server`, `unpack server status` | Whether it runs, and where its settings and logs are |
| `unpack server start` | Start the server and its database. Docker has to be running. |
| `unpack server stop` | Stop both |
| `unpack server restart` | Restart the server, for example after changing its settings |

## Background service and sign-in

| Command | What it does |
| --- | --- |
| `unpack start`, `unpack stop` | Start the background service, or stop and remove it |
| `unpack login`, `unpack logout` | Sign in or out on this computer |
| `unpack setup` | Sign in and start the background service; the installer does this for you |

`login` and `setup` take `--server ADDRESS`, `--invite CODE` to join a team, and `--no-browser` to only print the link. `setup` also takes
`--only owner/name`, and `--harness NAME` to skip the question about your harness.

## Install, update and remove

Run these in the folder that you cloned.

| Command | What it does |
| --- | --- |
| `./install.sh --server local` | Install everything on this computer. Run it again after `git pull` to update. |
| `./install.sh --server https://HOST` | Install the CLI for your own server |
| `unpack uninstall` | List what goes, ask once, and remove everything Unpack made here, with a local server and its database |
| `unpack uninstall --keep-data` | Keep the results and settings on this computer |
| `unpack uninstall --yes` | Don't ask, even if some results were not sent |
| `./uninstall.sh` | The same when the installation is broken; `--yes` doesn't ask |

The installer also takes `--port N` (only with `--server local`), `--only owner/name`, `--harness NAME` and `--invite CODE`.

## For finding faults

| Command | What it does |
| --- | --- |
| `unpack run` | The background loop itself; normally the service starts it |
| `unpack formats` | Show how older Kiro files are built, without any of their contents |
