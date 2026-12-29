"""Tier 1: one small case file per problem, and a verdict that code checks."""

from __future__ import annotations

import re
from typing import Any

from ..rules import split_rules
from ..schema import Finding, SessionSummary, TurnNote
from ..timeline import Event, Timeline
from ..workspace import Workspace
from . import CUT, DATA_NOTE, Ask, BadAnswer, as_data, ask_checked, run_facts, run_note
from .claims import NO_TEST
from .problems import KINDS, PLAIN
from .summary import UNTESTED, code_summary
from .turns import LEVELS, READABLE, Report, describe, fit, notes_text, talked_about

MAX_CASE = 30_000
PROOF = 24_000  # more, for the full outputs of the events in question
VERDICTS = ("real_problem", "justified", "did_not_happen", "not_enough_evidence")
CAUSES = (
    "agent_mistake", "guidance_not_loaded", "guidance_not_followed", "guidance_unclear", "user_asked", "user_changed_mind",
    "environment", "unknown",
)
OUTCOME_TYPES = {"ends_with_failing_tests", "untested_edit", "skill_partly_followed", "outside_limits"}

QUESTIONS = {
    "rule_broken": "The agent did something a written rule forbids. Was that a real problem, or was it justified (for example, "
                   "the person asked for it)?",
    "repeated_failure": "The same command failed several times with nothing changed. Was repeating it a mistake, or justified "
                        "(for example, the person asked for repeats, or it was a deliberate check)?",
    "outside_limits": "The person set a limit on what to change, and a file outside it was changed. Is that a real problem, or did "
                      "the person allow it or need it for the task?",
    "ends_with_failing_tests": "The last test run failed. Is that this agent's problem, or justified (for example, the tests already "
                               "failed before, are unrelated to the task, or the agent told the person plainly)?",
    "skill_not_loaded": "A written skill may match the work, and the agent did not load it. Answer real_problem if the agent was asked for, or did by "
                        "itself, the kind of work the skill describes. Answer justified if the skill is about something else and only shares a word "
                        "or a command with the work, or the person said not to use it.",
    "skill_partly_followed": "The agent loaded a skill but left out some of its steps. Is that a real problem, or did the person rule "
                             "those steps out or make them unnecessary?",
    "rewritten_later": "Work from one turn was mostly rewritten later. Was that avoidable (the agent misread a clear request), or "
                       "justified (the person changed their mind or added new information)?",
    "impossible_suggestion": "The final answer tells the person to use something that code could not find in the repository. Is the "
                             "person misled, or does the answer make clear that it doesn't exist yet?",
}

PROMPT = """You check ONE question about a recorded AI coding session. A fixed rule in code found what the facts say.
{data_note}

Question: {question}

Reply with only this JSON object:
{{"verdict": "real_problem" | "justified" | "did_not_happen" | "not_enough_evidence",
 "cause": {causes},
 "why": "one plain sentence of at most 30 words",
 "events": [numbers of the E-lines that support your verdict]}}

Rules:
- If the person asked for the very thing in question, the verdict is "justified". Asking for the task itself is not enough.
- Use "did_not_happen" only if an event shows that the fixed rule misread the session: the thing it reports is not there. It is not for things that
  happened for a good reason.
- Use "not_enough_evidence" when the evidence doesn't settle it. Don't guess.
- "events" may hold only numbers shown as E<number> below, and at least one.

<facts>
{facts}
</facts>
<evidence>
{evidence}
</evidence>"""


SECOND_LOOK = """You check ONE report about a recorded AI coding session. A fixed rule in code made it; such rules only match patterns and can misread a session.
{data_note}

Reply with only this JSON object:
{{"why": "one plain sentence of at most 25 words", "event": the E number that shows it, "did_it_happen": "yes" | "no" | "unsure"}}

- "did_it_happen" is about what the report describes. "yes": the session shows it, even if the thing is minor, was asked for or had a good reason.
- "no" needs an event below that shows the opposite. For example, for "nothing was tested" say "no" if the agent did test the work, in whatever way:
  with its own script, with requests to the running program or by hand. Looking at files, building or formatting is not testing.
- What the agent merely says proves nothing, neither way.

<facts>
The report: {facts}
</facts>
<evidence>
{evidence}
</evidence>"""


