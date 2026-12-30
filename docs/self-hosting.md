# Run Unpack yourself

You need macOS or Linux, git and curl. Unpack brings its own Python. The AI review uses the sign-in of your [agentic harness](harnesses.md).

```bash
git clone https://github.com/unpack-labs/unpack.git && cd unpack
```

## On your own computer

Docker has to be running, because the database lives in it. One command sets up the database, the server, the website and the CLI:

```bash
./install.sh --server local
```

The first time, it asks which agentic harness you use and which AI models. `--harness kiro` skips the questions. Then open http://localhost:8000. No sign-in and no API key are needed, and everything keeps running after a restart of the computer. If the port
is taken, add `--port 8010`. To begin with one repository, add `--only owner/name`.

Where Linux has no systemd, as in some containers and WSL, run `unpack server start` and `unpack start` after a restart of the computer.

`unpack status` shows how far it is, and `unpack server` whether the server runs. [All commands](commands.md)

### AI

**Fixes need no API key.** For each one, Unpack starts a new session of a harness on this computer with your own sign-in (Kiro, or Claude Code if there
is no Kiro): no tools, no files, deleted afterwards. `LOCAL_AI` in the [server's settings](configuration.md) chooses the agent.

### Pull requests

Press *Connect GitHub* in the settings or on a suggested fix. GitHub then asks you to create a small app (everything is
filled in), to choose repositories, and to sign in. The app belongs to you, can only add branches and pull requests, and its key stays encrypted
in your database. After a merge, the page shows it within a minute.

## With a server for your team

[Set up the server](../deploy/README.md) first. Then each person installs the CLI:

```bash
./install.sh --server https://your-host
```

This signs them in through the browser and starts the CLI in the background. Their sessions of the last 90 days then appear on the website.
Without a choice, the sessions of every repository on this computer go to that server. To send those of one repository only, add `--only owner/name`.

The hosted Unpack is not open yet, so `./install.sh` without `--server` only says so.

## Update

`git pull`, then the same install command again. Your sign-in, settings and data stay.

## Remove everything

```bash
unpack uninstall
```

It lists what goes, asks once, and removes the CLI, its settings, the sign-in and the results on this computer. With a local server, that goes
too, with its database. Then delete the folder. If the installation is broken, or you started things by hand, use `./uninstall.sh` in this folder.
The sessions of your harness and your repositories are never touched.
