import { useState } from "react";
import { api, type Device, type Me, type Team } from "../api";
import { Copy, Danger, day, Gate, go, Head, Link, num, Panel, plural, Problem, useAddress, useApi, useChange, when } from "../ui";
import { GitHubPanel } from "./GitHub";
import { installCommand } from "./Sessions";

export function Settings({ me }: { me: Me }) {
  const s = me.settings;
  const [limit, setLimit] = useState(String(s.daily_credits));
  const [repos, setRepos] = useState(s.excluded_repos.join("\n"));
  const save = useChange((b: Partial<Me["settings"]>) => api("/api/me/settings", "PATCH", b));
  const del = useChange<void>(() => api(`/api/me?confirm=${encodeURIComponent(me.login)}`, "DELETE"), () => location.assign("/"));
  const n = Number(limit);
  return (
    <main className="wrap page narrow">
      <Head title="Settings">Your machines pick up changes within 30 minutes.</Head>
      <Problem error={save.error} />
      <Panel title="AI review">
        <label className="check"><input type="checkbox" checked={s.ai_enabled} onChange={(e) => save.mutate({ ai_enabled: e.target.checked })} /> Let AI review what the checks find</label>
        <p className="quiet">It runs on your machine through your own Kiro sign-in and uses your Kiro credits. Without it, the fixed checks still run. <Link href="/machines">See the credits used</Link></p>
        <form className="row" onSubmit={(e) => { e.preventDefault(); save.mutate({ daily_credits: n }); }}>
          <label>At most <input type="number" min={0} max={1000} step="any" value={limit} onChange={(e) => setLimit(e.target.value)} /> credits a day on each machine, for reviews and fixes together. <code>unpack ai 200</code> on a machine wins over this.</label>
          {n !== s.daily_credits && <button className="btn sm" disabled={limit === "" || !(n >= 0) || save.isPending}>Save</button>}
        </form>
      </Panel>
      <Panel title="What is sent">
        <label className="check"><input type="checkbox" checked={s.metadata_only} onChange={(e) => save.mutate({ metadata_only: e.target.checked })} /> Send numbers and results only, no text</label>
        <p className="quiet">Then there are no timelines, and your sessions add no evidence for fixes. This counts for new uploads. For one repository, put <code>capture: metadata</code> or <code>capture: off</code> into its <code>.unpack.yml</code>.</p>
        <form onSubmit={(e) => { e.preventDefault(); save.mutate({ excluded_repos: repos.split("\n") }); }}>
          <label className="wide">Never look at these repositories (owner/name, one on each line)<textarea rows={3} value={repos} onChange={(e) => setRepos(e.target.value)} /></label>
          {repos !== s.excluded_repos.join("\n") && <button className="btn sm" disabled={save.isPending}>Save</button>}
        </form>
      </Panel>
      <GitHubPanel />
      <Panel title="Your data">
        <p className="row"><a className="btn sm" href="/api/me/export" download="unpack-sessions.json">Download my results</a></p>
        <Danger label="Delete my account" word={me.login} busy={del.isPending} onYes={() => del.mutate()}
          sure="This deletes your account, all your sessions in every team, and signs out your machines. It can't be undone." />
        <Problem error={del.error} />
      </Panel>
    </main>
  );
}

/** Credits by day, as the machine counts its days. */
function Used({ credits }: { credits: Record<string, number> | null }) {
  if (!credits) return <p className="quiet">Credits used by Unpack: unknown. This machine has not reported them yet.</p>;
  const ago = (n: number) => { const d = new Date(); d.setDate(d.getDate() - n); return d.toLocaleDateString("sv"); }; // as 2026-12-31
  const month = Object.entries(credits).filter(([day]) => day >= ago(29)).reduce((sum, [, n]) => sum + n, 0);
  return <p>Credits used by Unpack: <b>{num(credits[ago(0)] ?? 0)}</b> today, <b>{num(month)}</b> in the last 30 days</p>;
}

