import { useMemo, type ReactNode } from "react";
import { api, type OtherRepo, type RunSession, type SessionDetail, type Subagent } from "../api";
import { Danger, day, EventLink, Gate, go, Head, Link, num, OUTCOME, OutcomeChip, Panel, plural, Problem, RunChip, took, useApi, useChange, when } from "../ui";
import { Findings, plain, problemsOf } from "./Findings";
import { modelsOf, Row, Strip, Turns, turnsOf, type Turn } from "./Turns";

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
      {kind === "subagent" && <p>{parent ? "This is a subagent. The agent of another session" : "Another agent"} started this session and wrote its instructions.</p>}
      {kind === "likely_program" && <p>{plain(d.summary.started_by_why ?? "") || "The AI summary (Tier 2) thinks that a program ran this session."} <span className="quiet">Judged by the AI summary (Tier 2), so it can be wrong.</span></p>}
      {tool && <p>It was run by {tool}.</p>}
      {kind !== "person" && (same || after || once) ? <p className="quiet">{[same && `${plural(same, "other session")} on this machine began with the same instructions`, after && `it began ${after} s after a similar one ended`,
        once && `${plural(once, "similar session")} ran at the same time`].filter(Boolean).join("; ").replace(/^./, (x) => x.toUpperCase())}.</p> : null}
      {kind === "automated" && !tool && <p>Kiro ran from a script or command, with nobody there to answer.</p>}
      {worktree && <p>It worked in the git worktree <code>{worktree}</code>{d.repo.name === "local/unknown-repository" ? ". That folder is gone, and the session doesn't tell which repository it belonged to." : <> of <Link href={`/repos/${d.repo.id}`}>{d.repo.name}</Link>.</>}</p>}
      {parent && <p>{kind === "subagent" ? "It is part of" : "Started from"} <Link href={`/sessions/${parent.id}`}>{parent.title}</Link>.</p>}
      {others.length > 0 && <><h3>{kind === "workflow_step" ? "Other steps of this run" : "Its steps"}</h3><ul className="list">{others.map(row)}</ul></>}
    </Panel>
  );
}

/** Whom the agent sent off, what for, and what came of it. */
function Subagents({ list }: { list: Subagent[] }) {
  if (!list.length) return null;
  return (
    <Panel title={`Subagents (${list.length})`}>
      <ol className="list">
        {list.map((s, i) => (
          <li key={s.id ?? i} className="turn-row">
            <div className="row">
              <h3>{i + 1}. {s.name}</h3>
              {s.went_well === false && <span className="chip bad">failed</span>}
              {s.problems > 0 && <span className="chip warn">{plural(s.problems, "problem")}</span>}
              {s.outcome && <OutcomeChip o={s.outcome} />}
              {s.credits !== null && <span className="quiet">{num(s.credits, 3)} credits</span>}
            </div>
            <dl className="facts">
              {s.task && <><dt>Its task</dt><dd>{plain(s.task)}</dd></>}
              {s.result && <><dt>Result</dt><dd>{plain(s.result)}</dd></>}
              {s.files.length > 0 && <><dt>Files changed</dt><dd>{s.files.map((f, n) => <span key={f}>{n > 0 && ", "}<code>{f}</code></span>)}</dd></>}
              {s.titles.length > 0 && <><dt>What went wrong</dt><dd>{s.titles.join("; ")}</dd></>}
            </dl>
            {s.id && <Link className="link" href={`/sessions/${s.id}`}>Open its review and its steps</Link>}
            {s.events.length > 0 && <details><summary>Show {plural(s.events.length, "event")}</summary><ol className="events">{s.events.map((e) => <Row key={e.step} e={e} inside />)}</ol></details>}
          </li>
        ))}
      </ol>
      {list.some((s) => !s.id) && <p className="quiet">Kiro kept the log of {list.every((s) => !s.id) ? "these subagents" : "some subagents"} inside this session. Their steps are shown, but not reviewed on their own.</p>}
    </Panel>
  );
}

/** Which parts of the analysis ran for a session. */
const ran = (d: SessionDetail): [string, string][] => {
  const ai = { done: "ran", waiting: "waiting", off: "off" }[d.ai] ?? "not yet";
  return [["Fixed checks", "ran"], ["Tier 1, AI review", ai], ["Tier 2, AI summary", d.summary.written_by === "ai" ? "ran" : ai === "ran" ? "no usable answer" : ai]];
};

