import { memo, useEffect, useMemo, useState } from "react";
import { api, type Event, type RunSession, type SessionDetail } from "../api";
import { bringIntoView, Danger, day, eventInAddress, EventLink, Gate, go, Head, Kpi, Link, num, OutcomeChip, Panel, plural, Problem, RunChip, took, useApi, useChange, when } from "../ui";
import { Findings, plain } from "./Findings";

export const CAUSE: Record<string, string> = {
  agent_mistake: "The agent made a mistake", guidance_not_loaded: "The rule was not loaded", guidance_not_followed: "The rule was loaded but not followed",
  guidance_unclear: "The rule is unclear", user_asked: "The person asked for it", user_changed_mind: "The person changed their mind",
  environment: "Something in the environment", unknown: "Not clear", none: "No clear cause", not_reviewed: "Not reviewed by AI yet",
};
export const cause = (c: string) => CAUSE[c] ?? c.replace(/_/g, " ").replace(/^./, (x) => x.toUpperCase());
/** A session that a workflow, an agent or a script started, or that started a workflow itself. */
function Run({ d }: { d: SessionDetail }) {
  const { parent, steps } = d.same_run;
  const { kind, workflow, step, worktree } = d.run;
  const { tool, same_instructions: same, right_after: after, at_once: once } = d.run;
  if (kind === "person" && !steps.length && !worktree && !tool) return null;
  const others = steps.filter((s) => s.id !== d.id);
  const row = (s: RunSession) => (
    <li key={s.id}><Link href={`/sessions/${s.id}`} className="item">
      <span className="item-main"><b>{s.step || s.title}</b>{s.step && <small>{s.title}</small>}</span>
      <span className="item-side">{s.problems > 0 && <span className="chip warn">{plural(s.problems, "problem")}</span>}<OutcomeChip o={s.outcome} /></span>
    </Link></li>
  );
  return (
    <Panel title={kind === "person" ? (steps.length ? "Workflow started here" : worktree ? "Worktree" : tool) : kind === "likely_program" ? "Probably not started by a person" : kind === "workflow_step" ? "Part of a workflow run" : "Not started by a person"} aside={<RunChip run={d.run} />}>
      {kind === "workflow_step" && <p>This is {step ? <>the step <b>{step}</b></> : "one step"} of the workflow{workflow && <> <b>{workflow}</b></>}. Its instructions were written by the workflow, not typed by a person, and it is judged by those.</p>}
      {kind === "subagent" && <p>Another agent started this session and wrote its instructions.</p>}
      {kind === "likely_program" && <p>{plain(d.summary.started_by_why ?? "") || "The AI summary (Tier 2) thinks that a program ran this session."} <span className="quiet">Judged by the AI summary (Tier 2), so it can be wrong.</span></p>}
      {tool && <p>It was run by {tool}.</p>}
      {kind !== "person" && (same || after || once) ? <p className="quiet">{[same && `${plural(same, "other session")} on this machine began with the same instructions`, after && `it began ${after} s after a similar one ended`,
        once && `${plural(once, "similar session")} ran at the same time`].filter(Boolean).join("; ").replace(/^./, (x) => x.toUpperCase())}.</p> : null}
      {kind === "automated" && !tool && <p>Kiro ran from a script or command, with nobody there to answer.</p>}
      {worktree && <p>It worked in the git worktree <code>{worktree}</code>{d.repo.name === "local/unknown-repository" ? ". That folder is gone, and the session doesn't tell which repository it belonged to." : <> of <Link href={`/repos/${d.repo.id}`}>{d.repo.name}</Link>.</>}</p>}
      {parent && <p>Started from <Link href={`/sessions/${parent.id}`}>{parent.title}</Link>.</p>}
      {others.length > 0 && <><h3>{kind === "workflow_step" ? "Other steps of this run" : "Its steps"}</h3><ul className="list">{others.map(row)}</ul></>}
    </Panel>
  );
}

/** Which parts of the analysis ran for a session. */
const ran = (d: SessionDetail): [string, string][] => {
  const ai = { done: "ran", waiting: "waiting", off: "off" }[d.ai] ?? "not yet";
  return [["Fixed checks", "ran"], ["Tier 1, AI review", ai], ["Tier 2, AI summary", d.summary.written_by === "ai" ? "ran" : ai === "ran" ? "no usable answer" : ai]];
};

const WHAT: Record<string, string> = {
  user: "Person", say: "Agent", thinking: "Thinking", shell: "Command", read: "Read", edit: "Edit", search: "Search", tool: "Tool", skill: "Skill", note: "Note",
};
const LOADS: Record<string, string> = { always: "every time", on_match: "for matching files", on_description: "by its description", on_request: "only when named" };
const SKILL = { never_loads: "can never load", not_loaded: "not loaded", loaded_late: "loaded after work had begun", partly_followed: "loaded, partly followed", fully_followed: "loaded and followed", loaded: "loaded" };
const NOTE: Record<string, string> = { guidance_loaded: "Guidance loaded", prompt: "", compaction: "The conversation was shortened to save space", rollback: "The person went back to an earlier point", workflow_news: "News from the workflow", steer: "Said while the agent worked" };