export function Devices({ me }: { me: Me }) {
  const q = useApi<Device[]>("/api/devices");
  const remove = useChange((id: string) => api(`/api/devices/${id}`, "DELETE"));
  const move = useChange((v: { id: string; team: string }) => api(`/api/devices/${v.id}`, "PATCH", { team: v.team }));
  return (
    <main className="wrap page">
      <Head title="My machines" />
      <Problem error={remove.error ?? move.error} />
      <Gate q={q}>
        {(rows) => (
          <Panel>
            {rows.length === 0 && <p className="quiet">No machine is connected yet.</p>}
            <ul className="list">
              {rows.map((d) => (
                <li key={d.id} className={`finding ${d.removed ? "faded" : ""}`}>
                  <div className="row">
                    <b>{d.name}</b><span className="quiet">{d.os}{d.cli_version && ` · Unpack ${d.cli_version}`}</span>
                    {d.removed && <span className="chip">Signed out</span>}
                  </div>
                  <p className="quiet">Added {day(d.added)} · {d.removed ? `signed out ${when(d.removed)}${d.removed_why ? `: ${d.removed_why}` : ""}` : `last seen ${when(d.last_seen)}`}</p>
                  {!d.removed && <Used credits={d.credits} />}
                  {!d.removed && <div className="row">
                    <label>New results go to <select value={d.team?.id} onChange={(e) => move.mutate({ id: d.id, team: e.target.value })}>
                      {me.teams.map((t) => <option key={t.id} value={t.id}>{t.personal ? "only me" : t.name}</option>)}</select></label>
                    <Danger label="Sign out" sure="This machine stops sending at once." onYes={() => remove.mutate(d.id)} busy={remove.isPending} />
                  </div>}
                </li>
              ))}
            </ul>
          </Panel>
        )}
      </Gate>
      <Panel title="Add a machine"><p>Paste this into a terminal there:</p><Copy text={installCommand(me)} /></Panel>
    </main>
  );
}

export function Teams({ me }: { me: Me }) {
  const [name, setName] = useState("");
  const add = useChange<void>(() => api("/api/teams", "POST", { name }), (r) => go(`/teams/${r.id}`));
  const own = me.teams.filter((t) => !t.personal);
  return (
    <main className="wrap page narrow">
      <Head title="Teams">A team sees the repeated problems of its repositories together. Your sessions stay yours.</Head>
      <Panel title="Your teams">
        {own.length === 0 && <p className="quiet">You are in no team. You need none to use Unpack.</p>}
        <ul className="list">{own.map((t) => <li key={t.id}><a className="item" href={`/teams/${t.id}`} onClick={(e) => { e.preventDefault(); go(`/teams/${t.id}`); }}><b>{t.name}</b><span className="chip">{t.role}</span></a></li>)}</ul>
      </Panel>
      <Panel title="Create a team">
        <form className="row" onSubmit={(e) => { e.preventDefault(); add.mutate(); }}>
          <label>Name <input value={name} maxLength={80} onChange={(e) => setName(e.target.value)} /></label>
          <button className="btn sm" disabled={!name.trim() || add.isPending}>Create</button>
        </form>
        <Problem error={add.error} />
      </Panel>
    </main>
  );
}

export function TeamPage({ id }: { id: string }) {
  const q = useApi<Team>(`/api/teams/${id}`);
  return <main className="wrap page narrow"><Gate q={q}>{(t) => <TeamView key={t.id} t={t} />}</Gate></main>;
}

