import { Component, useState, type ReactNode } from "react";
import { Moon, Sun } from "lucide-react";
import { api, ApiError, type Me } from "./api";
import { Gate, Head, Link, loginHref, Panel, useAddress, useApi } from "./ui";
import { Approve, Devices, Join, Settings, TeamPage, Teams } from "./pages/Account";
import { Setup } from "./pages/GitHub";
import { How } from "./pages/How";
import { Issue } from "./pages/Issue";
import { Repo, Repos } from "./pages/Repos";
import { Session } from "./pages/Session";
import { Sessions } from "./pages/Sessions";
import "./styles/base.css";
import "./styles/app.css";

function ThemeButton() {
  const [dark, set] = useState(document.documentElement.dataset.theme === "dark");
  return (
    <button className="btn icon-btn" aria-label={`Use the ${dark ? "light" : "dark"} theme`} onClick={() => {
      const next = dark ? "light" : "dark";
      document.documentElement.dataset.theme = next;
      try { localStorage.setItem("unpack-theme", next); } catch { /* private window */ }
      set(!dark);
    }}>{dark ? <Sun size={16} /> : <Moon size={16} />}</button>
  );
}

const Mark = () => (
  <svg width={24} height={24} viewBox="0 0 26 26" aria-hidden="true">
    <rect x="1" y="1" width="16" height="16" rx="4" fill="var(--agent)" /><rect x="9" y="9" width="16" height="16" rx="4" fill="var(--human)" fillOpacity="0.92" />
  </svg>
);

/** If a page breaks, the rest of the site stays. */
class Safe extends Component<{ children: ReactNode }, { broken: boolean }> {
  state = { broken: false };
  static getDerivedStateFromError() { return { broken: true }; }
  render() {
    return this.state.broken ? <main className="wrap page"><Panel title="This page broke"><p><button className="btn sm" onClick={() => location.reload()}>Load it again</button></p></Panel></main> : this.props.children;
  }
}

function Page({ me }: { me: Me }) {
  const { path } = useAddress();
  const [, a, id] = path.split("/");
  if (!a) return <Sessions me={me} />;
  if (a === "sessions" && id) return <Session key={id} id={id} />;
  if (a === "repos") return id ? <Repo key={id} id={id} /> : <Repos me={me} />;
  if (a === "issues" && id) return <Issue key={id} id={id} />;
  if (a === "teams") return id ? <TeamPage key={id} id={id} /> : <Teams me={me} />;
  if (a === "machines") return <Devices me={me} />;
  if (a === "settings") return <Settings me={me} />;
  if (a === "how-it-works") return <How />;
  if (a === "setup") return <Setup me={me} />;
  if (a === "device") return <Approve me={me} />;
  if (a === "join") return <Join />;
  return <main className="wrap page"><Head title="Not found" /><Panel><p>This page doesn't exist. <Link className="link" href="/">Go to my sessions</Link></p></Panel></main>;
}

const Welcome = () => (
  <main className="wrap page narrow">
    <Head title="See what goes wrong in your AI coding sessions" />
    <Panel>
      <p>Unpack looks at your Kiro sessions on your own machine, finds rules that were ignored, work that was claimed but not done, and commands that kept failing. When something keeps happening, it writes a fix for your rules and shows whether it helped.</p>
      <p><a className="btn primary" href={loginHref()}>Sign in with GitHub</a></p>
    </Panel>
  </main>
);

const NAV: [string, string][] = [["/", "Sessions"], ["/repos", "Repositories"], ["/teams", "Teams"], ["/machines", "Machines"], ["/settings", "Settings"], ["/how-it-works", "How it works"]];

export default function App() {
  const { path } = useAddress();
  const me = useApi<Me>("/api/me");
  const out = me.error instanceof ApiError && me.error.status === 401;
  const here = (href: string) => href === "/" ? path === "/" || path.startsWith("/sessions") : path.startsWith(href) || (href === "/repos" && path.startsWith("/issues"));
  return (
    <>
      <header className="nav"><div className="wrap nav-in">
        <Link className="brand" href="/"><Mark />Unpack</Link>
        {me.data && <nav className="nav-links" aria-label="Main">{NAV.map(([href, label]) => <Link key={href} href={href} aria-current={here(href) ? "page" : undefined}>{label}</Link>)}</nav>}
        <div className="nav-end">
          {me.data && <button className="link" onClick={() => void api("/auth/logout", "POST").finally(() => location.assign("/"))}>Sign out {me.data.login}</button>}
          <ThemeButton />
        </div>
      </div></header>
      <Safe key={path}>{out ? (path === "/setup" ? <Setup me={null} /> : <Welcome />) : <Gate q={me}>{(d) => <Page me={d} />}</Gate>}</Safe>
    </>
  );
}
