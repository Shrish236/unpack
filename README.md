<div align="center">

# Unpack

**Automatic 3-tier session observability, on-demand MCP drill-down, and continuous improvement for AI coding agents.**

Unpack captures what your coding agents and developers actually did across sessions, tracks every credit/token spent,<br>
collates full sessions automatically, and synthesizes repo-level improvements so every future agent run produces better output with fewer tokens & credits.

[![Python](https://img.shields.io/badge/python-3.11%2B-blue)](pyproject.toml)
[![Node](https://img.shields.io/badge/node-20%2B-339933)](web/package.json)

[How it works](#how-it-works-3-automatic-tiers) · [Quickstart](#quickstart) · [CLI & API](#cli-commands) · [Configuration](#configuration)

</div>

---

## Focus

Unpack is focused strictly on **AI coding session observability and continuous improvement**:

- **Make every session better than the last:** Surface recurring tool/command failures, missed workspace skills, ignored or noisy steering rules, confusion loops, and context overload — then turn them into concrete `.kiro/steering/*.md`, `.kiro/skills/*/SKILL.md`, or repo updates.
- **Reduce tokens and credits:** Track both your development credits *and* Unpack's own analysis overhead in a universal harness/model-agnostic ledger (`analysis_llm_runs`), use debounced single-session collation and throttled repo synthesis, and attach a bounded read-only MCP server so Tier 2 & Tier 3 agents query underlying session/turn details **only on demand** instead of overloading context.
- **Evidence-strict & read-only:** Every finding is grounded in real Postgres `TurnFinding` IDs and verbatim quotes. Unpack **never modifies `.kiro/` or silently alters agent behavior** — all suggestions are surfaced for human review.

---

## How It Works (3 Automatic Tiers)

```mermaid
flowchart LR
    Kiro["Kiro CLI V3<br/>~/.kiro/sessions/&lt;hash&gt;/sess_*/"] -. read-only poll .-> Watch["unpack install --harness kiro<br/>(launchd / systemd watcher)"]
    Watch -- "repo-segregated turns<br/>secrets scrubbed locally" --> Ingest["POST /v1/ingest/turn"]
    subgraph Server["Unpack Server (unpack server up)"]
        Ingest --> T0["Tier 0 (0 credits)<br/>credits, tool errors, contextUsage%,<br/>compactions, noise filter"]
        T0 --> DB[("Postgres<br/>agent_sessions, turns, turn_findings,<br/>session_insights, repo_insights,<br/>repo_suggestions, analysis_llm_runs")]
        DB --> T1["Tier 1 — Per-Turn (auto, NO MCP)<br/>single-turn input/output, tools, errors,<br/>Turn N-1 handoff & context pressure"]
        T1 --> DB
        DB -. "debounced after last turn" .-> T2["Tier 2 — Session Collation (auto, +MCP)<br/>1 call/session: path, skills, steering,<br/>loops, human interventions"]
        T2 <--> MCP["Read-Only Unpack MCP<br/>(@unpack_db, repo/session-scoped)"]
        T2 --> DB
        DB -. "auto every N collated sessions" .-> T3["Tier 3 — Repo Synthesis (auto, +MCP)<br/>insights-first across 20-30 sessions:<br/>pain points & repo updates"]
        T3 <--> MCP
        T3 --> DB
    end
    DB --> CLI["unpack kiro insights / suggestions / usage"]
    DB --> UI["Web UI<br/>http://localhost:8000/"]
```

### Pluggable Read-Only MCP & Generic Harness `agent.json`

- **Tier 1 (Per-Turn):** Runs **without MCP** (1 fast, tool-free round-trip per qualifying turn) so per-turn credit cost stays minimal.
- **Tier 2 (Session Collation) & Tier 3 (Repo Synthesis):** Receive a compact, overload-free digest (turn timeline + findings for Tier 2; collated `SessionInsight` summaries only for Tier 3) and mount a strictly **read-only stdio MCP server** (`unpack mcp --readonly`, `server/app/mcp_server.py`) scoped to `UNPACK_MCP_REPO_ID` (and `UNPACK_MCP_SESSION_ID` for Tier 2) with a hard call budget (`UNPACK_MCP_MAX_CALLS`).
- **Generic `AnalyzerAgentSpec`** (`server/app/llm/agent_config.py`): Generates harness-specific agent configs (`.kiro/agents/unpack-analyzer.json` with `includeMcpJson: false`, `tools: ["@unpack_db"]` for Kiro CLI; `--mcp-config` JSON for Claude Code) with zero shell or filesystem tools.

### Universal Analysis Cost Ledger (`analysis_llm_runs`)

Every LLM call Unpack makes — whether via a local CLI harness (`kiro`, `claude_code`) or a direct API (`gemini`, `anthropic`, `openai`) — is recorded in `analysis_llm_runs` with:
- `scope` (`turn` | `session` | `repo`), `repo_id`, `session_id`, `turn_id`
- `backend`, `execution_mode` (`harness_cli` | `api`), `model`, `effort`, `prompt_version`
- Exact `credits_used` (parsed directly from Kiro V3 `stream-json` `meteringUsage`), `input_tokens` / `output_tokens` / `thinking_tokens` / `cached_tokens`, `estimated_cost_usd`, `mcp_tool_calls`, `latency_ms`, and `status`.

---

## Quickstart

You need **Python 3.11–3.13**, **Node 20+**, and **Docker** (for Postgres 16 — or an existing native Postgres 16).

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

*(Using native Homebrew Postgres 16 instead of Docker? Pass `--skip-docker --postgres-port 5432` to `unpack server setup`.)*

### Step 2: Install the Client Watcher (on each developer machine)

Make sure `kiro-cli` is signed in (`kiro-cli whoami`), then install the read-only client watcher:

```bash
# Prompts for your harness if --harness is omitted; points at localhost:8000 by default
.venv/bin/unpack install --harness kiro --server http://localhost:8000

# Trigger an immediate capture pass (the background watcher handles future turns automatically)
.venv/bin/unpack kiro sync
```

### Step 3: Inspect Sessions, Insights, Suggestions & Analysis Cost

- **Browser:** open `http://localhost:8000/`
- **Terminal:**
  ```bash
  .venv/bin/unpack kiro insights      # Tier 3 repo executive summary, ranked pain points & context health
  .venv/bin/unpack kiro suggestions   # copyable .kiro/steering/*.md and .kiro/skills/*/SKILL.md drafts
  .venv/bin/unpack kiro usage         # credits/tokens/MCP queries spent by Unpack's own analysis by tier
  ```

### Upgrading & Refreshing an Existing Install (No Reinstall Needed)

```bash
git pull
.venv/bin/unpack server setup --harness kiro   # updates .env defaults, runs new DB migrations, rebuilds web/dist
.venv/bin/unpack server up                     # starts API + worker

# In a second terminal: wipes stale Kiro state, resets local cursor,
# re-syncs ~/.kiro/sessions/v3/ from Turn 1, and queues Tier 1 -> Tier 2 -> Tier 3
.venv/bin/unpack kiro refresh
```

---

## CLI Commands

| Command | What it does |
|---|---|
| `unpack server setup --harness kiro` | Generate secrets/`.env`, start Postgres (auto-selecting port if 5432 is busy), run Alembic migrations, build `web/dist`. |
| `unpack server up` | Run FastAPI API + web dashboard + background worker together. |
| `unpack install --harness kiro [--server URL]` | Client-side setup: save `~/.config/unpack/kiro.json` and install + start OS background watcher (`launchd` / `systemd --user`). |
| `unpack kiro inspect [--session ID\|PATH] [--json]` | Parse and inspect a local Kiro V3 session on disk without talking to any server. |
| `unpack kiro sync [--reset] [--repo owner/name] [--dry-run]` | Run one capture, secret-scrub, and upload pass over `~/.kiro/sessions`. |
| `unpack kiro refresh [--repo owner/name] [--server-only] [--hard]` | Reset Kiro sessions, local cursor, stale findings/open suggestions, and re-run Tier 1 → Tier 2 → Tier 3 from scratch. |
| `unpack kiro collate --session ID [--background]` | Manually run Tier 2 holistic session collation for one session (runs automatically after idle debounce). |
| `unpack kiro synthesize [--repo owner/name] [--window 30]` | Manually run Tier 3 cross-session repo synthesis (runs automatically after newly collated sessions). |
| `unpack kiro insights [--repo owner/name] [--json]` | Show the latest cross-session executive summary, ranked pain points, and context health. |
| `unpack kiro suggestions [--repo owner/name] [--all] [--json]` | Print per-repo usage stats and copyable steering/skill/friction suggestion drafts. |
| `unpack kiro usage [--repo owner/name] [--days N] [--json]` | Show credits, tokens, USD, and MCP calls spent by Unpack's own analysis broken down by tier. |
| `unpack mcp --readonly --repo-id N [--session-id M]` | Run the read-only stdio MCP server used internally by Tier 2 & Tier 3 analyzer agents. |

## API Endpoints

| Endpoint | Purpose |
|---|---|
| `POST /v1/ingest/turn` | Idempotent gzipped turn-level ingest (sanitizes NUL bytes & lone surrogates for Postgres). |
| `GET /api/local/kiro/repos` | List repositories with captured sessions, credits, tool errors, and open suggestions. |
| `GET /api/local/kiro/repos/{owner}/{name}` | Repo KPIs, `analysis_usage`, tool & steering breakdown, latest `RepoInsight`, sessions (with Tier 2 outcomes), and suggestions. |
| `GET /api/local/kiro/sessions/{id_or_external_id}` | Full Tier 2 `SessionInsight`, session `analysis_usage`, and turn-by-turn breakdown. |
| `POST /api/local/kiro/sessions/{id_or_external_id}/collate` | Run (or queue) Tier 2 session collation. |
| `POST /api/local/kiro/repos/{owner}/{name}/synthesize` | Run (or queue) Tier 3 repo synthesis. |
| `GET /api/local/kiro/repos/{owner}/{name}/insights` | List synthesized `RepoInsight` reports. |
| `GET /api/local/kiro/usage` | Universal Unpack analysis LLM cost/usage breakdown across tiers, backends, and models. |
| `POST /api/local/kiro/refresh` | Reset Kiro state from scratch (re-parse stored transcripts + re-run Tier 1/2/3, or purge for fresh CLI re-sync). |
| `POST /api/local/kiro/suggestions/{id}/status` | Mark a suggestion as `accepted`, `dismissed`, or `open`. |

---

## Configuration

All settings are loaded via environment variables (generated by `unpack server setup`; see [`.env.example`](.env.example) and [`server/app/config.py`](server/app/config.py)):

| Variable | Purpose |
|---|---|
| `DATABASE_URL` | Postgres connection string (`postgresql+asyncpg://...`). |
| `POSTGRES_PORT` | Host port mapped to Docker Postgres (`5432` by default; auto-selects `5433+` only if `5432` is busy). |
| `UNPACK_BASE_URL` | Base URL (`http://localhost:8000` locally, or public HTTPS URL for remote deployments). |
| `DATA_DIR` | Directory for gzipped turn transcripts (`./data` by default). |
| `LLM_BACKEND` | Unified LLM backend: `kiro` (default, reuses `kiro-cli login`), `gemini`, `anthropic`, or `openai`. |
| `LLM_MODEL` | Model name (defaults to `claude-haiku-4.5` for `LLM_BACKEND=kiro`). |
| `LLM_API_KEY` | API key for hosted LLM backends (`gemini`, `anthropic`, `openai`). Not required for `kiro`. |
| `LLM_EFFORT` | Reasoning effort passed to CLI harnesses (`low` by default). |
| `LLM_MAX_CALLS_PER_DAY` | Daily cap on Tier 1 turn LLM calls per server (default `50`). |
| `SESSION_COLLATE_DEBOUNCE_SECONDS` | Idle wait after a session's last turn before auto-collating (default `120`). |
| `REPO_SYNTHESIS_MIN_NEW_SESSIONS` | Newly collated sessions before auto-running Tier 3 repo synthesis (default `3`; `1` on first run). |
| `MCP_MAX_CALLS_SESSION` / `MCP_MAX_CALLS_REPO` | Hard read-only MCP query budgets for Tier 2 (`4`) and Tier 3 (`6`). |
| `HARNESS_BIN` | Optional explicit path to `kiro-cli` (auto-detected from `PATH` or `~/.local/bin/kiro-cli`). |
| `ANALYSIS_ENABLED` | Enable LLM-backed 3-tier session analysis (default `true`). |
| `SESSION_SECRET`, `RENDER_TOKEN_SECRET`, `ADMIN_TOKEN`, `TOKEN_ENCRYPTION_KEY` | Required server secrets (auto-generated by `unpack server setup`). |
| `DEV_VIEWER_LOGIN` | Local single-dev viewer bypass (localhost only). |

---

## Run Tests & Linter

```bash
# Full session observability, 3-tier pipeline, MCP server, usage ledger, setup & CLI test suite
pytest tests/test_cli_setup.py tests/test_kiro_transcript.py tests/test_cli_kiro.py tests/server/ -v

# Linter & web production build
ruff check server/app cli/
cd web && npm run build
```