const Row = memo(function Row({ e, bad, at }: { e: Event; bad: boolean; at: boolean }) {
  const long = e.output || e.changes.length > 0;
  return (
    <li id={`step-${e.step}`} className={`event ${e.kind === "user" && !e.by_program ? "person" : ""} ${bad ? "flag" : ""} ${at ? "at" : ""}`} aria-current={at || undefined}>
      <span className="no">{e.step}</span>
      <div>
        <div className="row small">
          <b>{e.by_program ? "Instruction" : WHAT[e.kind] ?? (e.name || e.kind)}</b>
          {e.name && WHAT[e.kind] && <span className="quiet">{e.name}</span>}
          {NOTE[e.note] !== "" && e.note && <span className="quiet">{NOTE[e.note] ?? e.note.replace(/_/g, " ")}</span>}
          {e.test ? <span className="chip">Test</span> : e.tried && <span className="chip" title="It called the running program, for example its API">Tried out</span>}
          {e.state !== "ok" && <span className={`chip ${e.state === "failed" ? "bad" : "warn"}`}>{e.state}</span>}
        </div>
        {e.text && <p className="said">{e.text}</p>}
        {e.command && <pre>{e.command}</pre>}
        {e.path && !e.command && <code>{e.path}</code>}
        {e.paths.length > 0 && !e.path && <p className="quiet">{e.paths.join(", ")}</p>}
        {long && (
          <details>
            <summary>{e.changes.length ? "Show the change" : "Show the output"}</summary>
            {e.changes.map((c, i) => (
              <div key={i}><code>{c.path}</code>{c.deleted && " (deleted)"}{c.old && <pre className="minus">{c.old}</pre>}{c.new && <pre className="plus">{c.new}</pre>}</div>
            ))}
            {e.output && <pre>{e.output}</pre>}
          </details>
        )}
      </div>
    </li>
  );
});

function Timeline({ d }: { d: SessionDetail }) {
  const flagged = useMemo(() => new Set(d.findings.filter((f) => f.counts).flatMap((f) => f.steps)), [d.findings]);
  const [only, set] = useState(false);
  const [at, go] = useState(() => ({ step: eventInAddress() }));  // a new object each time, so that a second click scrolls again
  useEffect(() => {
    const f = () => go({ step: eventInAddress() });
    addEventListener("show-event", f);
    addEventListener("popstate", f);
    return () => { removeEventListener("show-event", f); removeEventListener("popstate", f); };
  }, []);
  useEffect(() => {
    if (!at.step) return;
    const el = document.getElementById(`step-${at.step}`);
    if (!el) { set(false); return; }  // hidden by the filter; this runs again once all events are shown
    el.querySelectorAll("details").forEach((x) => (x.open = true));
    return bringIntoView(el);
  }, [at, only]);
  if (!d.timeline) return <Panel title="Timeline"><p className="quiet">{d.capture_mode === "metadata" ? "This repository sends no text, so there is no timeline." : "The full text of this session has expired. Its results stay."}</p></Panel>;
  const events = only ? d.timeline.events.filter((e) => flagged.has(e.step) || e.kind === "user") : d.timeline.events;
  const turns = new Map(d.timeline.turns.map((t) => [t.turn, t]));
  let last = 0;
  return (
    <Panel title="Timeline" aside={<label className="check"><input type="checkbox" checked={only} onChange={(e) => { go({ step: 0 }); set(e.target.checked); }} /> Only problems and messages</label>}>
      <ol className="events">
        {events.map((e) => {
          const t = turns.get(e.turn);
          const head = e.turn !== last && e.turn > 0;
          last = e.turn;
          return [
            head && <li key={`t${e.turn}-${e.step}`} className="turn">Turn {e.turn}{t && <span> {t.copied ? "copied from an earlier session" : <>{num(t.credits, 3)} credits · {took(t.duration_ms)}{t.context_pct != null && ` · ${num(t.context_pct, 0)}% of the context used`}</>}</span>}</li>,
            <Row key={e.step} e={e} bad={flagged.has(e.step)} at={e.step === at.step} />,
          ];
        })}
      </ol>
    </Panel>
  );
}

const Note = ({ n }: { n: { turn: number; note: string; trouble: string; events: number[] } }) => (
  <div className="case">
    <b>Turn {n.turn}</b>
    <p>{plain(n.note)}</p>
    {n.trouble && <p><span className="chip warn">Trouble</span> {plain(n.trouble)}</p>}
  </div>
);

