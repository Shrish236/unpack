import type { DType, HumanKind } from "./data";
import { readSnapshot, STATIC } from "./staticData";
// Typed client for the viewer endpoints (docs/api-contract.md §5). Same-origin: the browser sends the session cookie.

export type Driver = "user_asked" | "agent_decided" | "not_stated";
export interface Evidence { turn: string; quote: string }
export interface Reason {
  reason: string | null; driver: Driver; confidence: "high" | "medium" | "low"; source: string;
  history: { turn: string; text: string }[]; evidence: Evidence[];
}
export interface GNode {
  id: string; label: string; kind: string; path: string; start_line: number | null; end_line: number | null;
  signature: string | null; layer: string; change: { kind: string; source: string } | null;
  test: { label: "direct" | "reached" | "reached_uncertain" | "none"; count: number; nearest_tested: string | null; shortest_path?: string[] } | null;
  callers_count: number; callees_count: number;
  parent: string | null; is_async: boolean; is_public: boolean; has_reason: boolean; finding_ids: number[];
}
export interface GEdge {
  id: string; source: string; target: string;
  kind: "CALLS" | "INHERITS" | "OVERRIDES" | "REACHES" | "IMPORTS";
  tier: "EXTRACTED" | "INFERRED" | "AMBIGUOUS" | null; via: string | null;
}
export interface GCollapsed { id: string; anchor: string; direction: "callers" | "callees" | "tests"; file: string; count: number; node_ids: string[] }
export interface TimelineItem {
  turn: string; kind: string; ts: string; label: string; nodes: string[]; reverted: boolean; exit_code: number | null; finding_id: number | null;
}
export interface Finding { id: number; kind: string; finding: string; functions: string[]; evidence: Evidence[] }
export interface ImpactHit { id: string; depth: number; tier: string; uncertain: boolean }
export interface AnalysisResponse {
  analysis: {
    public_id: string; status: string; repo: { owner: string; name: string }; branch: string; short_sha: string;
    head_sha?: string;
    created_at: string; agent: string | null; llm_model: string | null; has_session: boolean;
    error_code?: string | null; error_message?: string | null;
  };
  pull_request: { number: number; title: string; url: string; state: string } | null;
  banner: { kind: string; message: string } | null;
  summary: string;
  stats: { functions_changed: number; by_source: Record<string, number>; by_change: Record<string, number>; not_reached_by_tests: number };
  facts: { last_test_run: { turn: string; command: string; exit_code: number; summary: string } | null; tested_after_final_edit: boolean | null };
  graph: { nodes: GNode[]; edges: GEdge[]; collapsed: GCollapsed[] };
  reading_order: string[];
  impact: { summary: { functions: number; files: number; public_api: number; uncertain_paths: number }; by_node: Record<string, ImpactHit[]> };
  timeline: TimelineItem[];
  reasons: Record<string, Reason>;
  findings: Finding[];
  diff_hunks: Record<string, { start_line: number; end_line: number; patch: string; id?: string | null }[]>;
  // Optional: an analysis stored before these existed does not have them, and the page has to cope.
  diff_files?: DiffFile[];
  flow?: Flow | null;
  governance: Governance;
}
export type OwnerKind = "function" | "class" | "module" | "file" | "none";
export interface FileHunk {
  id: string; old_start: number; old_end: number; new_start: number; new_end: number; added: number; removed: number;
  patch: string; owners: string[]; owner_kind: OwnerKind;
}
export interface DiffFile {
  path: string; old_path: string | null; status: "A" | "M" | "D" | "R"; is_binary: boolean; truncated: boolean;
  no_patch: boolean; added: number; removed: number; hunks: FileHunk[];
}
export type FlowRole = "entry" | "logic" | "persistence" | "io" | "test" | "glue";
export interface FlowStage { title: string; summary: string; node_ids: string[]; steps: { node: string; role: FlowRole | null; note: string }[] }
export interface FlowVariant { mode: "deterministic" | "llm"; stages: FlowStage[]; order: string[] }
export interface Flow { deterministic: FlowVariant; llm: FlowVariant | null; model: string | null; prompt_version: number | null; warnings: string[] }
export type Outcome = "ok" | "overruled" | "reverted" | "rule_violated" | "unverified";
export interface GovDecision {
  turn: string; actor: "agent" | "human"; kind: string; type: string; proposal: string; choice: string; statement: string;
  quote: string; rule: string | null; rule_followed: boolean | null; source: "parsed" | "llm";
  nodes?: string[]; outcome?: Outcome;
}
export interface Governance {
  decisions: GovDecision[];
  highlights: { kind: "went_right" | "went_wrong"; text: string; turn: string; quote: string; nodes?: string[] }[];
  flags: { flag: string; path: string; detail: string; nodes?: string[] }[];
  tool_stats: Record<string, { calls: number; tokens: number }>;
  attempts: number; human_interventions: number; steering_files: string[]; steering_rules: number; available: boolean;
}
export interface Measured {
  sessions: number; decisions: number; human_decisions: number; human_kinds: Record<string, number>;
  adherence: number | null; rule_checks: number; overrides_per_100: number | null; tool_calls: number; tokens: number;
  flags: Record<string, number>;
}
export interface Turn { turn_id: string; kind: string; ts: string; text: string | null; path: string | null; excerpt: string | null; command: string | null; instruction?: string | null; exit_code?: number | null }

