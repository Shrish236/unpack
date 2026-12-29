import { useState } from "react";
import type { Me, SessionRow } from "../api";
import { Copy, Gate, go, Head, Link, num, OutcomeChip, OUTCOME, Panel, plural, RunChip, useAddress, useApi, when } from "../ui";

export const installCommand = (me: Me) => `curl -fsSL ${me.server}/install.sh | sh`;

export function Install({ me }: { me: Me }) {
  return (
    <Panel title="Set up your machine">
      <p>Paste this into a terminal on the machine where you use Kiro. It installs Unpack, signs you in and starts it in the background. That is all.</p>
      <Copy text={installCommand(me)} />
      <details>
        <summary>Only for some repositories?</summary>
        <p>Use this instead, with the repository's name on GitHub. Unpack then looks at nothing else. You can change it later with <code>unpack only</code>.</p>
        <Copy text={`${installCommand(me)} -s -- --only owner/name`} />
      </details>
      <p className="quiet">Your sessions from the last 90 days appear here first, new ones about 15 minutes after they end. Secrets are removed before anything leaves your machine.</p>
    </Panel>
  );
}

export function Sessions({ me }: { me: Me }) {
  const { search } = useAddress();
  const [limit, setLimit] = useState(50);
  const set = (k: string, v: string) => {
    const s = new URLSearchParams(search);
    v ? s.set(k, v) : s.delete(k);
    go(`/?${s}`);
  };
  const ask = new URLSearchParams({ limit: String(limit) });
  for (const k of ["repo", "outcome", "problems", "started_by"]) if (search.get(k)) ask.set(k, search.get(k)!);
  for (const k of ["after", "before"]) {
    const v = search.get(k);
    if (!v) continue;
    const d = new Date(`${v}T00:00:00`);
    if (k === "before") d.setDate(d.getDate() + 1); // up to the end of that day
    ask.set(k, d.toISOString());
  }
  const filtered = [...ask.keys()].length > 1;
  const q = useApi<{ sessions: SessionRow[]; more: boolean; repos: { id: string; name: string }[] }>(`/api/sessions?${ask}`, 60_000);
  return (
    <main className="wrap page">
      <Head title="My sessions">Only you can see these.</Head>
      <Gate q={q}>
        {(d) =>
          d.sessions.length === 0 && !filtered ? (
            me.devices ? <Panel title="No sessions yet"><p className="quiet">Your machine is connected. Sessions appear here about 15 minutes after they end.</p></Panel> : <Install me={me} />
          ) : (
            <>
              <div className="filters" role="group" aria-label="Filters">
                <label>Repository
                  <select value={search.get("repo") ?? ""} onChange={(e) => set("repo", e.target.value)}>
                    <option value="">All</option>
                    {d.repos.map((r) => <option key={r.id} value={r.id}>{r.name}</option>)}
                  </select>
                </label>
                <label>Outcome
                  <select value={search.get("outcome") ?? ""} onChange={(e) => set("outcome", e.target.value)}>
                    <option value="">All</option>
                    {Object.entries(OUTCOME).map(([k, v]) => <option key={k} value={k}>{v[0]}</option>)}
                  </select>
                </label>
                <label>Started by
                  <select value={search.get("started_by") ?? ""} onChange={(e) => set("started_by", e.target.value)}>
                    <option value="">All</option><option value="person">You</option><option value="program">Workflows and other programs</option>
                  </select>
                </label>
                <label>From <input type="date" value={search.get("after") ?? ""} onChange={(e) => set("after", e.target.value)} /></label>
                <label>To <input type="date" value={search.get("before") ?? ""} onChange={(e) => set("before", e.target.value)} /></label>
                <label className="check"><input type="checkbox" checked={search.has("problems")} onChange={(e) => set("problems", e.target.checked ? "true" : "")} /> Only with problems</label>
              </div>
              <Panel>
                {d.sessions.length === 0 && <p className="quiet">No session fits these filters.</p>}
                <ul className="list">
                  {d.sessions.map((s) => (
                    <li key={s.id}>
                      <Link href={`/sessions/${s.id}`} className="item">
                        <span className="item-main">
                          <b>{s.title}</b>
                          <small>{s.repo.name}{s.run.worktree && ` (worktree ${s.run.worktree})`}{s.custom_agent && ` · agent ${s.custom_agent.name}${s.custom_agent.repo && s.custom_agent.repo !== s.repo.name ? ` from ${s.custom_agent.repo}` : ""}`} · {when(s.started_at)} · {s.model || "unknown model"}{!!s.subagent_count && ` · ${plural(s.subagent_count, "subagent")}`}{!s.finished && " · still open"}</small>
                        </span>
                        <span className="item-side">
                          <RunChip run={s.run} />
                          {s.problems > 0 && <span className="chip warn">{plural(s.problems, "problem")}</span>}
                          <OutcomeChip o={s.outcome} />
                          <span className="figure">{s.credits === null ? "cost unknown" : `${num(s.credits)} credits`}</span>
                        </span>
                      </Link>
                    </li>
                  ))}
                </ul>
                {d.more && (limit < 200 ? <button className="btn sm" onClick={() => setLimit(200)}>Show more</button> : <p className="quiet">Showing the newest 200. Use the dates to go further back.</p>)}
              </Panel>
            </>
          )
        }
      </Gate>
    </main>
  );
}
