import { api, type FoundBy, type Finding, type SessionDetail } from "../api";
import { EventLink, num, Panel, plural, Problem, useChange } from "../ui";

export function cost(c: { credits: number | null; basis: string }) {
  if (c.credits === null) return null;
  return `${{ exact: "", estimate: "about ", upper_limit: "at most " }[c.basis] ?? ""}${num(c.credits)} credits`;
}

/** AI review refers to events as E12. */
export const plain = (s: string) => s.replace(/\bE(\d+)\b/g, "event $1");

const SOURCE: Record<FoundBy, [string, string, string]> = {
  check: ["Fixed check", "", "Found by a fixed rule in the session log, without AI"],
  tier1: ["AI review · Tier 1", "agent", "Found by the AI that reviews single problems and claims, so it can be wrong"],
  tier2: ["AI summary · Tier 2", "human", "Found by the AI that reads the whole session, so it can be wrong"],
};
/** What found a problem. */
export const FoundByChip = ({ by }: { by: FoundBy }) => <span className={`chip ${SOURCE[by][1]}`} title={SOURCE[by][2]}>{SOURCE[by][0]}</span>;

/** Why a kind of problem matters, for someone who never heard of the check behind it. */
export const WHY: Record<string, string> = {
  rule_broken: "Your written rules forbid this. If it keeps happening, the rule may be unclear or not loaded.",
  repeated_failure: "Running the same failing command again without a change costs time and credits and can't succeed.",
  ends_with_failing_tests: "The work was handed over while tests fail.",
  outside_limits: "The request said to leave this alone.",
  human_correction: "Someone had to step in. A rule or skill could prevent it next time.",
  rewritten_later: "Work that was done and then done again was paid for twice.",
  untested_edit: "Nothing in the log shows that the change works.",
  repeated_read: "The file had not changed, so reading it again only used up context.",
  missing_tool: "The agent called a tool that isn't there, and lost a step.",
  blocked_by_settings: "The agent tried something that the settings don't allow.",
  impossible_suggestion: "Following this answer would lead nowhere.",
  false_claim: "The answer says something that the log contradicts.",
  drift: "The result is not what was asked for.",
  guidance_never_loads: "The agent never sees this file, so nothing in it has an effect.",
  guidance_wrong_mode: "The file loads at other times than its header suggests.",
  guidance_not_given: "The agent worked without rules that were meant for this work.",
  guidance_pattern_too_narrow: "The agent works on files that the rules were meant for, but doesn't get them.",
  guidance_load_failed: "The agent wanted these instructions and worked without them.",
  skill_not_loaded: "The agent may have missed instructions that you wrote for this kind of work.",
  skill_partly_followed: "Steps you wrote down may have been left out.",
  skill_loaded_late: "Part of the work was done before the instructions were read.",
  mcp_failing: "The agent can't rely on this tool until it is repaired.",
};

const judged = (f: Finding) => f.found_by !== "check" ? "" : { real_problem: ", confirmed by AI review (Tier 1)", justified: ", AI review (Tier 1) says it had a good reason",
  not_enough_evidence: ", AI review (Tier 1) could not tell" }[f.judged_by ? f.verdict : ""] ?? "";

const Events = ({ f }: { f: Finding }) => (
  <>
    {f.steps.slice(0, 5).map((s) => <EventLink key={s} step={s} />)}
    {f.steps.length > 5 && <span className="quiet">and {f.steps.length - 5} more</span>}
  </>
);

function One({ f, sid, title }: { f: Finding; sid: string; title: boolean }) {
  const mark = useChange((wrong: boolean) => api(`/api/sessions/${sid}/findings/${f.id}`, "PATCH", { wrong }));
  const why = f.verdict_reason && f.verdict_reason !== f.detail ? f.verdict_reason : "";
  return (
    <div className="case">
      {title && <b>{f.title}</b>}
      {f.detail && <p>{plain(f.detail)}</p>}
      {why && <p>AI review: {plain(why)}</p>}
      <div className="row small">
        <Events f={f} />
        {cost(f.cost) && <span className="quiet">Cost: {cost(f.cost)}</span>}
        <span className="quiet" title={SOURCE[f.found_by][2]}>{SOURCE[f.found_by][0]}{judged(f)}</span>
        <button className="link" title="Unpack got this one wrong. It is no longer counted in this session or in the repository's issues." disabled={mark.isPending}
          onClick={() => mark.mutate(!f.marked_wrong)}>{f.marked_wrong ? "Dismissed. Undo" : "Not a problem"}</button>
      </div>
      <Problem error={mark.error} />
    </div>
  );
}

