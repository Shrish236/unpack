import { screen, waitFor, within } from "@testing-library/react";
import { expect, test, vi } from "vitest";
import type { Effect, IssueDetail, IssueRow, RepoDetail } from "../src/api";
import { me, open, openRecorded, panel, recorded, refuse, repo } from "./server";

test("the list of repositories", async () => {
  openRecorded("/repos", ["repos"]);
  const link = await screen.findByRole("link", { name: /acme\/shop/ });
  expect(link).toHaveAttribute("href", "/repos/id-4");
  expect(link).toHaveTextContent("8 sessions in 30 days");
});

test("without repositories there is the command to install", async () => {
  open("/repos", { "/api/repos": [] });
  expect(await screen.findByText("Set up your machine")).toBeVisible();
});

// One repository

const show = (change: Partial<RepoDetail> = {}, more = {}) => {
  const d = repo(change);
  return { d, ...open(`/repos/${d.id}`, { [`/api/repos/${d.id}`]: d, ...more }) };
};
const issue = (change: Partial<IssueRow>): IssueRow => ({ ...repo().issues[0], ...change });

test("three questions are answered in this order, under these headings", async () => {
  show();
  await screen.findByRole("heading", { level: 1, name: "acme/shop" });
  const titles = screen.getAllByRole("heading", { level: 2 }).map((h) => h.textContent);
  expect(titles.slice(0, 3)).toEqual(["What keeps going wrong", "Small things that add up", "What the sessions have in common"]);
});

test("a problem that repeats says how often, who found it and whether there is a fix", async () => {
  show();
  const row = await screen.findByRole("link", { name: /A written rule is not followed/ });
  for (const text of ["3 of 8 sessions (38%)", "Rule: .kiro/steering/rules.md: Never call pytest directly.", "Fixed check", "AI review agrees in 3", "Fix ready", "1 person"]) expect(row).toHaveTextContent(text);
  const failing = screen.getByRole("link", { name: /same failing command/ });
  expect(failing).toHaveTextContent("Mostly: npm run migrate");
  expect(failing).not.toHaveTextContent("Fix ready");
});

test("the overview is marked as written by AI, and leads only to your own sessions", async () => {
  const { user } = show();
  const box = (await screen.findByText("What the sessions have in common")).closest("section")!;
  expect(box).toHaveTextContent("AI overview · Tier 3");
  expect(box).toHaveTextContent("Tests are run directly");
  await user.click(within(box).getByText("Show your sessions"));
  expect(within(box).getAllByRole("link")).toHaveLength(3);
});

test.each([
  [{ overview: null, reviewed: 1 }, "This needs 3 sessions that AI has reviewed. So far there are 1."],
  [{ overview: null }, "Not written yet."],
  [{ overview: null, ai: null }, "This server has no AI to write it."],
])("without an overview the page says why: %#", async (change, says) => {
  show(change);
  await screen.findByRole("heading", { level: 1 });
  expect(panel("What the sessions have in common")).toHaveTextContent(says);
});

test("levels are kept apart, and closed issues are out of the way", async () => {
  const { user } = show({ issues: [issue({ id: "a", title: "Real" }), issue({ id: "b", title: "Small", level: "habit" }), issue({ id: "c", title: "Perhaps", level: "maybe" }),
    issue({ id: "d", title: "Old one", status: "ignored" }), issue({ id: "e", title: "Merged", status: "fixed" }), issue({ id: "f", title: "Waiting", pull: { id: "p", url: "u", number: 1, state: "open", merged_at: null, path: "x" } })] });
  await screen.findByRole("heading", { level: 1 });
  const wrong = panel("What keeps going wrong"), small = panel("Small things that add up");
  expect(within(wrong).getByText("Real")).toBeVisible();
  expect(within(small).getByText("Small")).toBeVisible();
  expect(within(wrong).queryByText("Small")).toBeNull();
  expect(within(wrong).getByText("Maybe a problem, not confirmed (1)").parentElement).toHaveTextContent("Perhaps");
  expect(within(wrong).getByRole("link", { name: /Merged/ })).toHaveTextContent("Fix merged");
  expect(within(wrong).getByRole("link", { name: /Waiting/ })).toHaveTextContent("Pull request open");
  expect(within(wrong).queryByText("Old one")).toBeNull();
  await user.click(within(wrong).getByRole("button", { name: "Show 1 closed" }));
  expect(within(wrong).getByRole("link", { name: /Old one/ })).toHaveTextContent("Ignored");
});

