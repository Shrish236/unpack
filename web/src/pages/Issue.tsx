import { useState } from "react";
import { api, ApiError, type Effect, type Fix, type IssueDetail, type Pull, type Side, type Underneath } from "../api";
import { Copy, Gate, Head, Link, num, Panel, pct, plural, Problem, useApi, useChange, when } from "../ui";
import { cost, FoundByChip, plain } from "./Findings";
import { cause } from "./Session";

const RESULT: Record<Effect["result"], [string, string]> = {
  fixed: ["Fixed", "ok"], improved: ["It helped", "ok"], got_worse: ["It got worse", "bad"], still_happens: ["Still happens", "warn"], not_enough_data: ["Not enough data yet", ""],
};
const MEASURES: [keyof Side, string][] = [
  ["credits_per_completed", "Credits per completed task"], ["turns", "Turns per session"], ["corrections", "Corrections per session"], ["failed_calls", "Failed calls per session"],
];

function EffectView({ e, needed }: { e: Effect; needed: number }) {
  const share = (s: Side) => (s.sessions ? `${s.with_problem} of ${s.sessions} (${pct(s.with_problem, s.sessions)})` : "no sessions");
  return (
    <div>
      <p className="row"><span className={`chip ${RESULT[e.result][1]}`}>{RESULT[e.result][0]}</span>
        {e.result === "not_enough_data" && <span className="quiet">This needs {needed} sessions with the changed file, and {needed} before it.</span>}</p>
      <div className="scroll"><table className="table">
        <thead><tr><th></th><th>Before</th><th>After</th></tr></thead>
        <tbody>
          <tr><td>Sessions with this problem</td><td>{share(e.before)}</td><td>{share(e.after)}</td></tr>
          <tr><td>Tasks completed</td>{[e.before, e.after].map((s, i) => <td key={i}>{s.sessions ? `${s.completed} of ${s.sessions}` : "–"}</td>)}</tr>
          {MEASURES.map(([k, label]) => <tr key={k}><td>{label}</td>{[e.before, e.after].map((s, i) => <td key={i}>{s.sessions ? num(s[k] as number | null) : "–"}</td>)}</tr>)}
        </tbody>
      </table></div>
      <ul className="bullets quiet">
        {e.notes.map((n) => <li key={n}>{n}</li>)}
        {e.left_out.version_unknown > 0 && <li>{plural(e.left_out.version_unknown, "session")} left out, because the version of the file is unknown.</li>}
        {e.left_out.newer_version > 0 && <li>{plural(e.left_out.newer_version, "session")} left out, because the file was changed again.</li>}
      </ul>
    </div>
  );
}

const Diff = ({ text }: { text: string }) => (
  <pre className="diff">{text.split("\n").map((l, i) => <span key={i} className={/^(---|\+\+\+) /.test(l) && i < 2 ? "quiet" : l.startsWith("+") ? "plus" : l.startsWith("-") ? "minus" : ""}>{l + "\n"}</span>)}</pre>
);

