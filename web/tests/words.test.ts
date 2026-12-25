import { expect, test } from "vitest";
import type { SessionDetail } from "../src/api";
import { cause } from "../src/pages/Session";
import { cost, plain } from "../src/pages/Findings";
import { modelsOf, turnsOf } from "../src/pages/Turns";
import { num, pct, plural, took } from "../src/ui";
import { session } from "./server";

test("numbers", () => {
  expect([num(null), num(undefined), num(0), num(0.001), num(1.5), num(2), num(1234.567), num(0.0004, 3)]).toEqual(["unknown", "unknown", "0", "<0.01", "1.50", "2", "1,234.57", "<0.001"]);
  expect([pct(1, 3), pct(0, 5), pct(0, 0)]).toEqual(["33%", "0%", "unknown"]);
  expect([plural(1, "turn"), plural(0, "turn"), plural(2, "person", "people")]).toEqual(["1 turn", "0 turns", "2 people"]);
  expect([took(null), took(1400), took(61_000), took(5_400_000)]).toEqual(["unknown", "1 s", "1 min", "1.5 h"]);
});

test("words", () => {
  expect(plain("E12 broke what E3 did, not AE4")).toBe("event 12 broke what event 3 did, not AE4");
  expect([cost({ credits: null, basis: "exact" }), cost({ credits: 2, basis: "exact" }), cost({ credits: 2, basis: "estimate" }), cost({ credits: 2, basis: "upper_limit" }), cost({ credits: 2, basis: "new" })])
    .toEqual([null, "2 credits", "about 2 credits", "at most 2 credits", "2 credits"]);
  expect([cause("agent_mistake"), cause("a_new_cause")]).toEqual(["The agent made a mistake", "A new cause"]);
});

test("a turn is told by the note of the AI, or by what was said", () => {
  const d = session("many-turns");
  const [first] = turnsOf(d);
  expect(first).toMatchObject({ asked: "Show euros", did: "Put the sign before the total", open: "", read: true });
  const without: SessionDetail = { ...d, summary: { ...d.summary, turn_notes: undefined } };
  const [said] = turnsOf(without);
  expect(said.read).toBe(false);
  expect(said.asked).toBe(d.timeline!.events[0].text);
  expect(turnsOf({ ...d, timeline: null }).map((t) => t.events.length)).toEqual([0, 0, 0]);
});

test("problems are numbered at the turns they are in", () => {
  expect(turnsOf(session("many-turns")).map((t) => t.problems.length > 0)).toEqual([false, true, true]);
});

test("models are listed with their turns, without copied ones", () => {
  const d = session("many-turns"), t = d.timeline!.turns[0];
  const turns = [1, 2, 3, 5].map((turn) => ({ ...t, turn, model: turn === 3 ? "b" : "a", credits: turn === 1 ? null : 1, copied: turn === 5 }));
  const events = turns.map((x) => ({ ...d.timeline!.events[0], turn: x.turn, step: x.turn }));
  expect(modelsOf(turnsOf({ ...d, summary: { ...d.summary, turn_notes: [] }, timeline: { ...d.timeline!, turns, events } }))).toEqual([
    { name: "a", turns: "1–2", many: true, credits: 1 }, { name: "b", turns: "3", many: false, credits: 1 }]);
});