test("several files that can never load take one row, and long lists are folded", async () => {
  const files = ["a", "b", "c"].map((id) => issue({ id, type: "guidance_never_loads", title: "A file can never load", target: `${id}.md`, sessions: 5 }));
  show({ issues: [...files, ...[1, 2, 3, 4, 5, 6].map((n) => issue({ id: `x${n}`, title: `Other ${n}` }))] });
  await screen.findByRole("heading", { level: 1 });
  const box = panel("What keeps going wrong");
  expect(within(box).getByText("3 steering or skill files can never load")).toBeVisible();
  expect(box).toHaveTextContent("Seen in up to 5 sessions.");
  expect(within(box).getByText("Show 2 more")).toBeVisible();
});

test("too little data is said, not shown as good news", async () => {
  show({ issues: [], enough: false, weeks: [], last_30_days: { ...repo().last_30_days, credits: null, credits_per_completed: null, completed: 0, not_done: 0, credits_unknown: 2 }, guidance: { sessions: 0, unknown: 2, files: [] } });
  await screen.findByRole("heading", { level: 1 });
  expect(panel("What keeps going wrong")).toHaveTextContent("Not enough data yet. This needs at least 3 sessions.");
  expect(screen.getByText("Tasks completed").parentElement).toHaveTextContent("unknown");
  expect(screen.getByText("Credits in total").parentElement).toHaveTextContent("2 sessions without a known cost");
  expect(screen.getByText(/The trend starts with the second week/)).toBeVisible();
});

test("the trend has a table with the same figures", async () => {
  const { user } = show();
  const chart = await screen.findByRole("img", { name: /Credits per completed task by week/ });
  expect(chart.querySelectorAll(".trend-bar")).toHaveLength(1);
  await user.hover(chart.querySelectorAll(".trend-col")[0]);
  expect(screen.getByText(/^Week of .*:/)).toHaveTextContent("not enough data, 2 completed, 0 not done, 0 unknown.");
  await user.hover(chart.querySelectorAll(".trend-col")[1]);
  expect(screen.getByText(/credits per completed task,/)).toHaveTextContent("0.05 credits per completed task, 5 completed, 1 not done");
});

test("a skill that was never loaded is marked, once there were enough sessions to tell", async () => {
  const file = (path: string, kind: string, available: number, loaded: number) => ({ path, kind, available, loaded, broken: 0, size: 500, rules: 0, checked: 0, unchecked: [] });
  show({ guidance: { sessions: 8, unknown: 0, files: [file("never.md", "skill", 5, 0), file("once.md", "skill", 5, 1), file("new.md", "skill", 4, 0), file("rule.md", "steering", 8, 0)] } });
  await screen.findByRole("heading", { level: 1 });
  const marked = panel("Rules and skills in this repository").querySelectorAll("tr:has(.chip.warn)");
  expect([...marked].map((r) => r.querySelector("code")!.textContent)).toEqual(["never.md"]);
  expect(marked[0]).toHaveTextContent("Never used");
});

test("rules, skills and tools of the repository", async () => {
  show({ guidance: { sessions: 8, unknown: 1, files: [{ path: "big.md", kind: "skill", available: 8, loaded: 1, broken: 0, size: 5000, rules: 4, checked: 1, unchecked: ["Be kind."] }] },
    tools: [{ name: "stock", available: 4, used: 2, calls: 10, failed: 5 }] });
  await screen.findByRole("heading", { level: 1 });
  const box = panel("Rules and skills in this repository");
  for (const text of ["Large, rarely used", "5 kB", "1 (13%)", "1 of 4", "Be kind.", "For 1 older session"]) expect(box).toHaveTextContent(text);
  expect(panel("Connected tools (MCP)")).toHaveTextContent("5 (50%)");
});

test("analyse again", async () => {
  const { press, sent, known, d } = show({}, { "POST /api/repos/id-4/analyse": { ok: true } });
  await screen.findByRole("button", { name: "Analyse again" });
  known["GET /api/repos/id-4"] = { ...d, analysing: true };
  await press("Analyse again");
  expect(await screen.findByRole("button", { name: "Analysing…" })).toBeDisabled();
  expect(sent()).toEqual([["POST", "/api/repos/id-4/analyse", undefined]]);
});

