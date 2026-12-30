// The server's API: one request function and the shapes of its answers.

export class ApiError extends Error {
  constructor(
    public status: number,
    public code: string,
    message: string,
    public details?: { link?: string; label?: string },
  ) {
    super(message);
  }
}

export async function api<T = unknown>(path: string, method = "GET", body?: unknown): Promise<T> {
  const headers: Record<string, string> = {};
  if (method !== "GET") headers["X-Unpack"] = "1"; // other websites can't send this header
  if (body !== undefined) headers["Content-Type"] = "application/json";
  let res: Response;
  try {
    res = await fetch(path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body), credentials: "same-origin" });
  } catch {
    throw new ApiError(0, "offline", "The server can't be reached. Check your connection and try again.");
  }
  const text = await res.text();
  let data: any = null;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    /* handled below */
  }
  if (!res.ok) throw new ApiError(res.status, data?.error?.code ?? `http_${res.status}`, data?.error?.message ?? `The server answered ${res.status}.`, data?.error?.details);
  return data as T;
}

export type Outcome = "verified" | "likely_done" | "not_done" | "unknown";
export interface Ref { id: string; name: string }
export interface TeamRef extends Ref { personal: boolean; role: "admin" | "member" }
export interface Me {
  login: string;
  avatar_url: string | null;
  devices: number;
  server: string;
  settings: { ai_enabled: boolean; daily_credits: number; metadata_only: boolean; excluded_repos: string[] };
  teams: TeamRef[];
}
export interface SessionRow {
  id: string; title: string; agent: string; model: string; repo: Ref; custom_agent: { name: string; repo: string } | null; team: Ref; started_at: string; outcome: Outcome;
  run: { kind: "person" | "workflow_step" | "subagent" | "automated" | "likely_program"; workflow: string; step: string; worktree: string; tool: string;
    same_instructions: number | null; right_after: number | null; at_once: number | null };
  credits: number | null; turns: number; subagent_count?: number; problems: number; finished: boolean; imported: boolean; ai: string; capture_mode: string;
}
export interface RunSession { id: string; title: string; step: string; outcome: Outcome; credits: number | null; problems: number }
export type FoundBy = "check" | "tier1" | "tier2";
export interface Finding {
  id: string; type: string; title: string; detail: string; steps: number[]; turn: number | null; severity: string;
  confidence: "measured" | "ai_review"; verdict: string; verdict_reason: string; cause: string;
  cost: { credits: number | null; tokens: number | null; basis: "exact" | "estimate" | "upper_limit" | "unknown" };
  found_by: FoundBy; judged_by: "tier1" | null; marked_wrong: boolean; experimental: boolean; counts: boolean;
  repeated: { id: string; sessions: number; has_fix: boolean } | null;
  of: Ref | null; not_opened: boolean; // the other repository that holds the file it is about; its rules were not given, because it wasn't opened
}
export interface Event {
  step: number; turn: number; kind: string; name: string; text: string; command: string; path: string; output: string; note: string;
  paths: string[]; test: boolean; tried?: boolean; by_program: boolean; time: string | null; state: "ok" | "failed" | "denied" | "unfinished";
  changes: { path: string; old: string; new: string; deleted: boolean }[];
}
/** Someone the agent sent off. `id`: it has a page of its own; without one its steps are in `events`. */
export interface Subagent {
  id: string | null; name: string; task: string; result: string; went_well: boolean | null; files: string[]; credits: number | null;
  outcome: SessionRow["outcome"] | null; problems: number; titles: string[]; events: Event[];
}
export interface OtherRepo { id: string | null; name: string; changed: number; opened: boolean; agent: boolean }
export interface SessionDetail extends SessionRow {
  other_repos: OtherRepo[];
  ended_at: string | null; corrections: number; tool_calls: number; failed_calls: number; findings: Finding[]; text_expires: string;
  summary: { outcome_reason: string; goal: string; summary: string; main_cause: string; written_by: "code" | "ai"; duration_ms: number | null;
    files_changed: string[]; context_peak_pct: number | null; check_ideas: string[]; turn_notes?: { turn: number; note: string; trouble: string; events: number[] }[]; started_by?: "person" | "program" | "unclear" | ""; started_by_why?: string };
  guidance: { path: string; kind: string; scope: string; loaded: boolean; loads?: string | null; why?: string; given_by?: string | null; not_opened?: boolean; unneeded?: boolean }[] | null;
  subagents: Subagent[];
  same_run: { parent: RunSession | null; steps: RunSession[] };
  tools: { name: string; calls: number; failed: number }[];
  timeline: { events: Event[]; skills: { name: string; why: string; state: "never_loads" | "not_loaded" | "given" | "loaded_late" | "partly_followed" | "fully_followed" | "loaded"; step: number | null; missing: string[] }[];
    agents?: string[]; start: { branch: string | null; commit: string | null }; turns: { turn: number; credits: number | null; duration_ms: number | null; context_pct: number | null; copied?: boolean; model?: string }[] } | null;
}
export interface RepoRow { id: string; name: string; team: Ref & { personal: boolean }; sessions_30d: number; elsewhere_30d: number; last_session: string | null; issues: number }
export interface Figures {
  sessions: number; completed: number; verified: number; not_done: number; outcome_unknown: number; credits: number | null;
  credits_unknown: number; credits_per_completed: number | null;
}
export interface Pull { id: string; url: string; number: number | null; state: "opening" | "open" | "closed" | "merged"; merged_at: string | null; path: string }
export interface IssueRow {
  id: string; type: string; title: string; target: string; status: "open" | "ignored" | "wrong" | "fixed" | "gone"; sessions: number; people: number;
  credits: number | null; first_seen: string; last_seen: string; recent: number; has_fix: boolean; pull: Pull | null;
  level: "problem" | "habit" | "maybe";
  detail: { of: number; found_by: Partial<Record<FoundBy, number>>; confirmed: number; more: number; mostly: { what: string; sessions: number }[]; loaded?: number } | null;
  under: { read: number; repeated: number; once: number; unclear: number; groups: { title: string; sessions: number }[] } | null;
}
export interface AgentRow extends Figures { name: string; home: string; here: boolean; with_problems: number; repos: (Ref & { sessions: number })[] }
interface Use { available: number; loaded: number; broken: number }
export interface RepoDetail {
  agents: AgentRow[]; elsewhere: number;
  id: string; name: string; team: Ref & { personal: boolean }; role: string; last_30_days: Figures; weeks: (Figures & { week: string })[]; enough: boolean; needed: number;
  figures_need: number; issues: IssueRow[]; checked: number; reviewed: number;
  overview: { text: string; patterns: { title: string; why: string; do: string; sessions: number; yours: { id: string; title: string }[] }[]; read: number; at: string } | null;
  analysing: boolean; ai: string | null;
  guidance: { sessions: number; unknown: number; files: (Use & { path: string; kind: string; not_opened?: number; unneeded?: number; by_agent?: (Use & { agent: string })[]; size?: number; rules?: number; checked?: number; unchecked?: string[] })[] };
  tools: { name: string; available: number; used: number; calls: number; failed: number }[];
}
export interface Side {
  sessions: number; with_problem: number; completed: number; credits_per_completed: number | null; turns: number | null; corrections: number | null; failed_calls: number | null;
}
export interface Effect {
  result: "fixed" | "improved" | "got_worse" | "still_happens" | "not_enough_data"; before: Side; after: Side; notes: string[]; change: [number, number] | null;
  left_out: { version_unknown: number; newer_version: number };
}
export interface Fix { id: string; kind: string; path: string; why: string; text: string; find: string; editable: boolean; key: string | null; by_ai: boolean; diff: string | null; outdated: boolean }
type CaseOf = { what: string; session: string | null };
export interface Underneath { read: number; repeated: number; unclear: number; at: string; once: CaseOf[]; groups: { title: string; why: string; do: string; sessions: number; cases: CaseOf[] }[] }
export interface IssueDetail extends Omit<IssueRow, "under"> {
  under: Underneath | null; compares: boolean;
  repo: Ref; causes: { cause: string; sessions: number }[]; fix: Fix | null; ai: string | null; needed: number; github_app: boolean; on_github: boolean; can_connect: boolean;
  evidence: { at: string; title: string; detail: string; review: string; found_by: FoundBy; session: string | null; yours: boolean;
    credits: number | null; basis: string; model: string; worked_in: string | null; agent: string }[];
  pulls: (Pull & { effect: Effect | null })[];
}
export interface GitHubStatus {
  app: { name: string; url: string | null } | null; can_create: boolean; can_forget: boolean; account: string | null; problem: string;
  repos: { name: string; installed: boolean | null }[];
}
export interface Team {
  id: string; name: string; personal: boolean; role: "admin" | "member"; install: string;
  members: { login: string; avatar_url: string | null; role: "admin" | "member"; you: boolean }[];
  settings: { session_days: number; result_days: number; repo_owners: string[]; auto_update: boolean };
  invites?: { id: string; expires_at: string; uses: number }[];
}
export interface Device {
  id: string; name: string; os: string; cli_version: string | null; last_seen: string | null; added: string; removed: string | null;
  credits: Record<string, number> | null;
  removed_why: string | null; team: (Ref & { personal: boolean }) | null;
}
