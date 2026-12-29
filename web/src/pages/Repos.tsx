import { Fragment, useState, type ReactNode } from "react";
import { api } from "../api";
import type { Figures, FoundBy, IssueRow, Me, RepoDetail, RepoRow } from "../api";
import { day, Gate, Head, Kpi, Link, num, Panel, pct, plural, useApi, useChange, when } from "../ui";
import { FoundByChip, WHY } from "./Findings";
import { Install } from "./Sessions";

const NEVER_USED_FROM = 5; // sessions; with fewer, the right kind of work may just not have come up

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
                      {r.elsewhere_30d > 0 && <span className="figure">{r.elsewhere_30d} by its agents elsewhere</span>}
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

const MOSTLY: Record<string, string> = { partly: "part left undone", different: "something else was done", extra: "more was changed than asked" };
const TIER: [FoundBy, string][] = [["check", "fixed check"], ["tier1", "AI review"], ["tier2", "AI summary"]];

/** Who found it, in sessions. */
function Sources({ i }: { i: IssueRow }) {
  const by = TIER.filter(([k]) => i.detail?.found_by[k]);
  return <>{by.map(([k]) => <span key={k}><FoundByChip by={k} /> </span>)}{(i.detail?.confirmed ?? 0) > 0 && <span className="chip ok" title="The AI review (Tier 1) looked at these cases and agrees">AI review agrees in {i.detail!.confirmed}</span>}</>;
}

const SHOWN = 5;

const Files = ({ list, children }: { list: IssueRow[]; children: ReactNode }) => (
  <li className="finding">
    <b>{list.length} steering or skill files can never load</b>
    <p>{WHY.guidance_never_loads} Seen in up to {plural(Math.max(...list.map((i) => i.sessions)), "session")}.</p>
    <details><summary>Show the files</summary><ul className="list">{children}</ul></details>
  </li>
);

function Rows({ list, d }: { list: IssueRow[]; d: RepoDetail }) {
  const row = (i: IssueRow) => {
    const of = i.detail?.of || d.checked;
    return (
      <li key={i.id}>
        <Link href={`/issues/${i.id}`} className="item">
          <span className="item-main">
            <b>{i.title}{/^(skill|guidance|mcp|loaded)_/.test(i.type) && i.target && <>: <code>{i.target}</code></>}</b>
            {WHY[i.type] && <small>{WHY[i.type]}</small>}
            {i.type === "rule_broken" && i.target && <small>Rule: {i.target}</small>}
            {i.under && <Under u={i.under} />}
            {!!i.detail?.loaded && <small>Loaded in {plural(i.detail.loaded, "reviewed session")}, not needed in {i.sessions} ({pct(i.sessions, i.detail.loaded)})</small>}
            {(i.detail?.mostly.length ?? 0) > 0 && <small>Mostly: {i.detail!.mostly.map((m, n) => <span key={m.what}>{n > 0 && ", "}{MOSTLY[m.what] ?? <code>{m.what}</code>} ({m.sessions})</span>)}</small>}
            <small><Sources i={i} /> {d.team.personal ? "" : `${plural(i.people, "person", "people")} · `}{i.recent} in the last 14 days · last seen {when(i.last_seen)}</small>
          </span>
          <span className="item-side">
            <span className="figure"><b>{i.sessions} of {plural(of, "session")}</b> ({pct(i.sessions, of)})</span>
            {i.credits !== null && <span className="figure">at most {num(i.credits)} credits</span>}
            {STATUS[i.status] && <span className={`chip ${i.status === "fixed" ? "ok" : ""}`}>{STATUS[i.status]}</span>}
            {i.status === "open" && (i.pull?.state === "open" ? <span className="chip human">Pull request open</span> : i.has_fix && <span className="chip human">Fix ready</span>)}
          </span>
        </Link>
      </li>
    );
  };
  // Several files that can never load are one thing to put right, so they take one row.
  const together = list.filter((i) => i.type === "guidance_never_loads" && i.status === "open");
  const shown = together.length > 1 ? list.filter((i) => i === together[0] || !together.includes(i)) : list;
  const rows = (some: IssueRow[]) => <ul className="list">{some.map((i) => together.length > 1 && i === together[0] ? <Files key={i.id} list={together}>{together.map(row)}</Files> : row(i))}</ul>;
  return (
    <>
      {rows(shown.slice(0, SHOWN))}
      {shown.length > SHOWN && <details className="fold"><summary>Show {shown.length - SHOWN} more</summary>{rows(shown.slice(SHOWN))}</details>}
    </>
  );
}

