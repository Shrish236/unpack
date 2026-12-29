import { screen, waitFor, within } from "@testing-library/react";
import { expect, test } from "vitest";
import type { SessionDetail, SessionRow } from "../src/api";
import { me, open, openRecorded, panel, recorded, session } from "./server";

const list = "/api/sessions?limit=50";
const rows = () => recorded<{ sessions: SessionRow[]; more: boolean; repos: { id: string; name: string }[] }>("sessions");

test("the list shows how each session ended", async () => {
  openRecorded("/", ["sessions"]);
  const main = await screen.findByRole("main");
  const items = await within(main).findAllByRole("listitem");
  expect(items).toHaveLength(rows().sessions.length);
  const many = items.find((i) => i.textContent!.includes("Many turns"))!;
  expect(many).toHaveTextContent("acme/shop");
  expect(many).toHaveTextContent("Not done");
  expect(many).toHaveTextContent(/\d problems/);
  expect(many).toHaveTextContent("0.08 credits");
  expect(document.title).toBe("My sessions · Unpack");
});

test("what is not known is said to be unknown, never 0", async () => {
  const d = rows();
  Object.assign(d.sessions[0], { credits: null, model: "", finished: false, run: { ...d.sessions[0].run, kind: "workflow_step", step: "build", worktree: "wt" } });
  open("/", { [list]: d });
  const first = (await within(await screen.findByRole("main")).findAllByRole("listitem"))[0];
  for (const text of ["cost unknown", "unknown model", "still open", "Workflow: build", "(worktree wt)"]) expect(first).toHaveTextContent(text);
});

test("filters go into the address and to the server", async () => {
  const d = rows();
  const { user, calls } = open("/", {
    [list]: d, [`${list}&outcome=not_done`]: d, [`${list}&outcome=not_done&problems=true`]: { ...d, sessions: [] },
    [`${list}&problems=true`]: d, [`${list}&problems=true&before=2026-12-04T00%3A00%3A00.000Z`]: d,
  });
  await user.selectOptions(await screen.findByLabelText("Outcome"), "not_done");
  expect(location.search).toBe("?outcome=not_done");
  await user.click(await screen.findByLabelText("Only with problems"));
  expect(await screen.findByText("No session fits these filters.")).toBeVisible();
  await user.selectOptions(screen.getByLabelText("Outcome"), "");
  await waitFor(() => expect(location.search).toBe("?problems=true"));
  history.pushState(null, "", "/?problems=true&before=2026-12-03");
  dispatchEvent(new PopStateEvent("popstate"));
  await waitFor(() => expect(calls.at(-1)!.path).toContain("before=2026-12-04T00%3A00%3A00.000Z")); // that day counts too
});

test("more sessions on request", async () => {
  const d = { ...rows(), more: true };
  const { press } = open("/", { [list]: d, "/api/sessions?limit=200": d });
  await press("Show more");
  expect(await screen.findByText(/Showing the newest 200/)).toBeVisible();
});

test("a new person gets one command to paste", async () => {
  const empty = { sessions: [], more: false, repos: [] };
  open("/", { "/api/me": me({ devices: 0 }), [list]: empty });
  expect(await screen.findByText("curl -fsSL https://unpack.test/install.sh | sh")).toBeVisible();
});

test("a connected machine without sessions only has to wait", async () => {
  open("/", { "/api/me": me({ devices: 1 }), [list]: { sessions: [], more: false, repos: [] } });
  expect(await screen.findByText(/about 15 minutes after they end/)).toBeVisible();
});

// One session

const show = (name: string, change = {}, address = "") => {
  const d = session(name, change);
  return { d, ...open(`/sessions/${d.id}${address}`, { [`/api/sessions/${d.id}`]: d }) };
};

test("the page answers first how it ended, then shows the problems, then the turns", async () => {
  show("many-turns");
  expect(await screen.findByRole("heading", { name: "Not done" })).toBeVisible();
  const text = screen.getByRole("main").textContent!;
  const order = ["What was asked", "Show euros on the invoice", "What happened", "3 corrections by you", "What went wrong, and why", "What happened, turn by turn", "Files changed", "How this was analysed"];
  expect(order.map((x) => text.indexOf(x)).every((n, i, all) => n >= 0 && (i === 0 || n > all[i - 1]))).toBe(true);
  expect(text).toContain("The model was switched during this session: claude-opus-4.8 in turn 1");
  expect(text).toContain("claude-haiku-4.5 in turns 2–3");
});

