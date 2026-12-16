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
| **Clean Client vs. Server Setup** (`unpack install --harness kiro` vs. `./scripts/setup-server.sh` + `unpack server up`) | Available | Works locally on one laptop or split across dev laptops + remote server |
| **Passive Kiro V3 watcher & repo segregation** (`unpack kiro watch` / `sync`) | Available | Kiro CLI V3 (`@kiro/agent`, tested on `kiro-cli 3.10.3`) |
| **Context-aware per-turn analysis (Tier 1)** with previous-turn handoff & context-overload detection | Available | Reuses existing `kiro-cli login` (`claude-haiku-5.5` default, zero extra API keys) |
| **Single-session cross-session repository synthesis (Tier 2)** (`unpack kiro synthesize` / `insights`) | Available | Analyzes 20–30 sessions of a repo in 1 pass for common pain points & context health |
| **Local Kiro UI (`#/kiro`) + CLI (`unpack kiro insights` / `suggestions`)** | Available | Repo insights, context health, turn inspector, copyable steering/skill drafts |
| **Pre-push session capture & local secret scrubbing** (`unpack install --harness claude\|gemini\|antigravity`) | Available | Gemini CLI, Antigravity, Claude Code |
| **PR code graph & change explanation** (`unpack_graph` + PR comments) | Available | Python repositories |
| **Governance inbox & Executive / Managers dashboards** | Available | Measured session rollups + sample baseline demo |

---

## Kiro V3 Local Observability

Unpack includes a 3-tier **local observability & improvement loop for Kiro V3** with **zero Kiro hooks** and **zero extra LLM API keys** (reuses your existing `kiro-cli login` subscription with `claude-haiku-5.5` by default).

### How it works (3 Tiers)

```mermaid
flowchart LR
    Kiro["Kiro CLI V3<br/>~/.kiro/sessions/&lt;hash&gt;/sess_*/"] -. read-only poll .-> Watch["unpack install --harness kiro<br/>(launchd / systemd watcher)"]
    Watch -- "repo-segregated turns<br/>secrets scrubbed locally" --> Ingest["POST /v1/ingest/turn"]
    subgraph Server["Unpack Server (unpack server up)"]
        Ingest --> T0["Tier 0 (0 credits)<br/>credits, tool errors, contextUsage%,<br/>compactions, noise filter"]
        T0 --> DB[("Postgres<br/>agent_sessions, turns,<br/>turn_findings, repo_insights,<br/>repo_suggestions")]
        DB --> T1["Tier 1 — Per-Turn Worker<br/>1 kiro-cli session / qualifying turn<br/>+ Turn N-1 context & context% curve"]
        T1 --> DB
        DB --> T2["Tier 2 — Repo Synthesis<br/>1 kiro-cli session across 20–30 sessions<br/>(common pain points + context health)"]
        T2 --> DB
    end
    DB --> CLI["unpack kiro insights / suggestions"]
    DB --> UI["Web UI<br/>http://localhost:8000/#/kiro"]
```

### Design guarantees

- **Strictly read-only on Kiro:** Never writes to `.kiro/` or `~/.kiro/`, installs zero Kiro hooks, and never silently alters agent behavior mid-session.
- **Clean client vs. server split:** `unpack install --harness kiro` sets up **only** the client background watcher on a developer's laptop. `unpack server setup` / `unpack server up` runs on whichever machine hosts the server — so moving the server to a remote machine later requires zero re-architecture.
- **Multi-turn context passing & context-overload detection:** Each qualifying turn runs in its own isolated ephemeral `kiro-cli` session (deleted immediately after via `--delete-session`), receiving a bounded handoff from `Turn N-1` (prompt, edited files, commands, assistant outcome), rolling `established_decisions`, and Kiro's real `contextUsage%` trajectory + compaction events. That surfaces cross-turn redirects, unused skills, wrong tool calls, and `context_overload` / noisy `always` steering files.
- **Tier 0 noise filtering:** Benign one-off misses (e.g. `grep` exit code 1, or a single TDD test failure that passes later in the same turn) are filtered out of friction findings, and friction suggestions require repetition (`>= 2`) or a retry loop.
- **Single-session cross-session repository synthesis (Tier 2):** One headless `kiro-cli` pass inspects a compact digest across up to 30 sessions of a repository to surface executive summaries, ranked cross-session pain points, context health recommendations, and deduplicated steering/skill drafts — strictly grounded in real `TurnFinding` IDs from Postgres.
- **Per-repo privacy & offline resilience:** Auto-segregates by git `origin` remote (`owner/name`), skips non-git folders and internal `eval-stage/`, honors `.unpack.yml` (`capture: false | metadata`), scrubs secrets locally via `SecretScanner`, and spools offline turns as `.json.gz` files under `~/.local/state/unpack/spool/`.