function TeamView({ t }: { t: Team }) {
  const at = `/api/teams/${t.id}`;
  const admin = t.role === "admin";
  const s = t.settings;
  const [form, set] = useState({ session_days: s.session_days, result_days: s.result_days, repo_owners: s.repo_owners.join(", "), auto_update: s.auto_update });
  const [made, setMade] = useState<{ install: string; link: string } | null>(null);
  const invite = useChange<void>(() => api(`${at}/invites`, "POST", {}), setMade);
  const change = useChange((f: () => Promise<unknown>) => f());
  const remove = useChange<void>(() => api(`${at}?confirm=${encodeURIComponent(t.name)}`, "DELETE"), () => go("/teams"));
  const you = t.members.find((m) => m.you)!;
  return (
    <>
      <Head title={t.name}>{plural(t.members.length, "member")}</Head>
      <Problem error={change.error ?? invite.error} />
      {admin && <Panel title="Invite people">
        {made ? <><p>Send this to your team. One command installs Unpack, signs them in and joins the team. It works for 7 days.</p><Copy text={made.install} />
          <p className="quiet">Already using Unpack? This link joins the team:</p><Copy text={made.link} /><p className="quiet">The code is shown only once.</p></>
          : <button className="btn primary" disabled={invite.isPending} onClick={() => invite.mutate()}>Make an invite</button>}
        {!!t.invites?.length && <ul className="bullets">{t.invites.map((i) => <li key={i.id}>Works until {day(i.expires_at)}, used {plural(i.uses, "time")} <button className="link" onClick={() => change.mutate(() => api(`${at}/invites/${i.id}`, "DELETE"))}>Cancel it</button></li>)}</ul>}
      </Panel>}
      <Panel title="Members">
        <ul className="list">
          {t.members.map((m) => (
            <li key={m.login} className="row member">
              <b>{m.login}{m.you && " (you)"}</b>
              {admin ? <select aria-label={`Role of ${m.login}`} value={m.role} onChange={(e) => { const role = e.target.value; change.mutate(() => api(`${at}/members/${m.login}`, "PATCH", { role })); }}><option value="admin">admin</option><option value="member">member</option></select> : <span className="chip">{m.role}</span>}
              {admin && !m.you && <Danger label="Remove" sure={`This removes ${m.login} and deletes their sessions in this team.`} onYes={() => change.mutate(() => api(`${at}/members/${m.login}`, "DELETE"))} />}
            </li>
          ))}
        </ul>
        <Danger label="Leave this team" sure="Your sessions in this team are deleted." onYes={() => change.mutate(() => api(`${at}/members/${you.login}`, "DELETE").then(() => go("/teams")))} />
      </Panel>
      {admin && <Panel title="Team settings">
        <form className="stack" onSubmit={(e) => { e.preventDefault(); change.mutate(() => api(at, "PATCH", { ...form, repo_owners: form.repo_owners.split(",") })); }}>
          <label>Keep the full text of sessions for <input type="number" min={1} max={365} value={form.session_days} onChange={(e) => set({ ...form, session_days: +e.target.value })} /> days</label>
          <label>Keep results for <input type="number" min={1} max={1095} value={form.result_days} onChange={(e) => set({ ...form, result_days: +e.target.value })} /> days</label>
          <label className="wide">Only take sessions of these GitHub owners (empty: all). Others stay in the person's own space.<input value={form.repo_owners} onChange={(e) => set({ ...form, repo_owners: e.target.value })} placeholder="my-company" /></label>
          <label className="check"><input type="checkbox" checked={form.auto_update} onChange={(e) => set({ ...form, auto_update: e.target.checked })} /> Keep Unpack up to date on the team's machines</label>
          <div className="row"><button className="btn sm" disabled={change.isPending}>Save</button>{change.isSuccess && <span className="quiet" role="status">Saved.</span>}</div>
        </form>
        <Danger label="Delete this team" word={t.name} busy={remove.isPending} onYes={() => remove.mutate()} sure="This deletes the team with all its sessions and results. It can't be undone." />
        <Problem error={remove.error} />
      </Panel>}
    </>
  );
}

export function Join() {
  const { search } = useAddress();
  const code = search.get("code") ?? "";
  const join = useChange<void>(() => api("/api/join", "POST", { code }), (r) => go(`/teams/${r.id}`));
  return <main className="wrap page narrow"><Head title="Join a team" /><Panel>
    <p>Members see the repeated problems of the team's repositories. Nobody else sees your sessions. New results of a machine go to the team only after you choose that under My machines.</p>
    <p className="row"><button className="btn primary" disabled={!code || join.isPending} onClick={() => join.mutate()}>Join</button></p><Problem error={join.error} /></Panel></main>;
}