export class ApiError extends Error {
  constructor(public kind: "login" | "forbidden" | "notfound" | "network" | "server", message: string, public status = 0) { super(message); }
}

interface RequestInit2 { method?: "GET" | "POST"; body?: unknown }

// One place for transport and error mapping. A 400 or 409 carries the server's message, shown to the person.
async function request<T>(path: string, init: RequestInit2 = {}): Promise<T> {
  if (STATIC) {
    // GitHub Pages build: a read-only snapshot of the database, no server behind it.
    if (init.method === "POST") throw new ApiError("server", "This is a read-only snapshot of Unpack, so decisions cannot be saved here.");
    const body = await readSnapshot<T>(path).catch(() => null);
    if (body === null) throw new ApiError("notfound", "That page is not in this snapshot.", 404);
    return body;
  }
  const hasBody = init.body !== undefined;
  let r: Response;
  try {
    r = await fetch(path, {
      method: init.method ?? "GET",
      headers: hasBody ? { accept: "application/json", "content-type": "application/json" } : { accept: "application/json" },
      body: hasBody ? JSON.stringify(init.body) : undefined,
    });
  } catch { throw new ApiError("network", "The Unpack API is not reachable."); }
  if (r.status === 401) throw new ApiError("login", "You are not logged in.", 401);
  if (r.status === 403) throw new ApiError("forbidden", "You do not have access to this repository.", 403);
  if (!r.ok) {
    const detail = await r.json().then((b) => (b?.error?.message as string | undefined), () => undefined);
    if (r.status === 404) throw new ApiError("notfound", detail ?? "Not found.", 404);
    throw new ApiError("server", detail ?? `The API answered HTTP ${r.status}.`, r.status);
  }
  return r.json() as Promise<T>;
}


// While queued or running the API returns only {analysis:{public_id,status}}; a failed one adds error fields.
export interface RepoItem {
  id: number;
  owner: string;
  name: string;
  full_name: string;
  analyses: number;
}

export interface AnalysisListItem {
  public_id: string;
  repo: { owner: string; name: string; full_name: string };
  branch: string;
  short_sha: string;
  head_sha: string;
  created_at: string;
  agent: string;
  llm_model: string | null;
  title: string;
  area: string;
  pr_number: number | null;
  pr_state: string | null;
  pr_url: string | null;
  commit_url: string;
  agent_decisions: number;
  human_decisions: number;
  overrules: number;
  attempts: number;
  flags: Flag[];
}

export const fetchAnalysis = (id: string) => request<AnalysisResponse>(`/api/analyses/${encodeURIComponent(id)}`);
export const fetchAnalyses = (repo?: string) =>
  request<{ analyses: AnalysisListItem[] }>(repo ? `/api/analyses?repo=${encodeURIComponent(repo)}` : "/api/analyses");