test("an error of analyse again is shown", async () => {
  const { press } = show({}, { "POST /api/repos/id-4/analyse": refuse(429, "busy", "Try again in a minute") });
  await press("Analyse again");
  expect(await screen.findByRole("alert")).toHaveTextContent("Try again in a minute");
});

// One issue

const one = (name: string, change: Partial<IssueDetail> = {}, more = {}) => {
  const d = { ...recorded<IssueDetail>(name), ...change };
  return { d, ...open(`/issues/${d.id}`, { [`/api/issues/${d.id}`]: d, ...more }) };
};

test("an issue shows the fix as a change of the file, its causes and the evidence", async () => {
  one("issue-with-fix");
  await screen.findByRole("heading", { level: 1, name: "A written rule is not followed" });
  const fix = panel("Suggested fix");
  expect(fix).toHaveTextContent("AI fix · Tier 3");
  expect(fix.querySelector(".diff .plus")).toHaveTextContent("+- Use `make test`, also when you check a single test.");
  expect(fix).toHaveTextContent("You review and merge it on GitHub; Unpack never merges.");
  expect(panel("Why it happens")).toHaveTextContent("The rule was loaded but not followed: 3 sessions");
  expect(within(panel("Evidence")).getAllByRole("link", { name: "Open your session" })).toHaveLength(3);
});

test("opening a pull request with the person's own wording", async () => {
  const { user, press, sent, known, d } = one("issue-with-fix", {}, { "POST /api/issues/id-13/pull": { id: "p" } });
  await press("Change the wording");
  const box = screen.getByLabelText("New text");
  await user.clear(box);
  expect(screen.getByRole("button", { name: "Open a pull request" })).toBeDisabled();
  await user.type(box, "Use `make test`.");
  known[`GET /api/issues/${d.id}`] = recorded("issue-with-pull");
  await press("Open a pull request");
  await screen.findByText("Waiting for you to review and merge it.");
  expect(sent()).toEqual([["POST", "/api/issues/id-13/pull", { fix: d.fix!.id, text: "Use `make test`." }]]);
  expect(screen.queryByRole("button", { name: "Open a pull request" })).toBeNull();
});

test("a missing step on GitHub says what to press", async () => {
  const { press } = one("issue-with-fix", {}, { "POST /api/issues/id-13/pull": refuse(409, "app_not_installed", "The app is not installed there", { link: "/auth/github/install", label: "Install it" }) });
  await press("Open a pull request");
  expect(await screen.findByRole("link", { name: "Install it" })).toHaveAttribute("href", "/auth/github/install");
});

test("a file that has changed needs a new suggestion", async () => {
  const d = recorded<IssueDetail>("issue-with-fix");
  const { press, sent } = one("issue-with-fix", { fix: { ...d.fix!, outdated: true, diff: null } }, { "POST /api/issues/id-13/fix": { ok: true } });
  expect(await screen.findByText("The file has changed since this was written.")).toBeVisible();
  expect(screen.queryByRole("button", { name: "Open a pull request" })).toBeNull();
  await press("Get a new suggestion");
  expect(await screen.findByText("Asked. This takes about a minute.")).toBeVisible();
  expect(sent()).toHaveLength(1);
});

test.each([
  [{ github_app: false, can_connect: true }, "Connect GitHub to open a pull request", "Or copy the text into the file yourself."],
  [{ github_app: false, can_connect: false }, null, "This server can't open pull requests, so copy the text into the file."],
  [{ on_github: false }, null, "This repository is not on GitHub, so copy the text into the file."],
])("without a connection the text can be copied: %#", async (change, link, says) => {
  one("issue-with-fix", change);
  expect(await screen.findByText(says)).toBeVisible();
  if (link) expect(screen.getByRole("link", { name: link })).toHaveAttribute("href", "/setup?next=%2Fissues%2Fid-13");
  else expect(screen.queryByRole("link", { name: /Connect GitHub/ })).toBeNull();
  expect(screen.getByRole("button", { name: "Copy" })).toBeVisible();
  expect(screen.queryByRole("button", { name: "Open a pull request" })).toBeNull();
});