function FixView({ d, fix }: { d: IssueDetail; fix: Fix }) {
  const [text, setText] = useState<string | null>(null);
  const pull = useChange<void>(() => api<Pull>(`/api/issues/${d.id}/pull`, "POST", { fix: fix.id, text }));
  const again = useChange<void>(() => api(`/api/issues/${d.id}/fix`, "POST"));
  const open = d.pulls.find((p) => p.state !== "closed");
  const err = pull.error instanceof ApiError ? pull.error : null;
  if (fix.kind === "none") return <><p>{fix.why || "A change to the rules would not help here."}</p>{d.ai && <button className="btn sm" disabled={again.isPending} onClick={() => again.mutate()}>Ask again</button>}</>;
  return (
    <>
      <p className="row"><span className={`chip ${fix.by_ai ? "agent" : ""}`}>{fix.by_ai ? "AI fix · Tier 3" : "Fixed rule, no AI"}</span></p>
      <p>{fix.why}</p>
      {fix.outdated ? <p className="error">The file has changed since this was written.</p> : fix.diff && <Diff text={fix.diff} />}
      {!fix.outdated && fix.editable && !open && (text === null ? <button className="link" onClick={() => setText(fix.text)}>Change the wording</button> :
        <label className="wide">New text<textarea rows={5} maxLength={2000} value={text} onChange={(e) => setText(e.target.value)} /></label>)}
      <div className="row">
        {!fix.outdated && !open && !d.github_app && d.on_github && d.can_connect && <a className="btn primary" href={`/setup?next=${encodeURIComponent(`/issues/${d.id}`)}`}>Connect GitHub to open a pull request</a>}
        {!fix.outdated && !open && d.github_app && d.on_github && <button className="btn primary" disabled={pull.isPending || text?.trim() === ""} onClick={() => pull.mutate()}>{pull.isPending ? "Opening…" : "Open a pull request"}</button>}
        {(fix.outdated || err?.code === "file_changed") && d.ai && <button className="btn" disabled={again.isPending} onClick={() => again.mutate()}>Get a new suggestion</button>}
        <span className="quiet">{!d.on_github ? "This repository is not on GitHub, so copy the text into the file." : d.github_app ? "You review and merge it on GitHub; Unpack never merges." : d.can_connect ? "Or copy the text into the file yourself." : "This server can't open pull requests, so copy the text into the file."}</span>
      </div>
      {!(d.github_app && d.on_github) && !fix.outdated && <Copy text={fix.key ? `${fix.key}: ${fix.key === "fileMatchPattern" ? fix.text : JSON.stringify(text ?? fix.text)}` : text ?? fix.text} />}
      <Problem error={pull.error ?? again.error} />
      {err?.details?.link && <p><a className="btn sm primary" href={err.details.link}>{err.details.label}</a></p>}
      {again.isSuccess && fix.outdated && <p className="quiet" role="status">Asked. This takes about a minute.</p>}
    </>
  );
}

const Cases = ({ list }: { list: Underneath["once"] }) => (
  <ul className="bullets">{list.map((c, i) => <li key={i}>{c.what || "No description"} {c.session && <Link className="link" href={`/sessions/${c.session}`}>Open your session</Link>}</li>)}</ul>
);

/** The problem has one name, its cases have different causes: which of them come back, and which happened once. */
function Under({ u, total }: { u: Underneath; total: number }) {
  const parts: [string, number, string][] = [["Repeated", u.repeated, "repeated"], ["Happened once", u.once.length, "once"], ["Unclear", u.unclear, "unclear"]];
  const some = parts.filter(([, n]) => n > 0);
  return (
    <>
      <div className="shares" aria-hidden="true">{some.map(([label, n, kind]) => <span key={label} className={kind} style={{ flexGrow: n }} />)}</div>
      <ul className="figures">{some.map(([label, n, kind]) => <li key={label}><i className={`dot ${kind}`} aria-hidden="true" /><b>{pct(n, u.read)}</b> {label.toLowerCase()} ({n} of {u.read})</li>)}</ul>
      {u.groups.length === 0 ? <p>{u.once.length ? "Nothing in common was found: each of these cases had a cause of its own, so one change would hardly prevent them all." : "The evidence doesn't tell what caused these cases."}</p> :
        <ol className="list">{u.groups.map((g) => (
          <li key={g.title} className="finding">
            <div className="row"><b>{g.title}</b><span className="chip warn">{g.sessions} of {u.read} ({pct(g.sessions, u.read)})</span></div>
            <p>{g.why}</p>
            {g.do && <p><b>What would help:</b> {g.do}</p>}
            <details><summary>Show its {g.sessions} cases</summary><Cases list={g.cases} /></details>
          </li>))}</ol>}
      {u.once.length > 0 && <details className="fold"><summary>Happened once ({u.once.length})</summary><Cases list={u.once} /></details>}
      <p className="quiet">Sorted by AI (Tier 3), so it can be wrong. {u.read < total && `It has read ${u.read} of the ${total} cases. `}<Link className="link" href="/how-it-works">How Unpack works</Link></p>
    </>
  );
}