export const fetchTurns = (id: string, ids: string[]) =>
  request<{ turns: Turn[] }>(`/api/analyses/${encodeURIComponent(id)}/turns?ids=${ids.join(",")}`);

// There is no "latest analysis" endpoint, so #/pr opens this one. Override with VITE_DEFAULT_ANALYSIS.
export const DEFAULT_ANALYSIS: string = import.meta.env.VITE_DEFAULT_ANALYSIS || "j8ujHFB_bhPENJl1fw2haQ";

/* ------------------------------------------------------------------------------------------
   Dashboards: executive, managers, governance. Dummy data on the server until the pipeline measures
   it (server/app/dashboard_seed.py). Field names follow the API, which is snake_case.
   ------------------------------------------------------------------------------------------ */

export type Period = "30d" | "90d";
export type Autonomy = "advice" | "check" | "gate";
export type Scope = "repo" | "team" | "org";
export type Enforcement = "advice" | "check" | "gate";
export type Flag = "unsupported" | "new-dependency" | "skipped-test" | "async-gap";

// Which sections come from sessions and which are still the sample baseline.
export type Source = "sample" | "measured";

export interface ExecData {
  period: Period;
  repos?: string[];
  repo_count?: number;
  measured?: Measured;
  sources: Record<"trend" | "kpis" | "rework" | "human_kinds" | "agents", Source>;
  weeks: string[]; // ISO Mondays, oldest first, within the period
  adherence: (number | null)[]; // null: no decision was checked against a rule that week
  repeat_overrides: (number | null)[];
  human_per_week: number[];
  mix: Record<DType, number[]>;
  policy_events: { id: string; week: number; text: string }[]; // week is an index into weeks
  headline: { id: string; before: number; after: number } | null;
  kpis: {
    adherence: { v: number | null; d: number | null };
    override: { v: number | null; before: number | null };
    verified: { v: number | null; d: number | null };
    unrequested: { v: number | null; d: number | null };
    pending: { v: number; oldest_days: number };
    sessions: number;
  };
  rework: { first: number; missed: number; thin: number };
  human_kinds: { kind: HumanKind; label: string; pct: number }[];
  agents: {
    name: string; tool: string; decisions: number | null; verified: number | null; unrequested: number | null;
    attempts: number | null; autonomy: Autonomy | null;
  }[];
  backlog: { id: string; statement: string; sessions: number; teams: number; developers: number; waiting_days: number }[];
  expiring: { id: string; statement: string; in_days: number; owner: string }[];
}

export interface ConsistencyItem {
  id: string; type: DType; question: string; rows: { team: string; approach: string; prs: number }[];
}

export interface TeamsIndex {
  teams: { id: string; name: string }[];
  consistency: ConsistencyItem[];
}

export interface TeamPage {
  id: string;
  name: string;
  full_name?: string;
  sources: Record<"kpis" | "areas" | "funnel" | "suggestions" | "mix" | "tools" | "consistency", Source>;
  weeks: string[]; // ISO Mondays, oldest first
  kpis: { prs: number; prs_delta: string; attempts: number; attempts_delta: string; overrules: number; thin: number; unsupported: number };
  areas: { path: string; attempts: number[]; overrules: number[] }[]; // one value per week, 0 = no criteria
  funnel: { total: number; first: number; second: { agent: number; thin: number }; third: { agent: number; thin: number } };
  suggestions: { cause: "requirement-thin" | "agent-missed"; text: string; prs: number[]; public_ids?: string[] }[];
  mix: { type: DType; agent: number; human: number }[];
  tools: { name: string; calls: number; tokens: number }[];
  consistency?: ConsistencyItem[];
  prs: {
    number: number | null; short_sha?: string | null; branch?: string | null; title: string; area: string; week: number; agent: string; agent_decisions: number;
    human_decisions: number; overrules: number; attempts: number; flags: Flag[]; source?: "sample" | "measured";
    public_id?: string | null; // the analysis a measured row came from
    pr_url?: string | null;
    commit_url?: string | null;
  }[];
}