### Kiro CLI commands

| Command | What it does |
|---|---|
| `unpack install --harness kiro [--server URL]` | Client-side one-time setup: saves `~/.config/unpack/kiro.json` and installs + starts the OS background watcher (`launchd` / `systemd --user`). |
| `unpack kiro inspect [--session ID\|PATH] [--json]` | Parse and inspect a local Kiro V3 session on disk without talking to any server. |
| `unpack kiro sync [--dry-run] [--json] [--server URL]` | Run one capture, secret-scrub, and upload pass over `~/.kiro/sessions` (and drain any offline spool). |
| `unpack kiro watch [--poll-seconds 10] [--server URL]` | Run the read-only polling watcher loop in the foreground. |
| `unpack kiro status` | Show watcher config, V3 sessions, legacy V2 count, tracked cursors, and pending offline spool. |
| `unpack kiro reanalyze [--repo owner/name] [--failed-only]` | Re-queue captured turns in `turn_index` order for context-aware reanalysis. |
| `unpack kiro synthesize [--repo owner/name] [--window 30]` | Run **one** headless cross-session synthesis pass across up to 30 sessions of a repository. |
| `unpack kiro insights [--repo owner/name] [--json]` | Show the latest cross-session executive summary, ranked pain points, and context health report. |
| `unpack kiro suggestions [--repo owner/name] [--all] [--json]` | Print per-repo usage stats and prioritized steering/skill/friction suggestions with ready-to-copy drafts. |
| `unpack kiro refresh [--repo owner/name] [--server-only] [--hard]` | Reset Kiro sessions, local cursor, stale findings/open suggestions, and re-run all sessions & analysis (Tier 0 → Tier 1 → Tier 2) from scratch without uninstalling/reinstalling. |

### Local Kiro API endpoints

| Endpoint | Purpose |
|---|---|
| `POST /v1/ingest/turn` | Idempotent gzipped turn-level ingest (auto-creates repo on localhost; bearer token required on remote servers). |
| `GET /api/local/kiro/repos` | List repositories with captured Kiro sessions, turn counts, Kiro credits, tool errors, and open suggestion counts. |
| `GET /api/local/kiro/repos/{owner}/{name}` | Usage KPIs, tool failure breakdown, steering loaded counts, latest `RepoInsight`, recent sessions, and prioritized suggestions. |
| `GET /api/local/kiro/sessions/{id_or_external_id}` | Turn-by-turn breakdown with prompts, `context_usage_pct`, `context_assessment`, steering loaded, tool calls, flags, and verified findings. |
| `POST /api/local/kiro/reanalyze` | Re-enqueue captured turns sequentially for context-aware analysis. |
| `POST /api/local/kiro/refresh` | Reset Kiro analysis state from scratch (re-parse stored transcripts + re-analyze, or purge sessions for a fresh CLI re-sync). |
| `POST /api/local/kiro/repos/{owner}/{name}/synthesize` | Run (or queue) a single cross-session Tier 2 synthesis pass over the repository's sessions. |
| `GET /api/local/kiro/repos/{owner}/{name}/insights` | List synthesized cross-session insights for a repository. |
| `POST /api/local/kiro/suggestions/{id}/status` | Mark a suggestion as `accepted`, `dismissed`, or `open`. |

---

## Quickstart

You need **Python 3.11–3.13**, **Node 20+**, and **Docker** (for Postgres 16).

### Step 1: Set up & start the Unpack Server (single command)

Run this once on whichever machine hosts the Unpack server (your laptop today, or a remote VM later):

```bash
git clone https://github.com/Shrish236/unpack.git
cd unpack

# Picks Python 3.11-3.13, creates .venv, generates .env secrets, picks port 5432
# (or auto-selects 5433+ if 5432 is busy), starts Postgres, runs migrations, builds web/dist
./scripts/setup-server.sh --harness kiro

# Start API + built Web Dashboard + Background Worker together
.venv/bin/unpack server up
```

