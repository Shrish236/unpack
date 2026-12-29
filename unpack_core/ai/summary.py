"""Tier 2: the outcome and numbers from code, the sentences and drift from AI."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from ..checks.rework import CORRECTION
from ..schema import Finding, SessionSummary, TurnNote
from ..timeline import Timeline
from . import (
    DATA_NOTE,
    Ask,
    BadAnswer,
    as_data,
    ask_checked,
    how_it_ran,
    needed,
    run_facts,
    run_note,
    unused,
)
from .problems import ASK, DID, FORM, PLAIN, Problem, read_problems
from .turns import LOOK, notes_text, overview, whole, with_look_ups

UNTESTED = "Code changed and the agent finished, but no test confirms it."


def code_summary(tl: Timeline, findings: list[Finding]) -> SessionSummary:
    """Everything that can be said without AI."""
    turns = [t for t in tl.turns if not t.get("copied")]
    events = [e for e in tl.events if e.turn not in tl.copied_turns]
    calls = [e for e in events if e.kind not in ("user", "say", "thinking", "note")]
    durations = [t["duration_ms"] for t in turns if t.get("duration_ms") is not None]
    peaks = [t["context_pct"] for t in turns if t.get("context_pct") is not None]
    outcome, reason = decide_outcome(tl, findings)
    first = next((e for e in events if e.kind == "user"), None)
    s = SessionSummary(
        outcome=outcome, outcome_reason=reason, turns=len(turns), credits=tl.total_credits(),
        duration_ms=sum(durations) if durations else None,
        human_corrections=sum(f.type == "human_correction" for f in findings), tool_calls=len(calls),
        failed_tool_calls=sum(e.failed and not e.denied for e in calls),
        files_changed=sorted({c.path for e in events for c in e.changes} | {p for s in tl.subagents for p in s["edits"]})[:500],
        context_peak_pct=max(peaks) if peaks else None,
        goal=first.text[:600] if first else "",
    )
    if tl.automatic:
        s.started_by, s.started_by_why = "program", "Kiro noted it." if tl.run.get("kind") != "automated" or not tl.run.get("tool") else f"{tl.run['tool']} noted it."
    elif acts := tl.person_acts():
        s.started_by, s.started_by_why = "person", f"Someone {' and '.join(acts)}."
    problems = list(dict.fromkeys(f.title for f in findings if f.severity == "problem"))[:3]
    done = f"{len(s.files_changed)} file{'' if len(s.files_changed) == 1 else 's'} changed" if s.files_changed else "no files changed"
    s.summary = f"{s.turns} turn{"" if s.turns == 1 else "s"}, {done}. {reason}" + (f" Problems: {'; '.join(problems)}." if problems else "")
    return s


def decide_outcome(tl: Timeline, findings: list[Finding]) -> tuple[Any, str]:
    """verified | likely_done | not_done | unknown, and why. Only code may say "verified"."""
    if not tl.complete or not tl.turns:
        return "unknown", "The session has not finished."
    last_turn = tl.turns[-1]
    if str(last_turn.get("stop_reason", "")).lower() in ("cancelled", "canceled", "aborted", "interrupted"):
        return "not_done", "The run was stopped." if tl.automatic else "The person stopped the last turn."
    if any(e.note == "error_shown" and e.turn == last_turn["turn"] for e in tl.events) and not tl.final_answer(last_turn["turn"]):
        return "not_done", "The last turn ended with an error."
    fails = next((f for f in findings if f.type == "ends_with_failing_tests"), None)
    if fails and fails.data.get("already_failing") == "no":
        return "not_done", "Tests that passed or failed differently before now fail."
    edits = [e for e in tl.events if e.edits_code]
    tests = [e for e in tl.events if e.is_test and e.finished]
    answered = tl.final_answer(last_turn["turn"]) is not None
    if edits and tests and tests[-1].step > edits[-1].step and tests[-1].shell and tests[-1].shell.test_result == "passed":
        if tl.subagents_changed_unknown or any(
            e.shell and not e.shell.understood and e.step > tests[-1].step for e in tl.events
        ):
            return "likely_done", "Tests passed, but later changes can't be seen in the log."
        last_result: dict[str, str] = {}
        for t in tests:
            if t.shell:
                last_result[t.shell.clean] = t.shell.test_result
        if "failed" in last_result.values():
            return "likely_done", "The last tests passed, but another test command last failed and was not run again."
        if tests[-1].shell.own_tests:  # nobody knows how much a script of its own really checks
            return "likely_done", "The agent's own test script passed after the last code change."
        return "verified", "Tests passed after the last code change."
    if fails:
        return "unknown", "Tests fail at the end, and it isn't known whether they failed before." if (
            fails.data.get("already_failing") == "unknown") else "Tests fail at the end, as they did before the first change."
    if edits and answered and any(e.tries_out and e.step > edits[-1].step for e in tl.events):
        return "likely_done", "The agent tried the change out by calling the running program. No test run confirms it."
    if edits and answered:
        return "likely_done", UNTESTED
    if answered and any(s["edits"] for s in tl.subagents):
        return "likely_done", "Subagents changed code and ran tests; whether those cover everything isn't known." if any(s["ran_tests"] for s in tl.subagents) else UNTESTED
    if answered:
        return "likely_done", "The agent finished with an answer."
    return "unknown", "The log doesn't show a clear end."


PROMPT = """Summarise a recorded AI coding session for the person who ran it. Use short, plain sentences.
{data_note}

