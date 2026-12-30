# Settings

You don't have to set anything: `./install.sh --server local` writes a settings file that works. This page lists every value, what it does and how to
change it.

## The quick way

Most things people want to change have a command or a place on the website:

| You want to | Do this |
| --- | --- |
| Change the credits a day | `unpack ai 200` for this computer, or the settings page of the website for all of your computers |
| Say which agentic harness you use | `unpack harness kiro`. The installer asks for it the first time. |
| Use a better or a cheaper AI model | `unpack model` shows both models and what you can choose; `unpack model analysis NAME`, `unpack model suggestions NAME` |
| Turn the AI review off or on | `unpack ai off`, `unpack ai on` |
| Look further back than 90 days | `unpack days 365` or `unpack days all` |
| Look at certain repositories only, or leave one out | `unpack only owner/name`, `unpack ignore owner/name` |
| Send numbers and results without any text | The settings page of the website, or `capture: metadata` in the file `.unpack.yml` of a repository |
| Keep sessions for a longer or shorter time | The settings page of the website, as the admin of the team |
| Use another port on your own computer | `./install.sh --server local --port 8010` |

For the credits, the value of this computer (`unpack ai 200`) wins over the website, and the website wins over `DAILY_CREDITS` of the server.

## The server's settings

They stand in a file named `.env`, one `NAME=value` in each line. Change the file, then restart the server. An empty value counts as not set.

| How you run it | The file | After a change |
| --- | --- | --- |
| `./install.sh --server local` | `~/.local/share/unpack/server/.env` | `unpack server restart` |
| A server for a team | `.env` next to `docker-compose.prod.yml` | `./deploy.sh` |
| From the source, for development | `.env` in the folder that you cloned, made from [`.env.example`](../.env.example) | Start the server and the worker again |

### Needed

The installer fills these in. For a team server, start from [`.env.prod.example`](../deploy/.env.prod.example).

| Name | What it does | Example or default |
| --- | --- | --- |
| `UNPACK_BASE_URL` | The address people open. It must start with `https://`, except on localhost. | `http://localhost:8000` |
| `DATABASE_URL` | Where the Postgres database is, with its user and password | `postgresql://unpack:PASSWORD@localhost:5432/unpack` |
| `SESSION_SECRET` | Protects sign-ins, and marks which problems are the same. **Don't change it later**, or known problems are listed anew. At least 32 characters: `openssl rand -hex 32`. It is not about the sessions of your agent. | none |
| `TOKEN_ENCRYPTION_KEY` | Encrypts the stored sessions. **Keep a copy: without it nobody can read them.** To change it, put the new key first: `NEW,OLD`. | none |
| `DATA_DIR` | The folder for the encrypted sessions | `/data` |
| `DEV_VIEWER_LOGIN` | On localhost only: everyone who opens the website is signed in under this name | `local`, set by the installer |

### Analysis

| Name | What it does | Default |
| --- | --- | --- |
| `DAILY_CREDITS` | Credits of your harness that Unpack may use in a day on each computer, for reviews and fixes together; 0 to 1000 | `100` |
| `ISSUE_MIN_SESSIONS` | In how many sessions a problem must occur before it is listed as repeated. Comparing before and after a fix needs as many. | `3` |
| `ISSUE_MIN_SESSIONS_COSTLY` | The same for problems that cost a lot | `2` |
| `ISSUE_COSTLY_CREDITS` | From how many credits on a problem counts as costly | `1` |

### The two AI models

| Name | What it does | Default |
| --- | --- | --- |
| `ANALYSIS_MODEL` | Reviews each session (Tier 1 and Tier 2). It runs on each person's computer, through their own sign-in and credits. | the default model of the harness |
| `SUGGESTION_MODEL` | Finds patterns across sessions and writes the suggested fixes (Tier 3), when Unpack runs on your own computer. A team server uses `LLM_MODEL` instead. | the default model of the harness |

- **The default** is the model that your harness uses when nobody chooses one. In Kiro that is `auto`, unless you set another default there.
- **Which names work** depends on your Kiro account. `unpack model` lists them with their price: `1.3x` costs about three times as much as `0.4x`.
- **A better model uses up the daily credits sooner.** The rest of the sessions then waits until the next day, so raise the limit too: `unpack ai 300`.
- **A new model counts from then on.** Sessions that were already reviewed stay as they are.
- `unpack model` on a computer wins over these two values. If your Kiro account doesn't have the model that the server names, choose another one that way.
- With `LOCAL_AI=claude`, give `SUGGESTION_MODEL` a name that Claude Code knows, such as `opus`.
- Our labelled sessions were reviewed with `claude-haiku-4.5`, which is also one of the cheaper models. Others may judge differently.

### AI that finds patterns and writes fixes

On your own computer, Unpack uses the Kiro or Claude Code that you are signed in to, and needs no API key:

| Name | What it does | Default |
| --- | --- | --- |
| `LOCAL_AI` | Which one: `auto` (Kiro, then Claude Code; the other way round if you use only Claude Code), `kiro`, `claude` or `off` | `auto` |
| `LOCAL_AI_DAILY_USD` | The most that Claude Code may cost in a day, in US dollars | `5` |
| `LOCAL_AI_TIMEOUT_S` | Seconds to wait for an answer | `180` |

A server for a team has no harness of its own, so it needs a service with an OpenAI-style API. Without one, everything else works. On your own computer
these win over `LOCAL_AI`. Short parts of sessions go to the service, so choose one that doesn't train on them.