*(If you've already activated `.venv`, you can run `unpack server setup --harness kiro` and `unpack server up` directly.)*

### Step 2: Install the Client Watcher (on each developer machine)

Make sure `kiro-cli` is signed in (`kiro-cli whoami`), then install the read-only client watcher:

```bash
# Prompts for your harness if --harness is omitted; points at localhost:8000 by default
.venv/bin/unpack install --harness kiro --server http://localhost:8000

# Trigger an immediate capture pass (the background watcher handles future turns automatically)
.venv/bin/unpack kiro sync
```

### Step 3: Inspect Usage, Synthesize Repo Insights & Review Suggestions

- **Browser:** open `http://localhost:8000/#/kiro` (or `http://localhost:8000/kiro`) and click **Synthesize repo insights**.
- **Terminal:**
  ```bash
  .venv/bin/unpack kiro synthesize    # 1 kiro-cli session across up to 30 sessions of this repo
  .venv/bin/unpack kiro insights      # executive summary, ranked pain points, context health
  .venv/bin/unpack kiro suggestions   # copyable .kiro/steering/*.md and .kiro/skills/*/SKILL.md drafts
  ```

### Upgrading & Refreshing an Existing Install (No Reinstall Needed)

If you pulled new changes or a previous analysis run failed/degraded, you do **not** need to uninstall or wipe Postgres:

```bash
git pull
.venv/bin/unpack server setup --harness kiro   # updates .env defaults, runs new DB migrations, rebuilds web/dist
.venv/bin/unpack server up                     # starts API + worker

# In a second terminal: wipes stale Kiro sessions/open suggestions, resets local cursor,
# re-syncs ~/.kiro/sessions/v3/ from Turn 1, and queues Tier 1 + Tier 2 analysis
.venv/bin/unpack kiro refresh
```

Use `unpack kiro refresh --server-only` (or the **Refresh analysis** button in `#/kiro`) to re-parse and re-analyze already-ingested transcripts on the server without re-uploading from `~/.kiro`. Pass `--repo owner/name` to refresh a single repository.

### Option B: Push-Based PR Analysis & Governance Dashboards

For Gemini CLI, Antigravity, or Claude Code pre-push capture:

```bash
make seed-dashboard
make fake-sessions
unpack install --harness gemini --server "http://localhost:8000" --token "<your-ingest-token>"
```

Use `unpack push --dry-run` to preview what would be uploaded and `unpack status` to inspect CLI state. See [cli/README.md](cli/README.md).

### Run the tests & linter

```bash
# Kiro V3 parser, watcher, setup, ingest, Tier 1 context handoff, Tier 2 synthesis & API tests
pytest tests/test_cli_setup.py tests/test_kiro_transcript.py tests/test_cli_kiro.py tests/server/test_turns_ingest.py tests/server/test_kiro_analysis.py tests/server/test_repo_synthesis.py tests/server/test_local_kiro_api.py -v

# Full test suite (requires Postgres)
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
| `#/kiro` (or `/kiro`) | **Local Kiro usage, insights & suggestions:** per-repo credits, tool error rates, steering usage, cross-session **Repo insights** synthesis, turn-by-turn session inspector with context-usage badges, and copyable steering/skill drafts. |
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

All settings are loaded via environment variables (generated automatically by `unpack server setup`; see [`.env.example`](.env.example) and [`server/app/config.py`](server/app/config.py)):

| Variable | Purpose |
|---|---|
| `DATABASE_URL` | Postgres connection string (`postgresql+asyncpg://...`). |
| `POSTGRES_PORT` | Host port mapped to Docker Postgres (`5432` by default; `unpack server setup` picks the next free port automatically if `5432` is already in use). |
| `UNPACK_BASE_URL` | Base URL (`http://localhost:8000` locally, or public HTTPS URL for GitHub App / OAuth). |
| `DATA_DIR` | Directory for cached mirrors, graphs, images, and gzipped turn transcripts. |
| `LLM_BACKEND` | Unified LLM backend for Tier 1 turn analysis, Tier 2 repo synthesis, and push reasoning: `kiro` (reuse local `kiro-cli`, default), `gemini`, `anthropic`, or `openai`. |
| `LLM_MODEL` | Model name for the chosen backend (defaults to `claude-haiku-5.5` when `LLM_BACKEND=kiro`). |
| `LLM_API_KEY` | API key for hosted LLM backends (`gemini`, `anthropic`, `openai`). Not required when `LLM_BACKEND=kiro`. |
| `LLM_EFFORT` | Reasoning effort passed to the backend (`low` by default). |
| `LLM_MAX_CALLS_PER_DAY` | Daily cap on LLM analysis calls per server (default `50`). |
| `HARNESS_BIN` | Optional explicit path to the local harness binary (e.g. `kiro-cli`; auto-detected from `PATH` or `~/.local/bin/kiro-cli`). |
| `ANALYSIS_ENABLED` | Enable LLM-backed Tier 1 turn analysis & Tier 2 repo synthesis (default `true`). |
| `REASONING_ENABLED` | Enable LLM passes for push-based PR/governance analyses. |
| `GITHUB_APP_ID`, `GITHUB_APP_PRIVATE_KEY_PATH`, `GITHUB_CLIENT_ID`, `GITHUB_CLIENT_SECRET` | Optional GitHub App & OAuth settings for team PR comments and private repo cloning. |
| `SESSION_SECRET`, `RENDER_TOKEN_SECRET`, `ADMIN_TOKEN`, `TOKEN_ENCRYPTION_KEY` | Required server secrets (minimum 32 chars; Fernet key for `TOKEN_ENCRYPTION_KEY`, auto-generated by `unpack server setup`). |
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