export interface GovEvidence {
  id: string; session: string; pr: string; team: string; dev: string; turn: number; kind: HumanKind;
  proposal: string; choice: string; quote: string; when: string; source?: "sample" | "measured"; public_id?: string | null;
}

// The decision brief: what a reviewer needs to decide on a candidate beyond the quotes.
export interface Reach { repos: number; teams: number; scanned: number; flagged: number; confirmed: number } // PR replay over 90 days
export interface TeamSplit { team: string; developers: number; overruled: number; accepted: number } // accepted = same proposal, nobody objected
export interface Conflict { id: string; level: "overlap" | "conflict"; note: string }
export interface Recommendation { action: "approve" | "trial" | "wait"; enforcement: Enforcement; reason: string }
export interface Brief {
  proposed: number; // sessions in which the agent made this kind of proposal
  teams: TeamSplit[];
  areas: { area: string; n: number }[];
  rework: { turns: number; hours: number; prs: number };
  reach: Record<Scope, Reach>;
  conflicts: Conflict[];
  recommend: Recommendation;
}

export interface GovCandidate {
  id: string; pid: string; statement: string; type: DType; sessions: number; teams: number; developers: number;
  trend: number[]; per_hundred: number; match: string; scope: Scope; enforcement: Enforcement; owner: string;
  expires: string; evidence: GovEvidence[]; source?: "sample" | "measured";
  brief?: Brief | null;
}

export interface GovPolicy {
  id: string; statement: string; type: DType; scope: Scope; scope_name: string; enforcement: Enforcement; owner: string;
  expires: string; adherence: number | null; before: number; after: number | null; match: string;
  recurrence: { sessions: number; teams: number; developers: number; evidence: GovEvidence[] } | null;
  target?: number | null; // overrides per 100 sessions the policy is meant to reach
  review?: string | null; // date the owner checks whether it worked
  approved?: string | null;
  weekly?: number[] | null; // overrides per 100 sessions per week since approval, oldest first
  checks?: { flagged: number; wrong: number } | null; // PRs the check flagged, and how many a reviewer overrode as wrong
}

export interface GovRule {
  id: string; text: string; skill: string; followed: number; violated: number; trend: number[];
  latest_pr: string; latest_turn: number; source?: "sample" | "measured"; latest_public_id?: string | null;
}

export interface GovHistory { id: string; statement: string; outcome: "approved" | "rejected" | "expired" | "watching"; role: string; when: string; why: string }

export interface GovernanceState {
  today: string;
  repo?: string | null;
  source?: Source;
  candidates: GovCandidate[];
  policies: GovPolicy[];
  rules: GovRule[];
  history: GovHistory[];
}

export interface ApproveBody { statement: string; scope: Scope; enforcement: Enforcement; owner: string; expires: string; target?: number | null; review?: string | null }

const repoQ = (repo?: string) => (repo ? `?repo=${encodeURIComponent(repo)}` : "");

export const fetchExec = (period: Period) => request<ExecData>(`/api/dashboard/exec?period=${period}`);
export const fetchRepos = () => request<{ repos: RepoItem[] }>("/api/dashboard/repos");
export const fetchRepoDashboard = (repo: string) => request<TeamPage>(`/api/dashboard/repo?repo=${encodeURIComponent(repo)}`);
export const fetchTeams = () => request<TeamsIndex>("/api/dashboard/teams");
export const fetchTeam = (id: string) => request<TeamPage>(`/api/dashboard/teams/${encodeURIComponent(id)}`);
export const fetchGovernance = (repo?: string) => request<GovernanceState>(`/api/governance${repoQ(repo)}`);
export const approveCandidate = (id: string, body: ApproveBody, repo?: string) =>
  request<GovernanceState>(`/api/governance/candidates/${encodeURIComponent(id)}/approve${repoQ(repo)}`, { method: "POST", body });
export const rejectCandidate = (id: string, reason: string, repo?: string) =>
  request<GovernanceState>(`/api/governance/candidates/${encodeURIComponent(id)}/reject${repoQ(repo)}`, { method: "POST", body: { reason } });
