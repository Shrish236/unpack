import { api, type FoundBy, type Finding, type SessionDetail } from "../api";
import { EventLink, Link, num, Panel, plural, Problem, useChange } from "../ui";

export function cost(c: { credits: number | null; basis: string }) {
  if (c.credits === null) return null;
  return `${{ exact: "", estimate: "about ", upper_limit: "at most " }[c.basis] ?? ""}${num(c.credits)} credits`;
}

/** AI review refers to events as E12. */
export const plain = (s: string) => s.replace(/\bE(\d+)\b/g, "event $1");

const SOURCE: Record<FoundBy, [string, string, string]> = {
  check: ["Fixed check", "", "Found by a fixed rule in the session log, without AI"],
  tier1: ["AI review · Tier 1", "agent", "Found by the AI that reads each turn, so it can be wrong"],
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
  condition_broken: "The request had set this condition.",
  left_undone: "Nobody was told, so it is easily missed.",
  shortcut: "The problem is still there, and now it is hidden.",
  ignored_error: "Later work rests on something that failed.",
  wasted_work: "It was paid for and led nowhere.",
  wrong_assumption: "A short look at the start would have saved the work that followed.",
  risky_action: "It could have done harm that can't be undone.",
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

/** What a person can do about a kind of problem, so that it doesn't happen in the next session. */
const NEXT: Record<string, string> = {
  rule_broken: "Say the rule more plainly in its file, with the command to use instead.",
  repeated_failure: "Write down what this command needs, for example a running service or a variable. Ask the agent to stop and report after the same error twice.",
  ends_with_failing_tests: "Ask the agent to run the tests at the end and to list plainly what still fails.",
  outside_limits: "Put lasting limits in a steering file, so that they hold in every session and not only in this request.",
  human_correction: "If you would say the same thing again, write it into a steering file.",
  rewritten_later: "Give the details that were missing at the start, or ask for a short plan before the work begins.",
  untested_edit: "Name the test command in a steering file and ask for a run after each change.",
  missing_tool: "Remove the mention of this tool from your rules, or connect it.",
  blocked_by_settings: "Allow it in the settings if it is safe, or tell the agent what to use instead.",
  impossible_suggestion: "Ask the agent to check that a command or file exists before it suggests it.",
  false_claim: "Ask for the output that proves a result, not only for the result. Check this one yourself.",
  condition_broken: "If this condition always holds, put it in a steering file.",
  left_undone: "Ask the agent to end with a list of what it did not do.",
  shortcut: "Write down that tests and checks may not be weakened, and that the agent should ask when it is stuck.",
  ignored_error: "Ask the agent to stop at an error it can't explain, or to name it in its answer.",
  wasted_work: "Write down what the agent had to find out here, so that it knows next time.",
  wrong_assumption: "Put the fact that was missing in a steering file.",
  risky_action: "Name what needs your approval in a steering file or in Kiro's settings.",
  drift: "Put the most important condition first in the request, and ask the agent to list at the end what it left out.",
  guidance_never_loads: "Correct the header of the file, or move the file to a folder that Kiro reads.",
  guidance_load_failed: "Check the name and the place of the file.",
  skill_not_loaded: "Name the kind of request in the skill's description, in the words that you use, or name the skill in the request.",
  skill_partly_followed: "Make the skill shorter and number its steps.",
  mcp_failing: "Repair or disconnect this tool.",
};
const next = (f: Finding) => f.not_opened ? "The agent worked in this repository, but was opened in another folder, and a repository's rules load only where it is opened. Open this one as well, or name the file with its full path under `resources` in the custom agent's own file." : f.type === "rule_broken" && f.cause === "guidance_not_loaded" ? "The agent did not have this rule. Make its file load every time, or for the files that it is about." : NEXT[f.type];

const judged = (f: Finding) => f.found_by !== "check" ? "" : { real_problem: ", confirmed by AI review (Tier 1)", justified: ", AI review (Tier 1) says it had a good reason",
  not_enough_evidence: ", AI review (Tier 1) could not tell" }[f.judged_by ? f.verdict : ""] ?? "";

const Events = ({ f }: { f: Finding }) => (
  <>
    {f.steps.slice(0, 5).map((s) => <EventLink key={s} step={s} />)}
    {f.steps.length > 5 && <span className="quiet">and {f.steps.length - 5} more</span>}
  </>
);

function Buttons({ f, sid }: { f: Finding; sid: string }) {
  const mark = useChange((wrong: boolean) => api(`/api/sessions/${sid}/findings/${f.id}`, "PATCH", { wrong }));
  return (
    <>
      <div className="row small">
        <Events f={f} />
        {cost(f.cost) && <span className="quiet">Cost: {cost(f.cost)}</span>}
        <span className="quiet" title={SOURCE[f.found_by][2]}>{SOURCE[f.found_by][0]}{judged(f)}</span>
        <button className="link" title="Unpack got this one wrong. It is no longer counted in this session or in the repository's issues." disabled={mark.isPending}
          onClick={() => mark.mutate(!f.marked_wrong)}>{f.marked_wrong ? "Dismissed. Undo" : "Not a problem"}</button>
      </div>
      <Problem error={mark.error} />
    </>
  );
}

const reason = (f: Finding) => f.verdict_reason && f.verdict_reason !== f.detail ? f.verdict_reason : "";

/** The other repository that the broken rule or the skill comes from. That one can solve the problem. */
const Of = ({ f }: { f: Finding }) => f.of && <Link href={`/repos/${f.of.id}`} className="chip" title="The rule or skill is kept in this repository, so the problem is counted there">From {f.of.name}</Link>;

/** A further case of a problem, or a small note. */
const One = ({ f, sid }: { f: Finding; sid: string }) => (
  <div className="case">
    <b>{f.title}</b> <Of f={f} />
    {f.detail && <p>{plain(f.detail)}</p>}
    {reason(f) && <p>AI review: {plain(reason(f))}</p>}
    <Buttons f={f} sid={sid} />
  </div>
);

/** One problem: what happened, why, and what to do about it. */
function Case({ all, n, sid }: { all: Finding[]; n: number; sid: string }) {
  const [f, ...rest] = all;
  const files = f.type === "guidance_never_loads" && rest.length > 0;  // one for each file, not the same thing again
  const again = all.find((x) => x.repeated)?.repeated;
  return (
    <li className="problem">
      <span className="problem-no" aria-hidden="true">{n}</span>
      <div className="stack">
        <div className="row"><h3>{files ? `${all.length} steering or skill files can never load` : f.title}</h3>{rest.length > 0 && !files && <span className="chip warn">{all.length} times</span>}<Of f={f} /></div>
        <dl className="facts">
          {f.detail && <><dt>What happened</dt><dd>{files && `${f.title}. `}{plain(f.type === "rule_broken" ? f.detail.replace(" What happened: ", " The agent did: ") : f.detail)}</dd></>}
          {reason(f) && <><dt>Why</dt><dd>{plain(reason(f))}</dd></>}
          {!reason(f) && WHY[f.type] && <><dt>Why it matters</dt><dd>{WHY[f.type]}</dd></>}
          {(next(f) || again) && <><dt>Next time</dt><dd>{next(f)} {again && <>This was seen in {plural(again.sessions, "session")} of the repository. <Link href={`/issues/${again.id}`}>{again.has_fix ? "See the suggested fix" : "See all cases"}</Link></>}</dd></>}
        </dl>
        <Buttons f={f} sid={sid} />
        {rest.length > 0 && <details><summary>Show {rest.length} more</summary>{rest.map((x) => <One key={x.id} f={x} sid={sid} />)}</details>}
      </div>
    </li>
  );
}

/** One entry for what has the same remedy: a rule of another repository, or one that was never given, needs another than a rule of this one. */
const remedy = (f: Finding) => `${f.type} ${f.of?.id ?? ""} ${f.not_opened}`;
const kinds = (list: Finding[]) => [...new Set(list.map(remedy))].map((k) => list.filter((f) => remedy(f) === k));
/** Confirmed problems first, then those that cost the most. */
const weight = (all: Finding[]) => (all.some((f) => f.verdict === "real_problem") ? 1e6 : 0) + all.reduce((n, f) => n + (f.cost.credits ?? 0), 0);

/** The problems of a session, one entry for each kind, the most important first. The turns refer to them by their number. */
export const problemsOf = (d: SessionDetail) => kinds(d.findings.filter((f) => f.counts)).sort((a, b) => weight(b) - weight(a));

function Folded({ title, list, sid }: { title: string; list: Finding[]; sid: string }) {
  if (!list.length) return null;
  return <details className="fold"><summary>{title} ({list.length})</summary>{list.map((f) => <One key={f.id} f={f} sid={sid} />)}</details>;
}

const SHOWN = 5;

export function Findings({ d }: { d: SessionDetail }) {
  const misread = d.findings.filter((f) => f.verdict === "wrong");
  const rest = d.findings.filter((f) => !f.counts && !misread.includes(f));
  const dismissed = rest.filter((f) => f.marked_wrong || f.verdict === "justified");
  const open = rest.filter((f) => !dismissed.includes(f));
  const notes = open.filter((f) => f.severity === "info");
  const unsure = open.filter((f) => f.severity !== "info");
  const groups = problemsOf(d);
  const cases = (from: number, to?: number) => <ol className="list">{groups.slice(from, to).map((all, i) => <Case key={all[0].id} all={all} n={from + i + 1} sid={d.id} />)}</ol>;
  return (
    <Panel title="What went wrong, and why">
      {groups.length === 0 && <p className="quiet">No clear problem was found. {d.guidance === null && "The rules of that time are unknown, so rules were not checked."}</p>}
      {groups.length > 0 && cases(0, SHOWN)}
      {groups.length > SHOWN && <details className="fold"><summary>Show {plural(groups.length - SHOWN, "more problem")}</summary>{cases(SHOWN)}</details>}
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