export function Issue({ id }: { id: string }) {
  const q = useApi<IssueDetail>(`/api/issues/${id}`, 15_000);
  const status = useChange((s: string) => api(`/api/issues/${id}`, "PATCH", { status: s }));
  const ask = useChange<void>(() => api(`/api/issues/${id}/fix`, "POST"));
  const [all, setAll] = useState(false);
  return (
    <main className="wrap page">
      <Gate q={q}>
        {(d) => (
          <>
            <Head title={d.title} crumbs={<><Link href="/repos">Repositories</Link><b>/</b><Link href={`/repos/${d.repo.id}`}>{d.repo.name}</Link></>}
              aside={<div className="row">
                {d.status === "ignored" || d.status === "wrong" ? <button className="btn sm" onClick={() => status.mutate("open")}>Open it again</button> : <>
                  <button className="btn sm" onClick={() => status.mutate("ignored")}>Ignore</button>
                  <button className="btn sm" onClick={() => status.mutate("wrong")}>Not a problem</button></>}
              </div>}>
              Seen in {plural(d.sessions, "session")} by {plural(d.people, "person", "people")}. {d.credits === null ? "Its cost is unknown." : `It cost at most ${num(d.credits)} credits.`}
              {d.status === "ignored" && " Ignored; it comes back if it keeps happening."}{d.status === "wrong" && " Marked as not a problem."}
            </Head>
            <Problem error={status.error} />
            {d.pulls.map((p) => (
              <Panel key={p.id} title={p.state === "merged" ? "Did the fix help?" : "Pull request"} aside={<a className="btn sm" href={p.url} rel="noreferrer">{p.state === "open" ? "Review" : "See"} on GitHub</a>}>
                {p.effect ? <EffectView needed={d.needed} e={p.effect} /> : <p className="quiet">{p.state === "open" ? "Waiting for you to review and merge it." : p.state === "closed" ? "Closed without merging." : "Being opened."}</p>}
              </Panel>
            ))}
            {(d.compares || d.under) && <Panel title="What lies underneath">
              {d.under ? <Under u={d.under} total={d.sessions} /> : <p className="quiet">{d.ai ? "The cases have not been compared yet. “Analyse again” on the page of the repository does it now." : "This server has no AI, so it can't compare the cases."}</p>}
            </Panel>}
            <Panel title="Suggested fix">
              {d.fix ? <FixView key={d.fix.id} d={d} fix={d.fix} /> : <div className="row">
                <p className="quiet">{ask.isSuccess ? "Asked. This takes about a minute." : d.ai ? "There is no suggestion yet." : d.can_connect ? "To write a fix, Unpack asks Kiro or Claude Code on this computer, but found neither. Install one and sign in to it." : "This server has no AI, so it writes no suggestions."}</p>
                {d.ai && !ask.isSuccess && <button className="btn sm" disabled={ask.isPending} onClick={() => ask.mutate()}>Suggest a fix</button>}
              </div>}
              <Problem error={ask.error} />
            </Panel>
            <Panel title="Why it happens">
              <ul className="bullets">{d.causes.map((c) => <li key={c.cause}>{cause(c.cause)}: {plural(c.sessions, "session")}</li>)}</ul>
            </Panel>
            <Panel title="Evidence">
              <ul className="list">
                {d.evidence.slice(0, all ? undefined : 3).map((e, i) => (
                  <li key={i} className="finding">
                    <div className="row"><b>{e.title}</b><FoundByChip by={e.found_by} /></div>
                    {e.detail && <p>{plain(e.detail)}</p>}
                    {e.review && e.review !== e.detail && <p className="quiet">Tier 1 review: {plain(e.review)}</p>}
                    <div className="row small quiet">{when(e.at)} · {e.model || "unknown model"}{e.agent && ` · agent ${e.agent}`}{e.worked_in && ` · worked in ${e.worked_in}`}{cost(e) && ` · ${cost(e)}`} {e.session ? <Link href={`/sessions/${e.session}`}>Open your session</Link> : "· a team member's session"}</div>
                  </li>
                ))}
              </ul>
              {d.evidence.length > 3 && <button className="link" onClick={() => setAll(!all)}>{all ? "Show less" : `Show all ${d.evidence.length}`}</button>}
            </Panel>
          </>
        )}
      </Gate>
    </main>
  );
}