function Overview({ d }: { d: RepoDetail }) {
  const o = d.overview;
  return (
    <Panel title="What the sessions have in common" aside={<span className="chip agent" title="Written by AI from the summaries of all sessions, so it can be wrong">AI overview · Tier 3</span>}>
      {!o ? <p className="quiet">{d.reviewed < d.needed ? `This needs ${d.needed} sessions that AI has reviewed. So far there are ${d.reviewed}.` : d.ai ? "Not written yet. “Analyse again” asks for it now." : "This server has no AI to write it."}</p> : <>
        <p>{o.text}</p>
        {o.patterns.length > 0 && <ul className="list">{o.patterns.map((p) => (
          <li key={p.title} className="finding">
            <div className="row"><b>{p.title}</b><span className="chip warn">{plural(p.sessions, "session")}</span></div>
            <p>{p.why}</p>
            {p.do && <p><b>What would help:</b> {p.do}</p>}
            {p.yours.length > 0 && <details><summary>Show {d.team.personal ? "the sessions" : "your sessions"}</summary><ul className="bullets">{p.yours.map((s) => <li key={s.id}><Link href={`/sessions/${s.id}`}>{s.title}</Link></li>)}</ul></details>}
          </li>))}</ul>}
        <p className="quiet">From {plural(o.read, "reviewed session")}, {when(o.at)}.</p>
      </>}
    </Panel>
  );
}

/** How each agent did, and in which repositories. */
const Agents = ({ d }: { d: RepoDetail }) => (
  <Panel title="Agents">
    <p className="quiet">Every agent that worked in this repository, and what the agents kept here did in others, in the last 12 weeks.</p>
    <div className="scroll"><table className="table">
      <thead><tr><th>Agent</th><th>Sessions</th><th>Worked in</th><th>Completed</th><th>With problems</th><th>Credits per completed task</th></tr></thead>
      <tbody>{d.agents.map((a) => (
        <tr key={`${a.name} ${a.home}`}>
          <td>{a.name ? <b>{a.name}</b> : "Kiro's own agent"}{a.name && <div className="small quiet">{a.here ? "kept here" : a.home ? `from ${a.home}` : "its file was not found"}</div>}</td>
          <td>{a.sessions}</td>
          <td>{a.repos.map((r) => <div key={r.id}>{r.id === d.id ? "this repository" : <Link href={`/repos/${r.id}`}>{r.name}</Link>}{a.repos.length > 1 && ` (${r.sessions})`}</div>)}</td>
          <td>{a.completed + a.not_done ? `${a.completed} of ${a.completed + a.not_done}` : "–"}{a.outcome_unknown > 0 && <div className="small quiet">{a.outcome_unknown} unknown</div>}</td>
          <td>{a.with_problems} ({pct(a.with_problems, a.sessions)})</td>
          <td>{a.credits_per_completed === null ? "–" : num(a.credits_per_completed)}</td>
        </tr>
      ))}</tbody>
    </table></div>
  </Panel>
);

/** How much was read. How it is read stands on a page of its own. */
const Read = ({ d }: { d: RepoDetail }) => (
  <p className="quiet">{plural(d.checked, "session")} in the last 12 weeks went through the fixed checks, and AI reviewed {d.reviewed} of them. <Link className="link" href="/how-it-works">How Unpack works</Link></p>
);

