// A made-up server for the website. What it says by default was recorded from the real one: see tests/server/test_website_data.py.
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { MutationCache, QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { vi } from "vitest";
import App from "../src/App";
import type { Me, RepoDetail, SessionDetail } from "../src/api";

const MOCKS = resolve(import.meta.dirname, "../../tests/mocks/api");

/** A recorded answer. Every call gives a new copy, so a test may change it. */
export function recorded<T = any>(name: string): T {
  return JSON.parse(readFileSync(`${MOCKS}/${name}.json`, "utf-8")).answer;
}
const pathOf = (name: string): string => JSON.parse(readFileSync(`${MOCKS}/${name}.json`, "utf-8")).path;

export const me = (change: Partial<Me> = {}): Me => ({ ...recorded<Me>("me"), ...change });
export const session = (name: string, change: Partial<SessionDetail> = {}): SessionDetail => ({ ...recorded<SessionDetail>(`session-${name}`), ...change });
export const repo = (change: Partial<RepoDetail> = {}): RepoDetail => ({ ...recorded<RepoDetail>("repo"), ...change });

export class Refusal {
  constructor(public status: number, public body: unknown = null) {}
}
export const refuse = (status: number, code: string, message: string, details?: unknown) => new Refusal(status, { error: { code, message, details } });

/** Requests that no answer was given for. tests/setup.ts looks at it after each test. */
export const unexpected: string[] = [];

type Answer = unknown | ((body: any) => unknown);
export interface Call { method: string; path: string; body: any; headers: Record<string, string> }

/**
 * Opens the website at an address. `answers` maps "GET /api/me", or only "/api/me", to what the server says.
 * A request that no answer was given for makes the test fail, so a new request of the website can't go unnoticed.
 */
export function open(address: string, answers: Record<string, Answer> = {}) {
  const calls: Call[] = [];
  const known: Record<string, Answer> = { "GET /api/me": me(), ...Object.fromEntries(Object.entries(answers).map(([k, v]) => [k.includes(" ") ? k : `GET ${k}`, v])) };
  vi.stubGlobal("fetch", vi.fn(async (path: string, init: RequestInit = {}) => {
    const method = init.method ?? "GET", body = init.body ? JSON.parse(String(init.body)) : undefined;
    calls.push({ method, path, body, headers: (init.headers ?? {}) as Record<string, string> });
    const key = `${method} ${path}`;
    if (!(key in known)) unexpected.push(key);
    let answer = known[key];
    if (typeof answer === "function") answer = (answer as (b: unknown) => unknown)(body);
    if (answer instanceof Error) throw answer;
    if (answer instanceof Refusal) return new Response(typeof answer.body === "string" ? answer.body : JSON.stringify(answer.body), { status: answer.status });
    return answer === undefined || answer === null ? new Response(null, { status: 204 }) : new Response(JSON.stringify(answer));
  }));
  history.replaceState(null, "", address);
  const client: QueryClient = new QueryClient({ defaultOptions: { queries: { retry: false } }, mutationCache: new MutationCache({ onSuccess: () => void client.invalidateQueries() }) });
  const view = render(<QueryClientProvider client={client}><App /></QueryClientProvider>);
  const user = userEvent.setup();
  return {
    ...view, user, calls, known,
    /** What was sent to the server to change something. */
    sent: () => calls.filter((c) => c.method !== "GET").map((c) => [c.method, c.path, c.body]),
    press: async (name: string | RegExp) => user.click(await screen.findByRole("button", { name })),
  };
}

/** Opens a page with recorded answers, each at the address where the server gave it. */
export function openRecorded(address: string, names: string[], more: Record<string, Answer> = {}) {
  return open(address, { ...Object.fromEntries(names.map((n) => [pathOf(n), recorded(n)])), ...more });
}

/** The panel with this title. */
export function panel(title: string | RegExp): HTMLElement {
  const found = screen.getByRole("heading", { name: title, level: 2 }).closest("section");
  if (!found) throw new Error(`no panel ${title}`);
  return found as HTMLElement;
}