export function Session({ id }: { id: string }) {
  const q = useApi<SessionDetail>(`/api/sessions/${id}`);
  const del = useChange(() => api(`/api/sessions/${id}`, "DELETE"), () => go("/"));
  return (
    <main className="wrap page">
      <Gate q={q}>
        {(d) => (
          <>
            <Head title={d.title} crumbs={<><Link href="/">My sessions</Link><b>/</b><Link href={`/repos/${d.repo.id}`}>{d.repo.name}</Link></>}>
              {when(d.started_at)} · {d.agent} · {d.model || "unknown model"}
              {d.timeline?.start.commit && <> · began at commit <code>{d.timeline.start.commit.slice(0, 8)}</code>{d.timeline.start.branch && <> on <code>{d.timeline.start.branch}</code></>}</>}
            </Head>
            <Panel title="Summary" aside={<OutcomeChip o={d.outcome} />}>
              {d.summary.goal && <p><b>Goal:</b> {d.summary.goal}</p>}
              <p>{plain(d.summary.summary)}</p>
              {d.summary.main_cause && <p><b>Main cause:</b> {plain(d.summary.main_cause)}</p>}
              {d.run.kind === "person" && d.summary.started_by && <p><b>Started by:</b> {d.summary.started_by === "unclear" ? "not clear" : d.summary.started_by === "person" ? "a person" : "a program"}.{d.summary.started_by_why && ` ${plain(d.summary.started_by_why)}`}</p>}
              <p className="quiet">{d.summary.outcome_reason} {d.summary.written_by === "ai" ? "Written by AI review." : d.ai === "waiting" ? "The AI review has not run yet." : "Written without AI."}</p>
              <p className="row small">{ran(d).map(([name, state]) => <span key={name} className={`chip ${state === "ran" ? "ok" : ""}`}>{name}: {state}</span>)}</p>
            </Panel>
            <Run d={d} />
            <div className="kpis">
              <Kpi value={num(d.credits)} label="Credits" />
              <Kpi value={took(d.summary.duration_ms)} label="Agent time" sub={plural(d.turns, "turn")} />
              {d.run.kind === "person" ? <Kpi value={d.corrections} label="Corrections by you" /> : <Kpi value={d.corrections} label="Corrections by a person" />}
              <Kpi value={d.failed_calls} label="Failed tool calls" sub={`of ${d.tool_calls}`} />
            </div>
            <Findings d={d} />
            {(d.summary.turn_notes?.length ?? 0) > 0 && <Panel title="Turn by turn" aside={<span className="chip agent" title="Written by the AI that reads the session turn by turn, so it can be wrong">AI review · Tier 1</span>}>
              {d.summary.turn_notes!.slice(0, 3).map((n) => <Note key={n.turn} n={n} />)}
              {d.summary.turn_notes!.length > 3 && <details className="fold"><summary>Show {plural(d.summary.turn_notes!.length - 3, "more turn")}</summary>{d.summary.turn_notes!.slice(3).map((n) => <Note key={n.turn} n={n} />)}</details>}
            </Panel>}
            <div className="grid-2">
              <Panel title="Files changed">
                {d.summary.files_changed.length ? <ul className="files">{d.summary.files_changed.map((f) => <li key={f}><code>{f}</code></li>)}</ul> : <p className="quiet">None.</p>}
              </Panel>
              <Panel title="Guidance the agent had">
                {d.guidance === null ? <p className="quiet">Unknown for this session.</p> : d.guidance.length === 0 ? <p className="quiet">None.</p> :
                  <ul className="files">{d.guidance.map((g) => <li key={g.path}><code>{g.path}</code> <span className="quiet">{g.loaded ? "loaded" : "not loaded"}{g.loads && LOADS[g.loads] && `, loads ${LOADS[g.loads]}`}</span>
                    {g.why && <div className="small error">{g.why}</div>}</li>)}</ul>}
              </Panel>
              <Panel title="Loaded by description">
                {!d.timeline ? <p className="quiet">Unknown for this session.</p> : d.timeline.skills.length === 0 ? <p className="quiet">No skills, and no steering with a description.</p> :
                  <ul className="files">{d.timeline.skills.map((s) => <li key={s.name}><code>{s.name}</code> <span className="quiet">{SKILL[s.state]}</span>{s.step !== null && <> <EventLink step={s.step} /></>}
                    {s.why && <div className="small error">{s.why}</div>}
                    {s.missing.length > 0 && <div className="quiet small">Not done: {s.missing.join("; ")}</div>}</li>)}</ul>}
              </Panel>
              <Panel title="Connected tools (MCP)">
                {d.tools.length === 0 ? <p className="quiet">None.</p> :
                  <ul className="files">{d.tools.map((t) => <li key={t.name}><code>{t.name}</code> <span className="quiet">{t.calls ? plural(t.calls, "call") : "available, not used"}</span>{t.failed > 0 && <> <span className="chip bad">{t.failed} failed</span></>}</li>)}</ul>}
              </Panel>
            </div>
            <Timeline d={d} />
            <div className="row">
              <Danger label="Delete this session" sure="This removes the session and its results from the server for good." onYes={() => del.mutate()} busy={del.isPending} />
              {d.timeline && <span className="quiet">The full text is deleted by itself on {day(d.text_expires)}.</span>}
            </div>
            <Problem error={del.error} />
          </>
        )}
      </Gate>
    </main>
  );
}
