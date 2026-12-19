import { useEffect, useState } from "react";
import { Check, Copy, FolderGit2, RotateCcw, Sparkles, Terminal, Wrench, X } from "lucide-react";
import {
  type KiroRepoDetail,
  type KiroRepoSummaryItem,
  type KiroSuggestion,
  type KiroSuggestionKind,
  type KiroSuggestionStatus,
} from "../api";
import {
  useCollateKiroSession,
  useKiroRepoDetail,
  useKiroRepos,
  useKiroSessionDetail,
  useKiroSuggestionStatus,
  useRefreshKiroRepo,
  useSynthesizeKiroRepo,
} from "../queries";
import { DataGate, Kpi, PageHead, Panel, Seg } from "../ui";
import "../styles/local_kiro.css";

type MainTab = "insights" | "suggestions" | "sessions" | "usage";
type KindFilter = "all" | KiroSuggestionKind;
type StatusFilter = "open" | "all";

function fmtDuration(ms: number | null | undefined): string {
  if (!ms || ms <= 0) return "0s";
  if (ms < 1000) return `${ms}ms`;
  const secs = ms / 1000;
  if (secs < 60) return `${secs.toFixed(1)}s`;
  const mins = Math.floor(secs / 60);
  const rem = Math.round(secs % 60);
  return `${mins}m ${rem}s`;
}

function fmtCredits(v: number | null | undefined): string {
  if (v === null || v === undefined) return "—";
  return v.toFixed(2);
}

function kindChipClass(kind: KiroSuggestionKind): string {
  if (kind === "steering" || kind === "repo_doc") return "chip human";
  if (kind === "skill" || kind === "mcp_or_tool") return "chip agent";
  return "chip bad";
}

function actionLabel(action?: string): string {
  if (action === "prune_or_scope") return "Prune / scope";
  if (action === "create_new") return "Create new";
  return "Edit existing";
}

function SuggestionCard({
  item,
  busy,
  onSetStatus,
}: {
  item: KiroSuggestion;
  busy: boolean;
  onSetStatus: (id: number, status: KiroSuggestionStatus) => void;
}) {
  const [copied, setCopied] = useState(false);

  const copyDraft = async () => {
    if (!item.draft_content) return;
    try {
      await navigator.clipboard.writeText(item.draft_content);
      setCopied(true);
      setTimeout(() => setCopied(false), 1800);
    } catch {
      /* clipboard may be blocked */
    }
  };

  return (
    <article className={`kr-sugg ${item.status !== "open" ? "is-muted" : ""}`}>
      <div className="kr-sugg-top">
        <div>
          <div className="kr-meta-row">
            <span className={`chip ${item.priority === "must_do" ? "bad" : "agent"}`}>
              {item.priority === "must_do" ? "Must-do (Tier 3)" : "Recommended"}
            </span>
            <span className={kindChipClass(item.kind)}>{item.kind.replace("_", " ")}</span>
            <span className="chip">{actionLabel(item.action)}</span>
            <span className={`chip ${item.status === "accepted" ? "ok" : item.status === "dismissed" ? "" : "warn"}`}>
              {item.status}
            </span>
            <span>{item.session_count} session{item.session_count === 1 ? "" : "s"}</span>
            <span>·</span>
            <span>{item.occurrence_count} hit{item.occurrence_count === 1 ? "" : "s"}</span>
          </div>
          <h3 className="kr-sugg-title">{item.title}</h3>
          <p className="kr-sugg-stmt">{item.statement}</p>
        </div>

        <div className="kr-sugg-actions">
          {item.status === "open" ? (
            <>
              <button
                className="btn sm primary"
                disabled={busy}
                onClick={() => onSetStatus(item.id, "accepted")}
              >
                <Check size={14} aria-hidden="true" />
                Accept
              </button>
              <button
                className="btn sm"
                disabled={busy}
                onClick={() => onSetStatus(item.id, "dismissed")}
              >
                <X size={14} aria-hidden="true" />
                Dismiss
              </button>
            </>
          ) : (
            <button
              className="btn sm"
              disabled={busy}
              onClick={() => onSetStatus(item.id, "open")}
            >
              <RotateCcw size={14} aria-hidden="true" />
              Reopen
            </button>
          )}
        </div>
      </div>

      {item.evidence.length > 0 && (
        <div style={{ display: "grid", gap: 6 }}>
          {item.evidence.slice(0, 2).map((ev, idx) =>
            ev.quote ? (
              <blockquote key={idx} className="kr-quote">
                “{ev.quote}”
                {(ev.session_id || ev.turn_index) && (
                  <span className="mono" style={{ marginLeft: 8, fontSize: "11px", color: "var(--ink-3)" }}>
                    [{ev.session_id ?? "session"}
                    {ev.turn_index ? ` · T${ev.turn_index}` : ""}]
                  </span>
                )}
              </blockquote>
            ) : null,
          )}
        </div>
      )}

      {item.draft_content && (
        <div className="kr-draft">
          <div className="kr-draft-head">
            <span>{item.target_path || "Suggested snippet"}</span>
            <button className="btn sm" onClick={copyDraft} type="button">
              {copied ? <Check size={13} aria-hidden="true" /> : <Copy size={13} aria-hidden="true" />}
              {copied ? "Copied" : "Copy draft"}
            </button>
          </div>
          <pre>{item.draft_content}</pre>
        </div>
      )}
    </article>
  );
}