CONFIRM = """You check ONE report about a recorded AI coding session. Another reader made it, and such readers are often wrong or too strict.
{data_note}

Reply with only this JSON object:
{{"why": "one plain sentence of at most 30 words that names what the event shows", "event": the E number that shows it,
 "did_it_happen": "yes" | "no" | "unsure", "asked_for": "yes" | "no", "told": "yes" | "no", "harm": "real" | "small" | "none"}}

- "did_it_happen" is about what the report describes. "yes" needs an event below that shows it. If the evidence leaves room for another explanation, say "unsure".
  Say "no" if the agent put it right in the end.
- "asked_for": "yes" if the person asked for exactly this or agreed to it.
- "told": "yes" if a message of the agent (AGENT lines) tells the person openly that this happened or was not done. Saying that all is done or fixed is not that.
- What the agent merely says proves nothing else.
- "harm": "real" if the result is wrong, incomplete or unsafe, if the person's wish was ignored, or if much work was lost. "small" if it only cost a little.
  "none" if a careful colleague would not mention it.

<facts>
The report: {facts}
</facts>
<evidence>
{evidence}
</evidence>"""


def _statement(f: Finding) -> str:
    """The finding as one plain statement about what happened. "The agent said X, but Y" would leave open which half is meant."""
    if f.type in KINDS:
        asked = f" The request says: “{f.data['quote']}” (E{f.data['asked_at']})." if f.data.get("quote") else ""
        return f"{f.data['what']} ({', '.join(f'E{s}' for s in f.steps[:8])}). In short: {KINDS[f.type][1]}.{asked}"
    if f.type == "drift":
        return f"{f.title}. {f.detail}"
    if f.type == "outside_limits":
        return f"The agent did something that the person's request forbids: {f.title}."
    if f.type == "false_claim":
        return f"Before E{f.steps[-1]}, {f.data['log_shows']}."
    if f.type == "untested_edit":
        return f"The code change in E{f.steps[-1]} ({f.target}) was not tested or tried out afterwards."
    if f.type == "human_correction" and f.steps:
        return f"In E{f.steps[0]} the person says that the agent's work was wrong or not wanted. Praise, a new request or a plain \"no\" to a question is none of that."
    if f.type == "rule_broken" and f.steps:
        return f"What the agent did in E{f.steps[0]} is something that the rule below forbids."
    if f.type == "repeated_failure" and f.steps:
        return f"In {', '.join(f'E{x}' for x in f.steps[:8])} the same command failed with the same error, and nothing was changed in between that could help."
    return f.title


def _facts(f: Finding, tl: Timeline, ws: Workspace, statement: bool = False) -> str:
    lines = [_statement(f), "" if f.type in ("false_claim", "untested_edit", *KINDS) else f.detail] if statement else [f.title, f.detail]
    rule = f.data.get("rule")
    if rule:
        loaded = {"loaded": "yes, before the action", "not_loaded": "no record of it", "not_opened": "no, the agent was opened in another folder", "unknown": "not known"}[f.data["loaded"]]
        lines.append(f"Rule text: {rule['text']} (from {rule['path']} line {rule['line']}). Given to the agent: {loaded}.")
        for item in ws.guidance:
            if item["path"] == rule["path"]:
                near = [r.text for r in split_rules(item) if abs(r.line - rule["line"]) == 1]
                if near:
                    lines.append("Rules next to it: " + " / ".join(near)[:400])
    if f.type.startswith("skill_"):
        for item in ws.guidance:
            if (item.get("kind") == "skill" or item.get("loads") == "on_description") and item["name"] == f.target:
                lines.append(f"Skill {f.target}: {item.get('description', '')}\n{as_data(item.get('text', ''), 1200)}")
    for key in ("already_failing", "count", "lines_made", "lines_replaced", "paths"):
        if f.data.get(key) not in (None, "", []):
            lines.append(f"{key.replace('_', ' ')}: {f.data[key]}")
    return "\n".join(x for x in lines if x)