const LOADS: Record<string, string> = { always: "every time", on_match: "for matching files", on_description: "by its description", on_request: "only when named" };
const SKILL = { never_loads: "can never load", not_loaded: "not loaded", given: "given in full by the custom agent", loaded_late: "loaded after work had begun", partly_followed: "loaded, partly followed", fully_followed: "loaded and followed", loaded: "loaded" };
/** What a reader needs in the first ten seconds: how it ended, what was wanted, what happened, and where the trouble was. */
function Glance({ d, turns }: { d: SessionDetail; turns: Turn[] }) {
  const inside = d.subagents.reduce((sum, s) => sum + s.problems, 0);
  const problems = problemsOf(d), n = problems.length, cases = problems.flat().length, models = modelsOf(turns);
  const fixed = [
    [num(d.credits), "credits"], [took(d.summary.duration_ms), "agent time"], [d.turns, d.turns === 1 ? "turn" : "turns"],
    [d.corrections, `${d.corrections === 1 ? "correction" : "corrections"} by ${d.run.kind === "person" ? "you" : "a person"}`], [`${d.failed_calls} of ${d.tool_calls}`, "tool calls failed"],
  ];
  return (
    <section className="panel glance">
      <div className="row">
        <h2 className={`verdict ${OUTCOME[d.outcome][1]}`}>{OUTCOME[d.outcome][0]}</h2>
        {n > 0 && <span className="chip bad">{plural(n, "problem")}{cases > n && `, ${cases} cases`}</span>}
        {inside > 0 && <span className="chip warn">{plural(inside, "problem")} in its subagents</span>}
        <RunChip run={d.run} />
      </div>
      {d.summary.outcome_reason && <p className="quiet">{plain(d.summary.outcome_reason)}</p>}
      <dl className="facts">
        {d.summary.goal && <><dt>{d.run.kind === "person" ? "What was asked" : "Its task"}</dt><dd>{plain(d.summary.goal)}</dd></>}
        {d.summary.summary && <><dt>What happened</dt><dd>{plain(d.summary.summary)}</dd></>}
        {d.summary.main_cause && <><dt>Main cause of trouble</dt><dd>{plain(d.summary.main_cause)}</dd></>}
      </dl>
      {models.length > 1 && <p className="small">The model was switched during this session: {models.map((m, i) => <span key={m.name}>{i > 0 && "; "}<b>{m.name}</b> in turn{m.many && "s"} {m.turns}{m.credits !== null && ` (${num(m.credits, 2)} credits)`}</span>)}.</p>}
      <Strip turns={turns} />
      <ul className="figures">{fixed.map(([v, label]) => <li key={label}><b>{v}</b> {label}</li>)}</ul>
      {d.ai !== "done" && <p className="quiet">{d.ai === "waiting" ? "The AI review has not run yet, so this comes from the fixed checks alone." : "Written without AI."}</p>}
    </section>
  );
}

/** From the short answer to the details: the session at a glance, its problems one by one, then the turns. */
function Story({ d }: { d: SessionDetail }) {
  const turns = useMemo(() => turnsOf(d), [d]);
  return <><Glance d={d} turns={turns} /><Findings d={d} /><Turns d={d} turns={turns} /><Subagents list={d.subagents} /></>;
}

/** Who ran the session, and which parts of the analysis have read it. */
const Judged = ({ d }: { d: SessionDetail }) => (
  <Panel title="How this was analysed">
    <p className="row small">{ran(d).map(([name, state]) => <span key={name} className={`chip ${state === "ran" ? "ok" : ""}`}>{name}: {state}</span>)}</p>
    {d.run.kind === "person" && d.summary.started_by && <p className="quiet">Started by {d.summary.started_by === "unclear" ? "a person or a program, that is not clear" : d.summary.started_by === "person" ? "a person" : "a program"}, as far as the AI summary can tell. {plain(d.summary.started_by_why ?? "")}</p>}
    <p className="small"><Link className="link" href="/how-it-works">How Unpack works</Link></p>
  </Panel>
);

const apart = (d: SessionDetail) => d.other_repos.length > 0;
const RepoLink = ({ r }: { r: { id: string | null; name: string } }) => r.id ? <Link href={`/repos/${r.id}`}>{r.name}</Link> : <b>{r.name}</b>;

