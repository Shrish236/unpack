import { useEffect, useState, type AnchorHTMLAttributes, type ReactNode } from "react";
import { useMutation, useQuery, type UseQueryResult } from "@tanstack/react-query";
import { api, ApiError, type Outcome, type SessionRow } from "./api";

// Addresses: the browser's own history, without a library.

export function go(to: string) {
  history.pushState(null, "", to);
  dispatchEvent(new PopStateEvent("popstate"));
  scrollTo(0, 0);
}

/** The event or turn that the address points at, as in #step-31 or #turn-4. */
export const placeInAddress = () => ({ step: Number(/^#step-(\d+)$/.exec(location.hash)?.[1] ?? 0), turn: Number(/^#turn-(\d+)$/.exec(location.hash)?.[1] ?? 0) });

/** Goes to a place in the list of turns, which opens the turn, scrolls to the place and marks it. */
export function PlaceLink({ to, ...rest }: AnchorHTMLAttributes<HTMLAnchorElement> & { to: `step-${number}` | `turn-${number}` }) {
  return (
    <a {...rest} href={`#${to}`} onClick={(e) => {
      if (e.metaKey || e.ctrlKey || e.shiftKey || e.button) return;
      e.preventDefault();
      if (location.hash !== `#${to}`) history.pushState(null, "", `#${to}`);
      dispatchEvent(new Event("show-place"));
    }} />
  );
}
export const EventLink = ({ step }: { step: number }) => <PlaceLink to={`step-${step}`}>Event {step}</PlaceLink>;

/** Puts an element below the page's header. Rows that were never drawn have only a guessed height, so one jump lands in the wrong place:
 * it is repeated until the element stays where it is. */
export function bringIntoView(el: HTMLElement) {
  let still = 0, last = NaN, frames = 0;
  const step = () => {
    el.scrollIntoView({ behavior: "instant", block: "start" });
    const top = el.getBoundingClientRect().top;
    still = Math.abs(top - last) < 1 ? still + 1 : 0;
    last = top;
    if (still < 5 && ++frames < 60) id = requestAnimationFrame(step);
  };
  let id = requestAnimationFrame(step);
  return () => cancelAnimationFrame(id);
}

export function useAddress() {
  const [, set] = useState(0);
  useEffect(() => {
    const f = () => set((n) => n + 1);
    addEventListener("popstate", f);
    return () => removeEventListener("popstate", f);
  }, []);
  return { path: location.pathname, search: new URLSearchParams(location.search) };
}

export function Link({ href, ...rest }: AnchorHTMLAttributes<HTMLAnchorElement> & { href: string }) {
  return (
    <a
      href={href}
      onClick={(e) => {
        if (e.metaKey || e.ctrlKey || e.shiftKey || e.button) return;
        e.preventDefault();
        go(href);
      }}
      {...rest}
    />
  );
}

export const useApi = <T,>(path: string, refetchInterval?: number | ((q: { state: { data?: T } }) => number)) => useQuery<T, Error>({ queryKey: [path], queryFn: () => api<T>(path), refetchInterval });

export function useChange<V = void>(fn: (v: V) => Promise<unknown>, done?: (r: any) => void) {
  return useMutation<unknown, Error, V>({ mutationFn: fn, onSuccess: done });
}

export const loginHref = () => `/auth/login?next=${encodeURIComponent(location.pathname + location.search)}`;

export function Gate<T>({ q, children }: { q: UseQueryResult<T, Error>; children: (d: T) => ReactNode }) {
  if (q.data !== undefined) return <>{children(q.data)}</>;
  if (!q.error) return <Panel><p className="quiet" role="status">Loading…</p></Panel>;
  const missing = q.error instanceof ApiError && q.error.status === 404;
  return (
    <Panel title={missing ? "Not found" : "This could not be loaded"}>
      <p className="quiet">{missing ? "This page doesn't exist, or you don't have access to it." : q.error.message}</p>
      {!missing && <p><button className="btn sm" onClick={() => void q.refetch()}>Try again</button></p>}
    </Panel>
  );
}

const RUN: Record<SessionRow["run"]["kind"], [string, string]> = {
  person: ["", ""], workflow_step: ["Workflow", "One step of a workflow run, started by a program"],
  subagent: ["Started by an agent", "Another agent started this session"], automated: ["Automated run", "Kiro ran from a script or command, with nobody there to answer"],
  likely_program: ["Probably automated", "Kiro noted nothing, but the AI summary (Tier 2) thinks that a program ran this session"],
};
/** Who started a session, if it was no person. */
export const RunChip = ({ run }: { run: SessionRow["run"] }) => RUN[run.kind][0] ? <span className="chip agent" title={RUN[run.kind][1]}>{run.tool && run.kind === "automated" ? run.tool : RUN[run.kind][0]}{run.step && `: ${run.step}`}</span> : null;

export function Panel({ title, aside, children, className = "" }: { title?: ReactNode; aside?: ReactNode; children: ReactNode; className?: string }) {
  return (
    <section className={`panel ${className}`}>
      {(title || aside) && <div className="panel-h"><h2 className="panel-title">{title}</h2>{aside}</div>}
      {children}
    </section>
  );
}

export function Head({ title, crumbs, children, aside }: { title: string; crumbs?: ReactNode; children?: ReactNode; aside?: ReactNode }) {
  useEffect(() => {
    document.title = `${title} · Unpack`;
  }, [title]);
  return (
    <header className="page-head">
      <div>
        {crumbs && <div className="crumbs">{crumbs}</div>}
        <h1 className="page-title">{title}</h1>
        {children && <div className="page-sub">{children}</div>}
      </div>
      {aside}
    </header>
  );
}

export const Kpi = ({ value, label, sub }: { value: ReactNode; label: string; sub?: ReactNode }) => (
  <div className="kpi"><b className="kpi-num">{value}</b><span className="kpi-label">{label}</span>{sub && <small className="kpi-sub">{sub}</small>}</div>
);

export const Problem = ({ error }: { error: Error | null }) => (error ? <p className="error" role="alert">{error.message}</p> : null);

export function Copy({ text }: { text: string }) {
  const [done, set] = useState(false);
  return (
    <div className="copy">
      <code>{text}</code>
      <button className="btn sm" onClick={() => void navigator.clipboard.writeText(text).then(() => { set(true); setTimeout(() => set(false), 1500); })}>
        {done ? "Copied" : "Copy"}
      </button>
    </div>
  );
}

/** A button that asks once more before it does something that can't be undone. */
export function Danger({ label, sure, word, onYes, busy }: { label: string; sure: string; word?: string; onYes: () => void; busy?: boolean }) {
  const [open, set] = useState(false);
  const [typed, type] = useState("");
  if (!open) return <button className="btn sm danger" onClick={() => set(true)}>{label}</button>;
  return (
    <div className="confirm">
      <p>{sure}</p>
      {word && <label>Type <b>{word}</b> to confirm <input value={typed} onChange={(e) => type(e.target.value)} autoFocus /></label>}
      <div className="row">
        <button className="btn sm danger" disabled={busy || (!!word && typed !== word)} onClick={onYes}>{label}</button>
        <button className="btn sm" onClick={() => set(false)}>Cancel</button>
      </div>
    </div>
  );
}

export const OUTCOME: Record<Outcome, [string, string]> = {
  verified: ["Done, tests passed", "ok"], likely_done: ["Probably done", "agent"], not_done: ["Not done", "bad"], unknown: ["Unknown", ""],
};
export const OutcomeChip = ({ o }: { o: Outcome }) => <span className={`chip ${OUTCOME[o][1]}`}>{OUTCOME[o][0]}</span>;

/** Something nobody measured is "unknown", never 0. */
export const num = (n: number | null | undefined, digits = 2) =>
  n === null || n === undefined ? "unknown" : n !== 0 && Math.abs(n) < 10 ** -digits ? `<${10 ** -digits}` : n.toLocaleString(undefined, { maximumFractionDigits: digits, minimumFractionDigits: Number.isInteger(n) ? 0 : digits });
export const plural = (n: number, one: string, many = `${one}s`) => `${n.toLocaleString()} ${n === 1 ? one : many}`;
export const pct = (a: number, b: number) => (b ? `${Math.round((100 * a) / b)}%` : "unknown");
export const when = (s: string | null) => (s ? new Date(s).toLocaleString(undefined, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) : "unknown");
export const day = (s: string) => new Date(s.length === 10 ? `${s}T00:00` : s).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });
export const took = (ms: number | null) => (ms === null ? "unknown" : ms < 60_000 ? `${Math.round(ms / 1000)} s` : ms < 3_600_000 ? `${Math.round(ms / 60_000)} min` : `${num(ms / 3_600_000, 1)} h`);