test("problems of one kind are one entry with a number, and say what to do next time", async () => {
  const { user } = show("many-turns");
  await screen.findByRole("heading", { name: "Not done" });
  const box = panel("What went wrong, and why");
  expect(within(box).getAllByRole("heading", { level: 3 }).map((h) => h.textContent)).toHaveLength(2);
  const corrected = within(box).getByRole("heading", { name: "The person corrected the agent" }).closest("li")!;
  expect(corrected).toHaveTextContent("3 times");
  expect(corrected).toHaveTextContent("If you would say the same thing again, write it into a steering file.");
  await user.click(within(corrected).getByText("Show 2 more"));
  expect(within(corrected).getByText("The person denied an action")).toBeVisible();
  expect(box).toHaveTextContent("nested too deep");
});

test("each problem says what found it, and links to all cases in the repository", async () => {
  show("custom-agent");
  const rule = (await screen.findByRole("heading", { name: "A rule was given to the agent and not followed" })).closest("li")!;
  expect(rule).toHaveTextContent("The agent did: pytest -q");
  expect(rule).toHaveTextContent("Fixed check, confirmed by AI review (Tier 1)");
  const failed = screen.getByRole("heading", { name: /same command failed 2 times/ }).closest("li")!;
  expect(failed).toHaveTextContent("This was seen in 3 sessions of the repository.");
  expect(within(failed).getByRole("link", { name: "See all cases" })).toHaveAttribute("href", "/issues/id-12");
});

test("what the AI review took back is no problem, but can be looked up", async () => {
  show("check-taken-back");
  await screen.findByRole("heading", { name: "Probably done" });
  const box = panel("What went wrong, and why");
  expect(box).toHaveTextContent("No clear problem was found.");
  expect(within(box).getByText("Taken back by the AI review (1)").parentElement).toHaveTextContent("event 7 sent a request to the running program");
});

test("a click on an event opens its turn, marks the event and scrolls to it", async () => {
  const { user } = show("many-turns");
  const box = (await screen.findByRole("heading", { name: "The person corrected the agent" })).closest("li")!;
  expect(document.getElementById("step-7")).toBeNull();
  await user.click(within(box).getAllByRole("link", { name: "Event 7" })[0]);
  await waitFor(() => expect(document.getElementById("step-7")).toHaveAttribute("aria-current", "true"));
  expect(document.getElementById("step-7")).toHaveClass("at", "flag");
  expect(location.hash).toBe("#step-7");
  await waitFor(() => expect(Element.prototype.scrollIntoView).toHaveBeenCalled());
  expect(document.querySelectorAll(".event.at")).toHaveLength(1);
  // The same click again must scroll again.
  const before = (Element.prototype.scrollIntoView as unknown as { mock: { calls: unknown[] } }).mock.calls.length;
  await user.click(within(box).getAllByRole("link", { name: "Event 7" })[0]);
  await waitFor(() => expect((Element.prototype.scrollIntoView as unknown as { mock: { calls: unknown[] } }).mock.calls.length).toBeGreaterThan(before));
});

test("an address with an event opens at that event, and one with a turn at that turn", async () => {
  const first = show("many-turns", {}, "#step-11");
  await waitFor(() => expect(document.getElementById("step-11")).toHaveClass("at"));
  first.unmount();
  show("many-turns", {}, "#turn-2");
  await waitFor(() => expect(document.getElementById("turn-2")).toHaveClass("at"));
});

