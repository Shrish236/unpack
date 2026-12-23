import { useState } from "react";
import { api } from "../api";
import type { Figures, IssueRow, Me, RepoDetail, RepoRow } from "../api";
import { day, Gate, Head, Kpi, Link, num, Panel, pct, plural, useApi, useChange, when } from "../ui";
import { FoundByChip } from "./Findings";
import { Install } from "./Sessions";

export function Repos({ me }: { me: Me }) {
  const q = useApi<RepoRow[]>("/api/repos");
  return (
    <main className="wrap page">
      <Head title="Repositories">What keeps going wrong, across every session in a repository.</Head>
      <Gate q={q}>
        {(rows) => rows.length === 0 ? <Install me={me} /> : (
          <Panel>
            <ul className="list">
              {rows.map((r) => (
                <li key={r.id}>
                  <Link href={`/repos/${r.id}`} className="item">
                    <span className="item-main"><b>{r.name}</b><small>{r.team.personal ? "Only you" : r.team.name} · last session {when(r.last_session)}</small></span>
                    <span className="item-side">
                      {r.issues > 0 && <span className="chip warn">{plural(r.issues, "repeated problem")}</span>}
                      <span className="figure">{plural(r.sessions_30d, "session")} in 30 days</span>
                    </span>
                  </Link>
                </li>
              ))}
            </ul>
          </Panel>
        )}
      </Gate>
    </main>
  );
}

/** One bar per week: credits per completed task. A week without enough data has no bar. */
function Trend({ weeks, need }: { weeks: (Figures & { week: string })[]; need: number }) {
  const [at, set] = useState<number | null>(null);
  const top = Math.max(...weeks.map((w) => w.credits_per_completed ?? 0));
  if (!top) return <p className="quiet">Not enough data yet. A week needs {need} sessions with a known outcome and cost.</p>;
  const w = at === null ? null : weeks[at];
  return (
    <>
      <div className="trend" role="img" aria-label="Credits per completed task by week; the table below has the same figures">
        <span className="trend-top">{num(top)}</span>
        {weeks.map((x, i) => (
          <div key={x.week} className="trend-col" tabIndex={0} onMouseEnter={() => set(i)} onMouseLeave={() => set(null)} onFocus={() => set(i)} onBlur={() => set(null)}>
            {x.credits_per_completed === null ? <span className="trend-none">–</span> : <span className="trend-bar" style={{ height: `${Math.max(2, (100 * x.credits_per_completed) / top)}%` }} />}
          </div>
        ))}
      </div>
      <div className="trend-x"><span>{day(weeks[0].week)}</span>{weeks.length > 1 && <span>{day(weeks[weeks.length - 1].week)}</span>}</div>
      <p className="quiet" aria-live="polite">
        {w ? `Week of ${day(w.week)}: ${w.credits_per_completed === null ? "not enough data" : `${num(w.credits_per_completed)} credits per completed task`}, ${w.completed} completed, ${w.not_done} not done, ${w.outcome_unknown} unknown.` : "Point at a week for its figures."}
      </p>
      <details>
        <summary>Show as a table</summary>
        <div className="scroll"><table className="table">
          <thead><tr><th>Week of</th><th>Per completed task</th><th>Completed</th><th>Not done</th><th>Unknown</th><th>Credits</th></tr></thead>
          <tbody>{weeks.map((x) => <tr key={x.week}><td>{day(x.week)}</td><td>{x.credits_per_completed === null ? "not enough data" : num(x.credits_per_completed)}</td><td>{x.completed}</td><td>{x.not_done}</td><td>{x.outcome_unknown}</td><td>{num(x.credits)}</td></tr>)}</tbody>
        </table></div>
      </details>
    </>
  );
}

const STATUS: Record<IssueRow["status"], string> = { open: "", fixed: "Fix merged", ignored: "Ignored", wrong: "Not a problem", gone: "No longer seen" };