/** What lies under a repeated problem, in one line. */
function Under({ u }: { u: NonNullable<IssueRow["under"]> }) {
  if (!u.groups.length) return <small>Underneath: nothing in common in {plural(u.read, "case")}{u.unclear > 0 && `, ${u.unclear} of them unclear`}</small>;
  return <small>Underneath: {pct(u.repeated, u.read)} repeated ({u.groups.map((g, n) => <span key={g.title}>{n > 0 && "; "}{g.title}, {g.sessions}</span>)}), {pct(u.once, u.read)} happened once{u.unclear > 0 && `, ${pct(u.unclear, u.read)} unclear`}</small>;
}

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
          const [problems, habits, maybe] = (["problem", "habit", "maybe"] as const).map((l) => shown.filter((i) => i.level === l));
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
              {d.elsewhere > 0 && <p className="quiet">{d.elsewhere} of {plural(d.checked, "session")} in the last 12 weeks worked in other repositories, with an agent that is kept here. They count here and there.</p>}
              <Panel title="What keeps going wrong" aside={d.issues.length > shown.length || all ? <button className="link" onClick={() => setAll(!all)}>{all ? "Hide closed ones" : `Show ${d.issues.length - shown.length} closed`}</button> : undefined}>
                {problems.length === 0 && <p className="quiet">{d.enough ? `No clear problem right now. One is listed once it was seen in ${d.needed} sessions.` : `Not enough data yet. This needs at least ${d.needed} sessions.`}</p>}
                <Rows list={problems} d={d} />
                {maybe.length > 0 && <details className="fold">
                  <summary>Maybe a problem, not confirmed ({maybe.length})</summary>
                  <p className="quiet">A fixed check asks these questions, and no AI review has answered them yet.</p>
                  <Rows list={maybe} d={d} />
                </details>}
                <Read d={d} />
              </Panel>
              <Panel title="Small things that add up">
                <p className="quiet">{habits.length > 0 ? `None of these is a problem by itself. They are listed because they happen in at least ${d.needed} sessions and in a tenth of all sessions.`
                  : d.enough ? `Nothing right now. A small thing is listed once it happens in at least ${d.needed} sessions and in a tenth of all sessions.` : `Not enough data yet. This needs at least ${d.needed} sessions.`}</p>
                <Rows list={habits} d={d} />
              </Panel>
              <Overview d={d} />
              <Panel title="Credits per completed task, by week">{d.weeks.length > 1 ? <Trend weeks={d.weeks} need={d.figures_need} /> : <p className="quiet">Not enough data yet. The trend starts with the second week.</p>}</Panel>
              {d.agents.length > 0 && <Agents d={d} />}
              <Panel title="Rules and skills in this repository">
                {d.guidance.files.length === 0 ? <p className="quiet">No steering or skill file was seen in the last 12 weeks.</p> : (
                  <div className="scroll"><table className="table">
                    <thead><tr><th>File</th><th>Size</th><th>Available in</th><th>Loaded in</th><th>Rules broken in</th><th>Rules that code can check</th></tr></thead>
                    <tbody>{d.guidance.files.map((g) => <Fragment key={g.path}><tr><td><code>{g.path}</code>{(g.size ?? 0) > 4000 && g.available >= d.needed && g.loaded * 5 < g.available && <> <span className="chip warn" title="Long, and loaded in less than one of five sessions">Large, rarely used</span></>}{g.kind === "skill" && g.available >= NEVER_USED_FROM && g.loaded === 0 && <> <span className="chip warn" title={`The agent could have loaded it in ${g.available} sessions and never did. Its description decides that.`}>Never used</span></>}{!!g.not_opened && <div className="small quiet">Not given in {plural(g.not_opened, "more session")}, because another folder was opened</div>}</td><td>{g.size === undefined ? "–" : `${num(g.size / 1000, 1)} kB`}</td><td>{plural(g.available, "session")}</td><td>{g.loaded} ({pct(g.loaded, g.available)}){!!g.unneeded && <div className="small quiet">not needed in {g.unneeded}</div>}</td><td>{g.broken || "–"}</td><td>{g.rules ? `${g.checked} of ${g.rules}` : "–"}</td></tr>
                      {g.by_agent?.map((a) => <tr key={a.agent} className="sub"><td colSpan={2}>{a.agent ? <>with agent <b>{a.agent}</b></> : "with Kiro's own agent"}</td><td>{plural(a.available, "session")}</td><td>{a.loaded} ({pct(a.loaded, a.available)})</td><td>{a.broken || "–"}</td><td /></tr>)}</Fragment>)}</tbody>
                  </table></div>
                )}
                {d.guidance.files.some((g) => g.unchecked?.length) && <details>
                  <summary>Rules that code can't check</summary>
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
