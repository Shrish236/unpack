import { memo, useMemo, useState } from "react";
import { api, type Event, type FoundBy, type Finding, type SessionDetail } from "../api";
import { Danger, day, Gate, go, Head, Kpi, Link, num, OutcomeChip, Panel, plural, Problem, took, useApi, useChange, when } from "../ui";

export const CAUSE: Record<string, string> = {
  agent_mistake: "The agent made a mistake", guidance_not_loaded: "The rule was not loaded", guidance_not_followed: "The rule was loaded but not followed",
  guidance_unclear: "The rule is unclear", user_asked: "The person asked for it", user_changed_mind: "The person changed their mind",
  environment: "Something in the environment", unknown: "Not clear", none: "No clear cause", not_reviewed: "Not reviewed by AI yet",
};
export const cause = (c: string) => CAUSE[c] ?? c.replace(/_/g, " ").replace(/^./, (x) => x.toUpperCase());
const VERDICT: Record<string, string> = { real_problem: "Real problem", justified: "Had a good reason", not_enough_evidence: "Not clear", not_reviewed: "" };

export function cost(c: { credits: number | null; basis: string }) {
  if (c.credits === null) return null;
  return `${{ exact: "", estimate: "about ", upper_limit: "at most " }[c.basis] ?? ""}${num(c.credits)} credits`;
}

/** Which parts of the analysis ran for a session. */
const ran = (d: SessionDetail): [string, string][] => {
  const ai = { done: "ran", waiting: "waiting", off: "off" }[d.ai] ?? "not yet";
  return [["Fixed checks", "ran"], ["Tier 1, AI review", ai], ["Tier 2, AI summary", d.summary.written_by === "ai" ? "ran" : ai === "ran" ? "no usable answer" : ai]];
};

/** AI review refers to events as E12. */
export const plain = (s: string) => s.replace(/\bE(\d+)\b/g, "event $1");

const SOURCE: Record<FoundBy, [string, string, string]> = {
  check: ["Fixed check", "", "Found by a fixed rule in the session log, without AI"],
  tier1: ["AI review · Tier 1", "agent", "Found by the AI that reviews single problems and claims, so it can be wrong"],
  tier2: ["AI summary · Tier 2", "human", "Found by the AI that reads the whole session, so it can be wrong"],
};
/** What found a problem. */
export const FoundByChip = ({ by }: { by: FoundBy }) => <span className={`chip ${SOURCE[by][1]}`} title={SOURCE[by][2]}>{SOURCE[by][0]}</span>;

function FindingCard({ f, sid }: { f: Finding; sid: string }) {
  const mark = useChange((wrong: boolean) => api(`/api/sessions/${sid}/findings/${f.id}`, "PATCH", { wrong }));
  return (
    <li className={`finding ${f.counts ? "" : "faded"}`}>
      <div className="row">
        <b>{f.title}</b>
        <FoundByChip by={f.found_by} />
        {f.experimental && <span className="chip sim" title="This check has not been proven on enough examples yet">Experimental</span>}
        {f.judged_by && VERDICT[f.verdict] && <span className={`chip ${f.verdict === "real_problem" ? "warn" : ""}`} title="The AI review (Tier 1) judged this problem">Tier 1: {VERDICT[f.verdict]}</span>}
      </div>
      {f.detail && <p>{plain(f.detail)}</p>}
      {f.verdict_reason && f.verdict_reason !== f.detail && <p className="quiet">Tier 1 review: {plain(f.verdict_reason)}</p>}
      <div className="row small">
        {f.steps.slice(0, 8).map((s) => <a key={s} href={`#step-${s}`} onClick={() => reveal(s)}>Event {s}</a>)}
        {f.steps.length > 8 && <span className="quiet">and {f.steps.length - 8} more</span>}
        {cost(f.cost) && <span className="quiet">Cost: {cost(f.cost)}</span>}
        <button className="link" disabled={mark.isPending} onClick={() => mark.mutate(!f.marked_wrong)}>{f.marked_wrong ? "Marked wrong. Undo" : "This is wrong"}</button>
      </div>
      <Problem error={mark.error} />
    </li>
  );
}

function reveal(step: number) {
  document.getElementById(`step-${step}`)?.querySelectorAll("details").forEach((d) => (d.open = true));
}

