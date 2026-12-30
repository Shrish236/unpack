import { screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { Device, Team } from "../src/api";
import { me, open, openRecorded, panel, recorded, refuse } from "./server";

const github = { "/api/github": { app: null, can_create: false, can_forget: false, account: null, problem: "", repos: [] } };
const list = { "/api/sessions?limit=50": { sessions: [], more: false, repos: [] } };

// The site as a whole

test("who is not signed in sees what Unpack is, and comes back to the same page", async () => {
  open("/repos/1?x=2", { "/api/me": refuse(401, "not_signed_in", "sign in first") });
  expect(await screen.findByRole("link", { name: "Sign in with GitHub" })).toHaveAttribute("href", "/auth/login?next=%2Frepos%2F1%3Fx%3D2");
  expect(screen.queryByRole("navigation")).toBeNull();
});

test("a new public server can be set up before anyone can sign in", async () => {
  const out = refuse(401, "not_signed_in", "sign in first");
  open("/setup", { "/api/me": out, "/api/github": out });
  expect(await screen.findByRole("button", { name: "Connect GitHub" })).toBeVisible();
});

test("every page of the menu opens, without loading the site again", async () => {
  const { user } = openRecorded("/", ["sessions", "repos", "devices"], github);
  const menu = await screen.findByRole("navigation", { name: "Main" });
  for (const [name, title, address] of [["Repositories", "Repositories", "/repos"], ["Teams", "Teams", "/teams"], ["Machines", "My machines", "/machines"], ["Settings", "Settings", "/settings"], ["Sessions", "My sessions", "/"]]) {
    await user.click(within(menu).getByRole("link", { name }));
    expect(await screen.findByRole("heading", { level: 1, name: title })).toBeVisible();
    expect(location.pathname).toBe(address);
    expect(within(menu).getByRole("link", { name })).toHaveAttribute("aria-current", "page");
  }
});

test("addresses that lead nowhere say so", async () => {
  const first = open("/nonsense");
  expect(await screen.findByText(/This page doesn't exist/)).toBeVisible();
  first.unmount();
  const second = open("/sessions/none", { "/api/sessions/none": refuse(404, "not_found", "no") });
  expect(await screen.findByText(/or you don't have access to it/)).toBeVisible();
  second.unmount();
});

test("when the server is away the page says so and can try again", async () => {
  const { press, known } = open("/repos", { "/api/repos": new TypeError("offline") });
  expect(await screen.findByText(/The server can't be reached/)).toBeVisible();
  known["GET /api/repos"] = recorded("repos");
  await press("Try again");
  expect(await screen.findByRole("link", { name: /acme\/shop/ })).toBeVisible();
});

test("an answer that is no JSON is an error with its number", async () => {
  open("/repos", { "/api/repos": Object.assign(refuse(502, "", ""), { body: "<html>Bad gateway</html>" }) });
  expect(await screen.findByText("The server answered 502.")).toBeVisible();
});

test("a page that breaks doesn't take the site with it", async () => {
  vi.spyOn(console, "error").mockImplementation(() => {});
  open("/repos", { "/api/repos": { not: "a list" } });
  expect(await screen.findByText("This page broke")).toBeVisible();
  expect(screen.getByRole("navigation", { name: "Main" })).toBeVisible();
});

test("the theme is remembered", async () => {
  const { press } = open("/", { ...list, "/api/me": me({ devices: 1 }) });
  await press(/Use the dark theme/);
  expect(document.documentElement.dataset.theme).toBe("dark");
  expect(localStorage.getItem("unpack-theme")).toBe("dark");
  await press(/Use the light theme/);
  expect(document.documentElement.dataset.theme).toBe("light");
});

test("signing out", async () => {
  const { press, sent } = open("/", { ...list, "POST /auth/logout": null });
  await press("Sign out ana");
  await waitFor(() => expect(sent()).toEqual([["POST", "/auth/logout", undefined]]));
});

// Settings

test("each choice in the settings is sent at once, and only that one", async () => {
  const { user, sent } = open("/settings", { ...github, "PATCH /api/me/settings": { ok: true } });
  await user.click(await screen.findByLabelText("Let AI review what the checks find"));
  await user.click(screen.getByLabelText("Send numbers and results only, no text"));
  const credits = screen.getByRole("spinbutton");
  await user.clear(credits);
  expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
  await user.type(credits, "7");
  await user.click(screen.getByRole("button", { name: "Save" }));
  await user.type(screen.getByLabelText(/Never look at these repositories/), "a/b{enter}c/d");
  await user.click(screen.getAllByRole("button", { name: "Save" }).at(-1)!);
  await waitFor(() => expect(sent()).toHaveLength(4));
  expect(sent().map((x) => x[2])).toEqual([{ ai_enabled: false }, { metadata_only: true }, { daily_credits: 7 }, { excluded_repos: ["a/b", "c/d"] }]);
});

test("deleting the account needs the name typed", async () => {
  const { user, press, sent } = open("/settings", { ...github, "DELETE /api/me?confirm=ana": refuse(500, "x", "Not possible now") });
  await press("Delete my account");
  const sure = screen.getByRole("button", { name: "Delete my account" });
  expect(sure).toBeDisabled();
  await user.type(screen.getByLabelText(/to confirm/), "ana");
  await user.click(sure);
  expect(await screen.findByRole("alert")).toHaveTextContent("Not possible now");
  expect(sent()).toHaveLength(1);
});

// Machines

test("machines can be moved to a team and signed out", async () => {
  const [d] = recorded<Device[]>("devices"), team = me().teams.find((t) => !t.personal)!, own = me().teams.find((t) => t.personal)!;
  const { user, press, sent } = open("/machines", { "/api/devices": [d, { ...d, id: "old", name: "old one", removed: "2026-12-01T10:00:00Z", removed_why: "removed on the website" }],
    [`PATCH /api/devices/${d.id}`]: { ok: true }, [`DELETE /api/devices/${d.id}`]: null });
  const choice = await screen.findByLabelText("New results go to");
  expect(choice).toHaveValue(team.id);
  await user.selectOptions(choice, "only me");
  await press("Sign out");
  await press("Sign out");
  await waitFor(() => expect(sent()).toEqual([["PATCH", `/api/devices/${d.id}`, { team: own.id }], ["DELETE", `/api/devices/${d.id}`, undefined]]));
  expect(screen.getByText("old one").closest("li")).toHaveTextContent("Signed out");
  expect(screen.getByText("old one").closest("li")).toHaveTextContent("removed on the website");
});

test("the credits that Unpack used on a machine", async () => {
  const [d] = recorded<Device[]>("devices");
  const ago = (n: number) => { const t = new Date(); t.setDate(t.getDate() - n); return t.toLocaleDateString("sv"); };
  open("/machines", { "/api/devices": [{ ...d, credits: { [ago(0)]: 1.5, [ago(29)]: 4, [ago(30)]: 100 } }, { ...d, id: "old", name: "older", credits: null }] });
  expect((await screen.findByText(d.name)).closest("li")).toHaveTextContent("1.50 today, 5.50 in the last 30 days");
  expect(screen.getByText("older").closest("li")).toHaveTextContent("unknown");
});

// Teams

test("making a team", async () => {
  const t = recorded<Team>("team-admin");
  const { user, press, sent } = open("/teams", { "POST /api/teams": { id: t.id }, [`/api/teams/${t.id}`]: t });
  await user.type(await screen.findByLabelText("Name"), "Shop");
  await press("Create");
  expect(await screen.findByRole("heading", { level: 1, name: "Shop" })).toBeVisible();
  expect(sent()).toEqual([["POST", "/api/teams", { name: "Shop" }]]);
});

const show = (t: Team, more = {}) => open(`/teams/${t.id}`, { [`/api/teams/${t.id}`]: t, ...more });

test("an admin invites, changes roles, removes people and saves settings", async () => {
  const t = recorded<Team>("team-admin"), at = `/api/teams/${t.id}`;
  const { user, press, sent } = show(t, { [`POST ${at}/invites`]: recorded("invite"), [`DELETE ${at}/invites/${t.invites![0].id}`]: null, [`PATCH ${at}/members/ben`]: { ok: true },
    [`DELETE ${at}/members/ben`]: null, [`PATCH ${at}`]: { ok: true } });
  await press("Make an invite");
  expect(await screen.findByText(/--invite inv_CODE/)).toBeVisible();
  expect(screen.getByText("https://unpack.test/join?code=inv_CODE")).toBeVisible();
  await press("Cancel it");
  await user.selectOptions(screen.getByLabelText("Role of ben"), "admin");
  await press("Remove");
  await press("Remove");
  const settings = panel("Team settings");
  await user.type(within(settings).getByLabelText(/Only take sessions/), "acme, more");
  await user.click(within(settings).getByRole("button", { name: "Save" }));
  await waitFor(() => expect(sent()).toHaveLength(5));
  expect(sent()[2]).toEqual(["PATCH", `${at}/members/ben`, { role: "admin" }]);
  expect(sent()[3].slice(0, 2)).toEqual(["DELETE", `${at}/members/ben`]);
  expect(sent()[4][2]).toEqual({ ...t.settings, repo_owners: ["acme", " more"] });
  expect(within(panel("Members")).queryAllByRole("button", { name: "Remove" })).toHaveLength(1); // nobody removes themself here
});

test("deleting a team needs its name", async () => {
  const t = recorded<Team>("team-admin");
  const { user, press, sent } = show(t, { [`DELETE /api/teams/${t.id}?confirm=Shop`]: null });
  await press("Delete this team");
  await user.type(screen.getByLabelText(/to confirm/), "Shop");
  await press("Delete this team");
  await waitFor(() => expect(location.pathname).toBe("/teams"));
  expect(sent()).toHaveLength(1);
});

test("a member can only leave", async () => {
  const t = recorded<Team>("team-member"), you = t.members.find((m) => m.you)!;
  const { press, sent } = show(t, { [`DELETE /api/teams/${t.id}/members/${you.login}`]: null });
  await screen.findByRole("heading", { level: 1, name: "Shop" });
  expect(screen.queryByText("Invite people")).toBeNull();
  expect(screen.queryByText("Team settings")).toBeNull();
  expect(screen.queryByRole("combobox")).toBeNull();
  await press("Leave this team");
  await press("Leave this team");
  await waitFor(() => expect(location.pathname).toBe("/teams"));
  expect(sent()).toHaveLength(1);
});

test("joining with a link, and an invite that no longer works", async () => {
  const t = recorded<Team>("team-member");
  const first = open("/join?code=inv_CODE", { "POST /api/join": { id: t.id }, [`/api/teams/${t.id}`]: t });
  await first.press("Join");
  expect(await screen.findByRole("heading", { level: 1, name: "Shop" })).toBeVisible();
  expect(first.sent()[0][2]).toEqual({ code: "inv_CODE" });
  first.unmount();
  const second = open("/join?code=old", { "POST /api/join": refuse(404, "invalid_invite", "this invite code is wrong, expired or cancelled") });
  await second.press("Join");
  expect(await screen.findByRole("alert")).toHaveTextContent("expired or cancelled");
});

// Connecting a machine

test("a person sees what is sent before connecting a machine", async () => {
  const { user, press, sent } = openRecorded("/device?code=ABCD-EFGH", ["device-request"], { "POST /api/device-requests/ABCD-EFGH": { approved: true }, ...list });
  expect(await screen.findByText("ABCD-EFGH")).toBeVisible();
  const main = screen.getByRole("main");
  for (const text of ["work-laptop", "What is sent:", "Who sees it:", "at most 100 a day", "short parts of sessions also go to Test (m)"]) expect(main).toHaveTextContent(text);
  const where = screen.getByLabelText("Results go to"), team = recorded("device-request").invited_to.id;
  expect(where).toHaveValue(team); // the invite decides
  expect(main).toHaveTextContent("Your team sees counts");
  await user.selectOptions(where, "only me");
  expect(main).toHaveTextContent("Nothing is shared.");
  await user.selectOptions(where, team);
  await press("Connect");
  expect(await screen.findByRole("heading", { name: "Your machine is connected" })).toBeVisible();
  expect(sent()[0][2]).toEqual({ approve: true, team });
  await press("See my sessions");
  expect(location.pathname).toBe("/");
});

test("a request can be turned down, and a code can be typed", async () => {
  const { user, press, sent } = openRecorded("/device", ["device-request"], { "POST /api/device-requests/ABCD-EFGH": { approved: false } });
  await user.type(await screen.findByLabelText("The code shown in your terminal"), "ABCD-EFGH");
  await press("Next");
  await press("Turn down");
  expect(await screen.findByRole("heading", { name: "Turned down" })).toBeVisible();
  expect(sent()[0][2]).toEqual({ approve: false, team: null });
});

// Copying

let copied: string[] = [];
beforeEach(() => { copied = []; });
afterEach(() => vi.unstubAllGlobals());

test("the command can be copied", async () => {
  const { user } = open("/machines", { "/api/devices": [] });
  vi.spyOn(navigator.clipboard, "writeText").mockImplementation(async (t) => void copied.push(t));
  await user.click(await screen.findByRole("button", { name: "Copy" }));
  expect(await screen.findByRole("button", { name: "Copied" })).toBeVisible();
  expect(copied).toEqual(["curl -fsSL https://unpack.test/install.sh | sh"]);
});