test("without a suggestion one can be asked for, or the reason is given", async () => {
  const first = one("issue-with-fix", { fix: null }, { "POST /api/issues/id-13/fix": { ok: true } });
  await first.press("Suggest a fix");
  expect(await screen.findByText("Asked. This takes about a minute.")).toBeVisible();
  first.unmount();
  const second = one("issue-with-fix", { fix: null, ai: null, can_connect: true });
  expect(await screen.findByText(/found neither/)).toBeVisible();
  second.unmount();
  one("issue-with-fix", { fix: { ...recorded<IssueDetail>("issue-with-fix").fix!, kind: "none", why: "The rule is clear already." } });
  expect(await screen.findByText("The rule is clear already.")).toBeVisible();
  expect(screen.getByRole("button", { name: "Ask again" })).toBeVisible();
});

test("ignoring, dismissing and opening again", async () => {
  const { press, sent, known, d } = one("issue-with-fix", {}, { "PATCH /api/issues/id-13": { ok: true } });
  known[`GET /api/issues/${d.id}`] = () => ({ ...d, status: sent().length ? sent().at(-1)![2].status : "open" });
  await press("Ignore");
  await press("Open it again");
  await press("Not a problem");
  expect(await screen.findByText(/Marked as not a problem/)).toBeVisible();
  expect(sent().map((x) => x[2].status)).toEqual(["ignored", "open", "wrong"]);
});

test("after the merge the page answers whether the fix helped", async () => {
  one("issue-merged");
  await screen.findByRole("heading", { level: 1 });
  const box = panel("Did the fix help?");
  expect(box).toHaveTextContent("Not enough data yet");
  expect(box).toHaveTextContent("This needs 3 sessions with the changed file, and 3 before it.");
  expect(within(box).getByRole("link", { name: "See on GitHub" })).toHaveAttribute("href", "https://github.com/acme/shop/pull/1");
});

test.each([["fixed", "Fixed"], ["improved", "It helped"], ["got_worse", "It got worse"], ["still_happens", "Still happens"]] as [Effect["result"], string][])("the result %s is said plainly", async (result, says) => {
  const d = recorded<IssueDetail>("issue-merged"), e = d.pulls[0].effect!;
  const side = { ...e.before, sessions: 10, with_problem: 4, completed: 8, turns: 2.5, credits_per_completed: null };
  one("issue-merged", { pulls: [{ ...d.pulls[0], effect: { ...e, result, before: side, after: { ...side, with_problem: 0 }, left_out: { version_unknown: 1, newer_version: 2 } } }] });
  await screen.findByRole("heading", { level: 1 });
  const box = panel("Did the fix help?");
  for (const text of [says, "4 of 10 (40%)", "0 of 10 (0%)", "8 of 10", "2.50", "1 session left out, because the version", "2 sessions left out, because the file was changed again"]) expect(box).toHaveTextContent(text);
  expect(within(box).getByText("Credits per completed task").parentElement).toHaveTextContent("unknown");
});

test("evidence of others has no link, and long lists are cut", async () => {
  const e = recorded<IssueDetail>("issue-with-fix").evidence[0];
  const { press } = one("issue-with-fix", { evidence: [{ ...e, session: null, yours: false, credits: 2, basis: "upper_limit" }, e, e, e] });
  await screen.findByRole("heading", { level: 1 });
  const box = panel("Evidence");
  expect(within(box).getAllByRole("listitem")[0]).toHaveTextContent("at most 2 credits · a team member's session");
  expect(within(box).getAllByRole("listitem")).toHaveLength(3);
  await press("Show all 4");
  expect(within(box).getAllByRole("listitem")).toHaveLength(4);
});

// GitHub

test("connecting GitHub sends the browser there with the form", async () => {
  const submit = vi.spyOn(HTMLFormElement.prototype, "submit").mockImplementation(() => {});
  const github = { app: null, can_create: true, can_forget: false, account: null, problem: "", repos: [] };
  const { press, sent } = open("/setup?next=/issues/1", { "/api/github": github, "POST /api/setup/github": { action: "https://github.com/x", manifest: "{}" } });
  await press("Connect GitHub");
  await waitFor(() => expect(submit).toHaveBeenCalled());
  expect(sent()[0][2]).toEqual({ organization: "", code: "", next: "/issues/1" });
  const form = document.querySelector<HTMLFormElement>("form[action='https://github.com/x']")!;
  expect(form.querySelector<HTMLInputElement>("input[name=manifest]")!.value).toBe("{}");
  form.remove();
});

