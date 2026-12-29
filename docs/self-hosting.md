# Run Unpack yourself

You need macOS or Linux, git and curl. Unpack brings its own Python. The AI review uses your own Kiro sign-in.

```bash
git clone https://github.com/Shrish236/unpack.git && cd unpack
```

## On your own computer

Docker has to be running, because the database lives in it. One command sets up the database, the server, the website and the laptop program:

```bash
./install.sh --server local
```

Then open http://localhost:8000. No sign-in and no API key are needed, and everything keeps running after a restart of the computer. If the port
is taken, add `--port 8010`.

| Command | What it does |
| --- | --- |
| `unpack status` | How many sessions were looked at, sent, and reviewed by AI |
| `unpack server` | Whether the local server runs, and where its settings and logs are. Also `start`, `stop` and `restart`. |
| `unpack only owner/name` | Look at this repository alone |
| `unpack days all` | Look at older sessions too, not only those of the last 90 days |
| `unpack check` | In a repository: how each steering and skill file loads, and which can never load. Needs no server. |

### AI

**Fixes need no API key.** For each one, Unpack starts a new Kiro session (or Claude Code, if there is no Kiro) with your own sign-in: no tools, no
files, deleted afterwards. `LOCAL_AI` in the server's settings chooses the agent.

### Pull requests

Press *Connect GitHub* in the settings or on a suggested fix. GitHub then asks you to create a small app (everything is
filled in), to choose repositories, and to sign in. The app belongs to you, can only add branches and pull requests, and its key stays encrypted
in your database. After a merge, the page shows it within a minute.

## With a server for your team

[Set up the server](../deploy/README.md) first. Then each person installs the laptop program:

```bash
./install.sh --server https://your-host
```

This signs them in through the browser and starts the program in the background. Their sessions of the last 90 days then appear on the website.
To begin with one repository, add `--only owner/name`.

The hosted Unpack is not open yet, so `./install.sh` without `--server` only says so.

## Update

`git pull`, then the same install command again. Your sign-in, settings and data stay.

## Remove everything

```bash
unpack uninstall
```

It lists what goes, asks once, and removes the program, its settings, the sign-in and the results on this computer. With a local server, that goes
too, with its database. Then delete the folder. If the installation is broken, or you started things by hand, use `./uninstall.sh` in this folder.
Kiro's own sessions and your repositories are never touched.