interface Ask { code: string; device_name: string; os: string; invited_to: { id: string; name: string } | null; teams: { id: string; name: string }[]; server_ai: string | null }

export function Approve({ me }: { me: Me }) {
  const { search } = useAddress();
  const code = search.get("code") ?? "";
  const [typed, setTyped] = useState("");
  if (!code) return <main className="wrap page narrow"><Head title="Connect a machine" /><Panel>
    <form className="row" onSubmit={(e) => { e.preventDefault(); go(`/device?code=${encodeURIComponent(typed)}`); }}>
      <label>The code shown in your terminal <input value={typed} onChange={(e) => setTyped(e.target.value)} autoFocus /></label><button className="btn sm" disabled={!typed.trim()}>Next</button></form></Panel></main>;
  return <ApproveCode key={code} code={code} me={me} />;
}

function ApproveCode({ code, me }: { code: string; me: Me }) {
  const path = `/api/device-requests/${encodeURIComponent(code)}`;
  const q = useApi<Ask>(path);
  const [team, setTeam] = useState<string | null>(null);
  const [done, setDone] = useState<boolean | null>(null);
  const send = useChange((v: { approve: boolean; team: string | null }) => api(path, "POST", v), (r) => setDone(r.approved));
  if (done !== null) return <main className="wrap page narrow"><Head title={done ? "Your machine is connected" : "Turned down"} /><Panel>
    <p>{done ? "You can close this page. Unpack now runs in the background; there is nothing else to do." : "This machine was not connected."}</p>
    {done && <p><button className="btn" onClick={() => go("/")}>See my sessions</button></p>}</Panel></main>;
  return (
    <main className="wrap page narrow">
      <Gate q={q}>
        {(d) => {
          const target = team ?? d.invited_to?.id ?? "";
          const options = [...(d.invited_to && !d.teams.some((t) => t.id === d.invited_to!.id) ? [d.invited_to] : []), ...d.teams];
          return (
            <>
              <Head title="Connect this machine?">Signed in as {me.login}</Head>
              <Panel>
                <p className="big-code">{d.code}</p>
                <p>Check that your terminal shows this code. The machine calls itself <b>{d.device_name}</b> ({d.os || "unknown system"}). If you did not just start this, turn it down.</p>
                {options.length > 0 && <label>Results go to <select value={target} onChange={(e) => setTeam(e.target.value)}><option value="">only me</option>{options.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}</select></label>}
                <h3>What Unpack does</h3>
                <ul className="bullets">
                  <li><b>What is sent:</b> your Kiro sessions, also those outside a git repository, from the last 90 days and from now on: messages, commands, file changes, and the rules and skills they used. Passwords and keys are removed first.</li>
                  <li><b>Who sees it:</b> only you see your sessions. {target ? "Your team sees counts and short evidence for repeated problems, without names." : "Nothing is shared."}</li>
                  <li><b>AI:</b> a small AI review runs on this machine through your own Kiro sign-in. It uses your Kiro credits, at most {me.settings.daily_credits} a day.{d.server_ai && ` To write fixes for repeated problems, short parts of sessions also go to ${d.server_ai}.`}</li>
                  <li><b>Your choice:</b> you can turn off AI, leave out repositories, send no text, or delete everything at any time in the settings.</li>
                </ul>
                <div className="row">
                  <button className="btn primary" disabled={send.isPending} onClick={() => send.mutate({ approve: true, team: target || null })}>Connect</button>
                  <button className="btn" disabled={send.isPending} onClick={() => send.mutate({ approve: false, team: null })}>Turn down</button>
                </div>
                <Problem error={send.error} />
              </Panel>
            </>
          );
        }}
      </Gate>
    </main>
  );
}