test("the setup page never leads to another website, and names what went wrong", async () => {
  const { sent, press } = open("/setup?next=//evil.test&problem=expired", { "/api/github": { app: null, can_create: true, can_forget: false, account: null, problem: "", repos: [] },
    "POST /api/setup/github": refuse(400, "x", "Not now") });
  expect(await screen.findByRole("alert")).toHaveTextContent("Nothing was connected");
  await press("Connect GitHub");
  await waitFor(() => expect(sent()[0][2].next).toBe("/settings"));
});

test("what is connected is shown for each repository", async () => {
  const github = { app: { name: "unpack-x", url: "https://github.com/apps/unpack-x" }, can_create: false, can_forget: true, account: null, problem: "GitHub can't be reached now.",
    repos: [{ name: "acme/a", installed: true }, { name: "acme/b", installed: false }, { name: "acme/c", installed: null }] };
  const { press, sent } = open("/setup", { "/api/github": github, "DELETE /api/setup/github": null });
  const main = await screen.findByRole("main");
  await within(main).findByText("acme/a");
  for (const text of ["acme/a Ready for pull requests", "acme/b App not installed", "acme/c Unknown", "GitHub can't be reached now."]) expect(main).toHaveTextContent(text);
  expect(within(main).getByRole("link", { name: "Sign in with GitHub" })).toHaveAttribute("href", "/auth/login?next=%2Fsettings");
  await press("Start again");
  await press("Start again");
  await waitFor(() => expect(sent()).toHaveLength(1));
});

test("the recorded status of GitHub can be read", async () => {
  openRecorded("/settings", ["github"], { "/api/me": me() });
  const box = (await screen.findByRole("heading", { name: "GitHub" })).closest("section")!;
  expect(await within(box).findByText("Ready for pull requests")).toBeVisible();
  expect(box).toHaveTextContent("acme/shop");
});

// An agent that is kept in one repository and works in another

test("the repository of an agent shows what it did in others", async () => {
  const d = recorded<RepoDetail>("two-hub");
  openRecorded(`/repos/${d.id}`, ["two-hub"]);
  const main = await screen.findByRole("main");
  await within(main).findByRole("heading", { level: 1, name: "acme/agent-hub" });
  expect(main).toHaveTextContent("3 of 3 sessions in the last 12 weeks worked in other repositories");
  const agents = panel("Agents");
  for (const text of ["fixer", "kept here", "3 of 3", "3 (100%)"]) expect(agents).toHaveTextContent(text);
  expect(within(agents).getByRole("link", { name: "acme/shop" })).toHaveAttribute("href", `/repos/${d.agents[0].repos[0].id}`);
  expect(panel("Rules and skills in this repository")).toHaveTextContent("with agent fixer3 sessions3 (100%)3");
});

test("the repository where it worked says where the agent comes from, and which rules never reached it", async () => {
  const d = recorded<RepoDetail>("two-shop");
  openRecorded(`/repos/${d.id}`, ["two-shop"]);
  await screen.findByRole("heading", { level: 1, name: "acme/shop" });
  expect(panel("Agents")).toHaveTextContent("from acme/agent-hub");
  expect(panel("Agents")).toHaveTextContent("this repository");
  expect(panel("Rules and skills in this repository")).toHaveTextContent("Not given in 3 more sessions, because another folder was opened");
});

test("agents are told apart from Kiro's own, and an unknown home is said", async () => {
  const d = recorded<RepoDetail>("two-shop"), a = d.agents[0];
  const own = { ...a, name: "", home: "", sessions: 5, completed: 0, not_done: 0, outcome_unknown: 5, credits_per_completed: null };
  open(`/repos/${d.id}`, { [`/api/repos/${d.id}`]: { ...d, agents: [{ ...a, home: "" }, { ...own, repos: [a.repos[0], { id: "z", name: "acme/z", sessions: 2 }] }] } });
  await screen.findByRole("heading", { level: 1, name: "acme/shop" });
  for (const text of ["its file was not found", "Kiro's own agent", "5 unknown", "acme/z (2)"]) expect(panel("Agents")).toHaveTextContent(text);
});

test("the list counts what the agents of a repository did elsewhere", async () => {
  openRecorded("/repos", ["two-repos"]);
  expect(await screen.findByRole("link", { name: /acme\/agent-hub/ })).toHaveTextContent("3 by its agents elsewhere");
});