function SessionInspector({
  sessionId,
  owner,
  name,
}: {
  sessionId: number | null;
  owner: string;
  name: string;
}) {
  const q = useKiroSessionDetail(sessionId);
  const collateMutation = useCollateKiroSession(owner, name);
  if (sessionId === null) {
    return (
      <Panel title="Session turns" sub="Select a Kiro session on the left to inspect turns and findings.">
        <p className="panel-sub">No session selected.</p>
      </Panel>
    );
  }
  return (
    <DataGate q={q}>
      {(detail) => {
        const si = detail.session_insight;
        const sUsage = detail.analysis_usage;
        return (
          <div style={{ display: "grid", gap: 16 }}>
            <Panel
              title="Session collation (Tier 2)"
              sub={
                si
                  ? `Outcome: ${si.outcome} · ${si.human_interventions} human intervention(s) · model ${si.model_id || "—"}`
                  : "Holistic session path, skills/steering check, loops & human guidance"
              }
              aside={
                <button
                  type="button"
                  className="btn sm"
                  disabled={collateMutation.isPending}
                  onClick={() => collateMutation.mutate(detail.session.id)}
                >
                  <Sparkles size={13} aria-hidden="true" />
                  {collateMutation.isPending ? "Collating…" : si ? "Re-collate" : "Collate session"}
                </button>
              }
            >
              {!si || si.status !== "done" ? (
                <p className="panel-sub">
                  {si?.error
                    ? `Collation failed: ${si.error}`
                    : "Auto-collation runs shortly after the last turn finishes, or click Collate session now."}
                </p>
              ) : (
                <div style={{ display: "grid", gap: 10 }}>
                  <div className="kr-meta-row">
                    <span
                      className={`chip ${
                        si.outcome === "smooth" ? "ok" : si.outcome === "looped" || si.outcome === "struggled" ? "bad" : "agent"
                      }`}
                    >
                      {si.outcome}
                    </span>
                    <span className="chip">{si.human_interventions} human interventions</span>
                    {typeof si.peak_context_pct === "number" && (
                      <span className={`chip ${si.peak_context_pct >= 65 ? "bad" : ""}`}>
                        peak ctx {si.peak_context_pct.toFixed(0)}%
                      </span>
                    )}
                    {sUsage && sUsage.total_calls > 0 && (
                      <span className="chip">
                        unpack cost: {sUsage.total_credits.toFixed(3)} cr ({sUsage.total_mcp_tool_calls} MCP)
                      </span>
                    )}
                  </div>
                  {si.session_summary && <p style={{ fontSize: "var(--fs-3)", lineHeight: 1.5 }}>{si.session_summary}</p>}
                  {(si.initial_goal || si.final_outcome_achieved) && (
                    <div style={{ display: "grid", gap: 4 }}>
                      {si.initial_goal && (
                        <p className="panel-sub">
                          <strong>Started with:</strong> {si.initial_goal}
                        </p>
                      )}
                      {si.final_outcome_achieved && (
                        <p className="panel-sub">
                          <strong>Achieved:</strong> {si.final_outcome_achieved}
                        </p>
                      )}
                      {si.goal_deviation_summary && (
                        <p className="panel-sub">
                          <strong>Deviation / drift:</strong> {si.goal_deviation_summary}
                        </p>
                      )}
                    </div>
                  )}
                  {si.path_assessment && (
                    <p className="panel-sub">
                      <strong>Path:</strong> {si.path_assessment}
                    </p>
                  )}
                  {si.human_guidance_summary && (
                    <p className="panel-sub">
                      <strong>Human guidance:</strong> {si.human_guidance_summary}
                    </p>
                  )}
                  {(si.skills_assessment?.skills_missed?.length ||
                    si.steering_assessment?.steering_ignored_or_noisy?.length ||
                    si.steering_assessment?.existing_files_to_edit?.length ||
                    si.efficiency_audit?.unused_available_tools_or_mcps?.length ||
                    si.efficiency_audit?.missing_tools_or_mcps?.length) ? (
                    <div className="kr-meta-row">
                      {(si.skills_assessment?.skills_missed || []).map((sk) => (
                        <span key={`sk-${sk}`} className="chip bad">
                          missed skill: {sk}
                        </span>
                      ))}
                      {(si.steering_assessment?.steering_ignored_or_noisy || []).map((st) => (
                        <span key={`st-${st}`} className="chip bad">
                          steering issue: {st}
                        </span>
                      ))}
                      {(si.steering_assessment?.existing_files_to_edit || []).map((ef) => (
                        <span key={`ef-${ef}`} className="chip human">
                          edit existing: {ef}
                        </span>
                      ))}
                      {(si.efficiency_audit?.unused_available_tools_or_mcps || []).map((um) => (
                        <span key={`um-${um}`} className="chip warn">
                          unused tool/MCP: {um}
                        </span>
                      ))}
                      {(si.efficiency_audit?.missing_tools_or_mcps || []).map((mm) => (
                        <span key={`mm-${mm}`} className="chip agent">
                          missing tool/MCP: {mm}
                        </span>
                      ))}
                    </div>
                  ) : null}
                  {si.confusion_and_loops.length > 0 && (
                    <div style={{ display: "grid", gap: 6 }}>
                      {si.confusion_and_loops.map((ev, i) => (
                        <div key={i} className="kr-finding friction">
                          <strong>
                            Loop / confusion{ev.turns?.length ? ` (T${ev.turns.join(", T")})` : ""}:
                          </strong>{" "}
                          {ev.description}
                          {ev.resolution ? ` — ${ev.resolution}` : ""}
                        </div>
                      ))}
                    </div>
                  )}
                  {(si.session_recommendations?.length ?? 0) > 0 && (
                    <div style={{ display: "grid", gap: 6 }}>
                      <strong style={{ fontSize: "var(--fs-2)" }}>Session-level recommendations (Tier 2 · 3x)</strong>
                      {si.session_recommendations!.map((rec, i) => (
                        <div key={i} className="kr-finding">
                          <div className="kr-meta-row">
                            <span className="chip agent">{rec.kind.replace("_", " ")}</span>
                            <span className="chip">{actionLabel(rec.action)}</span>
                            {rec.target_path && <span className="mono">{rec.target_path}</span>}
                          </div>
                          <strong>{rec.title}</strong>
                          <div>{rec.recommendation}</div>
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              )}
            </Panel>

            <Panel
              title={detail.session.title}
              sub={`${detail.session.external_session_id} · ${detail.session.model_id || "unknown model"} · ${detail.session.capture_mode}`}
            >
              <div className="kr-turn-list">
            {detail.turns.map((t) => (
              <div key={t.id} className="kr-turn">
                <div className="kr-turn-head">
                  <div className="kr-meta-row">
                    <span className="chip agent">T{t.turn_index}</span>
                    <span className={`chip ${t.status === "done" ? "ok" : t.status === "failed" ? "bad" : ""}`}>
                      {t.status}
                    </span>
                    {t.turn_evaluation?.alignment && (
                      <span
                        className={`chip ${
                          t.turn_evaluation.alignment === "aligned"
                            ? "ok"
                            : t.turn_evaluation.alignment === "deviated" || t.turn_evaluation.alignment === "blocked"
                              ? "bad"
                              : "warn"
                        }`}
                      >
                        {t.turn_evaluation.alignment}
                      </span>
                    )}
                    {t.turn_evaluation?.efficiency && t.turn_evaluation.efficiency !== "efficient" && (
                      <span className={`chip ${t.turn_evaluation.efficiency === "looped" ? "bad" : "warn"}`}>
                        {t.turn_evaluation.efficiency.replace("_", " ")}
                      </span>
                    )}
                    <span>{fmtCredits(t.credits)} turn cr</span>
                    <span>·</span>
                    <span>{fmtDuration(t.duration_ms)}</span>
                    <span>·</span>
                    <span>
                      {t.tool_calls_count} tool{t.tool_calls_count === 1 ? "" : "s"}
                      {t.failed_tool_calls > 0 ? ` (${t.failed_tool_calls} failed)` : ""}
                    </span>
                    {typeof t.context_usage_pct === "number" && (
                      <span className={`chip ${t.context_usage_pct >= 65 ? "bad" : ""}`}>
                        ctx {t.context_usage_pct.toFixed(0)}%
                      </span>
                    )}
                  </div>
                  {t.analysis_model && <span className="panel-sub">analyzed by {t.analysis_model}</span>}
                </div>

                {t.prompt && <div className="kr-prompt">{t.prompt}</div>}

                {t.turn_evaluation && (t.turn_evaluation.outcome_achieved || t.turn_evaluation.deviation_reason || t.turn_evaluation.wasted_effort_notes) && (
                  <div className="kr-finding">
                    {t.turn_evaluation.outcome_achieved && (
                      <div>
                        <strong>Turn output:</strong> {t.turn_evaluation.outcome_achieved}
                      </div>
                    )}
                    {t.turn_evaluation.deviation_reason && (
                      <div style={{ color: "var(--bad)" }}>
                        <strong>Deviation:</strong> {t.turn_evaluation.deviation_reason}
                      </div>
                    )}
                    {t.turn_evaluation.wasted_effort_notes && (
                      <div>
                        <strong>Efficiency note:</strong> {t.turn_evaluation.wasted_effort_notes}
                      </div>
                    )}
                  </div>
                )}

                {t.context_assessment?.overload_cause && (
                  <div className="kr-finding friction">
                    <div className="kr-meta-row">
                      <span className="chip bad">context overload</span>
                    </div>
                    <div>{t.context_assessment.overload_cause}</div>
                  </div>
                )}

                {t.steering_loaded.length > 0 && (
                  <div className="kr-meta-row">
                    <span>Steering loaded:</span>
                    {t.steering_loaded.map((s) => (
                      <span key={s} className="chip">
                        {s}
                      </span>
                    ))}
                  </div>
                )}

                {t.tool_calls.length > 0 && (
                  <table className="table">
                    <thead>
                      <tr>
                        <th>Tool</th>
                        <th>Target / Command</th>
                        <th>Status</th>
                        <th>Time</th>
                      </tr>
                    </thead>
                    <tbody>
                      {t.tool_calls.map((tc, idx) => (
                        <tr key={tc.tool_call_id || tc.tool_use_id || idx}>
                          <td className="mono">{tc.tool_name || tc.name || "tool"}</td>
                          <td className="mono" style={{ maxWidth: 360, overflow: "hidden", textOverflow: "ellipsis" }}>
                            {tc.command || tc.path || "—"}
                          </td>
                          <td>
                            <span className={`chip ${tc.is_error || tc.status === "error" || tc.status === "failed" ? "bad" : "ok"}`}>
                              {tc.is_error || tc.status === "error" || tc.status === "failed" ? "error" : tc.status || "ok"}
                            </span>
                          </td>
                          <td className="mono">{fmtDuration(tc.duration_ms)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}

                {t.findings.length > 0 && (
                  <div style={{ display: "grid", gap: 6 }}>
                    {t.findings.map((f) => (
                      <div key={f.id} className={`kr-finding ${f.kind === "friction" ? "friction" : ""}`}>
                        <div className="kr-meta-row">
                          <span className={`chip ${f.kind === "friction" ? "bad" : "human"}`}>{f.type}</span>
                          <span className="chip">{f.source}</span>
                          {f.entity_key && <span>{f.entity_key}</span>}
                          {f.rule_ref && <span>rule: {f.rule_ref}</span>}
                        </div>
                        <div>{f.statement}</div>
                        {f.quote && <div style={{ color: "var(--ink-3)", fontStyle: "italic" }}>“{f.quote}”</div>}
                      </div>
                    ))}
                  </div>
                )}
              </div>
            ))}
          </div>
        </Panel>
          </div>
        );
      }}
    </DataGate>
  );
}

function RepoView({
  repos,
  selected,
  onSelectRepo,
  detail,
}: {
  repos: KiroRepoSummaryItem[];
  selected: string;
  onSelectRepo: (fullName: string) => void;
  detail: KiroRepoDetail;
}) {
  const [tab, setTab] = useState<MainTab>(detail.latest_insight ? "insights" : "suggestions");
  const [kindFilter, setKindFilter] = useState<KindFilter>("all");
  const [statusFilter, setStatusFilter] = useState<StatusFilter>("open");
  const [selectedSessionId, setSelectedSessionId] = useState<number | null>(detail.sessions[0]?.id ?? null);

  const statusMutation = useKiroSuggestionStatus(detail.repo.owner, detail.repo.name);
  const synthesizeMutation = useSynthesizeKiroRepo(detail.repo.owner, detail.repo.name);
  const refreshMutation = useRefreshKiroRepo(detail.repo.owner, detail.repo.name);

  useEffect(() => {
    setSelectedSessionId(detail.sessions[0]?.id ?? null);
  }, [detail.repo.full_name, detail.sessions]);

  const visibleSuggestions = detail.suggestions.filter((s) => {
    if (statusFilter === "open" && s.status !== "open") return false;
    if (kindFilter !== "all" && s.kind !== kindFilter) return false;
    return true;
  });

  const { summary, latest_insight: insight, analysis_usage: usage } = detail;
  const errPct =
    summary.failure_rate === null ? "0%" : `${Math.round(summary.failure_rate * 100)}%`;

  return (
    <>
      <PageHead
        crumbs={
          <>
            Unpack Sessions <b>/</b> <span>{detail.repo.full_name}</span>
          </>
        }
        title="Session observability & insights"
        sub="Automatic 3-tier analysis (Turn → Session Collation → Repo Synthesis) with read-only MCP drill-down. Review and adopt suggested steering files or skills — Unpack never modifies .kiro/ automatically."
        meta={
          <>
            <label className="chip" style={{ display: "inline-flex", alignItems: "center", gap: 6, paddingRight: 8 }}>
              <FolderGit2 size={13} aria-hidden="true" />
              <select
                aria-label="Kiro repository"
                value={selected}
                onChange={(e) => onSelectRepo(e.target.value)}
                style={{ background: "transparent", border: "none", color: "inherit", font: "inherit", fontWeight: 600 }}
              >
                {repos.map((r) => (
                  <option key={r.full_name} value={r.full_name}>
                    {r.full_name} ({r.sessions_count})
                  </option>
                ))}
              </select>
            </label>
            {detail.pipeline_status &&
              (detail.pipeline_status.pending_turns > 0 ||
                detail.pipeline_status.pending_collations > 0 ||
                detail.pipeline_status.pending_synthesis > 0) && (
                <span className="chip warn">
                  {detail.pipeline_status.pending_turns > 0
                    ? `Tier 1 running (${detail.pipeline_status.pending_turns} turns left)`
                    : detail.pipeline_status.pending_collations > 0
                      ? `Tier 2 running (${detail.pipeline_status.pending_collations} sessions left)`
                      : "Tier 3 synthesis running…"}
                </span>
              )}
            {Object.entries(summary.models).map(([model, count]) => (
              <span key={model} className="chip agent">
                {model}: {count}t
              </span>
            ))}
            <button
              type="button"
              className="btn sm"
              disabled={refreshMutation.isPending}
              title="Re-parse stored transcripts and re-run Tier 1 -> Tier 2 -> Tier 3 in strict order"
              onClick={() => refreshMutation.mutate()}
            >
              <RotateCcw size={13} aria-hidden="true" />
              {refreshMutation.isPending
                ? "Refreshing…"
                : refreshMutation.isSuccess
                  ? `Queued ${refreshMutation.data.turns_queued}t`
                  : "Refresh analysis"}
            </button>
            <button
              type="button"
              className="btn sm primary"
              disabled={synthesizeMutation.isPending}
              onClick={() => {
                synthesizeMutation.mutate(30, { onSuccess: () => setTab("insights") });
              }}
            >
              <Sparkles size={13} aria-hidden="true" />
              {synthesizeMutation.isPending ? "Synthesizing…" : "Synthesize repo insights"}
            </button>
          </>
        }
      />

      <section className="kpis" aria-label="Session usage summary">
        <Kpi
          value={summary.sessions_count}
          label="Sessions captured"
          sub={`${summary.collated_sessions_count ?? 0} collated · ${summary.turns_count} turns`}
        />
        <Kpi
          value={fmtCredits(summary.total_credits)}
          label="Dev credits used"
          sub={fmtDuration(summary.total_duration_ms)}
          tone="agent"
        />
        <Kpi
          value={usage ? fmtCredits(usage.total_credits) : "0.00"}
          label="Unpack analysis cost"
          sub={
            usage
              ? `${usage.total_calls} calls · ${usage.total_mcp_tool_calls} MCP`
              : "0 analysis calls"
          }
          tone="ok"
        />
        <Kpi
          value={errPct}
          label="Tool error rate"
          sub={`${summary.failed_tool_calls} / ${summary.total_tool_calls} tool calls`}
          tone={summary.failed_tool_calls > 0 ? "bad" : "ok"}
        />
        <Kpi
          value={summary.open_suggestions}
          label="Tier 3 suggestions"
          sub={`${summary.analyzed_turns} / ${summary.turns_count} turns analyzed`}
          tone={summary.open_suggestions > 0 ? "hot" : "ok"}
        />
      </section>

      <div className="kr-bar">
        <Seg<MainTab>
          value={tab}
          onChange={setTab}
          options={[
            { id: "insights", label: `Repo insights${insight ? ` (${insight.pain_points.length})` : ""}` },
            { id: "suggestions", label: `Suggestions (${detail.suggestions.length})` },
            { id: "sessions", label: `Sessions (${detail.sessions.length})` },
            { id: "usage", label: "Usage breakdown" },
          ]}
        />

        {tab === "suggestions" && (
          <div className="kr-filters">
            <Seg<StatusFilter>
              value={statusFilter}
              onChange={setStatusFilter}
              options={[
                { id: "open", label: "Open" },
                { id: "all", label: "All" },
              ]}
            />
            <Seg<KindFilter>
              value={kindFilter}
              onChange={setKindFilter}
              options={[
                { id: "all", label: "All kinds" },
                { id: "steering", label: "Steering" },
                { id: "skill", label: "Skills" },
                { id: "mcp_or_tool", label: "Tools / MCP" },
                { id: "repo_doc", label: "Repo docs" },
              ]}
            />
          </div>
        )}
      </div>

      {tab === "insights" && (
        <section className="kr-sugg-list">
          {!insight ? (
            <Panel
              title="Cross-session repository insights (Tier 3)"
              sub="Automatically triggers once all Tier 1 turns and Tier 2 session audits for this repository complete."
            >
              <div style={{ display: "flex", gap: 12, alignItems: "center", flexWrap: "wrap" }}>
                <button
                  type="button"
                  className="btn primary"
                  disabled={synthesizeMutation.isPending}
                  onClick={() => synthesizeMutation.mutate(30)}
                >
                  <Sparkles size={14} aria-hidden="true" />
                  {synthesizeMutation.isPending ? "Running synthesis…" : "Synthesize repo insights now"}
                </button>
                <span className="mono" style={{ fontSize: 12, color: "var(--ink-3)" }}>
                  or run: unpack kiro synthesize --repo {detail.repo.full_name}
                </span>
              </div>
            </Panel>
          ) : (
            <>
              <Panel
                title="Executive summary"
                sub={`${insight.analyzed_sessions_count} sessions · ${insight.analyzed_turns_count} turns · ${fmtCredits(insight.total_credits)} total session credits · model ${insight.model_id || "—"}`}
              >
                <p style={{ fontSize: "var(--fs-4)", lineHeight: 1.6 }}>{insight.executive_summary}</p>
              </Panel>

              <section className="grid-2">
                <Panel title={`Top cross-session pain points (${insight.pain_points.length})`} sub="Grounded in verified Tier 1 & Tier 2 findings">
                  {insight.pain_points.length === 0 ? (
                    <p className="panel-sub">No recurring cross-session pain points flagged.</p>
                  ) : (
                    <div className="kr-sugg-list">
                      {insight.pain_points.map((pp, idx) => (
                        <div key={idx} className="kr-finding friction">
                          <div className="kr-meta-row">
                            <span className="chip bad">{pp.category.replace(/_/g, " ")}</span>
                            <span>{pp.sessions_affected} session{pp.sessions_affected === 1 ? "" : "s"}</span>
                            {typeof pp.turns_affected === "number" && pp.turns_affected > 0 && (
                              <>
                                <span>·</span>
                                <span>{pp.turns_affected} turn{pp.turns_affected === 1 ? "" : "s"}</span>
                              </>
                            )}
                          </div>
                          <strong>{pp.title}</strong>
                          <div>{pp.impact_summary}</div>
                          {pp.evidence[0]?.quote && (
                            <div style={{ color: "var(--ink-3)", fontStyle: "italic" }}>“{pp.evidence[0].quote}”</div>
                          )}
                        </div>
                      ))}
                    </div>
                  )}
                </Panel>

                <Panel title="Context health" sub="Window pressure, compaction, and steering scope">
                  <div style={{ display: "grid", gap: 10 }}>
                    <div className="kr-meta-row">
                      <span className="chip">
                        avg peak {insight.context_health.avg_peak_context_pct ?? "n/a"}%
                      </span>
                      <span className={`chip ${(insight.context_health.overload_sessions_count ?? 0) > 0 ? "bad" : "ok"}`}>
                        {insight.context_health.overload_sessions_count ?? 0} overload sessions
                      </span>
                      <span className="chip">
                        {insight.context_health.compacted_sessions_count ?? 0} compacted
                      </span>
                    </div>
                    {insight.context_health.summary && <p style={{ fontSize: "var(--fs-3)" }}>{insight.context_health.summary}</p>}
                    {(insight.context_health.noisy_steering_files?.length ?? 0) > 0 && (
                      <div className="kr-meta-row">
                        <span>Noisy steering:</span>
                        {insight.context_health.noisy_steering_files!.map((f) => (
                          <span key={f} className="chip warn">{f}</span>
                        ))}
                      </div>
                    )}
                    {(insight.context_health.recommendations?.length ?? 0) > 0 && (
                      <ul style={{ margin: 0, paddingLeft: 18, fontSize: "var(--fs-3)", display: "grid", gap: 4 }}>
                        {insight.context_health.recommendations!.map((r, idx) => (
                          <li key={idx}>{r}</li>
                        ))}
                      </ul>
                    )}
                  </div>
                </Panel>
              </section>
            </>
          )}
        </section>
      )}

      {tab === "suggestions" && (
        <section className="kr-sugg-list">
          {visibleSuggestions.length === 0 ? (
            <Panel
              title="No Tier 3 suggestions match this filter"
              sub="Tier 3 cross-session synthesis automatically generates high-conviction edits to existing steering/skill/doc files once all Tier 1 turns and Tier 2 sessions finish."
            >
              <div className="kr-code-box">unpack kiro synthesize --repo {detail.repo.full_name}</div>
            </Panel>
          ) : (
            visibleSuggestions.map((s) => (
              <SuggestionCard
                key={s.id}
                item={s}
                busy={statusMutation.isPending}
                onSetStatus={(id, status) => statusMutation.mutate({ id, status })}
              />
            ))
          )}
        </section>
      )}

      {tab === "sessions" && (
        <section className="kr-sessions-grid">
          <Panel title="Recent sessions" sub={`${detail.sessions.length} captured`}>
            <div className="kr-session-list">
              {detail.sessions.map((s) => (
                <button
                  key={s.id}
                  type="button"
                  className={`kr-session-btn ${selectedSessionId === s.id ? "on" : ""}`}
                  onClick={() => setSelectedSessionId(s.id)}
                >
                  <strong style={{ fontSize: "var(--fs-3)" }}>{s.title}</strong>
                  <div className="kr-meta-row">
                    <span>{s.turns_count}t</span>
                    <span>·</span>
                    <span>{fmtCredits(s.total_credits)} cr</span>
                    {s.failed_tool_calls > 0 && (
                      <>
                        <span>·</span>
                        <span style={{ color: "var(--bad)" }}>{s.failed_tool_calls} err</span>
                      </>
                    )}
                    {s.outcome && (
                      <span
                        className={`chip ${
                          s.outcome === "smooth" ? "ok" : s.outcome === "looped" || s.outcome === "struggled" || s.outcome === "diverted" ? "bad" : "agent"
                        }`}
                      >
                        {s.outcome}
                      </span>
                    )}
                    {s.findings_count > 0 && (
                      <>
                        <span>·</span>
                        <span>{s.findings_count} notes</span>
                      </>
                    )}
                  </div>
                </button>
              ))}
            </div>
          </Panel>

          <SessionInspector sessionId={selectedSessionId} owner={detail.repo.owner} name={detail.repo.name} />
        </section>
      )}

      {tab === "usage" && (
        <section className="grid-2">
          <Panel
            title="Unpack analysis usage (by tier)"
            sub="Credits, tokens, and MCP calls spent by Unpack's own analyzer across any harness or model"
          >
            {!usage || usage.total_calls === 0 ? (
              <p className="panel-sub">No analysis LLM calls logged yet.</p>
            ) : (
              <table className="table">
                <thead>
                  <tr>
                    <th>Tier</th>
                    <th>Calls</th>
                    <th>Credits</th>
                    <th>MCP queries</th>
                    <th>Cost (USD)</th>
                  </tr>
                </thead>
                <tbody>
                  {(["turn", "session", "repo"] as const).map((tier) => {
                    const b = usage.by_scope[tier];
                    if (!b) return null;
                    return (
                      <tr key={tier}>
                        <td className="mono">{tier}</td>
                        <td className="mono">{b.calls}</td>
                        <td className="mono">{b.credits_used.toFixed(4)}</td>
                        <td className="mono">{b.mcp_tool_calls}</td>
                        <td className="mono">${b.cost_usd.toFixed(4)}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            )}
          </Panel>

          <Panel title="Tool usage" sub="Calls and failure rate across captured turns" aside={<Wrench size={15} />}>
            {summary.tools.length === 0 ? (
              <p className="panel-sub">No tool calls recorded yet.</p>
            ) : (
              <table className="table">
                <thead>
                  <tr>
                    <th>Tool</th>
                    <th>Calls</th>
                    <th>Errors</th>
                    <th>Error rate</th>
                  </tr>
                </thead>
                <tbody>
                  {summary.tools.map((t) => (
                    <tr key={t.name}>
                      <td className="mono">{t.name}</td>
                      <td className="mono">{t.calls}</td>
                      <td className="mono" style={{ color: t.errors > 0 ? "var(--bad)" : undefined }}>
                        {t.errors}
                      </td>
                      <td className="mono">{Math.round(t.error_rate * 100)}%</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </Panel>

          <Panel title="Repeated retry loops" sub="Only genuine multi-failure loops (single errors excluded)" aside={<Sparkles size={15} />}>
            {summary.top_friction_entities.length === 0 ? (
              <p className="panel-sub">No recurring retry loops detected.</p>
            ) : (
              <table className="table">
                <thead>
                  <tr>
                    <th>Entity</th>
                    <th>Sessions</th>
                    <th>Loops</th>
                  </tr>
                </thead>
                <tbody>
                  {summary.top_friction_entities.map((e) => (
                    <tr key={e.entity_key}>
                      <td className="mono">{e.entity_key}</td>
                      <td className="mono">{e.sessions ?? 1}</td>
                      <td className="mono">{e.count}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </Panel>

          <Panel title="Steering files loaded" sub="Observed in Kiro V3 turn transcripts">
            {summary.steering_loaded.length === 0 ? (
              <p className="panel-sub">No steering files were referenced in captured turns.</p>
            ) : (
              <table className="table">
                <thead>
                  <tr>
                    <th>Steering file</th>
                    <th>Turns loaded</th>
                  </tr>
                </thead>
                <tbody>
                  {summary.steering_loaded.map((st) => (
                    <tr key={st.path}>
                      <td className="mono">{st.path}</td>
                      <td className="mono">{st.turns}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </Panel>

          <Panel title="Detected workspace config" sub="Read-only snapshot from .kiro/ and ~/.kiro/" aside={<Terminal size={15} />}>
            {!summary.workspace_snapshot ? (
              <p className="panel-sub">No workspace snapshot captured yet.</p>
            ) : (
              <div style={{ display: "grid", gap: 10 }}>
                <div className="kr-meta-row">
                  <span className="chip">{summary.workspace_snapshot.steering.length} steering</span>
                  <span className="chip">{summary.workspace_snapshot.skills.length} skills</span>
                  <span className="chip">{summary.workspace_snapshot.mcp_servers.length} MCP servers</span>
                  <span className="chip">{summary.workspace_snapshot.specs.length} specs</span>
                </div>
                {summary.workspace_snapshot.steering.length > 0 && (
                  <div className="mono" style={{ fontSize: 12, color: "var(--ink-2)" }}>
                    {summary.workspace_snapshot.steering.map((s) => `${s.path} (${s.inclusion})`).join(" · ")}
                  </div>
                )}
                {summary.workspace_snapshot.skills.length > 0 && (
                  <div className="mono" style={{ fontSize: 12, color: "var(--ink-2)" }}>
                    Skills: {summary.workspace_snapshot.skills.map((s) => s.name || s.path).join(", ")}
                  </div>
                )}
              </div>
            )}
          </Panel>
        </section>
      )}
    </>
  );
}

export default function LocalKiro() {
  const reposQ = useKiroRepos();
  const repos = reposQ.data?.repos ?? [];
  const [selected, setSelected] = useState<string>("");

  useEffect(() => {
    if (!selected && repos.length > 0) {
      setSelected(repos[0].full_name);
    }
  }, [selected, repos]);

  const active = repos.find((r) => r.full_name === selected) ?? repos[0];
  const detailQ = useKiroRepoDetail(active?.owner ?? "", active?.name ?? "");

  return (
    <main className="wrap page">
      <DataGate q={reposQ}>
        {({ repos: list }) => {
          if (list.length === 0) {
            return (
              <>
                <PageHead
                  crumbs={
                    <>
                      Local Kiro V3 <b>/</b> <span>Getting started</span>
                    </>
                  }
                  title="Kiro usage & suggestions"
                  sub="No Kiro V3 sessions have been ingested by this local server yet."
                />
                <Panel
                  title="Connect your local Kiro CLI"
                  sub="One-time setup — strictly read-only on ~/.kiro/sessions"
                >
                  <div className="kr-code-box">
                    {"unpack kiro install --server http://localhost:8000\nunpack kiro sync\nunpack kiro suggestions"}
                  </div>
                </Panel>
              </>
            );
          }
          return (
            <DataGate q={detailQ}>
              {(detail) => (
                <RepoView
                  repos={list}
                  selected={active?.full_name ?? detail.repo.full_name}
                  onSelectRepo={setSelected}
                  detail={detail}
                />
              )}
            </DataGate>
          );
        }}
      </DataGate>
    </main>
  );
}
