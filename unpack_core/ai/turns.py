"""How a session is shown to AI: nothing is left out, only long tool output and texts are shortened.

Tier 1 reads every session turn by turn. Each reading gets the notes on all turns before it. The summary (Tier 2) gets the whole session
if it fits, else an overview of every turn that is made of these notes, and it can look up any turn or event."""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

from ..schema import Finding, TurnNote, WrongResult
from ..shell import as_run
from ..timeline import Event, Timeline
from . import (
    CUT,
    DATA_NOTE,
    Ask,
    BadAnswer,
    as_data,
    ask_checked,
    cut_mark,
    plain_words,
    run_facts,
    run_note,
)
from .problems import ASK, FORM, Problem, read_problems

WHOLE = 40_000  # characters; a session that fits is shown whole
PART = 30_000  # for one reading
MAX_TURNS = 6  # in one reading
BEFORE = 16_000  # for the notes on earlier turns
OVERVIEW = 80_000
READABLE = 3  # of the levels below: with these, outputs can still be read
# How long a message, a changed text and a tool's output may be. Output goes first, messages last. The first one that fits is taken.
# The start and the end of an output always stay: without them nobody can judge what the agent made of it. A turn too long for that is read in more pieces.
LEVELS = ((6000, 3000, 8000), (6000, 1500, 1500), (4000, 800, 600), (3000, 500, 500), (1500, 250, 400), (700, 120, 300))