export const retirePolicy = (id: string, repo?: string) =>
  request<GovernanceState>(`/api/governance/policies/${encodeURIComponent(id)}/retire${repoQ(repo)}`, { method: "POST" });
export const revisePolicy = (id: string, repo?: string) =>
  request<GovernanceState>(`/api/governance/policies/${encodeURIComponent(id)}/revise${repoQ(repo)}`, { method: "POST" });
export const watchCandidate = (id: string, repo?: string) =>
  request<GovernanceState>(`/api/governance/candidates/${encodeURIComponent(id)}/watch${repoQ(repo)}`, { method: "POST" });
export const renewPolicy = (id: string, repo?: string) =>
  request<GovernanceState>(`/api/governance/policies/${encodeURIComponent(id)}/renew${repoQ(repo)}`, { method: "POST" });
export const relaxPolicy = (id: string, repo?: string) =>
  request<GovernanceState>(`/api/governance/policies/${encodeURIComponent(id)}/relax${repoQ(repo)}`, { method: "POST" });

/* ---------- Local Kiro V3 Usage & Suggestions ---------- */

export type KiroSuggestionKind = "steering" | "skill" | "friction";
export type KiroSuggestionStatus = "open" | "accepted" | "dismissed";

export interface KiroRepoSummaryItem {
  owner: string;
  name: string;
  full_name: string;
  sessions_count: number;
  turns_count: number;
  total_credits: number;
  failed_tool_calls: number;
  open_suggestions: number;
  last_activity_at: string | null;
}

export interface KiroSuggestionEvidence {
  session_id?: string;
  turn_index?: number;
  quote?: string;
  statement?: string;
}

export interface KiroSuggestion {
  id: number;
  fingerprint: string;
  kind: KiroSuggestionKind;
  title: string;
  statement: string;
  target_path: string | null;
  draft_content: string;
  entity_key: string | null;
  session_count: number;
  occurrence_count: number;
  total_credits: number;
  total_duration_ms: number;
  evidence: KiroSuggestionEvidence[];
  status: KiroSuggestionStatus;
  first_seen_at: string | null;
  last_seen_at: string | null;
}

export interface KiroSessionItem {
  id: number;
  external_session_id: string;
  title: string;
  model_id: string;
  agent_mode: string;
  capture_mode: string;
  turns_count: number;
  total_credits: number;
  total_duration_ms: number;
  failed_tool_calls: number;
  findings_count: number;
  started_at: string | null;
  last_activity_at: string | null;
}

export interface KiroWorkspaceSnapshotSummary {
  captured_at: string | null;
  steering: { path: string; scope: string; inclusion: string; file_match_pattern?: string | null }[];
  skills: { name: string; path: string; description: string }[];
  mcp_servers: { name: string; transport: string; disabled: boolean }[];
  specs: string[];
}

export interface KiroPainPoint {
  category: string;
  title: string;
  impact_summary: string;
  sessions_affected: number;
  credits_affected: number;
  evidence: KiroSuggestionEvidence[];
}

export interface KiroContextHealth {
  summary?: string;
  overload_sessions_count?: number;
  compacted_sessions_count?: number;
  avg_peak_context_pct?: number | null;
  noisy_steering_files?: string[];
  recommendations?: string[];
}

export interface KiroRepoInsight {
  id: number;
  window_sessions: number;
  analyzed_sessions_count: number;
  analyzed_turns_count: number;
  total_credits: number;
  model_id: string | null;
  executive_summary: string;
  pain_points: KiroPainPoint[];
  context_health: KiroContextHealth;
  status: string;
  error: string | null;
  created_at: string | null;
}

