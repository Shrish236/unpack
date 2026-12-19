// Typed HTTP client for Unpack's session observability API (3-tier analysis + usage ledger).

export class ApiError extends Error {
  status: number;
  code: string;
  constructor(status: number, code: string, message: string) {
    super(message);
    this.status = status;
    this.code = code;
  }
}

async function request<T>(path: string, init?: { method?: string; body?: unknown }): Promise<T> {
  const res = await fetch(path, {
    method: init?.method ?? "GET",
    headers: init?.body !== undefined ? { "Content-Type": "application/json" } : undefined,
    body: init?.body !== undefined ? JSON.stringify(init.body) : undefined,
    credentials: "same-origin",
  });
  const text = await res.text();
  let data: unknown = null;
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = { message: text };
    }
  }
  if (!res.ok) {
    const obj = (data && typeof data === "object" ? data : {}) as {
      error?: { code?: string; message?: string };
      code?: string;
      message?: string;
    };
    const code = obj.error?.code ?? obj.code ?? `http_${res.status}`;
    const msg = obj.error?.message ?? obj.message ?? `Request failed (${res.status})`;
    throw new ApiError(res.status, code, msg);
  }
  return data as T;
}

export type KiroSuggestionKind = "steering" | "skill" | "mcp_or_tool" | "repo_doc" | "workflow" | "friction";
export type KiroSuggestionAction = "edit_existing" | "prune_or_scope" | "create_new";
export type KiroSuggestionPriority = "must_do" | "recommended";
export type KiroSuggestionStatus = "open" | "accepted" | "dismissed";

export interface AnalysisUsageScopeBucket {
  calls: number;
  ok_calls: number;
  credits_used: number;
  tokens: number;
  cost_usd: number;
  mcp_tool_calls: number;
}

export interface AnalysisUsageSummary {
  total_calls: number;
  ok_calls: number;
  error_calls: number;
  total_credits: number;
  total_cost_usd: number;
  total_input_tokens: number;
  total_output_tokens: number;
  total_mcp_tool_calls: number;
  avg_latency_ms: number;
  by_scope: Record<string, AnalysisUsageScopeBucket>;
  by_model: { backend: string; model: string; calls: number; credits_used: number; tokens: number; cost_usd: number }[];
}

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
  session_id?: string | number;
  external_session_id?: string;
  turn_index?: number;
  quote?: string;
  statement?: string;
}

export interface KiroSuggestion {
  id: number;
  fingerprint: string;
  kind: KiroSuggestionKind;
  action?: KiroSuggestionAction;
  priority?: KiroSuggestionPriority;
  title: string;
  statement: string;
  target_path: string | null;
  draft_content: string;
  entity_key: string | null;
  session_count: number;
  occurrence_count: number;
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
  outcome?: string | null;
  human_interventions?: number | null;
  session_summary?: string | null;
  started_at: string | null;
  last_activity_at: string | null;
}

export interface KiroSessionEfficiencyAudit {
  excessive_or_fruitless_tools?: string[];
  explored_before_guidance?: string[];
  unused_available_tools_or_mcps?: string[];
  missing_tools_or_mcps?: string[];
  repeated_work_notes?: string;
}

export interface KiroSessionRecommendation {
  kind: string;
  action?: KiroSuggestionAction;
  target_path?: string | null;
  title: string;
  recommendation: string;
}

export interface KiroSessionInsight {
  id: number;
  session_id: number;
  turns_analyzed: number;
  human_interventions: number;
  total_credits: number;
  peak_context_pct: number | null;
  outcome: string;
  initial_goal?: string;
  final_outcome_achieved?: string;
  goal_deviation_summary?: string;
  session_summary: string;
  path_assessment: string;
  confusion_and_loops: { turns?: number[]; description: string; resolution?: string }[];
  human_guidance_summary: string;
  efficiency_audit?: KiroSessionEfficiencyAudit;
  skills_assessment: { skills_used?: string[]; skills_missed?: string[]; searched_before_skill?: string[]; notes?: string };
  steering_assessment: {
    steering_effective?: string[];
    steering_ignored_or_noisy?: string[];
    existing_files_to_edit?: string[];
    notes?: string;
  };
  context_verdict: { helped?: boolean; peak_context_pct?: number | null; issues?: string[]; summary?: string };
  collated_findings: { kind: string; title: string; statement: string; evidence_finding_ids?: number[] }[];
  session_recommendations?: KiroSessionRecommendation[];
  model_id: string | null;
  status: string;
  error: string | null;
  updated_at: string | null;
}

export interface KiroWorkspaceSnapshotSummary {
  captured_at: string | null;
  steering: { path: string; scope: string; inclusion: string; file_match_pattern?: string | null }[];
  skills: { name: string; path: string; description: string }[];
  repo_docs?: { path: string }[];
  mcp_servers: { name: string; transport: string; disabled: boolean }[];
  specs: string[];
}

export interface KiroPainPoint {
  category: string;
  title: string;
  impact_summary: string;
  sessions_affected: number;
  turns_affected?: number;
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
  pipeline_status?: {
    pending_turns: number;
    pending_collations: number;
    pending_synthesis: number;
  };
  summary: {
    sessions_count: number;
    collated_sessions_count?: number;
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
    top_friction_entities: { entity_key: string; count: number; sessions?: number }[];
    workspace_snapshot: KiroWorkspaceSnapshotSummary | null;
  };
  analysis_usage?: AnalysisUsageSummary | null;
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
  source: string;
}

export interface KiroTurnEvaluation {
  goal_summary?: string;
  outcome_achieved?: string;
  alignment?: "aligned" | "partial" | "deviated" | "blocked" | "no_op";
  deviation_reason?: string;
  efficiency?: "efficient" | "minor_waste" | "wasteful" | "looped";
  wasted_effort_notes?: string;
  applicable_steering?: string[];
  steering_used?: string[];
  steering_missed_or_ignored?: string[];
  applicable_skills?: string[];
  skills_used?: string[];
  skills_missed?: string[];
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
  turn_evaluation?: KiroTurnEvaluation | null;
  tool_calls: {
    tool_call_id?: string;
    tool_use_id?: string;
    tool_name?: string;
    name?: string;
    status?: string;
    is_error?: boolean;
    duration_ms?: number | null;
    command?: string | null;
    path?: string | null;
  }[];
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
  session_insight?: KiroSessionInsight | null;
  analysis_usage?: AnalysisUsageSummary | null;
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
export const collateKiroSession = (sessionRef: string | number) =>
  request<{ status: string; insight?: KiroSessionInsight | null }>(
    `/api/local/kiro/sessions/${encodeURIComponent(String(sessionRef))}/collate`,
    { method: "POST", body: { run_inline: true } },
  );
export const refreshKiroRepo = (owner: string, name: string) =>
  request<{
    mode: string;
    turns_reparsed: number;
    turns_queued: number;
    session_collations_queued?: number;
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
