"""Tier 1: one small case file per problem, and a verdict that code checks."""

from __future__ import annotations

from typing import Any

from ..rules import split_rules
from ..schema import Finding, TurnNote
from ..timeline import Event, Timeline
from ..workspace import Workspace
from . import DATA_NOTE, Ask, BadAnswer, as_data, ask_checked, run_facts, run_note
from .turns import LEVELS, describe, fit, notes_text

MAX_CASE = 30_000
VERDICTS = ("real_problem", "justified", "not_enough_evidence")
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
    "skill_not_loaded": "A written skill may match the request, and the agent did not load it. Answer real_problem if the request is the kind of "
                        "work the skill describes (its steps were then missed). Answer justified only if the skill is about "
                        "something else, or the person said not to use it.",
    "skill_partly_followed": "The agent loaded a skill but left out some of its steps. Is that a real problem, or did the person rule "
                             "those steps out or make them unnecessary?",
    "rewritten_later": "Work from one turn was mostly rewritten later. Was that avoidable (the agent misread a clear request), or "
                       "justified (the person changed their mind or added new information)?",
    "impossible_suggestion": "The final answer tells the person to use something that code could not find in the repository. Is the "
                             "person misled, or does the answer make clear that it doesn't exist yet?",
}

PROMPT = """You check ONE question about a recorded AI coding session. Code already measured the facts below; don't question them.
{data_note}

Question: {question}

Reply with only this JSON object:
{{"verdict": "real_problem" | "justified" | "not_enough_evidence",
 "cause": {causes},
 "why": "one plain sentence of at most 30 words",
 "events": [numbers of the E-lines that support your verdict]}}

Rules:
- If the person asked for the very thing in question, the verdict is "justified". Asking for the task itself is not enough.
- Use "not_enough_evidence" when the evidence doesn't settle it. Don't guess.
- "events" may hold only numbers shown as E<number> below, and at least one.

<facts>
{facts}
</facts>
<evidence>
{evidence}
</evidence>"""


def _facts(f: Finding, tl: Timeline, ws: Workspace) -> str:
    lines = [f.title, f.detail]
    rule = f.data.get("rule")
    if rule:
        loaded = {"loaded": "yes, before the action", "not_loaded": "no record of it", "unknown": "not known"}[f.data["loaded"]]
        lines.append(f"Rule text: {rule['text']} (from {rule['path']} line {rule['line']}). Given to the agent: {loaded}.")
        for item in ws.guidance:
            if item["path"] == rule["path"]:
                near = [r.text for r in split_rules(item) if abs(r.line - rule["line"]) == 1]
                if near:
                    lines.append("Rules next to it: " + " / ".join(near)[:400])
    if f.type.startswith("skill_"):
        for item in ws.guidance:
            if item.get("kind") == "skill" and item["name"] == f.target:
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


def build_case(f: Finding, tl: Timeline, ws: Workspace, notes: list[TurnNote] | None = None) -> tuple[str, set[int]]:
    """The full prompt and the event numbers it shows: every event of the turns the problem is in, what the reviewer needs from
    other turns, and what happened before."""
    wanted = {id(e) for e in case_events(f, tl)}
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
    facts = "\n".join(x for x in (_facts(f, tl, ws), run_facts(tl.run)) if x)
    prompt = PROMPT.format(
        data_note=DATA_NOTE + run_note(tl.run), question=QUESTIONS[f.type], causes=" | ".join(f'"{c}"' for c in CAUSES),
        facts=as_data(facts, 5000) + (f"\nWhat happened in the turns before:\n{as_data(notes_text(before, 8000), 9000)}" if before else ""),
        evidence="\n".join(out),
    )
    return prompt, shown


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
    cause = ans["cause"]
    # The log says whether the rule was loaded, so the AI may not claim otherwise.
    loaded = f.data.get("loaded")
    if (cause == "guidance_not_loaded" and loaded == "loaded") or (cause == "guidance_not_followed" and loaded == "not_loaded"):
        cause = {"loaded": "guidance_not_followed", "not_loaded": "guidance_not_loaded"}[loaded]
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