const WHAT: Record<string, string> = {
  user: "Person", say: "Agent", thinking: "Thinking", shell: "Command", read: "Read", edit: "Edit", search: "Search", tool: "Tool", skill: "Skill", note: "Note",
};
const LOADS: Record<string, string> = { always: "every time", on_match: "for matching files", on_description: "by its description", on_request: "only when named" };
const SKILL = { never_loads: "can never load", not_loaded: "not loaded", loaded_late: "loaded after work had begun", partly_followed: "loaded, partly followed", fully_followed: "loaded and followed", loaded: "loaded" };
const NOTE: Record<string, string> = { guidance_loaded: "Guidance loaded", prompt: "", compaction: "The conversation was shortened to save space", rollback: "The person went back to an earlier point", steer: "Said while the agent worked" };

const Row = memo(function Row({ e, bad }: { e: Event; bad: boolean }) {
  const long = e.output || e.changes.length > 0;
  return (
    <li id={`step-${e.step}`} className={`event ${e.kind === "user" ? "person" : ""} ${bad ? "flag" : ""}`}>
      <span className="no">{e.step}</span>
      <div>
        <div className="row small">
          <b>{WHAT[e.kind] ?? (e.name || e.kind)}</b>
          {e.name && WHAT[e.kind] && <span className="quiet">{e.name}</span>}
          {NOTE[e.note] !== "" && e.note && <span className="quiet">{NOTE[e.note] ?? e.note.replace(/_/g, " ")}</span>}
          {e.test && <span className="chip">Test</span>}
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
  if (!d.timeline) return <Panel title="Timeline"><p className="quiet">{d.capture_mode === "metadata" ? "This repository sends no text, so there is no timeline." : "The full text of this session has expired. Its results stay."}</p></Panel>;
  const events = only ? d.timeline.events.filter((e) => flagged.has(e.step) || e.kind === "user") : d.timeline.events;
  const turns = new Map(d.timeline.turns.map((t) => [t.turn, t]));
  let last = 0;
  return (
    <Panel title="Timeline" aside={<label className="check"><input type="checkbox" checked={only} onChange={(e) => set(e.target.checked)} /> Only problems and messages</label>}>
      <ol className="events">
        {events.map((e) => {
          const t = turns.get(e.turn);
          const head = e.turn !== last && e.turn > 0;
          last = e.turn;
          return [
            head && <li key={`t${e.turn}-${e.step}`} className="turn">Turn {e.turn}{t && <span> {t.copied ? "copied from an earlier session" : <>{num(t.credits, 3)} credits · {took(t.duration_ms)}{t.context_pct !== null && ` · ${num(t.context_pct, 0)}% of the context used`}</>}</span>}</li>,
            <Row key={e.step} e={e} bad={flagged.has(e.step)} />,
          ];
        })}
      </ol>
    </Panel>
  );
}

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
              <p className="quiet">{d.summary.outcome_reason} {d.summary.written_by === "ai" ? "Written by AI review." : d.ai === "waiting" ? "The AI review has not run yet." : "Written without AI."}</p>
              <p className="row small">{ran(d).map(([name, state]) => <span key={name} className={`chip ${state === "ran" ? "ok" : ""}`}>{name}: {state}</span>)}</p>
            </Panel>
            <div className="kpis">
              <Kpi value={num(d.credits)} label="Credits" />
              <Kpi value={took(d.summary.duration_ms)} label="Agent time" sub={plural(d.turns, "turn")} />
              <Kpi value={d.corrections} label="Corrections by you" />
              <Kpi value={d.failed_calls} label="Failed tool calls" sub={`of ${d.tool_calls}`} />
            </div>
            <Panel title="What went wrong">
              {d.findings.length === 0 ? <p className="quiet">The checks found nothing. {d.guidance === null && "The rules of that time are unknown, so rules were not checked."}</p>
                : <ul className="list">{[...d.findings].sort((a, b) => +b.counts - +a.counts).map((f) => <FindingCard key={f.id} f={f} sid={id} />)}</ul>}
              {d.summary.check_ideas.length > 0 && <><h3>Worth checking yourself</h3><ul className="bullets">{d.summary.check_ideas.map((c) => <li key={c}>{c}</li>)}</ul></>}
            </Panel>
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
                  <ul className="files">{d.timeline.skills.map((s) => <li key={s.name}><code>{s.name}</code> <span className="quiet">{SKILL[s.state]}</span>{s.step !== null && <> <a href={`#step-${s.step}`}>Event {s.step}</a></>}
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
