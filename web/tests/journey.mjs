// A person's way through the website in a real browser, against a real server. tests/e2e/test_browser.py starts it.
//   node tests/journey.mjs <address of the server> <folder for pictures of a failure>
// The browser: CHROME (a path), or the Chrome that is installed.
import assert from "node:assert/strict";
import { join } from "node:path";
import { chromium } from "playwright-core";

const [base, pictures] = process.argv.slice(2);
const browser = await chromium.launch(process.env.CHROME ? { executablePath: process.env.CHROME } : { channel: "chrome" });
const context = await browser.newContext({ viewport: { width: 1200, height: 700 } });
context.setDefaultTimeout(15_000);
const page = await context.newPage();
const problems = [];
page.on("pageerror", (e) => problems.push(`the page broke: ${e.message}`));
page.on("console", (m) => m.type() === "error" && problems.push(`console: ${m.text()}`)); // also a blocked script or style
page.on("response", (r) => r.status() >= 400 && problems.push(`${r.status()} ${r.url()}`));

const title = (text) => page.getByRole("heading", { level: 1, name: text }).waitFor();
const sideways = () => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
/** The event is on the screen, under the menu bar, and has the coloured box. */
const isShown = async (id) => {
  await page.waitForFunction((x) => {
    const el = document.getElementById(x), box = el?.getBoundingClientRect();
    if (!el || !box || !el.matches(".at") || box.top < 0 || box.top > innerHeight - 20) return false;
    const over = document.elementFromPoint(box.left + box.width / 2, box.top + Math.min(8, box.height / 2));
    if (!over || (el !== over && !el.contains(over))) return false;
    // Compared with itself without the mark, because an event with a problem looks different anyway.
    const look = () => { const s = getComputedStyle(el); return [s.backgroundColor, s.outlineStyle].join(); };
    const marked = look();
    el.classList.remove("at");
    const plain = look();
    el.classList.add("at");
    return marked !== plain;
  }, id);
};

const steps = {
  "the list leads to a session": async () => {
    await page.goto(base);
    await title("My sessions");
    await page.getByRole("link", { name: /Many turns/ }).click();
    await title("Many turns");
    await page.getByRole("heading", { name: "Not done" }).waitFor();
  },
  "an event is scrolled to and marked, each time": async () => {
    const link = page.getByRole("link", { name: "Event 7" }).first();
    await link.click();
    await isShown("step-7");
    await page.evaluate(() => scrollTo(0, 0));
    await link.click();
    await isShown("step-7");
  },
  "a shared address opens at the event": async () => {
    await page.reload();
    await isShown("step-7");
  },
  "a dismissed problem stays dismissed": async () => {
    await page.getByRole("button", { name: "Not a problem" }).first().click();
    await page.getByText(/^Dismissed, or had a good reason \(\d\)/).waitFor();
    await page.reload();
    await page.getByText(/^Dismissed, or had a good reason \(\d\)/).click();
    await page.getByRole("button", { name: "Dismissed. Undo" }).first().click();
    await page.getByText(/^Dismissed, or had a good reason/).waitFor({ state: "detached" });
  },
  "a repository leads to a problem and its fix": async () => {
    await page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: "Repositories" }).click();
    await page.getByRole("link", { name: /acme\/shop/ }).click();
    await title("acme/shop");
    const titles = await page.getByRole("heading", { level: 2 }).allTextContents();
    assert.deepEqual(titles.slice(0, 3), ["What keeps going wrong", "Small things that add up", "What the sessions have in common"]);
    await page.getByRole("link", { name: /A written rule is not followed/ }).click();
    await page.getByRole("heading", { name: "Suggested fix" }).waitFor();
    assert.match(await page.locator(".diff .plus").first().textContent(), /make test/);
    await page.goBack();
    await title("acme/shop");
  },
  "a problem can be ignored and opened again": async () => {
    await page.getByRole("link", { name: /A written rule is not followed/ }).click();
    await page.getByRole("button", { name: "Ignore" }).click();
    await page.getByRole("button", { name: "Open it again" }).click();
    await page.getByRole("button", { name: "Ignore" }).waitFor();
  },
  "every page fits a phone, light and dark": async () => {
    const session = await page.evaluate(async () => `/sessions/${(await (await fetch("/api/sessions?limit=50")).json()).sessions[0].id}`);
    const repo = await page.evaluate(async () => `/repos/${(await (await fetch("/api/repos")).json())[0].id}`);
    await page.setViewportSize({ width: 375, height: 800 });
    for (const theme of ["dark", "light"]) {
      await page.evaluate((t) => localStorage.setItem("unpack-theme", t), theme);
      for (const at of ["/", session, "/repos", repo, "/teams", "/machines", "/settings"]) {
        await page.goto(base + at);
        await page.getByRole("heading", { level: 1 }).waitFor();
        await page.waitForLoadState("networkidle");
        assert.equal(await page.evaluate(() => document.documentElement.dataset.theme), theme);
        assert.equal(await sideways(), 0, `${at} is wider than a phone`);
      }
    }
  },
};

let now = "";
try {
  for (const [name, step] of Object.entries(steps)) {
    now = name;
    await step();
    assert.deepEqual(problems, []);
    console.log(`ok: ${name}`);
  }
} catch (e) {
  await page.screenshot({ path: join(pictures, "failure.png"), fullPage: true }).catch(() => {});
  console.error(`FAILED: ${now}\nat ${page.url()}\n${e.stack}\n${problems.join("\n")}`);
  process.exitCode = 1;
} finally {
  await browser.close();
}
