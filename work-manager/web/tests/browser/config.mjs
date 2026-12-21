/**
 * Shared settings for the browser tests. Each test talks to a running Work Manager
 * server with the web app built into web/dist, so run `npm run build` first.
 *
 *   WORK_MANAGER_BASE       server origin, default http://127.0.0.1:8000
 *   WORK_MANAGER_WORKSPACE  id of a workspace the token can write to (required)
 *   WORK_MANAGER_TOKEN      access credential (or WORK_MANAGER_TOKEN_FILE with the credential)
 *   CHROME_PATH             optional Chromium executable; Playwright's bundled browser otherwise
 *   WORK_MANAGER_SHOTS      optional directory for screenshots
 *
 * The tests create their own items, labels and views, so they leave data behind in the workspace.
 * Use a scratch database.
 */
import { readFileSync } from "node:fs";
import { chromium } from "playwright";

export const BASE = process.env.WORK_MANAGER_BASE ?? "http://127.0.0.1:8000";
export const WS = process.env.WORK_MANAGER_WORKSPACE ?? "";
export const SHOTS = process.env.WORK_MANAGER_SHOTS ?? "";

function readToken() {
  if (process.env.WORK_MANAGER_TOKEN) return process.env.WORK_MANAGER_TOKEN.trim();
  if (process.env.WORK_MANAGER_TOKEN_FILE) return readFileSync(process.env.WORK_MANAGER_TOKEN_FILE, "utf8").trim();
  throw new Error("Set WORK_MANAGER_TOKEN or WORK_MANAGER_TOKEN_FILE.");
}

export const TOKEN = readToken();
if (!WS) throw new Error("Set WORK_MANAGER_WORKSPACE to the workspace id.");

/** Starts a browser for a test run. */
export function launch() {
  return chromium.launch({
    executablePath: process.env.CHROME_PATH || undefined,
    args: ["--no-sandbox"],
  });
}

const startsWith = (label) => new RegExp(`^${label.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}(\\s|$)`);

/**
 * The sidebar link for a page. A page can show a count badge, which is part of the link's
 * name ("Inbox 5"), so match the start of the name rather than the whole of it.
 */
export function pageLink(page, label) {
  return page.getByRole("navigation", { name: "Pages" }).getByRole("link", { name: startsWith(label) });
}

/** Opens every collapsed sidebar group, so all the pages a credential can reach are listed. */
export async function expandSidebar(page) {
  const closed = page.getByRole("navigation", { name: "Pages" }).locator('button[aria-expanded="false"]');
  while ((await closed.count()) > 0) await closed.first().click();
}

/** Opens a page from the sidebar and waits for its heading. */
export async function openView(page, label, heading = label) {
  await expandSidebar(page);
  await pageLink(page, label).click();
  await page.getByRole("heading", { name: heading, level: 1, exact: true }).waitFor();
}

/** Picks an option of a segmented control, such as List or Board. The radio itself is visually hidden. */
export async function chooseSegment(page, name) {
  await page.locator(".bbb-segmented__option", { hasText: new RegExp(`^${name}$`) }).click();
}

/** The panel that shows the open item. */
export function itemPanel(page) {
  return page.getByRole("complementary", { name: "Work item" });
}

/** Searches all work from the command palette and waits for the results page. */
export async function searchFor(page, term) {
  await page.keyboard.press("Control+k");
  const palette = page.getByRole("dialog", { name: "Search and commands" });
  await palette.getByRole("searchbox").fill(term);
  await palette.getByRole("menuitem", { name: /^Search everything for/ }).click();
  await page.getByRole("heading", { name: "Search results", level: 1 }).waitFor();
}

/** Finds an item by its title and opens it. */
export async function openItem(page, title) {
  await searchFor(page, title);
  await page.locator(".search-results").getByRole("button", { name: startsWith(title) }).first().click();
  const panel = itemPanel(page);
  await panel.getByRole("heading", { level: 2, name: title, exact: true }).waitFor();
  return panel;
}

/**
 * Opens one collapsible section of the item panel ("Plan", "Relations", ...) and returns
 * when it is expanded. Every section but Details starts closed.
 */
export async function openSection(scope, title) {
  const summary = scope.locator("summary").filter({ hasText: new RegExp(`^${title}$`) }).first();
  await summary.waitFor({ timeout: 10000 });
  const isOpen = await summary.evaluate((element) => element.parentElement.open);
  if (!isOpen) await summary.click();
}

/** Saves a screenshot when WORK_MANAGER_SHOTS is set. */
export async function shot(target, name, options = {}) {
  if (!SHOTS) return;
  await target.screenshot({ path: `${SHOTS}/${name}.png`, ...options });
}