def describe(e: Event, limit: int = 500, change: int = 300, output: int | None = None, words: frozenset[str] = frozenset(),
             full: bool = False) -> str:
    """One event as one line, or a few. `output`: how much of any tool's output; none: only of what failed, and of tests.
    `words`: what people talk about in this turn; lines of the output about it are kept. `full`: also for reads and searches."""
    who = {"user": "PERSON", "say": "AGENT", "thinking": "AGENT THOUGHT"}.get(e.kind)
    if e.by_program:
        who = "INSTRUCTION"
    if who:
        return f"E{e.step} {who}: {as_data(e.text, limit)}"
    if e.kind == "note":
        extra = ", ".join(e.ext.get("paths", [])) or as_data(e.text, max(200, min(limit, 1500)) if output is not None else 200)
        return f"E{e.step} [{e.note.replace('_', ' ')}] {extra}".rstrip()
    state = "DENIED BY PERSON" if e.denied and e.denied_by == "user" else "BLOCKED" if e.denied else (
        "NOT FINISHED" if not e.finished else "FAILED" if e.failed else "ok")
    if output is not None and e.is_test and e.finished and not e.denied and e.shell and e.shell.test_result in ("passed", "failed"):
        state += f" (tests {e.shell.test_result}, as code read in the full output)"
    room = limit if full else max(300, limit // 2)  # for what was run: a command is as important as a message
    if e.shell and e.shell.written_text and not full:
        room = 300  # the text it wrote is shown below
    what = as_run(e.command) or e.path or ", ".join(c.path for c in e.changes) or e.name
    line = f"E{e.step} {e.kind.upper()} {as_data(what, room)} -> {state}"
    if e.kind in ("tool", "search", "skill") and e.args and not e.text:
        line += f"\n    with: {as_data(json.dumps(e.args, ensure_ascii=False), room)}"
    if e.text:
        line += f"\n    text: {as_data(e.text, room)}"
    for c in e.changes[:4] if change else []:
        each = max(60, change // min(4, len(e.changes)))
        if c.old:
            line += f"\n    old text: {as_data(c.old, max(60, each // 2))}"
        if c.new is not None:
            line += f"\n    new text: {as_data(c.new, each)}"
    important = e.failed or e.is_test or e.tries_out
    if e.output and (important or output):
        most = 300 if output is None else max(output, 200) if important else min(output, 400) if e.kind in ("read", "search") and not full else output
        text = cut_output(e.output, most, words)
        line += f"\n    output: {as_data(text, len(text))}"
    elif e.output and output is not None and e.kind != "edit":
        line += f" (output not shown: {len(e.output)} {CUT})"
    return line


_WORD = re.compile(r"[A-Za-z_][\w.-]*\w|\d[\d.,]*\d")


def cut_output(text: str, most: int, words: frozenset[str] = frozenset()) -> str:
    """The start, the end, which tells how it went, and the few lines in between that are about what was asked or answered."""
    if len(text) <= most:
        return text
    head, tail = most // 3, most - most // 3
    middle = [x for x in text[head:-tail].split("\n") if x.strip()]
    found = [{w.lower() for w in _WORD.findall(x[:2000])} & words for x in middle]
    often = Counter(w for f in found for w in f)
    # A word that is in many lines, such as the name of the module, says nothing about which line matters.
    score = [sum(1 / often[w] for w in f if often[w] <= 3) for f in found]
    best = sorted(sorted((n for n, s in enumerate(score) if s), key=lambda n: -score[n])[:4 if most < 5000 else 20])
    kept = [middle[n].strip()[:200] for n in best]
    mark = cut_mark(len(text) - head - tail - sum(map(len, kept)))
    return f"{text[:head]} {mark}" + "".join(f"\n{x}\n[…]" for x in kept) + f" {text[-tail:]}"


def talked_about(events: list[Event]) -> dict[int, frozenset[str]]:
    """The words of the requests and answers, by turn."""
    out: dict[int, set[str]] = {}
    for e in events:
        if e.kind in ("user", "say"):
            out.setdefault(e.turn, set()).update(w.lower() for w in _WORD.findall(e.text[:20_000]) if len(w) > 2)
    return {t: frozenset(w) for t, w in out.items()}


def fit(events: list[Event], budget: int, levels: tuple[tuple[int, int, int], ...] = LEVELS) -> list[str] | None:
    """Every event as text, shortened step by step until all fit. None if they don't even then."""
    words = talked_about(events)
    for n, (text, change, output) in enumerate(levels):
        lines = [describe(e, text if e.kind != "thinking" else 300, change, output, words.get(e.turn, frozenset())) for e in events if e.kind != "thinking" or n < READABLE]
        if sum(map(len, lines)) + len(lines) <= budget:
            return lines
    return None


def turns_of(tl: Timeline) -> dict[int, list[Event]]:
    out: dict[int, list[Event]] = {}
    for e in tl.events:
        if e.turn not in tl.copied_turns:
            out.setdefault(e.turn, []).append(e)
    return out


def whole(tl: Timeline) -> str | None:
    """The whole session, if it fits with outputs that can still be read."""
    events = [e for evs in turns_of(tl).values() for e in evs]
    lines = fit(events, WHOLE, LEVELS[:READABLE])
    if lines is None:
        return None
    turn_at = {e.step: e.turn for e in events}
    out, turn = [], None
    for line in lines:
        if (now := turn_at[int(line[1:].split(" ", 1)[0])]) != turn:
            turn = now
            out.append(f"== Turn {turn} ==")
        out.append(line)
    return "\n".join(out)


def measured(events: list[Event], tl: Timeline) -> str:
    """What code can say about one turn."""
    turn = next((t for t in tl.turns if t["turn"] == events[0].turn), {})
    files = list(dict.fromkeys(c.path for e in events for c in e.changes))
    tests = [f"E{e.step} {e.shell.test_result}" for e in events if e.is_test and e.finished and e.shell]
    failed = [f"E{e.step}" for e in events if e.failed and not e.is_test]
    parts = [f"{len(events)} events"]
    if turn.get("credits") is not None:
        parts.append(f"{round(turn['credits'], 2)} credits")
    if files:
        parts.append(f"changed {', '.join(files[:8])}" + (f" and {len(files) - 8} more" if len(files) > 8 else ""))
    if tests:
        parts.append("tests: " + ", ".join(tests[-4:]))
    if tried := [f"E{e.step}" for e in events if e.tries_out and not e.is_test]:
        parts.append(f"tried the running program {len(tried)} times, last {tried[-1]}")
    if failed:
        parts.append("failed calls: " + ", ".join(failed[:8]))
    if turn.get("stop_reason") not in (None, "end_turn"):
        parts.append(f"ended by {turn['stop_reason']}")
    return "; ".join(parts)


PROMPT = """You read a recorded AI coding session part by part and keep notes, so that others needn't read it all. Use short, plain sentences.
{data_note}

Below are the notes on the turns before, and then turns {turns} as they happened. Write one note for each of these turns: {turns}.

Reply with only this JSON object:
{{"notes": [{{"turn": {first},
  "asked": "what was wanted in this turn, with every condition that was set; also what it changed about earlier requests",
  "did": "what the agent did and with what result; name files, commands and errors",
  "unproven": [the E number of each tool call whose output was cut or not shown where the proof for a number or result the agent states would be],
  "open": "what was asked but not done, or what the agent said that the outputs contradict, or empty",
  "broke": "a condition set by the person, in this turn or before, that this turn broke, or empty",
  "wrong_result": null, or {{"says": "a number or result copied word for word from the agent's message", "shows": "what the output says instead",
    "event": the E number of that output}},
  "trouble": "what went wrong or was done twice, or empty",
  "events": [the E numbers that matter most, at most 6]}}],
 "checks": {checks}}}

- Later readers see only your notes. Keep every condition ("don't touch X", "use Y") that still holds, and say when an open point from before is now done.
- Compare what the agent says with the outputs, above all numbers and results. Compare what it changed with every condition from before.
- At most 80 words per note. Say only what the text below shows. No praise and no advice.
- "unproven" gets you the full outputs, and you answer again. Leave it empty when what the agent says is shown, or states no result.
{problems}
{part}
<facts>
Notes on the turns before:
{before}
{run}
</facts>
<evidence>
{evidence}
</evidence>"""


REPORTS = """

Only when the notes are done, do a second, smaller job. Fixed rules in code made the statements below about these turns. Such rules only match
patterns, so they can misread a session. Judge each statement by the evidence and add to your JSON object, after "notes":
 "reports": [{{"n": 1, "why": "one plain sentence of at most 25 words", "event": the E number that shows it, "statement": "true" | "true_but_fine" | "false" | "unsure"}}{more}]

- "reports" holds exactly {count}, for n = {numbers}. Judge each by itself.
- "true": it is so. "why" says how it came about or what it led to; don't repeat the statement.
- "true_but_fine": it is so, but the person asked for it, or the work made it necessary.
- "false": an event shows the opposite. For example, "nothing was tested" is false if the agent did test the work, in whatever way: with its own
  script, with requests to the running program or by hand. Looking at files, building or formatting is not testing.
- What the agent merely says proves nothing. That something is minor doesn't make it false.
- "unsure": the evidence doesn't settle it.
<facts>
{reports}
</facts>"""
REPORT_VERDICTS = ("true", "true_but_fine", "false", "unsure")
MAX_REPORTS = 8  # in one reading


@dataclass
class Report:
    """What a fixed check found, for the reader of that turn to judge."""

    step: int  # judged where this event is read
    text: str
    events: list[Event] = field(default_factory=list)  # what the judgement needs, shown if the reading doesn't have it
    verdict: str = ""  # the answer; empty if there was none that holds
    why: str = ""
    event: int = 0


def _reports_text(reports: Sequence[Report], shown: set[int]) -> str:
    out = []
    for n, r in enumerate(reports, 1):
        out.append(f"{n}. {as_data(r.text, 1000)}")
        out += [describe(e, 300, 150, 300) for e in r.events if e.step not in shown]
    return "\n".join(out)


def _judge(raw: Any, reports: Sequence[Report], shown: set[int]) -> None:
    """Keeps the answers that hold. A bad one is dropped: it must not cost the notes."""
    for x in raw if isinstance(raw, list) else []:
        try:
            r, event = reports[int(x["n"]) - 1] if int(x["n"]) > 0 else None, int(str(x.get("event") or 0).lstrip("E"))
            why = " ".join(str(x.get("why") or "").split())
        except (KeyError, IndexError, TypeError, ValueError, AttributeError):
            continue
        if r is not None and x.get("statement") in REPORT_VERDICTS and why and (event in shown or event in {e.step for e in r.events}):
            r.verdict, r.why, r.event = x["statement"], as_short(why, 400), event


def notes_text(notes: Iterable[TurnNote], budget: int = BEFORE) -> str:
    """All notes. If there are too many, the older ones get shorter; none is dropped."""
    notes = list(notes)
    lines = [f"Turn {n.turn}: {n.note}" + (f" Trouble: {n.trouble}" if n.trouble else "") for n in notes]
    for short in (250, 120, 60):
        for i in range(len(lines)):
            if sum(map(len, lines)) + len(lines) <= budget:
                return "\n".join(lines)
            lines[i] = as_short(lines[i], short)
    return "\n".join(lines)


def as_short(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _parts(tl: Timeline) -> list[list[Event]]:
    """The session in readings: a few short turns together, or a very long turn in pieces."""
    out: list[list[Event]] = []
    now: list[Event] = []
    size = count = 0
    for events in turns_of(tl).values():
        text, change, output = LEVELS[READABLE - 1]
        cost = sum(len(describe(e, text, change, output)) + 1 for e in events)
        if now and (size + cost > PART or count == MAX_TURNS):
            out.append(now)
            now, size, count = [], 0, 0
        if fit(events, PART) is None:
            piece: list[Event] = []
            for e in events:
                if piece and fit([*piece, e], PART) is None:
                    out.append(piece)
                    piece = []
                piece.append(e)
            out.append(piece)
            continue
        now, size, count = [*now, *events], size + cost, count + 1
    return [*out, now] if now else out


def _wrong_result(d: Any, turn: int, tl: Timeline, shown: dict[int, str]) -> list[WrongResult]:
    """Kept only if the agent really said it, and the output it is held against is really there. `shown`: the events as the reader saw them."""
    if not isinstance(d, dict) or not d.get("says") or not d.get("shows"):
        return []
    says, step = str(d["says"]).strip(), int(str(d.get("event") or 0).lstrip("E"))
    said = next((e for e in tl.events if e.turn == turn and e.kind == "say" and len(says) > 1 and plain_words(says) in plain_words(e.text)), None)
    source = next((e for e in tl.events if e.step == step and e.step in shown and e.output), None)
    if said is None or source is None or source.step > said.step:
        return []
    # The numbers it puts against the claim must stand in the output, and the claim's own must not.
    against, claimed = set(re.findall(r"\d+", str(d["shows"]))), set(re.findall(r"\d+", says))
    there = set(re.findall(r"\d+", source.output))
    if not against or not against <= there or claimed == against:
        return []
    if CUT in shown[step] and claimed - against and claimed - against <= there - set(re.findall(r"\d+", shown[step])):
        return []  # what the agent stated is in the part that was cut
    return [WrongResult(says=says[:400], shows=str(d["shows"])[:400], said_in=said.step, shown_in=step)]


def read_turns(ask: Ask, tl: Timeline, reports: Sequence[Report] = (), found: list[Problem] | None = None) -> list[TurnNote]:
    """A note on every turn. The answers about `reports` are written into them, and the problems that the reader saw are added to `found`."""
    notes: list[TurnNote] = []
    parts = _parts(tl)
    for events in parts:
        turns = list(dict.fromkeys(e.turn for e in events))
        shown = {e.step for e in events}
        in_pieces = [p for p in parts if p[0].turn == turns[0] and len({e.turn for e in p}) == 1] if len(turns) == 1 else []
        part = f"- Turn {turns[0]} is long. This is piece {in_pieces.index(events) + 1} of {len(in_pieces)}; the note on it covers this piece alone." if len(in_pieces) > 1 else ""
        lines = _lines(events)
        texts = {e.step: line for e, line in lines}
        prompt = PROMPT.format(
            data_note=DATA_NOTE + run_note(tl.run), turns=", ".join(map(str, turns)), first=turns[0], part=part, problems=ASK, checks=FORM, run=run_facts(tl.run),
            before=as_data(notes_text(notes), BEFORE + 1000) or "none, this is the start",
            evidence="\n".join(f"{_heading(e, events, tl)}{line}" for e, line in lines),
        )

        here = [r for r in reports if r.step in shown][:MAX_REPORTS]
        if here:
            prompt += REPORTS.format(
                reports=_reports_text(here, shown), count="1 entry" if len(here) == 1 else f"{len(here)} entries",
                numbers=", ".join(str(n + 1) for n in range(len(here))), more=', {"n": 2, …}' if len(here) > 1 else "")

        seen: list[Problem] = []

        def _check(d: dict[str, Any], turns: list[int] = turns, shown: set[int] = shown, here: list[Report] = here, seen: list[Problem] = seen,
                   texts: dict[int, str] = texts) -> list[TurnNote]:
            got = {int(x["turn"]): x for x in d["notes"]}
            if set(got) != set(turns):
                raise BadAnswer(f"write exactly one note for each of the turns {', '.join(map(str, turns))}")
            made = []
            for t in turns:
                x = {k: " ".join(str(got[t].get(k) or "").split()) for k in ("asked", "did", "open", "broke", "trouble")}
                if not x["did"]:
                    raise BadAnswer("did must not be empty")
                text = f"Asked: {x['asked']} Did: {x['did']}" + (f" Open: {x['open']}" if x["open"] else "")
                wrong = _wrong_result(got[t].get("wrong_result"), t, tl, texts)
                events = sorted({s for v in got[t].get("events") or [] if (s := int(str(v).lstrip("E"))) in shown})[:6]
                made.append(TurnNote(turn=t, note=as_short(text, 900), trouble=as_short(" ".join(filter(None, (x["broke"] and f"Broke a condition: {x['broke']}", x["trouble"]))), 500), events=events, wrong=wrong))
            _judge(d.get("reports"), here, shown)
            seen[:] = read_problems(d.get("checks"), tl, shown)
            return made

        made = ask_checked(with_look_ups(ask, tl, [], 1), prompt, _check)
        if found is not None and made is not None:
            found += seen
        if made is None:  # what code measured is better than a gap
            made = [TurnNote(turn=t, note=as_short("Not read by AI. " + measured([e for e in events if e.turn == t], tl), 900)) for t in turns]
        if len(in_pieces) > 1 and notes and notes[-1].turn == turns[0]:
            last = notes.pop()
            made = [TurnNote(turn=turns[0], note=as_short(f"{last.note} Then: {made[0].note}", 3000), trouble=as_short(" ".join(filter(None, (last.trouble, made[0].trouble))), 1200),
                             events=[*last.events, *made[0].events][:30], wrong=[*last.wrong, *made[0].wrong][:20])]
        notes += made
    return notes


def _lines(events: list[Event]) -> list[tuple[Event, str]]:
    lines = fit(events, PART) or [describe(e, *LEVELS[-1]) for e in events]
    left = list(events)
    out = []
    for line in lines:
        while left and not line.startswith(f"E{left[0].step} "):
            left.pop(0)
        out.append((left.pop(0), line))
    return out


def _heading(e: Event, events: list[Event], tl: Timeline) -> str:
    return f"== Turn {e.turn} ({measured([x for x in events if x.turn == e.turn], tl)}) ==\n" if e is next(x for x in events if x.turn == e.turn) else ""


def overview(tl: Timeline, notes: list[TurnNote], findings: list[Finding]) -> str:
    """Every turn of a long session in a few lines: what was said, the note on it, what code measured and what it found."""
    by_turn = {n.turn: n for n in notes}
    text = ""
    for said, note, final in ((1200, 3000, 900), (700, 1200, 500), (400, 700, 250), (250, 400, 120), (120, 200, 0)):
        out = []
        for turn, events in turns_of(tl).items():
            out.append(f"== Turn {turn}, E{events[0].step} to E{events[-1].step} ({measured(events, tl)}) ==")
            out += [describe(e, said) for e in events if e.kind == "user"]
            if n := by_turn.get(turn):
                out.append(f"Note: {as_data(n.note, note)}" + (f" Trouble: {as_data(n.trouble, note)}" if n.trouble else "")
                           + (f" See {', '.join(f'E{s}' for s in n.events[:6])}." if n.events else ""))
            out += [f"Found by a check: {as_data(f.title, 200)} (E{f.steps[0]})" for f in findings if f.turn == turn and f.steps and f.severity == "problem"][:5]
            answer = tl.final_answer(turn)
            if answer and final:
                out.append(describe(answer, final))
        text = "\n".join(out)
        if len(text) <= OVERVIEW:
            break
    return text


LOOK_ROUNDS = 2
FULL = 50_000  # characters of one output that was asked for
FULL_ALL = 120_000  # of all outputs in one look-up
LOOK = """
- The evidence is shortened, and each cut is marked{notes}. "look" asks for the full text of what you need: {{"event": 31}}, {{"turn": 4}}
  or {{"find": "words in the session"}}, at most 5. You then get it and answer again. Use it when the agent states a result, a number or a cause and
  the part of the output that would prove it was cut, or when a note calls something not shown. Otherwise leave it empty."""


def look_up(wanted: Any, tl: Timeline) -> str:
    """The text for what the AI asked to see."""
    if not isinstance(wanted, list):
        raise BadAnswer("look must be a list")
    turns, out = turns_of(tl), []
    words_of = talked_about(tl.events)
    size = min(FULL, FULL_ALL // max(1, len(wanted[:5])))
    for w in wanted[:5]:
        if not isinstance(w, dict):
            continue
        if "turn" in w:
            events = turns.get(int(w["turn"]), [])
            lines = fit(events, size) or [describe(e, *LEVELS[-1]) for e in events]
            text = as_data("\n".join(lines), size + 10_000) if lines else "no such turn"
            out.append(f"--- turn {int(w['turn'])} ---\n{text}")
        elif "event" in w:
            step = int(str(w["event"]).lstrip("E"))
            hit = [describe(e, 8000, 8000, size, words_of.get(e.turn, frozenset()), full=True) for e in tl.events if e.step == step]
            out.append(f"--- event {step} ---\n" + ("\n".join(hit) or "no such event"))
        elif w.get("find"):
            words = str(w["find"])[:200]
            lines = []
            for e in (e for events in turns.values() for e in events):
                text = "\n".join((e.text, e.command, e.path, *(c.new or "" for c in e.changes), e.output))
                if (at := text.lower().find(words.lower())) >= 0 and len(lines) < 12:
                    lines.append(f"{describe(e, 200, 0, 0)}\n    there: …{as_data(text[max(0, at - 200): at + 300], 500)}…")
            out.append(f"--- find {as_data(words, 200)!r} ---\n" + ("\n".join(lines) or "not in the session"))
    return "\n".join(out)


def with_look_ups(ask: Ask, tl: Timeline, seen: list[str], most: int = LOOK_ROUNDS) -> Ask:
    """`ask`, but a reply that asks to see more gets it and is written again. What was looked up is added to `seen` and stays for a second try."""
    from . import parse_json

    rounds = [0]

    def _ask(prompt: str) -> str:
        while True:
            more = "\n\n<evidence>\nWhat you looked up:\n" + "\n".join(seen) + "\n</evidence>" if seen else ""
            end = "" if rounds[0] < most else "\nThere are no more look-ups. Reply with the final JSON object and leave the look-up lists empty."
            reply = ask(prompt + more + end)
            try:
                d = parse_json(reply)
                # A small model rarely asks for more, but it does say what it could not confirm.
                wanted = d.get("look") or [{"event": e} for n in d.get("notes") or [] for e in n.get("unproven") or []]
                if not wanted or rounds[0] >= most:
                    return reply
                rounds[0] += 1
                seen.append(look_up(wanted, tl))
            except (BadAnswer, TypeError, ValueError, AttributeError):
                return reply

    return _ask