test("evidence says where the work was", async () => {
  const d = recorded<IssueDetail>("two-issue");
  openRecorded(`/issues/${d.id}`, ["two-issue"]);
  await screen.findByRole("heading", { level: 1 });
  expect(screen.getAllByText(/agent fixer · worked in acme\/shop/).length).toBeGreaterThan(0);
});

// What lies underneath a repeated problem

test("a repeated problem says in one line which share has a common cause", async () => {
  show();
  const row = await screen.findByRole("link", { name: /A written rule is not followed/ });
  expect(row).toHaveTextContent("Underneath: 67% repeated (Only one test was wanted, 2), 33% happened once");
});

test("cases without anything in common are named as such", async () => {
  show({ issues: [issue({ under: { read: 6, repeated: 0, once: 4, unclear: 2, groups: [] } })] });
  expect(await screen.findByText("Underneath: nothing in common in 6 cases, 2 of them unclear")).toBeVisible();
});

const under = (change: Partial<IssueDetail> = {}) => {
  const d = { ...recorded<IssueDetail>("issue-with-fix"), ...change };
  return { d, ...open(`/issues/${d.id}`, { [`/api/issues/${d.id}`]: d }) };
};

test("the page of a problem sorts its cases into common causes and single ones", async () => {
  const { user } = under();
  await screen.findByRole("heading", { level: 1 });
  const box = panel("What lies underneath");
  for (const text of ["67% repeated (2 of 3)", "33% happened once (1 of 3)", "Only one test was wanted", "2 of 3 (67%)", "What would help: Say how to run one test."]) expect(box).toHaveTextContent(text);
  await user.click(within(box).getByText("Show its 2 cases"));
  await user.click(within(box).getByText("Happened once (1)"));
  expect(within(box).getByText(/called from a script/)).toBeVisible();
  expect(within(box).getAllByRole("link", { name: "Open your session" })).toHaveLength(3);
});

test.each([
  [{ under: { read: 4, repeated: 0, unclear: 0, at: "", groups: [], once: [1, 2, 3, 4].map((n) => ({ what: `Reason ${n}`, session: null })) }, sessions: 9 }, ["Nothing in common was found", "It has read 4 of the 9 cases."]],
  [{ under: { read: 3, repeated: 0, unclear: 3, at: "", groups: [], once: [] } }, ["100% unclear (3 of 3)", "The evidence doesn't tell"]],
  [{ under: null }, ["have not been compared yet"]],
  [{ under: null, ai: null }, ["This server has no AI"]],
])("without a common cause the page says so: %#", async (change, says) => {
  under(change);
  await screen.findByRole("heading", { level: 1 });
  for (const text of says) expect(panel("What lies underneath")).toHaveTextContent(text);
});

test("a problem that names its cause has no such panel", async () => {
  under({ under: null, compares: false });
  await screen.findByRole("heading", { level: 1 });
  expect(screen.queryByRole("heading", { name: "What lies underneath" })).toBeNull();
});

test("a file that is loaded without need shows how often, in the list and in the table", async () => {
  const d = repo();
  d.guidance.files[0].unneeded = 3;
  show({ guidance: d.guidance, issues: [issue({ type: "loaded_unneeded", title: "Rules or a skill are loaded without need", target: ".kiro/steering/rules.md", level: "habit", sessions: 3, detail: { ...d.issues[0].detail!, mostly: [], loaded: 4 } })] });
  const row = await screen.findByRole("link", { name: /loaded without need: .kiro\/steering\/rules.md/ });
  expect(row).toHaveTextContent("Loaded in 4 reviewed sessions, not needed in 3 (75%)");
  expect(panel("Small things that add up")).toContainElement(row);
  expect(panel("Rules and skills in this repository")).toHaveTextContent("4 (100%)not needed in 3");
});

test("the analysis is explained on one page, which the others only link to", async () => {
  const { user } = show();
  await user.click(within(await screen.findByRole("navigation", { name: "Main" })).getByRole("link", { name: "How it works" }));
  expect(await screen.findByRole("heading", { level: 1, name: "How Unpack works" })).toBeVisible();
  for (const text of ["Fixed check", "AI review · Tier 1", "AI summary · Tier 2", "Repository · Tier 3"]) expect(panel("Who finds a problem")).toHaveTextContent(text);
});