/** All cases of one kind of problem, as one entry. */
function Kind({ all, sid }: { all: Finding[]; sid: string }) {
  const [first, ...rest] = all;
  return (
    <li className="finding">
      <div className="row"><b>{first.title}</b>{rest.length > 0 && <span className="chip warn">{all.length} times</span>}</div>
      {WHY[first.type] && <p className="quiet">{WHY[first.type]}</p>}
      <One f={first} sid={sid} title={false} />
      {rest.length > 0 && <details><summary>Show {rest.length} more</summary>{rest.map((f) => <One key={f.id} f={f} sid={sid} title />)}</details>}
    </li>
  );
}

const kinds = (list: Finding[]) => [...new Set(list.map((f) => f.type))].map((t) => list.filter((f) => f.type === t));
/** Confirmed problems first, then those that cost the most. */
const weight = (all: Finding[]) => (all.some((f) => f.verdict === "real_problem") ? 1e6 : 0) + all.reduce((n, f) => n + (f.cost.credits ?? 0), 0);

function Folded({ title, list, sid }: { title: string; list: Finding[]; sid: string }) {
  if (!list.length) return null;
  return <details className="fold"><summary>{title} ({list.length})</summary><ul className="list">{kinds(list).map((all) => <Kind key={all[0].id} all={all} sid={sid} />)}</ul></details>;
}

const SHOWN = 3;

export function Findings({ d }: { d: SessionDetail }) {
  const misread = d.findings.filter((f) => f.verdict === "wrong");
  const real = d.findings.filter((f) => f.counts);
  const rest = d.findings.filter((f) => !f.counts && !misread.includes(f));
  const dismissed = rest.filter((f) => f.marked_wrong || f.verdict === "justified");
  const open = rest.filter((f) => !dismissed.includes(f));
  const notes = open.filter((f) => f.severity === "info");
  const unsure = open.filter((f) => f.severity !== "info");
  const groups = kinds(real).sort((a, b) => weight(b) - weight(a));
  const more = groups.slice(SHOWN);
  return (
    <Panel title="What to look at" aside={real.length > 0 && <span className="chip warn">{plural(real.length, "problem")}</span>}>
      {groups.length === 0 && <p className="quiet">No clear problem was found. {d.guidance === null && "The rules of that time are unknown, so rules were not checked."}</p>}
      {groups.length > 0 && <ul className="list">{groups.slice(0, SHOWN).map((all) => <Kind key={all[0].id} all={all} sid={d.id} />)}</ul>}
      {more.length > 0 && <details className="fold"><summary>{plural(more.length, "more kind")} of problem</summary><ul className="list">{more.map((all) => <Kind key={all[0].id} all={all} sid={d.id} />)}</ul></details>}
      <Folded title="Maybe a problem, not confirmed" list={unsure} sid={d.id} />
      <Folded title="Small notes" list={notes} sid={d.id} />
      <Folded title="Dismissed, or had a good reason" list={dismissed} sid={d.id} />
      {d.summary.check_ideas.length > 0 && <details className="fold"><summary>Worth checking yourself ({d.summary.check_ideas.length})</summary><ul className="bullets">{d.summary.check_ideas.map((c) => <li key={c}>{c}</li>)}</ul></details>}
      {d.findings.length > 0 && (
        <details className="fold">
          <summary>How Unpack finds these</summary>
          <p className="quiet">A <b>fixed check</b> is a rule in Unpack's code that reads the session log, for example "the same command failed three times with no change between". It uses no AI, and it can't
            know your reasons. The <b>AI review (Tier 1)</b> reads every turn, says why each finding happened and takes back those that the check got wrong, and the <b>AI summary (Tier 2)</b> compares the whole session with the request.</p>
          {misread.length > 0 && <details><summary>Taken back by the AI review ({misread.length})</summary><ul className="bullets">{misread.map((f) => <li key={f.id}>{f.title}. {plain(f.verdict_reason)}</li>)}</ul></details>}
          {d.findings.some((f) => f.experimental) && <p className="quiet">These checks are new, and their accuracy has not been measured on enough sessions yet. "Not a problem" takes a wrong one out of the count.</p>}
        </details>
      )}
    </Panel>
  );
}