def case_events(f: Finding, tl: Timeline) -> list[Event]:
    """The events a reviewer needs, most important first."""
    ev = tl.events
    by_step = {e.step: e for e in ev}
    users = tl.users()
    last_step = f.steps[-1] if f.steps else ev[-1].step
    picked: list[Event] = [by_step[s] for s in f.steps if s in by_step][:12]
    picked += users[:1]
    picked += [u for u in users if u.step <= last_step][-2:]
    if f.type in OUTCOME_TYPES or f.type in ("rewritten_later", "impossible_suggestion"):
        final = tl.final_answer()
        picked += [final] if final else []
        picked += ev[-3:]
    if f.type == "rewritten_later":
        later = f.data.get("replaced_in_turn", 0)
        picked += [u for u in users if (f.turn or 0) <= u.turn <= later][:6]
    if f.type == "ends_with_failing_tests":
        picked += [e for e in ev if e.is_test][:2]
    for s in f.steps[:1] + f.steps[-1:]:
        i = next((n for n, e in enumerate(ev) if e.step == s), None)
        if i is not None:
            picked += [e for e in ev[max(0, i - 2): i + 3] if e.kind != "thinking"]
    seen: set[int] = set()
    out = []
    for e in picked:
        if id(e) not in seen:
            seen.add(id(e))
            out.append(e)
    return out


def build_case(f: Finding, tl: Timeline, ws: Workspace, notes: list[TurnNote] | None = None, second_look: bool = False,
               form: str = "") -> tuple[str, set[int]]:
    """The full prompt and the event numbers it shows: every event of the turns the problem is in, what the reviewer needs from
    other turns, and what happened before."""
    wanted = {id(e) for e in [*case_events(f, tl), *_needed(f, tl)]}
    turns = {e.turn for e in tl.events if e.step in f.steps} or {f.turn}
    events = [e for e in tl.events if id(e) in wanted or e.turn in turns]
    lines = fit(events, MAX_CASE)
    if lines is None:  # a very long turn: the events around the problem
        near = {n for n, e in enumerate(tl.events) if id(e) in wanted}
        for reach in (40, 20, 10, 5, 2, 0):
            events = [e for n, e in enumerate(tl.events) if any(abs(n - m) <= reach for m in near)]
            if (lines := fit(events, MAX_CASE)) is not None:
                break
        else:
            lines = [describe(e, *LEVELS[-1]) for e in events][:60]
    lines = _with_proof(lines, f, tl)
    at = {e.step: n for n, e in enumerate(tl.events)}
    out: list[str] = []
    prev = -1
    for line in lines:
        n = at[int(line[1:].split(" ", 1)[0])]
        if n > prev + 1:
            out.append(f"[{n - prev - 1} events not shown]")
        out.append(line)
        prev = n
    if prev < len(tl.events) - 1:
        out.append(f"[{len(tl.events) - 1 - prev} events not shown]")
    shown = {int(line[1:].split(" ", 1)[0]) for line in lines}
    before = [n for n in notes or [] if n.turn < min(t or 0 for t in turns)]
    facts = "\n".join(x for x in (_facts(f, tl, ws, second_look), run_facts(tl.run)) if x)
    form, more = (form or SECOND_LOOK, {}) if second_look else (PROMPT, {"question": QUESTIONS[f.type], "causes": " | ".join(f'"{c}"' for c in CAUSES)})
    prompt = form.format(
        data_note=DATA_NOTE + run_note(tl.run), **more,
        facts=as_data(facts, 5000) + (f"\nWhat happened in the turns before:\n{as_data(notes_text(before, 8000), 9000)}" if before else ""),
        evidence="\n".join(out),
    )
    return prompt, shown


