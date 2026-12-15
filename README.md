<div align="center">

# Unpack

**Turn-by-turn session observability, evidence-checked analysis, and human-reviewed improvement suggestions for AI coding agents.**

Unpack captures what your coding agents and developers actually did, verifies every claim against verbatim transcript evidence,<br>
and turns repeated corrections, skill gaps, and tool friction into actionable steering/skill drafts and team policies.

[![Live demo](https://img.shields.io/badge/live%20demo-GitHub%20Pages-2ea44f)](https://shrish236.github.io/unpack/)
[![Python](https://img.shields.io/badge/python-3.11%2B-blue)](pyproject.toml)
[![Node](https://img.shields.io/badge/node-20%2B-339933)](web/package.json)

[Kiro V3 local observability](#kiro-v3-local-observability) · [Quickstart](#quickstart) · [What Unpack does](#what-unpack-does) · [PR analysis](#pr-analysis) · [Live demo](https://shrish236.github.io/unpack/) · [Docs](docs/README.md)

<img src="docs/images/executive.png" alt="The executive dashboard: skill adherence, repeat overrides, claims verified by code and changes nobody asked for" width="860">

</div>

---

## Why

Coding agents make engineering decisions all day: which library to pull in, which pattern to follow, whether to retry a failing tool, whether to follow your steering rules. Most of that context vanishes as soon as the terminal closes.

Unpack answers practical questions from ground-truth session data:

- **Where are agent credits and time actually going?** Which tools fail most, which files/MCP servers cause rework loops, and how often are steering files loaded?
- **What do developers keep repeating to their agent?** Which corrections or missing conventions should become a `.kiro/steering/*.md` rule or `.kiro/skills/*/SKILL.md` skill?
- **Did the agent follow our rules and do what it claimed?** Every extracted finding is checked against verbatim transcript quotes and deterministic facts — never taken on faith.
- **For teams & PR reviewers:** Why did each function in a PR change, which changes lack test reach, and which repeated overrides should graduate into tracked team policies?

> **AI proposes, evidence decides.** Deterministic signals (tool errors, credits, denials, reverts, test runs, diffs) are computed directly from raw transcripts with no LLM involved. Any LLM-extracted finding must include a **verbatim quote** verified against the exact turn before it is stored. And Unpack **never silently mutates `.kiro/` or agent behavior** — every suggestion is surfaced for a human to review, copy, or dismiss.

---

## Current Capabilities at a Glance

| Capability | Status | Harness / Scope |
|---|---|---|
| **Passive Kiro V3 watcher & repo segregation** (`unpack kiro watch` / `sync` / `install`) | Available | Kiro CLI V3 (`@kiro/agent`, tested on `kiro-cli 3.10.3`) |
| **Zero-API-key turn analysis via local `kiro-cli`** | Available | Reuses existing `kiro-cli login` subscription (`qwen3-coder-next` 0.05x, `auto`, etc.) |
| **Local Kiro usage & suggestions UI (`#/kiro`) + CLI (`unpack kiro suggestions`)** | Available | Single-developer local loop (usage KPIs, turn inspector, draft steering/skill snippets) |
| **Pre-push session capture & local secret scrubbing** (`unpack install` / `unpack push`) | Available | Gemini CLI, Antigravity, Claude Code |
| **PR code graph & change explanation** (`unpack_graph` + PR comments) | Available | Python repositories |
| **Governance inbox & Executive / Managers dashboards** | Available | Measured session rollups + sample baseline demo |

---

## Kiro V3 Local Observability

Unpack includes an end-to-end **single-developer local observability loop for Kiro V3** that requires **one-time installation**, **zero Kiro hooks**, and **zero extra LLM API keys**.

### How it works

```mermaid
flowchart LR
    Kiro["Kiro CLI V3<br/>~/.kiro/sessions/&lt;hash&gt;/sess_*/"] -. read-only poll .-> Watch["unpack kiro watch<br/>(launchd / systemd)"]
    Watch -- "repo-segregated turns<br/>secrets scrubbed locally" --> Ingest["POST /v1/ingest/turn"]
    subgraph LocalServer["Local Unpack Server (localhost:8000)"]
        Ingest --> DB[("Postgres<br/>agent_sessions, turns,<br/>turn_findings, repo_suggestions")]
        Ingest --> T0["Tier 0 extractor<br/>credits, tool errors,<br/>denials, reverts, steering"]
        DB --> Worker["Background worker<br/>analyze_turn"]
        Worker -- "headless, --trust-tools=<br/>isolated eval-stage/" --> Eval["Local kiro-cli<br/>(your subscription)"]
        Eval -- "verbatim-quote checked" --> Sugg["Suggestion synthesizer<br/>steering / skill / friction"]
        Sugg --> DB
    end
    DB --> CLI["unpack kiro suggestions"]
    DB --> UI["Local Web UI<br/>http://localhost:8000/#/kiro"]
```

### Design guarantees

- **Strictly read-only on Kiro:** Never writes to `.kiro/` or `~/.kiro/`, installs zero Kiro hooks, and never silently alters agent behavior mid-session.
- **Automatic repository segregation:** Reads `workspacePaths` from each session's `session.json`, resolves the git `origin` remote into `owner/name`, and segregates all turns, metrics, and suggestions per repository. Non-git scratch directories are skipped automatically.
- **Per-repo privacy controls (`.unpack.yml`):** Drop a `.unpack.yml` in any repo root to opt out (`capture: false` or `capture: off`) or upload metrics/tool names without prompt text (`capture: metadata`). All payloads are scrubbed locally by `SecretScanner` before leaving the CLI.
- **Sleep, reboot & offline resilient:** Tracks exact byte offsets per `messages.jsonl` (advancing only past completed `turn_end` records), spools failed uploads as atomic `.json.gz` files under `~/.local/state/unpack/spool/` and drains them FIFO once the server is reachable, and installs as a user-level OS background service (`launchd` on macOS, `systemd --user` on Linux).
- **Zero extra API keys & anti-recursion:** Tier 1 turn analysis runs your existing `kiro-cli` login headlessly (`kiro-cli chat --v3 --no-interactive --trust-workspace --output-format stream-json --trust-tools= --effort low`) inside `~/.local/state/unpack/eval-stage/` (which the watcher unconditionally ignores) and deletes its temporary eval session via `--delete-session` right after reading the JSON response.
- **Credit protection:** Trivial turns (no tool failures, denials, reverts, or steering signals) skip the LLM automatically; a configurable daily call cap (`KIRO_MAX_ANALYSIS_CALLS_PER_DAY`, default `50`) degrades gracefully to Tier 0; and you can point `KIRO_CLI_MODEL=qwen3-coder-next` (0.05x credit multiplier) to analyze turns for fractions of a credit.

### Kiro CLI commands

| Command | What it does |
|---|---|
| `unpack kiro inspect [--session ID\|PATH] [--json]` | Parse and inspect a local Kiro V3 session on disk (turns, credits, tools, Tier 0 flags, workspace snapshot) without talking to any server. |
| `unpack kiro sync [--dry-run] [--json] [--server URL]` | Run a single capture, secret-scrub, and upload pass over `~/.kiro/sessions` (plus drain any offline spool). |
| `unpack kiro watch [--poll-seconds 10] [--server URL]` | Run the read-only polling background watcher loop in the foreground (guarded by a process lock). |
| `unpack kiro install [--server URL] [--no-start]` | Save `~/.config/unpack/kiro.json` and install the macOS `launchd` or Linux `systemd --user` background service. |
| `unpack kiro uninstall [--remove-config]` | Stop and remove the OS background watcher service. |
| `unpack kiro status` | Show watcher config, discovered V3 sessions, legacy V2 count, tracked cursors, and pending offline spool size. |
| `unpack kiro suggestions [--repo owner/name] [--all] [--no-drafts] [--json]` | Print per-repo Kiro usage stats and prioritized steering/skill/friction suggestions with ready-to-copy draft snippets. |

### Local Kiro API endpoints

| Endpoint | Purpose |
|---|---|
| `POST /v1/ingest/turn` | Idempotent gzipped turn-level ingest (auto-creates repo on localhost; bearer token required on remote servers). |
| `GET /api/local/kiro/repos` | List repositories with captured Kiro sessions, turn counts, Kiro credits, tool errors, and open suggestion counts. |
| `GET /api/local/kiro/repos/{owner}/{name}` | Usage KPIs, tool failure breakdown, steering loaded counts, top friction entities, workspace config snapshot, recent sessions, and prioritized suggestions. |
| `GET /api/local/kiro/sessions/{id_or_external_id}` | Turn-by-turn breakdown with prompts, steering loaded, tool calls, subagents, Tier 0 flags, and verified `TurnFinding`s. |
| `POST /api/local/kiro/suggestions/{id}/status` | Mark a suggestion as `accepted`, `dismissed`, or `open`. |

---

## Quickstart

You need **Python 3.11+**, **Node 20+**, and **Docker** (for Postgres 16).

### Option A: Local Kiro V3 Observability (Zero API Keys)

1. **Install dependencies & start Postgres:**

```bash
git clone https://github.com/Shrish236/unpack.git
cd unpack

docker compose up -d postgres
pip install -e ".[dev]"
(cd web && npm install && npm run build)
```

2. **Create a local `.env`:**

```bash
cp .env.example .env
```

Set these values in `.env` for local single-developer mode (generate secrets with `openssl rand -hex 32` and a Fernet key with `python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`):

```dotenv
UNPACK_BASE_URL=http://localhost:8000
DATABASE_URL=postgresql+asyncpg://unpack:unpackpass@localhost:5432/unpack
DEV_VIEWER_LOGIN=local-dev
DATA_DIR=./data

# Reuse your local kiro-cli login subscription (no Gemini/Anthropic API keys needed)
KIRO_ANALYSIS_ENABLED=true
KIRO_CLI_MODEL=qwen3-coder-next
KIRO_CLI_EFFORT=low
KIRO_MAX_ANALYSIS_CALLS_PER_DAY=50
```

3. **Run migrations and start the local server + worker:**

```bash
alembic -c server/alembic.ini upgrade head

# Terminal 1: API + built Web UI on http://localhost:8000
make dev-server

# Terminal 2: Background worker (runs Tier 1 Kiro turn analysis & suggestion synthesis)
make dev-worker
```

*(For frontend hot-reload during UI development, you can also run `make dev-ui` on `http://localhost:5173`.)*

4. **Connect your Kiro CLI (one-time setup):**

Make sure `kiro-cli` is signed in (`kiro-cli whoami`), then install or run the passive watcher:

```bash
# Inspect your latest local Kiro V3 session right away (offline, read-only)
unpack kiro inspect

# Install the OS background watcher (or run `unpack kiro sync` for a single manual pass)
unpack kiro install --server http://localhost:8000
unpack kiro sync
```

5. **View your usage & suggestions:**

- **Terminal:** `unpack kiro suggestions`
- **Browser:** open `http://localhost:8000/#/kiro` (or `http://localhost:8000/kiro`)

### Option B: Push-Based PR Analysis & Governance Dashboards

To also run the push-based workflow (Gemini CLI, Antigravity, Claude Code) with sample dashboard data:

```bash
make seed-dashboard
make fake-sessions
```

Register a repository via `POST /admin/repos` (see [docs/api-contract.md](docs/api-contract.md)) to obtain an ingest token, then install the git pre-push hook inside the target repo:

```bash
unpack install --server "http://localhost:8000" --token "<your-ingest-token>"
```

Use `unpack push --dry-run` to preview what would be uploaded and `unpack status` to inspect CLI state. See [cli/README.md](cli/README.md).

### Run the tests & linter

```bash
# Kiro V3 parser, watcher, ingest, analyzer, and local API tests (24 tests)
pytest tests/test_kiro_transcript.py tests/test_cli_kiro.py tests/server/test_turns_ingest.py tests/server/test_kiro_analysis.py tests/server/test_local_kiro_api.py -v

# Full test suite (requires Postgres on localhost:5432)
make test

# Linter
make lint
```

LLM calls are mocked in the test suite, so running tests spends zero Kiro credits and requires no API keys.

---

## What Unpack Does (Full Platform)

### 1. Analyse agent sessions

Unpack supports two capture modes:

- **Turn-by-turn passive capture (Kiro V3):** `unpack kiro watch` polls `~/.kiro/sessions/` in the background and uploads completed turns incrementally per repository.
- **Push-time capture (Gemini CLI, Antigravity, Claude Code):** `unpack install` attaches a non-blocking `pre-push` hook that captures the branch session, scrubs secrets locally, and uploads it alongside the diff.

**Deterministic signals (no LLM involved):**

| Signal | How it is measured |
|---|---|
| Tool usage & error rates | Per tool (`read_file`, shell, MCP tools, etc.), calls, failures, and error rate directly from transcripts. |
| Credits & latency | Kiro V3 credits (`usage_summary.promptTurnSummaries`) and turn elapsed duration (`elapsedTime`). |
| Permission denials | Tool calls rejected or denied by the developer, plus repeated approval prompt counts. |
| Rework & rollbacks | Failing test/edit loops (`attempts`), `checkpoint_revert` tombstones, and cancelled turns. |
| Steering & workspace config | Loaded steering files per turn plus read-only snapshots of `.kiro/steering/`, `.kiro/skills/`, `.kiro/settings/mcp.json` (metadata only), and `.kiro/specs/`. |
| Diff & test facts | `new-dependency` / `skipped-test` flags from diffs, test commands run, exit codes, and edits after the last test run. |

### 2. Validate every model claim

Unpack never treats an agent's or analyzer's prose as ground truth:

- **Verbatim quotes required:** Every extracted finding or decision must carry a quote that matches the cited turn verbatim (whitespace-normalized). Anything hallucinated or paraphrased is dropped and counted (`rejected_llm` / `decisions_rejected`).
- **Role & rule checks:** Human corrections must sit on user turns; cited steering rules must exist in the workspace/repo snapshot.
- **Fact checking:** Claims like "all tests pass" or "only touched file X" are checked against actual tool runs and diffs; unsupported claims raise an `unsupported` flag.

### 3. Turn repeated patterns into suggestions & policies

- **Local Kiro suggestions (`repo_suggestions`):** Repeated corrections, ignored/unused skills, and recurring entity friction (failing MCP servers, commands, tests) are clustered across turns and sessions into prioritized suggestions with draft `.kiro/steering/<slug>.md` or `.kiro/skills/<name>/SKILL.md` snippets. Developers review, copy, accept, or dismiss them.
- **Governance inbox & decision briefs:** Across push-based team sessions, repeated overrides graduate into policy candidates (`CANDIDATE_MIN_SESSIONS`, default `2`) with rework estimates, reach analysis, conflict checks, and post-approval adherence tracking (`advice`, `check`, `gate`).
- **Dashboards:**

| Route | Audience / Purpose |
|---|---|
| `#/kiro` (or `/kiro`) | **Local Kiro usage & suggestions:** per-repo credits, tool error rates, steering usage, turn-by-turn session inspector, and copyable steering/skill drafts. |
| `#/exec` | **Executive:** skill adherence, repeat overrides per 100 sessions, claims verified by code, unrequested changes, policy backlog. |
| `#/team` | **Managers:** team/repo rework hotspots, requirement vs. agent friction split, prioritized suggestions. |
| `#/govern` | **Governance inbox:** policy candidates, decision briefs, active policies, skill rule adherence, and decision history. |
| `#/pr` (and `/a/{id}`) | **PR analysis:** interactive Python change graph, per-function reasons with turn evidence, test reach, and grouped diffs. |

<p align="center">
  <img src="docs/images/governance.png" alt="The governance inbox" width="860">
</p>

---

## PR Analysis

Alongside session observability and governance, Unpack explains Python pull requests so reviewers can understand agent-written changes without reading diffs linearly:

<p align="center">
  <img src="docs/images/pr-analysis.png" alt="A PR analysis: the change graph, the reason for each function, and the diff" width="860">
</p>

- **Change graph (`unpack_graph/`):** Interactive tree-sitter graph of changed functions, callers, callees, and blast radius with edge confidence tiers (`EXTRACTED`, `INFERRED`, `AMBIGUOUS`).
- **Per-function reasons & evidence:** Whether the user asked for the change or the agent decided it, anchored to the exact session turn.
- **Test reachability:** Functions labelled `direct`, `reached`, `reached_uncertain`, or `none`.
- **PR comment automation:** Keeps one GitHub PR comment updated with a summary, risk flags, rendered graph PNG, and link to the live page.

---

## Security & Privacy

- **Local secret scrubbing before upload:** The CLI strips `.env` values, provider token patterns (GitHub, AWS, Google, OpenAI, Anthropic, Slack, Stripe, etc.), private keys, and high-entropy secrets before anything leaves the machine.
- **MCP secret safety:** Workspace snapshots capture MCP server names and transports only — never `env` secret values from `mcp.json`.
- **Per-repo opt-out & metadata-only mode:** Controlled via `.unpack.yml` in any repository root.
- **Non-blocking & read-only capture:** The Kiro watcher is strictly read-only on `~/.kiro/`; the git pre-push hook never blocks a push.
- **Auth boundaries:** Localhost / `DEV_VIEWER_LOGIN` works seamlessly for single-dev local setups; non-local servers enforce bearer ingest tokens and GitHub OAuth viewer checks.

Never commit a real `.env`, GitHub App private key (`*.pem`), or API key.

---

## Configuration

All settings are loaded via environment variables (see [`.env.example`](.env.example) and [`server/app/config.py`](server/app/config.py)):

| Variable | Purpose |
|---|---|
| `DATABASE_URL` | Postgres connection string (`postgresql+asyncpg://...`). |
| `UNPACK_BASE_URL` | Base URL (`http://localhost:8000` locally, or public HTTPS URL for GitHub App / OAuth). |
| `DATA_DIR` | Directory for cached mirrors, graphs, images, and gzipped turn transcripts. |
| `KIRO_ANALYSIS_ENABLED` | Enable Tier 1 turn analysis for Kiro V3 sessions (default `true`). |
| `KIRO_CLI_BIN` | Optional explicit path to `kiro-cli` (auto-detected from `PATH` or `~/.local/bin/kiro-cli`). |
| `KIRO_CLI_MODEL` | Model passed to headless `kiro-cli` (e.g. `qwen3-coder-next` for 0.05x credits, or empty for default). |
| `KIRO_CLI_EFFORT` | Reasoning effort for headless `kiro-cli` analysis (`low` by default). |
| `KIRO_MAX_ANALYSIS_CALLS_PER_DAY` | Daily cap on headless Kiro LLM evaluations per local server (default `50`). |
| `GEMINI_BACKEND` | LLM backend for push analyses: `ai_studio` (Gemini API key) or `kiro_cli` (reuse local Kiro CLI). |
| `GEMINI_API_KEY`, `REASONING_ENABLED` | Enable Gemini API passes for push-based PR/governance analyses. |
| `GITHUB_APP_ID`, `GITHUB_APP_PRIVATE_KEY_PATH`, `GITHUB_CLIENT_ID`, `GITHUB_CLIENT_SECRET` | Optional GitHub App & OAuth settings for team PR comments and private repo cloning. |
| `SESSION_SECRET`, `RENDER_TOKEN_SECRET`, `ADMIN_TOKEN`, `TOKEN_ENCRYPTION_KEY` | Required server secrets (minimum 32 chars; Fernet key for `TOKEN_ENCRYPTION_KEY`). |
| `DEV_VIEWER_LOGIN`, `PUBLIC_VIEWER` | Local dev / public demo viewer bypass. Never enable on a server hosting private data. |

---

## Live Demo & Deployment

- **Static demo:** **https://shrish236.github.io/unpack/** hosts a read-only snapshot of 20 analyzed pushes to a fork of `httpx` (published via [`.github/workflows/pages.yml`](.github/workflows/pages.yml)). See [web/README.md](web/README.md#static-demo-github-pages).
- **Self-hosted deployment:** See [`deploy/docker-compose.prod.yml`](deploy/docker-compose.prod.yml), [`cloudbuild.yaml`](cloudbuild.yaml), and [deploy/README.md](deploy/README.md).

---

## Repository Layout

| Path | What it is |
|---|---|
| [`cli/`](cli/README.md) | The `unpack` CLI: passive Kiro V3 watcher (`cli/kiro/`), workspace snapshotter, offline spool, OS service installer, pre-push hook, secret scrubber, and adapters for Gemini CLI, Antigravity, and Claude Code. |
| [`server/`](server/README.md) | FastAPI API, Postgres models & Alembic migrations, background job worker, Kiro V3 transcript/turn analysis & suggestion engine, `KiroCLIClient` headless backend, push governance pipeline, and GitHub App integration. |
| [`unpack_graph/`](unpack_graph/README.md) | Tree-sitter Python code knowledge graph library and `unpack-graph` CLI behind PR analysis. |
| [`web/`](web/README.md) | React 19 + TypeScript + Vite UI: Local Kiro usage & suggestions (`#/kiro`), Executive/Managers dashboards, Governance inbox, and PR graph viewer. |
| [`contract/`](contract/) | Exported API JSON Schemas and frontend contract fixtures. |
| [`deploy/`](deploy/README.md) | Production Docker Compose, Cloud Run front door, and backup scripts. |
| [`docs/`](docs/README.md) | Architecture docs, pipeline designs, and API contract. |
| [`tests/`](tests/) | Unit and Postgres integration tests for Kiro V3, CLI, server pipelines, and code graph. |

---

## Documentation

Start at [docs/README.md](docs/README.md):

- [Governance pipeline](docs/governance-pipeline.md): how sessions become decisions, policy candidates, and dashboard numbers.
- [Session pipeline](docs/session-pipeline.md): how transcripts become turns, reasons, and verified evidence.
- [Server design](docs/server-design.md) and [API contract](docs/api-contract.md).
- [Code graph design](docs/graph-design.md), [graph API](docs/graph-api.md), and [UI design](docs/ui-design.md).

---

## Status and Current Limits

- **Kiro V3 observability** is currently focused on the **single-developer local loop** (passive watcher → local server/Postgres → headless `kiro-cli` analysis → local CLI & `#/kiro` UI). Multi-developer org/team rollups for Kiro sessions and automated GitHub PR generation for suggested steering/skill changes are planned next.
- **PR code graph analysis** (`unpack_graph`) supports **Python only**. Session capture, turn analysis, and suggestions are language-agnostic.
- **Legacy Kiro V2 sessions** (`~/.kiro/sessions/cli/`) are detected and reported by `unpack kiro status` / `sync`, but only Kiro V3 (`@kiro/agent`) transcripts are parsed.
- **Push-based capture** supports Gemini CLI, Antigravity, and Claude Code.
- Neo4j is optional and used only by the standalone `unpack-graph` CLI and its tests.
