import { memo, useEffect, useMemo, useState } from "react";
import type { Event, SessionDetail } from "../api";
import { bringIntoView, num, Panel, placeInAddress, PlaceLink, plural, took } from "../ui";
import { plain, problemsOf } from "./Findings";

const WHAT: Record<string, string> = {
  user: "Person", say: "Agent", thinking: "Thinking", shell: "Command", read: "Read", edit: "Edit", search: "Search", tool: "Tool", skill: "Skill", note: "Note",
};
const NOTE: Record<string, string> = { guidance_loaded: "Guidance loaded", prompt: "", compaction: "The conversation was shortened to save space", rollback: "The person went back to an earlier point", workflow_news: "News from the workflow", steer: "Said while the agent worked", subagent_started: "Subagent started", subagent_finished: "Subagent finished" };

export const Row = memo(function Row({ e, bad = false, at = false, inside }: { e: Event; bad?: boolean; at?: boolean; inside?: boolean }) {
  const long = e.output || e.changes.length > 0;
  return (
    <li id={inside ? undefined : `step-${e.step}`} className={`event ${e.kind === "user" && !e.by_program ? "person" : ""} ${bad ? "flag" : ""} ${at ? "at" : ""}`} aria-current={at || undefined}>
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

export interface Turn {
  turn: number; asked: string; did: string; open: string; trouble: string; read: boolean; events: Event[]; problems: number[]; copied: boolean;
  credits: number | null; ms: number | null; context: number | null; model: string;
}

const short = (s: string, most: number) => (s.length > most ? `${s.slice(0, most).trimEnd()}…` : s);
/** Tier 1 writes a note as "Asked: … Did: … Open: …". */
const NOTED = /^Asked:\s*([\s\S]*?)\s*Did:\s*([\s\S]*?)(?:\s*Open:\s*([\s\S]*))?$/;

/** Every turn with what is known about it: from the note of the AI review, or else from what was said. */
export function turnsOf(d: SessionDetail): Turn[] {
  const events = new Map<number, Event[]>();
  for (const e of d.timeline?.events ?? []) events.set(e.turn, events.get(e.turn) ?? []).get(e.turn)!.push(e);
  const notes = new Map(d.summary.turn_notes?.map((n) => [n.turn, n]));
  const facts = new Map(d.timeline?.turns.map((t) => [t.turn, t]));
  const turnOf = new Map(d.timeline?.events.map((e) => [e.step, e.turn]));
  const problems = new Map<number, number[]>();
  problemsOf(d).forEach((all, i) => {
    for (const t of new Set(all.flatMap((f) => (f.steps.length && turnOf.size ? f.steps.map((s) => turnOf.get(s) ?? f.turn) : [f.turn])))) if (t !== null) problems.set(t, [...(problems.get(t) ?? []), i + 1]);
  });
  return [...new Set([...events.keys(), ...notes.keys()])].filter((t) => t > 0).sort((a, b) => a - b).map((turn) => {
    const its = events.get(turn) ?? [], note = notes.get(turn), t = facts.get(turn), m = NOTED.exec(note?.note ?? "");
    const said = its.filter((e) => e.kind === "say" && e.text).pop()?.text ?? "";
    return {
      turn, events: its, problems: problems.get(turn) ?? [], trouble: note?.trouble ?? "", copied: !!t?.copied, read: !!m,
      asked: m?.[1] || short(its.find((e) => e.kind === "user" && e.text)?.text ?? "", 300), did: m ? m[2] : short(said, 400) || note?.note || "", open: m?.[3] ?? "",
      credits: t?.credits ?? null, ms: t?.duration_ms ?? null, context: t?.context_pct ?? null, model: t?.model ?? "",
    };
  });
}

/** Each model of the session with its turns and credits, in the order of their first turn. */
export function modelsOf(turns: Turn[]) {
  const by = new Map<string, Turn[]>();
  for (const t of turns) if (t.model && !t.copied) by.set(t.model, [...(by.get(t.model) ?? []), t]);
  return [...by].map(([name, its]) => {
    const known = its.filter((t) => t.credits !== null);
    return { name, turns: ranges(its.map((t) => t.turn)), many: its.length > 1, credits: known.length ? known.reduce((n, t) => n + t.credits!, 0) : null };
  });
}

/** 1, 2, 3, 7 as "1–3, 7". */
function ranges(n: number[]) {
  const out: number[][] = [];
  for (const x of n) if (out.length && out[out.length - 1][1] === x - 1) out[out.length - 1][1] = x; else out.push([x, x]);
  return out.map(([a, b]) => (a === b ? `${a}` : `${a}–${b}`)).join(", ");
}

const start = (s: string) => plain(s).replace(/^[a-z](?=[a-z]* )/, (c) => c.toUpperCase());
const state = (t: Turn) => (t.problems.length ? "bad" : t.trouble || t.open ? "warn" : "");

/** The whole session as a row of turns. */
export function Strip({ turns }: { turns: Turn[] }) {
  const bad = turns.filter((t) => state(t) === "bad").length, warn = turns.filter((t) => state(t) === "warn").length;
  if (turns.length < 2) return null;
  return (
    <div>
      <div className="strip">
        {turns.map((t) => <PlaceLink key={t.turn} to={`turn-${t.turn}`} className={`strip-turn ${state(t)}`} title={`Turn ${t.turn}: ${short(plain(t.asked), 120)}`}
          aria-label={`Turn ${t.turn}${state(t) === "bad" ? ", with a problem" : state(t) === "warn" ? ", with some trouble" : ""}`}>{t.turn}</PlaceLink>)}
      </div>
      <p className="quiet strip-key">{plural(turns.length, "turn")}{bad > 0 && <> · <i className="key bad" /> {bad} with a problem</>}{warn > 0 && <> · <i className="key warn" /> {warn} with some trouble or something left open</>}. Click one to read it.</p>
    </div>
  );
}

export function Turns({ d, turns }: { d: SessionDetail; turns: Turn[] }) {
  const flagged = useMemo(() => new Set(d.findings.filter((f) => f.counts).flatMap((f) => f.steps)), [d.findings]);
  const problems = useMemo(() => problemsOf(d), [d]);
  const mixed = modelsOf(turns).length > 1;
  const switched = new Set(turns.filter((t, i) => i > 0 && t.model && turns[i - 1].model && t.model !== turns[i - 1].model).map((t) => t.turn));
  const early = d.timeline?.events.filter((e) => e.turn <= 0) ?? [];
  const [only, setOnly] = useState(false);
  const [open, setOpen] = useState(() => new Set(turns.length === 1 ? [turns[0].turn] : []));
  const [at, setAt] = useState({ step: 0, turn: 0 });  // a new object each time, so that a second click scrolls again
  useEffect(() => {
    const f = () => {
      const to = placeInAddress();
      const turn = to.turn || (to.step ? d.timeline?.events.find((e) => e.step === to.step)?.turn : undefined);
      setAt(to);
      if (turn === undefined) return;
      setOnly(false);
      if (to.step) setOpen((was) => new Set(was).add(turn));
    };
    f();
    addEventListener("show-place", f);
    addEventListener("popstate", f);
    return () => { removeEventListener("show-place", f); removeEventListener("popstate", f); };
  }, [d.timeline]);
  useEffect(() => {
    const el = at.step || at.turn ? document.getElementById(at.step ? `step-${at.step}` : `turn-${at.turn}`) : null;
    if (!el) return;
    if (at.step) el.querySelectorAll("details").forEach((x) => (x.open = true));
    return bringIntoView(el);
  }, [at]);
  const toggle = (turn: number) => setOpen((was) => { const now = new Set(was); if (!now.delete(turn)) now.add(turn); return now; });
  const events = (list: Event[]) => <ol className="events">{list.map((e) => <Row key={e.step} e={e} bad={flagged.has(e.step)} at={e.step === at.step} />)}</ol>;
  const some = turns.filter(state), shown = only ? some : turns;
  const all = shown.length > 0 && shown.every((t) => open.has(t.turn));
  return (
    <Panel title="What happened, turn by turn" aside={turns.length > 1 && <div className="row small">
      {some.length > 0 && some.length < turns.length && <label className="check"><input type="checkbox" checked={only} onChange={(e) => setOnly(e.target.checked)} /> Only turns with trouble</label>}
      {d.timeline && <button className="link" onClick={() => setOpen(new Set(all ? [] : shown.map((t) => t.turn)))}>{all ? "Close all" : "Open all"}</button>}
    </div>}>
      {!d.timeline && <p className="quiet">{d.capture_mode === "metadata" ? "This repository sends no text, so the events can't be shown." : "The full text of this session has expired. Its results stay."}</p>}
      {early.length > 0 && <details className="fold" open={open.has(0)} onToggle={(e) => { if (e.currentTarget.open !== open.has(0)) toggle(0); }}><summary>Before the first turn ({plural(early.length, "event")})</summary>{open.has(0) && events(early)}</details>}
      <ol className="list">
        {shown.map((t) => (
          <li key={t.turn} id={`turn-${t.turn}`} className={`turn-row ${state(t)} ${t.turn === at.turn ? "at" : ""}`}>
            <div className="row">
              <h3>Turn {t.turn}</h3>
              {t.problems.map((n) => <span key={n} className="chip bad" title={problems[n - 1][0].title}>Problem {n}</span>)}
              {switched.has(t.turn) && <span className="chip">Switched to {t.model}</span>}
              <span className="quiet">{t.copied ? "copied from an earlier session" : [mixed && !switched.has(t.turn) && t.model, t.credits !== null && `${num(t.credits, 3)} credits`, t.ms !== null && took(t.ms), t.context !== null && `${num(t.context, 0)}% of the context used`].filter(Boolean).join(" · ")}</span>
            </div>
            <dl className="facts">
              {t.asked && <><dt>{t.events.some((e) => e.kind === "user" && e.by_program) ? "Instruction" : "Asked"}</dt><dd>{start(t.asked)}</dd></>}
              {t.did && <><dt>{t.read || !t.events.length ? "Done" : "Answer"}</dt><dd>{start(t.did)}</dd></>}
              {t.open && <><dt>Left open</dt><dd>{start(t.open)}</dd></>}
              {t.trouble && <><dt>Trouble</dt><dd>{start(t.trouble)}</dd></>}
            </dl>
            {t.events.length > 0 && <button className="link" aria-expanded={open.has(t.turn)} onClick={() => toggle(t.turn)}>{open.has(t.turn) ? "Hide" : "Show"} {plural(t.events.length, "event")}</button>}
            {open.has(t.turn) && events(t.events)}
          </li>
        ))}
      </ol>
      {turns.some((t) => t.read) && <p className="quiet">The notes on the turns were written by the AI review (Tier 1), so they can be wrong. The events are the log itself.</p>}
    </Panel>
  );
}