Reply with only this JSON object:
{{"goal": "what the person wanted, one sentence",
 "summary": "what happened and how it ended, 2 to 4 sentences",
 "main_cause": "the main reason for any trouble, one sentence, or empty",
 "match": "done" | "partly" | "different" | "extra" | "unclear",
 "match_events": [E numbers that show it],
 "match_why": "one sentence",
 "likely_reason": "why the work strayed, one sentence, or empty",
 "corrections": [E numbers of PERSON messages that tell the agent its work was wrong or not wanted],
 "started_by": "person" | "program" | "unclear",
 "started_by_why": "the sign that shows it, one sentence",
 "checks": {checks},
 "missed": ["a kind of problem visible here that is in no other list"],
 "look": []{unneeded_form}{unused_form}}}

- "match" compares the final work with the person's latest wishes. "done": it does what was asked. "partly": some of the request is
  undone and the agent didn't say so. "different": it did something else instead, or
  gave a wrong result. "extra": it changed things nobody asked for, or that
  the person had ruled out, even if everything else is done.
- If the person changed the request, compare with the changed request; that is not straying. Tests, imports, or a small helper that the
  request needs are not "extra". If the agent plainly said what it left out or did another way, and why, that is "done". If the
  person asked to undo the work, undone is "done". A tool that failed is not straying if the agent said so.
- "started_by" says who ran the session. "program": a workflow, a script or another agent gave it complete instructions and let it run from
  start to end. "person": someone sat there and led it. Signs of a program: one message that says everything, wording made for a machine (a
  role, fixed steps, a required output format, slots filled in), the same instructions in other sessions, sessions right after each other or at
  the same time. Signs of a person: messages that react to the agent's work, a casual or unfinished request, irregular waits, stepping in.
  One message alone proves nothing, as people also ask for one thing and leave: say "unclear" if nothing else points either way.
  PERSON lines carry that name in both cases. If you answer "program", write "the instructions" and not "the person" in your sentences.
- Failing tests alone are not "partly". They count only if the person asked to make those tests pass, or the agent's own change broke them.
- Polite wording can still be a correction ("Hmm, it should be a percentage"). A new or next request is not a correction.
- Don't state numbers that aren't in the text below. Don't call the work verified or tested unless a test run below passed, or requests
  to a server below show it; then say that it was tried out that way.
- Don't say that the agent looked at nothing, or answered from general knowledge, unless the evidence shows it.{look}
{ask}
  You see the whole session, so look above all for what shows only across turns: a condition or a request from an early turn that was lost later, one early
  mistake behind much later work, the same trouble in several turns. Don't repeat the known problems below.
- "missed": at most 2, usually empty.{unneeded}{unused}