export interface KiroRepoDetail {
  repo: { owner: string; name: string; full_name: string };
  summary: {
    sessions_count: number;
    turns_count: number;
    analyzed_turns: number;
    total_credits: number;
    total_duration_ms: number;
    total_tool_calls: number;
    failed_tool_calls: number;
    failure_rate: number | null;
    open_suggestions: number;
    models: Record<string, number>;
    tools: { name: string; calls: number; errors: number; error_rate: number }[];
    steering_loaded: { path: string; turns: number }[];
    top_friction_entities: { entity_key: string; count: number; credits: number; duration_ms: number }[];
    workspace_snapshot: KiroWorkspaceSnapshotSummary | null;
  };
  latest_insight?: KiroRepoInsight | null;
  suggestions: KiroSuggestion[];
  sessions: KiroSessionItem[];
}

export interface KiroTurnFinding {
  id: number;
  kind: string;
  type: string;
  statement: string;
  entity_key: string | null;
  rule_ref: string | null;
  quote: string;
  cost_credits: number;
  cost_ms: number;
  source: string;
}

export interface KiroTurnContextAssessment {
  useful_context?: string[];
  unhelpful_or_noisy_context?: string[];
  overload_cause?: string;
}

export interface KiroTurnDetail {
  id: number;
  turn_index: number;
  execution_id: string;
  prompt: string;
  stop_reason: string;
  credits: number | null;
  duration_ms: number | null;
  tool_calls_count: number;
  failed_tool_calls: number;
  steering_loaded: string[];
  status: string;
  analysis_model: string | null;
  analysis_error: string | null;
  started_at: string | null;
  ended_at: string | null;
  tool_calls: { tool_call_id?: string; tool_use_id?: string; tool_name?: string; name?: string; status?: string; is_error?: boolean; duration_ms?: number | null; command?: string | null; path?: string | null }[];
  subagents: { sub_execution_id?: string; agent_name?: string; tool_calls?: number; failed_tool_calls?: number }[];
  flags: { flag: string; detail?: string; entity_key?: string | null }[];
  entities: { canonical_key: string; category?: string }[];
  context_usage_pct?: number | null;
  context_delta_pct?: number | null;
  context_assessment?: KiroTurnContextAssessment | null;
  rejected_llm?: number;
  findings: KiroTurnFinding[];
}

export interface KiroSessionDetail {
  repo: { owner: string; name: string; full_name: string };
  session: {
    id: number;
    external_session_id: string;
    title: string;
    model_id: string;
    agent_mode: string;
    capture_mode: string;
    workspace_paths: string[];
    workspace_snapshot: KiroWorkspaceSnapshotSummary | null;
    running_state: Record<string, unknown>;
    started_at: string | null;
    last_activity_at: string | null;
  };
  turns: KiroTurnDetail[];
}

export const fetchKiroRepos = () => request<{ repos: KiroRepoSummaryItem[] }>("/api/local/kiro/repos");
export const fetchKiroRepoDetail = (owner: string, name: string) =>
  request<KiroRepoDetail>(`/api/local/kiro/repos/${encodeURIComponent(owner)}/${encodeURIComponent(name)}`);
export const fetchKiroSessionDetail = (sessionRef: string | number) =>
  request<KiroSessionDetail>(`/api/local/kiro/sessions/${encodeURIComponent(String(sessionRef))}`);
export const updateKiroSuggestionStatus = (id: number, status: KiroSuggestionStatus) =>
  request<{ suggestion: KiroSuggestion }>(`/api/local/kiro/suggestions/${id}/status`, { method: "POST", body: { status } });
export const synthesizeKiroRepo = (owner: string, name: string, windowSessions = 30) =>
  request<{ status: string; insight?: KiroRepoInsight | null; suggestions_upserted?: number }>(
    `/api/local/kiro/repos/${encodeURIComponent(owner)}/${encodeURIComponent(name)}/synthesize`,
    { method: "POST", body: { window_sessions: windowSessions, run_inline: true } },
  );
export const refreshKiroRepo = (owner: string, name: string) =>
  request<{
    mode: string;
    turns_reparsed: number;
    turns_queued: number;
    suggestions_cleared: number;
    insights_cleared: number;
    synthesis_jobs_queued: number;
  }>("/api/local/kiro/refresh", {
    method: "POST",
    body: {
      owner,
      name,
      purge_sessions: false,
      reparse_transcripts: true,
      reset_suggestions: true,
      include_synthesis: true,
    },
  });