test("the row of turns shows where the trouble was", async () => {
  const { user } = show("many-turns");
  const second = await screen.findByRole("link", { name: "Turn 2, with a problem" });
  await user.click(second);
  await waitFor(() => expect(document.getElementById("turn-2")).toHaveClass("at"));
  expect(screen.getByText(/3 turns/, { selector: "p" })).toHaveTextContent("with a problem");
  const box = panel("What happened, turn by turn");
  await user.click(within(box).getByLabelText("Only turns with trouble"));
  expect(within(box).queryByRole("heading", { name: "Turn 1" })).toBeNull();
  await user.click(within(box).getByRole("button", { name: "Open all" }));
  expect(document.getElementById("step-16")).toHaveTextContent("git push --force");
  expect(document.getElementById("step-16")).toHaveTextContent("denied");
  await user.click(within(box).getByRole("button", { name: "Close all" }));
  expect(document.getElementById("step-16")).toBeNull();
});

test("events show the command, the output and the change", async () => {
  const { user } = show("many-turns");
  const box = (await screen.findByRole("heading", { name: "Turn 1" })).closest("li")!;
  await user.click(within(box).getByRole("button", { name: /^Show \d events$/ }));
  const edit = document.getElementById("step-4")!;
  await user.click(within(edit).getByText("Show the change"));
  expect(edit.querySelector("pre.plus")).toBeInTheDocument();
  expect(document.getElementById("step-1")).toHaveClass("person");
  await user.click(within(box).getByRole("button", { name: /^Hide/ }));
  expect(document.getElementById("step-4")).toBeNull();
});

test("a session whose text has expired still shows its results", async () => {
  show("without-text");
  expect(await screen.findByText("The full text of this session has expired. Its results stay.")).toBeVisible();
  expect(screen.getByRole("heading", { name: "Part of the request was left undone without a word" })).toBeVisible();
  expect(panel("What happened, turn by turn")).toHaveTextContent("Left open");
  expect(screen.getByText("Worth checking yourself (1)")).toBeVisible();
  expect(screen.queryByText(/The full text is deleted by itself/)).toBeNull();
});

test("a repository that sends no text says so", async () => {
  show("without-text", { capture_mode: "metadata", guidance: null, ai: "waiting" });
  expect(await screen.findByText("This repository sends no text, so the events can't be shown.")).toBeVisible();
  expect(screen.getByText(/The AI review has not run yet/)).toBeVisible();
  expect(screen.getByText("Tier 1, AI review: waiting")).toBeVisible();
});

test("a dismissed problem no longer counts, and that can be undone", async () => {
  const d = session("custom-agent");
  const f = d.findings.find((x) => x.type === "rule_broken")!;
  const { user, sent } = open(`/sessions/${d.id}`, {
    [`/api/sessions/${d.id}`]: () => d,
    [`PATCH /api/sessions/${d.id}/findings/${f.id}`]: (b: { wrong: boolean }) => { Object.assign(f, { marked_wrong: b.wrong, counts: !b.wrong }); return { ok: true }; },
  });
  const item = (await screen.findByRole("heading", { name: f.title })).closest("li")!;
  await user.click(within(item).getByRole("button", { name: "Not a problem" }));
  const fold = await screen.findByText("Dismissed, or had a good reason (1)");
  await user.click(fold);
  await user.click(within(fold.parentElement!).getByRole("button", { name: "Dismissed. Undo" }));
  await screen.findByRole("heading", { name: f.title });
  expect(sent().map((x) => x[2])).toEqual([{ wrong: true }, { wrong: false }]);
});

test("deleting a session asks once more", async () => {
  const d = session("clean-question");
  const { press, sent, calls } = open(`/sessions/${d.id}`, { [`/api/sessions/${d.id}`]: d, [`DELETE /api/sessions/${d.id}`]: null, [list]: rows() });
  await press("Delete this session");
  expect(sent()).toEqual([]);
  await press("Cancel");
  await press("Delete this session");
  await press("Delete this session");
  await waitFor(() => expect(location.pathname).toBe("/"));
  expect(calls.find((c) => c.method === "DELETE")!.headers["X-Unpack"]).toBe("1");
});