| Name | What it does | Default |
| --- | --- | --- |
| `LLM_API_KEY` | The key of the service. The next three are needed with it. | none |
| `LLM_BASE_URL` | Its address, such as `https://api.example.com/v1` | none |
| `LLM_PROVIDER` | Its name, which people see on the website | none |
| `LLM_MODEL` | The model to use | none |
| `LLM_USD_PER_M_INPUT` | Its price for a million input tokens in US dollars. The monthly limit is counted with it. | `1` |
| `LLM_USD_PER_M_OUTPUT` | Its price for a million output tokens | `5` |
| `LLM_MONTHLY_USD_PER_TEAM` | The most a team may use in a month, in US dollars | `2` |
| `LLM_EXTRA` | More fields for each request, as JSON | `{}` |
| `LLM_TIMEOUT_S` | Seconds to wait for an answer | `60` |

### GitHub

On your own computer there is nothing to set: press *Connect GitHub* on the website. A team server needs only `SETUP_CODE`.

| Name | What it does | Default |
| --- | --- | --- |
| `SETUP_CODE` | A code of at least 20 characters. Whoever enters it at `/setup` may create the GitHub App. It does nothing once the app exists. | none |
| `GITHUB_CLIENT_ID` | Only for an app that you made by hand, as the next five: its client id, for sign-in | none |
| `GITHUB_CLIENT_SECRET` | Its client secret | none |
| `GITHUB_APP_ID` | Its number, for pull requests | none |
| `GITHUB_APP_SLUG` | Its name in the address on GitHub | none |
| `GITHUB_APP_PRIVATE_KEY_PATH` | The file with its private key | `/secrets/app.pem` |
| `GITHUB_WEBHOOK_SECRET` | The secret of its webhook; needed with `GITHUB_APP_ID` | none |
| `GITHUB_API_URL` | The address of GitHub's API | `https://api.github.com` |
| `GITHUB_WEB_URL` | The address of GitHub's website | `https://github.com` |

### Only for Docker Compose

| Name | What it does | Default |
| --- | --- | --- |
| `POSTGRES_PORT` | From the source: the port of the database on your computer. Change it in `DATABASE_URL` too. | `5432` |
| `POSTGRES_PASSWORD` | Team server: the password of the database, the same as in `DATABASE_URL` | none |
| `UNPACK_IMAGE` | Team server: the image to run | none |
| `UNPACK_REGISTRY` | Team server: where `./deploy.sh VERSION` finds the image of that version | none |

### Rarely needed

| Name | What it does | Default |
| --- | --- | --- |
| `WORKER_CONCURRENCY` | How many jobs the worker does at the same time | `2` |
| `GROUP_DELAY_SECONDS` | How long to wait for more sessions before problems are grouped again | `30` |
| `JOB_STUCK_SECONDS` | After how many seconds a job counts as stuck and is started again | `600` |
| `MAX_PAYLOAD_COMPRESSED_BYTES` | The largest upload of one session, compressed | 25 MB |
| `MAX_PAYLOAD_UNCOMPRESSED_BYTES` | The same, unpacked | 150 MB |
| `MIN_CLI_VERSION` | The oldest CLI that may send sessions | `0.2.0` |
| `CLI_DIR` | The folder with the CLI that the server hands out | `dist/cli` |
| `CLI_RELEASE_FILE` | The signed release that CLIs update themselves to. It does nothing until you have a [release key](../deploy/README.md#cli-releases). | none |

## The settings of the CLI

They stand in `~/.config/unpack/config.json`. Use the commands where there is one; the background service takes a change over by itself.

| Name | What it does | How to change it |
| --- | --- | --- |
| `server` | The server that results go to | `unpack login --server ADDRESS` |
| `harnesses` | The agentic harnesses that you use. Only Kiro's sessions can be read today. | `unpack harness NAME` |
| `ai` | Whether AI reviews your sessions | `unpack ai on`, `unpack ai off` |
| `daily_credits` | Credits a day on this computer | `unpack ai 200` |
| `analysis_model` | The model that reviews sessions | `unpack model analysis NAME` |
| `suggestion_model` | The model that writes fixes, for a server on this computer | `unpack model suggestions NAME` |
| `import_days` | How many days to look back; `0` is all | `unpack days 365`, `unpack days all` |
| `only_repos` | Look at these repositories and no other | `unpack only owner/name` |
| `excluded_repos` | Never look at these | `unpack ignore owner/name` |
| `auto_update` | `false`: this computer doesn't update itself | In the file |
| `token_store` | `file`: keep the sign-in in a private file, not in the key store of the system | In the file |

Environment variables of the CLI are for unusual setups. Set them before you install, so that the background service gets them too.

| Name | What it does | Default |
| --- | --- | --- |
| `UNPACK_HOME` | Where Unpack is installed | `~/.local/share/unpack` |
| `UNPACK_STATE_DIR` | Where it keeps its results and logs | `~/.local/state/unpack` |
| `UNPACK_CONFIG_PATH` | The settings file of the CLI | `~/.config/unpack/config.json` |
| `UNPACK_KIRO_DIR` | Where Kiro keeps its sessions | `~/.kiro` |
| `UNPACK_KIRO_BIN` | The `kiro-cli` program, if Unpack doesn't find it | found by itself |
| `UNPACK_CLAUDE_BIN` | The `claude` program, for a server that you start by hand | found by itself |
| `UNPACK_SERVER` | Another server, only for commands in this terminal | the `server` above |