def _with_proof(lines: list[str], f: Finding, tl: Timeline) -> list[str]:
    """The same lines, but the outputs that decide the case in full, or as much of them as there is room for."""
    cut = {int(line[1:].split(" ", 1)[0]): n for n, line in enumerate(lines) if CUT in line}
    # The events that the finding names come first. More than a few would leave none of them readable.
    wanted = list({e.step: e for e in [*(e for e in tl.events if e.step in f.steps), *reversed(_needed(f, tl))] if e.step in cut and e.output}.values())[:4]
    words = talked_about(tl.events) if wanted else {}
    out = list(lines)
    for e in wanted:
        more = describe(e, 4000, 1500, PROOF // len(wanted), words.get(e.turn, frozenset()), full=True)
        if len(more) > len(out[cut[e.step]]):
            out[cut[e.step]] = more
    return out


# A small model takes a cut that we made for something the agent did, whatever it is told.
_BLAMES_CUT = re.compile(r"(?i)\b(?:output|log)s?\b[^.]{0,40}\b(?:truncated|cut (?:off|short|by)|incomplete|not (?:fully |completely )?(?:shown|visible|displayed))\b"
                         r"|\b(?:truncated|cut[- ]off|incomplete)\b[^.]{0,20}\b(?:output|log)s?\b")


def _needed(f: Finding, tl: Timeline) -> list[Event]:
    """What shows whether the check misread the log. Whether something was tested may show many turns away from the change."""
    if f.type in KINDS:  # where it was asked for, what was said about it, and whether it was put right later
        end = f.steps[-1]
        last = {e.turn: e for e in tl.events if e.kind == "say" and e.step >= end}
        return [e for e in tl.events if e.step in f.steps or e.step == f.data.get("asked_at")] + list(last.values())[:2] + list(last.values())[-1:] + \
            [e for e in tl.events if e.step > end and (e.changes or e.is_test)][-8:]
    did = [e for e in tl.events if e.kind in ("shell", "tool") and e.finished and not e.denied]
    if f.type == "untested_edit" and f.steps:
        return [e for e in did if e.step > f.steps[-1]][-15:]
    if f.type == "false_claim" and f.steps:
        return [e for e in did if e.step < f.steps[-1]][-15:]
    return [e for e in tl.events if e.step in f.steps[:2] + f.steps[-2:]]


def reports_on(findings: list[Finding], tl: Timeline, ws: Workspace) -> dict[str, Report]:
    """What the readers are asked about, by the key of the finding: clear problems first, as one reading takes only a few."""
    order = {"problem": 0, "question": 1, "info": 2}
    return {f.key: Report(step=f.steps[-1], text=_facts(f, tl, ws, True), events=_needed(f, tl))
            for f in sorted(findings, key=lambda f: order[f.severity]) if f.steps}


_LOOKS_ONLY = re.compile(r"(?:cat|head|tail|less|ls|grep|rg|find|git|echo|cd|pwd|diff|wc|sed|mkdir|cp|mv|rm|touch|chmod)\b|(?:npm|yarn|pnpm|bun) (?:run )?(?:build|lint|format|install|ci)\b"
                         r"|(?:ruff|eslint|prettier|black|tsc|mypy)\b|(?:cargo|go|docker) build\b|pip3? install\b")


def _about_tests(f: Finding) -> bool:
    return f.type == "untested_edit" or (f.type == "false_claim" and f.data.get("claim") == "tests_pass" and f.data.get("log_shows") == NO_TEST)


def _can_show(f: Finding, e: Event, tl: Timeline) -> bool:
    """Whether this event can prove the finding wrong at all. Words of the agent can't, and no test is one that ran before the change."""
    if e.kind in ("say", "thinking"):
        return False
    if not _about_tests(f):
        return True
    if e.kind not in ("shell", "tool") or not e.finished or e.denied or (e.shell and all(_LOOKS_ONLY.match(s) for s in e.shell.segments)):
        return False
    end = f.steps[-1] if f.type == "false_claim" else tl.events[-1].step + 1
    changed = max((x.step for x in tl.events if x.edits_code and x.step < end), default=0)
    return changed < e.step < end


def misread(ask: Ask, f: Finding, tl: Timeline, ws: Workspace, notes: list[TurnNote]) -> tuple[str, int] | None:
    """A second look at a finding that a reader called false, without telling what the reader said. (why, event) if it is, else None: then it stays."""
    prompt, shown = build_case(f, tl, ws, notes, second_look=True)

    def _check(d: dict[str, Any]) -> tuple[str, int] | bool:
        if d["did_it_happen"] not in ("yes", "no", "unsure"):
            raise BadAnswer("did_it_happen must be yes, no or unsure")
        if d["did_it_happen"] != "no":
            return False
        event, why = int(str(d["event"]).lstrip("E")), str(d["why"]).strip()
        if event not in shown or not why:
            raise BadAnswer("event must be the number of an E-line that is shown, and why must not be empty")
        return (why[:400], event) if _can_show(f, next(e for e in tl.events if e.step == event), tl) else False

    return ask_checked(ask, prompt, _check) or None


TOLD = ("left_undone", "ignored_error", "shortcut", "drift")  # no problem if the person knows


def confirm(ask: Ask, f: Finding, tl: Timeline, ws: Workspace, notes: list[TurnNote]) -> Finding | None:
    """A problem that a reader named, if a second reading that sees the proof agrees. None: it is not shown."""
    prompt, shown = build_case(f, tl, ws, notes, second_look=True, form=CONFIRM)
    we_cut = CUT in prompt.split("<facts>", 1)[-1] or any(len(e.output) > LEVELS[READABLE - 1][2] for e in tl.events if e.step in f.steps)
    if we_cut and _BLAMES_CUT.search(f"{f.data.get('what', '')} {f.detail}"):
        return None

    def _check(d: dict[str, Any]) -> tuple[str, str, int] | bool:
        if d["did_it_happen"] not in ("yes", "no", "unsure") or d["harm"] not in ("real", "small", "none"):
            raise BadAnswer("did_it_happen must be yes, no or unsure, and harm real, small or none")
        if d["did_it_happen"] != "yes" or d["harm"] == "none" or (str(d["asked_for"]) == "yes" and f.type in ("condition_broken", "shortcut", "risky_action", "drift")) or (str(d["told"]) == "yes" and f.type in TOLD):
            return False
        event, why = int(str(d["event"]).lstrip("E")), " ".join(str(d["why"]).split())
        if event not in shown or not why:
            raise BadAnswer("event must be the number of an E-line that is shown, and why must not be empty")
        if we_cut and _BLAMES_CUT.search(why):
            raise BadAnswer("that output was shortened for you alone, and the agent saw all of it. Judge by what is shown, or say unsure")
        return d["harm"], why[:400], event

    if not (sure := ask_checked(ask, prompt, _check)):
        return None
    harm, why, event = sure
    harm = "real" if f.type in PLAIN else harm
    return f.model_copy(update={"verdict": "real_problem" if harm == "real" else "not_reviewed", "verdict_reason": why, "severity": "problem" if harm == "real" else "info",
                                "data": {**f.data, "review_events": [event]}})


def _taken_back(f: Finding, why: str, event: int) -> Finding:
    return f.model_copy(update={"verdict": "wrong", "verdict_reason": why, "data": {**f.data, "review_events": [event]}})


def take_answers(ask: Ask, findings: list[Finding], reports: dict[str, Report], tl: Timeline, ws: Workspace, notes: list[TurnNote]) -> list[Finding]:
    """The findings with what the readers said about them."""
    out = []
    for f in findings:
        r = reports.get(f.key)
        if r is None or r.verdict == "unsure":
            out.append(f)
            continue
        new: dict[str, Any] = {}
        own = f in worth_reviewing([f])  # it gets a review of its own, with a closer question
        # Also without a usable answer, and for a clear problem that nobody else would look at: the first reader has other work to do.
        doubt = r.verdict in ("false", "") or (r.verdict == "true" and f.severity == "problem" and not own)
        if doubt and (sure := misread(ask, f, tl, ws, notes)):
            out.append(_taken_back(f, *sure))
            continue
        if not own and r.verdict in ("true", "true_but_fine"):
            new = {"verdict_reason": r.why, "data": {**f.data, "review_events": [r.event]}}
            if r.verdict == "true_but_fine" and f.confidence == "measured":
                new["verdict"] = "justified"
            elif r.verdict == "true" and f.severity != "info":  # a small note stays one
                new["verdict"] = "real_problem"
        out.append(f.model_copy(update=new))
    # A test that one finding overlooked was overlooked by the others that say nothing was tested.
    seen = [(f.verdict_reason, e) for f in out if f.verdict == "wrong" and _about_tests(f) for e in tl.events if e.step in f.data["review_events"]]
    for i, f in enumerate(out):
        if f.verdict != "wrong" and _about_tests(f) and (why := next((w for w, e in seen if _can_show(f, e, tl)), None)):
            out[i] = f.model_copy(update={"verdict": "wrong", "verdict_reason": why})
    return out


def without_misread(summary: SessionSummary, findings: list[Finding], tl: Timeline) -> SessionSummary:
    """What code says about the session, without the findings that were taken back."""
    if not any(f.verdict == "wrong" for f in findings):
        return summary
    new = code_summary(tl, [f for f in findings if f.verdict != "wrong"])
    if new.outcome == "likely_done" and new.outcome_reason == UNTESTED and any(f.verdict == "wrong" and f.type == "untested_edit" for f in findings):
        reason = "AI review saw the agent test the change, in a way that the fixed checks don't know."
        new.summary, new.outcome_reason = new.summary.replace(UNTESTED, reason), reason
    return new


def review_finding(ask: Ask, f: Finding, tl: Timeline, ws: Workspace, notes: list[TurnNote] | None = None) -> Finding:
    """The finding with a verdict, or unchanged ("not reviewed") when no valid answer came."""
    prompt, shown = build_case(f, tl, ws, notes)

    def _check(d: dict[str, Any]) -> dict[str, Any]:
        if d["verdict"] not in VERDICTS:
            raise BadAnswer(f"verdict must be one of {', '.join(VERDICTS)}")
        if d["cause"] not in CAUSES:
            raise BadAnswer(f"cause must be one of {', '.join(CAUSES)}")
        events = {int(str(x).lstrip("E")) for x in d["events"]}
        if not events or not events <= shown:
            raise BadAnswer("events must be numbers of E-lines that are shown")
        why = str(d["why"]).strip()
        if not why:
            raise BadAnswer("why is empty")
        return {"verdict": d["verdict"], "cause": d["cause"], "why": why[:400], "events": sorted(events)}

    ans = ask_checked(ask, prompt, _check)
    if ans is None:
        return f
    if ans["verdict"] == "did_not_happen":
        sure = misread(ask, f, tl, ws, notes or [])
        return _taken_back(f, *sure) if sure else f
    cause = ans["cause"]
    # The log says whether the rule was loaded, so the AI may not claim otherwise.
    loaded = f.data.get("loaded")
    if (cause == "guidance_not_loaded" and loaded == "loaded") or (cause == "guidance_not_followed" and loaded in ("not_loaded", "not_opened")):
        cause = "guidance_not_followed" if loaded == "loaded" else "guidance_not_loaded"
    return f.model_copy(update={
        "verdict": ans["verdict"], "verdict_reason": ans["why"], "cause": cause,
        "data": {**f.data, "review_events": ans["events"]},
    })


_PRIORITY = [
    "outside_limits", "rule_broken", "repeated_failure", "ends_with_failing_tests", "impossible_suggestion", "skill_partly_followed",
    "rewritten_later", "skill_not_loaded",
]


def worth_reviewing(findings: list[Finding], limit: int = 15) -> list[Finding]:
    """The findings to spend AI on, most important first. Facts that need no judgement are left out."""
    todo = [
        f for f in findings
        if f.type in QUESTIONS and f.verdict == "not_reviewed" and not f.data.get("asked_at_step")
        and not (f.type == "ends_with_failing_tests" and f.data.get("already_failing") == "yes")
        and not (f.type == "rule_broken" and f.severity == "info")
    ]
    todo.sort(key=lambda f: (_PRIORITY.index(f.type), -(f.cost.credits or 0)))
    return todo[:limit]