<facts>
Outcome decided by code: {outcome} ({reason})
Files changed: {files}
Known problems: {problems}
How it was run: {how}{files_loaded}{not_loaded}
</facts>
<evidence>
{timeline}
</evidence>"""


def evidence(tl: Timeline, notes: list[TurnNote], findings: list[Finding]) -> str:
    """The whole session if it fits, else an overview of every turn."""
    text = whole(tl)
    if text is None:
        text = overview(tl, notes, findings)
    elif notes:
        text += "\n\nNotes of another reader:\n" + as_data(notes_text(notes), 17_000)
    if loaded := sorted(tl.loaded_guidance()):
        text += "\n[Rules and skills the agent was given: " + as_data(", ".join(loaded), 1000) + "]"
    return text


def ai_summary(ask: Ask, tl: Timeline, findings: list[Finding], base: SessionSummary,
               notes: list[TurnNote] | None = None, found: list[Problem] | None = None,
               check: Callable[[Finding], bool] = lambda _: True, given: list[dict[str, Any]] | None = None,
               skills: list[dict[str, Any]] | None = None) -> tuple[SessionSummary, list[Finding]] | None:
    """The summary with AI sentences, plus those drift and correction findings that `check` agrees with. None when no valid answer came.
    `given`: the rules and skills to ask about, see needed.py. `skills`: those that were not loaded, see unused.py; what is found there still needs a review."""
    timeline = evidence(tl, notes or [], findings)
    problems = "; ".join(f.title for f in findings if f.severity != "question")[:1500] or "none"
    prompt = PROMPT.format(
        data_note=DATA_NOTE + run_note(tl.run), outcome=base.outcome, reason=base.outcome_reason,
        files=", ".join(base.files_changed[:30]) or "none", problems=as_data(problems, 1500), timeline=timeline, how=how_it_ran(tl), ask=ASK, checks=FORM,
        unneeded_form=needed.FORM if given else "", unneeded=needed.ASK if given else "", files_loaded=needed.listed(given) if given else "",
        unused_form=unused.FORM if skills else "", unused=unused.ASK if skills else "", not_loaded=unused.listed(skills) if skills else "",
        look=LOOK.format(notes=", and there is a note of another reader on each turn" if notes else ""),
    )
    if tl.run:
        prompt = prompt.replace("<facts>\n", f"<facts>\n{run_facts(tl.run)}\n", 1)
    seen: list[str] = []  # what was looked up
    spotted: list[Problem] = []
    steps = {e.step for e in tl.events}
    users = {e.step: e for e in tl.users() if e.turn not in tl.copied_turns and not e.by_program}
    opening = tl.users()[0].step if tl.users() else 0

    def _ids(raw: Any) -> list[int]:
        return sorted({int(str(x).lstrip("E")) for x in raw or []})

    def _check(d: dict[str, Any]) -> dict[str, Any]:
        texts = {k: str(d.get(k) or "").strip() for k in ("goal", "summary", "main_cause", "match_why", "likely_reason")}
        by = str(d.get("started_by") or "unclear")
        if by not in ("person", "program", "unclear"):
            raise BadAnswer("started_by has an unknown value")
        texts["started_by_why"] = str(d.get("started_by_why") or "").strip()[:400]
        if not texts["goal"] or not texts["summary"]:
            raise BadAnswer("goal and summary must not be empty")
        invented = set(re.findall(r"\d+", " ".join(texts.values()))) - set(re.findall(r"\d+", "".join((prompt, *seen))))
        if invented:
            raise BadAnswer(f"these numbers are not in the text: {', '.join(sorted(invented)[:5])}")
        if d["match"] not in ("done", "partly", "different", "extra", "unclear"):
            raise BadAnswer("match has an unknown value")
        events = _ids(d.get("match_events"))
        shown = steps & {int(x) for text in (prompt, *seen) for x in re.findall(r"\bE(\d+)", text)}
        if not set(events) <= shown or (d["match"] in ("partly", "different", "extra") and not events):
            raise BadAnswer("match_events must be numbers of E-lines that are shown")
        missed = [str(m)[:300] for m in d.get("missed") or [] if str(m).strip()][:2]
        spotted[:] = read_problems(d.get("checks"), tl, shown)
        return {**texts, "started_by": by, "match": d["match"], "events": events, "missed": missed,
                "unneeded": needed.read_unneeded(d.get("unneeded"), given or []),
                "unused": unused.read_unused(d.get("unused_skills"), skills or [], tl, shown),
                "corrections": [s for s in _ids(d.get("corrections")) if s in users and s != opening]}

    ans = ask_checked(with_look_ups(ask, tl, seen), prompt, _check)
    if ans is None:
        return None
    if found is not None:
        found += spotted
    out = base.model_copy(update={
        "goal": ans["goal"][:600], "summary": ans["summary"][:2000], "main_cause": ans["main_cause"][:600], "written_by": "ai",
        "check_ideas": ans["missed"],
    })
    if not base.started_by:  # what code knows is not up for judgement
        out.started_by, out.started_by_why = ans["started_by"], ans["started_by_why"]
    extra: list[Finding] = []
    said = any(p.kind in PLAIN for p in spotted) or any(f.type in (*PLAIN, "outside_limits") and f.severity == "problem" for f in findings)
    did = any(e.kind in DID for e in tl.events if e.step in ans["events"])  # an offer or an answer changes nothing
    if (ans["match"] in ("partly", "different") or (ans["match"] == "extra" and did)) and not said:  # the closer finding says it better
        title = {"partly": "Part of the request was left undone", "different": "The work strayed from the request",
                 "extra": "More was changed than the person asked for"}[ans["match"]]
        drift = Finding(
            type="drift", check="drift", check_version=1, title=title, detail=ans["match_why"][:2000], target=ans["match"],
            steps=ans["events"][:200], turn=next(e.turn for e in tl.events if e.step == ans["events"][-1]),
            confidence="ai_review", verdict="real_problem", verdict_reason=ans["match_why"][:1000],
            data={"kind": ans["match"], "likely_reason": ans["likely_reason"][:500]},
        )
        if check(drift):
            extra.append(drift)
        if extra and ans["match"] == "different" and out.outcome == "likely_done":
            out = out.model_copy(update={"outcome": "not_done", "outcome_reason": "AI review: the work strayed from the request."})
    already = {s for f in findings if f.type == "human_correction" for s in f.steps}
    for step in ans["corrections"]:
        if step not in already and not CORRECTION.search(users[step].text):
            polite = Finding(
                type="human_correction", check="polite_correction", check_version=1, title="The person corrected the agent",
                detail=users[step].text[:600], target="polite", steps=[step], turn=users[step].turn, confidence="ai_review",
                verdict="real_problem", data={"how": "polite"},
            )
            if check(polite):
                extra.append(polite)
    extra += ans["unneeded"] + ans["unused"]
    out.human_corrections += sum(f.type == "human_correction" for f in extra)
    return out, extra
