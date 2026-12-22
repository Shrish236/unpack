import { useState } from "react";
import { api, ApiError, type GitHubStatus, type Me } from "../api";
import { Danger, Head, Link, Panel, Problem, useAddress, useApi, useChange } from "../ui";

const install = (next: string) => `/auth/github/install?next=${encodeURIComponent(next)}`;
const login = (next: string) => `/auth/login?next=${encodeURIComponent(next)}`;

/** GitHub wants the app's description as a posted form, so the browser sends one. */
function sendTo(action: string, manifest: string) {
  const form = Object.assign(document.createElement("form"), { method: "post", action });
  form.append(Object.assign(document.createElement("input"), { type: "hidden", name: "manifest", value: manifest }));
  document.body.append(form);
  form.submit();
}

const PROBLEM: Record<string, string> = {
  expired: "That took too long, or it was opened in another browser. Nothing was connected; please start again.",
  github: "GitHub did not hand over the new app. Please start again. If an unused app is left on GitHub, you can delete it there.",
  exists: "This server already has a GitHub App.",
};

function Create({ next, askCode }: { next: string; askCode: boolean }) {
  const [organization, setOrg] = useState("");
  const [code, setCode] = useState("");
  const start = useChange<void>(() => api("/api/setup/github", "POST", { organization: organization.trim(), code: code.trim(), next }), (r) => sendTo(r.action, r.manifest));
  return (
    <form className="stack" onSubmit={(e) => { e.preventDefault(); start.mutate(); }}>
      <p>Unpack gets its own small GitHub App, so that it can open pull requests for you. GitHub asks you three things:</p>
      <ol className="bullets">
        <li><b>Create the app.</b> Everything is filled in; press the green button.</li>
        <li><b>Install it.</b> Choose the repositories where Unpack may open pull requests.</li>
        <li><b>Sign in.</b> This shows Unpack that you may change those repositories.</li>
      </ol>
      <p className="quiet">The app can read code, add a branch and open a pull request. Unpack never merges and never writes to an existing branch. The app belongs to you, and its key is stored encrypted on this server.</p>
      {askCode && <label>The setup code of this server <input type="password" autoComplete="off" value={code} onChange={(e) => setCode(e.target.value)} /></label>}
      <details><summary>The repositories belong to an organization</summary>
        <label>Name of the organization on GitHub <input value={organization} maxLength={39} onChange={(e) => setOrg(e.target.value)} placeholder="empty: your own account" /></label>
      </details>
      <div className="row"><button className="btn primary" disabled={start.isPending || start.isSuccess || (askCode && !code.trim())}>{start.isPending || start.isSuccess ? "Opening GitHub…" : "Connect GitHub"}</button></div>
      <Problem error={start.error} />
    </form>
  );
}

function Status({ s, next }: { s: GitHubStatus; next: string }) {
  const forget = useChange<void>(() => api("/api/setup/github", "DELETE"));
  const missing = s.repos.filter((r) => r.installed === false);
  return (
    <>
      {s.problem && <p className="error" role="alert">{s.problem}</p>}
      <p className="row">
        {s.account ? <span>Your account: <b>{s.account}</b></span> : <><span>Your GitHub account is not connected yet.</span><a className="btn sm primary" href={login(next)}>Sign in with GitHub</a></>}
      </p>
      {s.repos.length === 0 ? <p className="quiet">Your repositories appear here with their first session.</p> : (
        <ul className="files">{s.repos.map((r) => <li key={r.name}><code>{r.name}</code> <span className={`chip ${r.installed ? "ok" : ""}`}>{r.installed ? "Ready for pull requests" : r.installed === null ? "Unknown" : "App not installed"}</span></li>)}</ul>
      )}
      <div className="row">
        <a className={`btn sm ${missing.length && s.account ? "primary" : ""}`} href={install(next)}>Choose repositories on GitHub</a>
        {s.app?.url && <a className="btn sm" href={s.app.url} rel="noreferrer">See the app</a>}
        {s.can_forget && <Danger label="Start again" sure="Unpack forgets this app and you can create a new one. Delete the old one on GitHub yourself." onYes={() => forget.mutate()} busy={forget.isPending} />}
      </div>
      <Problem error={forget.error} />
    </>
  );
}

/** In the settings: what is connected, or how to connect it. */
export function GitHubPanel() {
  const q = useApi<GitHubStatus>("/api/github");
  return (
    <Panel title="GitHub">
      {q.data ? q.data.app ? <Status s={q.data} next="/settings" />
        : q.data.can_create ? <Create next="/settings" askCode={false} />
          : <p className="quiet">This server can't open pull requests yet. Its owner can connect it at <Link className="link" href="/setup">/setup</Link>.</p>
        : <Problem error={q.error} />}
      {!q.data && !q.error && <p className="quiet" role="status">Loading…</p>}
    </Panel>
  );
}

/** The page people land on from an issue, or on a new public server before anyone can sign in. */
export function Setup({ me }: { me: Me | null }) {
  const { search } = useAddress();
  const wanted = search.get("next") ?? "";
  const next = wanted.startsWith("/") && !wanted.startsWith("//") ? wanted : me ? "/settings" : "/";
  const problem = PROBLEM[search.get("problem") ?? ""];
  const q = useApi<GitHubStatus>("/api/github");
  const out = q.error instanceof ApiError && q.error.status === 401;
  const local = ["localhost", "127.0.0.1"].includes(location.hostname);
  return (
    <main className="wrap page narrow">
      <Head title="Connect GitHub" />
      <Panel>
        {problem && <p className="error" role="alert">{problem}</p>}
        {q.data?.app ? <Status s={q.data} next={next} />
          : q.data || out ? <Create next={next} askCode={!local} />
            : q.error ? <Problem error={q.error} /> : <p className="quiet" role="status">Loading…</p>}
      </Panel>
    </main>
  );
}