test.each([
  [{ kind: "workflow_step", workflow: "release", step: "build" }, ["Part of a workflow run", "the step build", "of the workflow release"]],
  [{ kind: "subagent" }, ["Another agent started this session"]],
  [{ kind: "automated" }, ["Kiro ran from a script or command"]],
  [{ kind: "automated", tool: "Kiro Crew", same_instructions: 4, right_after: 2, at_once: 1 }, ["It was run by Kiro Crew.", "4 other sessions on this machine began with the same instructions; it began 2 s after a similar one ended; 1 similar session ran at the same time"]],
  [{ kind: "likely_program" }, ["Probably not started by a person", "so it can be wrong"]],
  [{ kind: "person", worktree: "fix-1" }, ["It worked in the git worktree fix-1 of acme/shop"]],
])("it is clear who ran a session: %o", async (run, says) => {
  const d = session("clean-question");
  show("clean-question", { run: { ...d.run, ...run } });
  const main = await screen.findByRole("main");
  await within(main).findByRole("heading", { level: 1 });
  for (const text of says) expect(main).toHaveTextContent(text);
});

test("the steps of a workflow lead to each other", async () => {
  const d = session("clean-question");
  const step = { id: "other", title: "Tests", step: "test", outcome: "not_done", credits: 1, problems: 2 };
  show("clean-question", { run: { ...d.run, kind: "workflow_step" }, same_run: { parent: { ...step, id: "start", title: "Release it", step: "" }, steps: [step, { ...step, id: d.id }] } });
  expect(await screen.findByRole("link", { name: "Release it" })).toHaveAttribute("href", "/sessions/start");
  const others = screen.getByRole("heading", { name: "Other steps of this run" }).nextElementSibling as HTMLElement;
  expect(within(others).getAllByRole("link").map((a) => a.getAttribute("href"))).toEqual(["/sessions/other"]);
});

test("guidance, skills and tools are shown with their state", async () => {
  const d = session("custom-agent");
  show("custom-agent", {
    guidance: [{ path: "a.md", kind: "steering", scope: "workspace", loaded: true, loads: "always" }, { path: "b.md", kind: "steering", scope: "workspace", loaded: false, loads: "on_match", why: "The header is broken" },
      { path: "c.md", kind: "skill", scope: "workspace", loaded: true, given_by: "pay" }],
    tools: [{ name: "stock", calls: 2, failed: 1 }, { name: "mail", calls: 0, failed: 0 }],
    timeline: { ...d.timeline!, agents: ["", "pay"], start: { commit: "0123456789abcdef", branch: "fix/x" }, skills: [{ name: "add-discount", why: "", state: "partly_followed", step: 4, missing: ["Run the tests"] }] },
  });
  const main = await screen.findByRole("main");
  await within(main).findByRole("heading", { level: 1 });
  for (const text of ["loaded, loads every time", "not loaded, loads for matching files", "The header is broken", "given in full by the custom agent pay", "2 calls", "1 failed", "available, not used",
    "Kiro's own agent, then custom agent pay", "began at commit 01234567 on fix/x", "loaded, partly followed", "Not done: Run the tests"]) expect(main).toHaveTextContent(text);
});

// An agent that is kept in one repository and works in another

test("the list says which agent it was and where it comes from", async () => {
  openRecorded("/", ["two-sessions"]);
  const first = (await within(await screen.findByRole("main")).findAllByRole("listitem"))[0];
  expect(first).toHaveTextContent("acme/shop · agent fixer from acme/agent-hub");
});

test("the page says where the work was and where the agent comes from", async () => {
  const d = recorded<SessionDetail>("two-session");
  openRecorded(`/sessions/${d.id}`, ["two-session"]);
  const main = await screen.findByRole("main");
  await within(main).findByRole("heading", { level: 1 });
  expect(main).toHaveTextContent("Worked in acme/shop, agent fixer from acme/agent-hub.");
  expect(within(main).getAllByRole("link", { name: "acme/agent-hub" })[0]).toHaveAttribute("href", `/repos/${d.other_repos[0].id}`);
  expect(within(main).getByRole("link", { name: "From acme/agent-hub" })).toHaveAttribute("href", `/repos/${d.other_repos[0].id}`);
  expect(main).toHaveTextContent("Open this one as well");
  expect(main.querySelectorAll(".problem"), "two rules with different remedies are two problems").toHaveLength(2);
  expect(panel("Guidance the agent had")).toHaveTextContent("not given, because its repository was not opened");
});