export function Repo({ id }: { id: string }) {
  const q = useApi<RepoDetail>(`/api/repos/${id}`, (x) => (x.state.data?.analysing ? 3_000 : 60_000));
  const again = useChange<void>(() => api(`/api/repos/${id}/analyse`, "POST"));
  const [all, setAll] = useState(false);
  return (
    <main className="wrap page">
      <Gate q={q}>
        {(d) => {
          const f = d.last_30_days;
          const shown = d.issues.filter((i) => all || i.status === "open" || i.status === "fixed");
          return (
            <>
              <Head title={d.name} crumbs={<Link href="/repos">Repositories</Link>} aside={
                <button className="btn" disabled={d.analysing || again.isPending} onClick={() => again.mutate()}
                  title={`Runs the checks again on every stored session, then redoes the problems${d.ai ? ` and asks ${d.ai} for new fixes` : ""}.`}>{d.analysing ? "Analysing…" : "Analyse again"}</button>
              }>{d.team.personal ? "Only you can see this." : `Everyone in ${d.team.name} sees this: counts and short evidence, without names or full sessions.`}</Head>
              {again.error && <p className="error" role="alert">{again.error.message}</p>}
              <div className="kpis">
                <Kpi value={f.sessions} label="Sessions, last 30 days" />
                <Kpi value={pct(f.completed, f.completed + f.not_done)} label="Tasks completed" sub={`${f.completed} of ${f.completed + f.not_done}, ${f.verified} proven by tests. ${f.outcome_unknown} unknown, not counted.`} />
                <Kpi value={f.credits_per_completed === null ? "–" : num(f.credits_per_completed)} label="Credits per completed task" sub={f.credits_per_completed === null ? "Not enough data yet" : "all credits spent on them, failed ones included"} />
                <Kpi value={num(f.credits)} label="Credits in total" sub={f.credits_unknown ? `${plural(f.credits_unknown, "session")} without a known cost` : undefined} />
              </div>
              <Panel title="Problems that keep coming back" aside={d.issues.length > shown.length || all ? <button className="link" onClick={() => setAll(!all)}>{all ? "Hide closed ones" : `Show ${d.issues.length - shown.length} closed`}</button> : undefined}>
                {shown.length === 0 && <p className="quiet">{d.enough ? `None right now. A problem is listed once it was seen in ${d.needed} sessions.` : `Not enough data yet. This needs at least ${d.needed} sessions.`}</p>}
                <ul className="list">
                  {shown.map((i) => (
                    <li key={i.id}>
                      <Link href={`/issues/${i.id}`} className="item">
                        <span className="item-main">
                          <b>{i.title}</b>
                          <small><FoundByChip by={i.found_by} /> {plural(i.sessions, "session")}, {plural(i.people, "person", "people")} · {i.recent} in the last 14 days · last seen {when(i.last_seen)}</small>
                        </span>
                        <span className="item-side">
                          {STATUS[i.status] && <span className={`chip ${i.status === "fixed" ? "ok" : ""}`}>{STATUS[i.status]}</span>}
                          {i.status === "open" && (i.pull?.state === "open" ? <span className="chip human">Pull request open</span> : i.has_fix && <span className="chip human">Fix ready</span>)}
                          <span className="figure">{i.credits === null ? "cost unknown" : `at most ${num(i.credits)} credits`}</span>
                        </span>
                      </Link>
                    </li>
                  ))}
                </ul>
              </Panel>
              <Panel title="Credits per completed task, by week">{d.weeks.length > 1 ? <Trend weeks={d.weeks} need={d.figures_need} /> : <p className="quiet">Not enough data yet. The trend starts with the second week.</p>}</Panel>
              <Panel title="Rules and skills in this repository">
                {d.guidance.files.length === 0 ? <p className="quiet">No steering or skill file was seen in the last 12 weeks.</p> : (
                  <div className="scroll"><table className="table">
                    <thead><tr><th>File</th><th>Size</th><th>Available in</th><th>Loaded in</th><th>Rules broken in</th><th>Rules that code can check</th></tr></thead>
                    <tbody>{d.guidance.files.map((g) => <tr key={g.path}><td><code>{g.path}</code>{(g.size ?? 0) > 4000 && g.available >= d.needed && g.loaded * 5 < g.available && <> <span className="chip warn" title="Long, and loaded in less than one of five sessions">Large, rarely used</span></>}</td><td>{g.size === undefined ? "–" : `${num(g.size / 1000, 1)} kB`}</td><td>{plural(g.available, "session")}</td><td>{g.loaded} ({pct(g.loaded, g.available)})</td><td>{g.broken || "–"}</td><td>{g.rules ? `${g.checked} of ${g.rules}` : "–"}</td></tr>)}</tbody>
                  </table></div>
                )}
                {d.guidance.files.some((g) => g.unchecked?.length) && <details>
                  <summary>Rules that code can't check</summary>
                  <p className="quiet">Only AI review looks at these. A rule like “Never run `x`” or “Don't edit `path/`” can be checked exactly.</p>
                  {d.guidance.files.filter((g) => g.unchecked?.length).map((g) => <div key={g.path}><code>{g.path}</code><ul className="bullets">{g.unchecked!.map((r, i) => <li key={i}>{r}</li>)}</ul></div>)}
                </details>}
                {d.guidance.unknown > 0 && <p className="quiet">For {plural(d.guidance.unknown, "older session")} the files of that time are unknown.</p>}
              </Panel>
              {d.tools.length > 0 && <Panel title="Connected tools (MCP)">
                <div className="scroll"><table className="table">
                  <thead><tr><th>Server</th><th>Available in</th><th>Used in</th><th>Calls</th><th>Failed</th></tr></thead>
                  <tbody>{d.tools.map((t) => <tr key={t.name}><td><code>{t.name}</code></td><td>{plural(t.available, "session")}</td><td>{t.used}</td><td>{t.calls}</td><td>{t.failed ? `${t.failed} (${pct(t.failed, t.calls)})` : "–"}</td></tr>)}</tbody>
                </table></div>
              </Panel>}
            </>
          );
        }}
      </Gate>
    </main>
  );
}