/** Where the work happened and where the agent comes from, if that is not one and the same repository. */
function Where({ d }: { d: SessionDetail }) {
  if (!apart(d)) return null;
  const home = d.other_repos.find((r) => r.agent), changed = d.other_repos.filter((r) => r.changed > 0), rest = d.other_repos.filter((r) => r.opened && !r.changed && !r.agent);
  const list = (some: OtherRepo[], say: (r: OtherRepo) => ReactNode) => some.map((r, i) => <span key={r.name}>{i > 0 && ", "}{say(r)}</span>);
  return (
    <div>
      Worked in <RepoLink r={d.repo} />{d.custom_agent && <>, agent <b>{d.custom_agent.name}</b>{home && <> from <RepoLink r={home} /></>}</>}.
      {changed.length > 0 && <> Also changed {list(changed, (r) => <>{plural(r.changed, "file")} in <RepoLink r={r} /></>)}.</>}
      {rest.length > 0 && <> Also open: {list(rest, (r) => <RepoLink r={r} />)}.</>}
    </div>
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
            <Head title={d.title} crumbs={<><Link href="/">My sessions</Link><b>/</b><Link href={`/repos/${d.repo.id}`}>{d.repo.name}</Link>{d.run.kind === "subagent" && d.same_run.parent && <><b>/</b><Link href={`/sessions/${d.same_run.parent.id}`}>{d.same_run.parent.title}</Link></>}</>}>
              {when(d.started_at)} · {d.agent} · {d.model || "unknown model"}{!apart(d) && d.timeline?.agents?.some(Boolean) ? <> · {d.timeline.agents.map((a, i) => <span key={a}>{i > 0 && ", then "}{a ? <>custom agent <b>{a}</b></> : "Kiro's own agent"}</span>)}</> : null}
              {d.timeline?.start.commit && <> · began at commit <code>{d.timeline.start.commit.slice(0, 8)}</code>{d.timeline.start.branch && <> on <code>{d.timeline.start.branch}</code></>}</>}
              <Where d={d} />
            </Head>
            <Story d={d} />
            <Run d={d} />
            <div className="grid-2">
              <Panel title="Files changed">
                {d.summary.files_changed.length ? <ul className="files">{d.summary.files_changed.map((f) => <li key={f}><code>{f}</code></li>)}</ul> : <p className="quiet">None.</p>}
              </Panel>
              <Panel title="Guidance the agent had">
                {d.guidance === null ? <p className="quiet">Unknown for this session.</p> : d.guidance.length === 0 ? <p className="quiet">None.</p> :
                  <ul className="files">{d.guidance.map((g) => <li key={g.path}><code>{g.path}</code> {g.unneeded && <><span className="chip warn">not needed here</span> </>}<span className="quiet">{g.not_opened ? "not given, because its repository was not opened" : g.given_by ? `given in full by the custom agent ${g.given_by}` : <>{g.loaded ? "loaded" : "not loaded"}{g.loads && LOADS[g.loads] && `, loads ${LOADS[g.loads]}`}</>}</span>
                    {g.why && <div className="small error">{g.why}</div>}</li>)}</ul>}
              </Panel>
              <Panel title="Loaded by description">
                {!d.timeline ? <p className="quiet">Unknown for this session.</p> : d.timeline.skills.length === 0 ? <p className="quiet">No skills, and no steering with a description.</p> :
                  <ul className="files">{d.timeline.skills.map((s, i) => <li key={i}><code>{s.name}</code> <span className="quiet">{SKILL[s.state]}</span>{s.step !== null && <> <EventLink step={s.step} /></>}
                    {s.why && <div className="small error">{s.why}</div>}
                    {s.missing.length > 0 && <div className="quiet small">Not done: {s.missing.join("; ")}</div>}</li>)}</ul>}
              </Panel>
              <Panel title="Connected tools (MCP)">
                {d.tools.length === 0 ? <p className="quiet">None.</p> :
                  <ul className="files">{d.tools.map((t) => <li key={t.name}><code>{t.name}</code> <span className="quiet">{t.calls ? plural(t.calls, "call") : "available, not used"}</span>{t.failed > 0 && <> <span className="chip bad">{t.failed} failed</span></>}</li>)}</ul>}
              </Panel>
            </div>
            <Judged d={d} />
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