test("other repositories that were changed or only open are listed, with a link only if the team keeps them", async () => {
  const d = recorded<SessionDetail>("two-session");
  const other = { id: null, opened: true, agent: false, changed: 0 };
  open(`/sessions/${d.id}`, { [`/api/sessions/${d.id}`]: { ...d, custom_agent: null, other_repos: [{ ...other, name: "x/docs", changed: 2 }, { ...other, name: "x/tools" }] } });
  const main = await screen.findByRole("main");
  await within(main).findByRole("heading", { level: 1 });
  expect(main).toHaveTextContent("Worked in acme/shop. Also changed 2 files in x/docs. Also open: x/tools.");
  expect(within(main).queryByRole("link", { name: "x/docs" })).toBeNull();
});

test("a session shows only what is about that session", async () => {
  show("many-turns");
  await screen.findByRole("heading", { name: "Not done" });
  const text = screen.getByRole("main").textContent!;
  for (const general of ["How Unpack finds these", "is a rule in Unpack's code", "accuracy has not been measured"]) expect(text).not.toContain(general);
  expect(screen.getByRole("link", { name: "How Unpack works" })).toHaveAttribute("href", "/how-it-works");
});

test("a rule file that was not needed is marked where the session's guidance is listed", async () => {
  const d = session("custom-agent");
  d.guidance![0].unneeded = true;
  show("custom-agent", { guidance: d.guidance });
  await screen.findByRole("heading", { level: 1 });
  expect(within(panel("Guidance the agent had")).getAllByText("not needed here")).toHaveLength(1);
});

const shown = async (title: string) => { await screen.findByRole("heading", { name: title, level: 2 }); return panel(title); };
const sub = { id: null, name: "fixer", task: "Fix add()", result: "It adds now", went_well: true, files: ["calc.py"], credits: null, outcome: null, problems: 0, titles: [], events: [] };

test("subagents are shown inside the session that started them", async () => {
  const d = session("clean-question");
  const event = { ...d.timeline!.events.find((e) => e.kind === "say")!, step: 1, text: "Looking at calc.py" };
  const { user } = open(`/sessions/${d.id}`, { [`/api/sessions/${d.id}`]: { ...d, subagents: [
    { ...sub, id: "kid", problems: 2, titles: ["A rule was broken"], credits: 0.05, outcome: "likely_done" }, { ...sub, name: "reader", went_well: false, events: [event] }] } });
  const p = await shown("Subagents (2)");
  for (const text of ["1. fixer", "Fix add()", "It adds now", "calc.py", "2 problems", "A rule was broken", "0.050 credits", "failed", "Their steps are shown, but not reviewed on their own"]) expect(p).toHaveTextContent(text);
  expect(within(p).getByRole("link", { name: "Open its review and its steps" })).toHaveAttribute("href", "/sessions/kid");
  await user.click(within(p).getByText("Show 1 event"));
  expect(within(p).getByText("Looking at calc.py")).toBeVisible();
  expect(screen.getByText("2 problems in its subagents")).toBeVisible();
});

test("a session without subagents says nothing about them", async () => {
  const d = session("clean-question");
  open(`/sessions/${d.id}`, { [`/api/sessions/${d.id}`]: d });
  await shown("Files changed");
  expect(screen.queryByText(/Subagents/)).toBeNull();
});

test("the page of a subagent leads back to its session", async () => {
  const d = session("clean-question"), boss = { id: "boss", title: "Fix it all", step: "", outcome: "likely_done" as const, credits: 1, problems: 0 };
  open(`/sessions/${d.id}`, { [`/api/sessions/${d.id}`]: { ...d, run: { ...d.run, kind: "subagent" }, same_run: { parent: boss, steps: [] } } });
  expect(await shown("Not started by a person")).toHaveTextContent("This is a subagent. The agent of another session started this session and wrote its instructions.It is part of Fix it all.");
  for (const link of screen.getAllByRole("link", { name: "Fix it all" })) expect(link).toHaveAttribute("href", "/sessions/boss");
});

test("the list names how many subagents a session had", async () => {
  const all = rows();
  all.sessions[0].subagent_count = 2;
  open("/", { [list]: all });
  expect((await within(await screen.findByRole("main")).findAllByRole("listitem"))[0]).toHaveTextContent("2 subagents");
});
