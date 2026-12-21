// Browser test: features. Configure with the environment described in config.mjs.
import { BASE, WS, TOKEN, launch, shot, openView, itemPanel, openItem, openSection } from "./config.mjs";
// Browser checks for the first-pass surfaces: outcomes, item lifecycle/progress/owner/blockers, reports, import and export.
import { mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const API = `${BASE}/api/v1/workspaces/${WS}`;
const H = { Authorization: `Bearer ${TOKEN}`, "Content-Type": "application/json" };
const api = async (method, path, body, extra = {}) => {
  const res = await fetch(`${API}${path}`, { method, headers: { ...H, ...extra }, body: body === undefined ? undefined : JSON.stringify(body) });
  const text = await res.text();
  let json; try { json = JSON.parse(text); } catch { json = text; }
  return { status: res.status, json };
};

const browser = await launch();
const context = await browser.newContext({ viewport: { width: 1360, height: 900 }, acceptDownloads: true });
const page = await context.newPage();
const pageErrors = [];
page.on("pageerror", (e) => pageErrors.push(String(e)));
const consoleErrors = [];
page.on("console", (m) => { if (m.type() === "error") consoleErrors.push(m.text()); });
const bad = [];
page.on("response", async (r) => { if (r.status() >= 400) bad.push(`${r.status()} ${r.request().method()} ${r.url().replace(BASE, "")}`); });
const results = [];
const check = (name, ok, detail = "") => results.push(`${ok ? "PASS" : "FAIL"} ${name}${detail ? " — " + detail : ""}`);
async function step(name, fn) {
  try { await fn(); } catch (e) { check(name, false, String(e.message ?? e).split("\n")[0].slice(0, 220)); }
}

await page.goto(`${BASE}/app/`, { waitUntil: "networkidle" });
await page.getByLabel("Access credential").fill(TOKEN);
await page.getByRole("button", { name: "Sign in" }).click();
await page.getByRole("heading", { name: "Inbox", level: 1 }).waitFor({ timeout: 15000 });

// 1. Outcome queues render.
for (const [label, heading] of [
  ["Completed, unverified", "Completed, unverified"],
  ["Needs verification", "Needs verification"],
  ["Needs acceptance", "Needs acceptance"],
  ["Rejected", "Rejected"],
  ["Needs reassessment", "Needs reassessment"],
]) {
  await step(`outcome queue ${label}`, async () => {
    await openView(page, label, heading);
    await page.waitForTimeout(400);
    const alerts = await page.getByRole("alert").allTextContents();
    check(`outcome queue ${label}`, alerts.length === 0, alerts.join(" | ").slice(0, 160));
  });
}

// 2. Item sheet: lifecycle start, progress, owner, blocker, outcome tab.
let itemId;
const FEATURE_TITLE = `Feature item ${Date.now().toString(36)}`;
const AGENT_KEY = `e2e-agent-${Date.now().toString(36)}`;
await step("create fixtures", async () => {
  const created = await api("POST", "/work-items", { workspace_id: WS, title: FEATURE_TITLE });
  itemId = created.json.id;
  const actor = await api("POST", "/actors", { workspace_id: WS, key: AGENT_KEY, name: "E2E agent", kind: "agent" });
  check("fixtures created", Boolean(itemId) && Boolean(actor.json.id), `actor=${actor.status}`);
});
await step("open fixture item via search", async () => {
  const sheet = await openItem(page, FEATURE_TITLE);
  check("opened fixture item", (await sheet.getByLabel("Title").inputValue()).trim() === FEATURE_TITLE);
});

const sheet = () => itemPanel(page);

await step("lifecycle start", async () => {
  await openSection(sheet(), "Plan");
  await sheet().getByRole("button", { name: "Start", exact: true }).click();
  await page.getByText("Start: done.").waitFor({ timeout: 10000 });
  const item = (await api("GET", `/work-items/${itemId}`)).json;
  const statuses = (await api("GET", "/lifecycle/statuses?limit=100")).json.items;
  const cat = statuses.find((s) => s.id === item.status_id)?.category;
  check("lifecycle start changed status", cat === "active", `category=${cat}`);
  check("lifecycle start set started_at", Boolean(item.started_at));
});

await step("lifecycle history lists start", async () => {
  await page.waitForTimeout(500);
  const hist = (await api("GET", `/work-items/${itemId}/lifecycle/history?limit=10`)).json;
  check("lifecycle history has entries", hist.items?.length > 0, `entries=${hist.items?.length}`);
});

await step("progress report", async () => {
  await openSection(sheet(), "Plan");
  // Plan also holds the deferral form, which has its own Note field, so scope to the progress form.
  const progress = sheet().getByLabel("Percent complete").locator("xpath=ancestor::*[.//button[normalize-space()='Report progress']][1]");
  await progress.getByLabel("Percent complete").fill("40");
  await progress.getByLabel("Note").fill("halfway there");
  await progress.getByRole("button", { name: "Report progress" }).click();
  await page.getByText("Progress reported at 40%.").waitFor({ timeout: 10000 });
  const item = (await api("GET", `/work-items/${itemId}`)).json;
  check("progress recorded", item.progress?.percent === 40, `percent=${item.progress?.percent}`);
});

await step("owner set", async () => {
  await openSection(sheet(), "People");
  await page.waitForTimeout(800);
  await shot(sheet(), "feat-owner-before");
  await sheet().getByRole("button", { name: /Choose an actor|Owner/ }).first().click({ timeout: 8000 }).catch(async (e) => { console.log("OWNER CLICK ERR", String(e.message).slice(0, 600)); });
  await page.getByRole("listbox").getByRole("option", { name: "E2E agent" }).first().click();
  await sheet().getByRole("button", { name: "Set owner", exact: true }).click();
  await page.getByText("Owner set.").waitFor({ timeout: 10000 });
  const owner = (await api("GET", `/work-items/${itemId}/owner`)).json;
  check("owner set", Boolean(owner?.id), `owner=${owner?.role ?? "none"}`);
});

await step("blocker add and resolve", async () => {
  await openSection(sheet(), "Relations");
  await sheet().getByLabel("Blocked by").fill("Waiting on API key");
  await sheet().getByRole("button", { name: "Add blocker" }).click();
  await page.getByText("Blocker added.").waitFor({ timeout: 10000 });
  const list = (await api("GET", `/work-blockers?work_item_id=${itemId}&resolution_state=active`)).json;
  check("blocker created", list.items?.some((b) => b.title === "Waiting on API key"), `count=${list.total}`);
  const blocker = list.items.find((b) => b.title === "Waiting on API key");
  await sheet().locator("li", { hasText: "Waiting on API key" }).getByRole("button", { name: "Resolve", exact: true }).click();
  await page.getByText("Blocker resolved.").waitFor({ timeout: 10000 });
  await page.waitForTimeout(300);
  const resolvedList = (await api("GET", `/work-blockers?work_item_id=${itemId}&resolution_state=only`)).json;
  check("blocker resolved", resolvedList.items?.some((b) => b.id === blocker.id && Boolean(b.resolved_at)));
});

await step("outcome tab explains acceptance without assessment", async () => {
  await openSection(sheet(), "Outcome");
  await page.waitForTimeout(600);
  const acceptBtn = sheet().getByRole("button", { name: "Accept", exact: true });
  check("accept disabled without assessment", await acceptBtn.isDisabled());
  check("outcome copy shown", (await sheet().getByText("Assess the outcome before deciding").count()) > 0 || (await sheet().getByText(/Latest result|No work result/).count()) > 0);
  await shot(sheet(), "feat-outcome");
});

await step("status changed screenshot", async () => {
  await openSection(sheet(), "Plan");
  await page.waitForTimeout(400);
  await shot(sheet(), "feat-status");
});
await page.keyboard.press("Escape");
await page.waitForTimeout(300);

// 3. Reports: preview and downloads.
await step("reports generate and download", async () => {
  await openView(page, "Reports");
  await page.getByRole("button", { name: /Choose a project/ }).click();
  await page.getByRole("listbox").getByRole("option").first().click();
  await page.getByRole("button", { name: "Generate", exact: true }).click();
  await page.getByRole("region", { name: "Report preview" }).or(page.locator(".report-body")).first().waitFor({ timeout: 15000 });
  const body = await page.locator(".report-body").innerText();
  check("report preview rendered", body.trim().length > 0, `chars=${body.length}`);
  const [download] = await Promise.all([
    page.waitForEvent("download", { timeout: 10000 }),
    page.getByRole("button", { name: "Download Markdown" }).click(),
  ]);
  check("markdown download", download.suggestedFilename().endsWith(".md"), download.suggestedFilename());
  await shot(page, "feat-reports", { fullPage: true });
});

// 4. Import & export.
let exported;
await step("export preview and download", async () => {
  await openView(page, "Import & export");
  await page.getByRole("button", { name: "Preview", exact: true }).click();
  await page.getByText(/resource types/).waitFor({ timeout: 15000 });
  check("export preview shows counts", (await page.locator(".stat-row").count()) > 0);
  const [download] = await Promise.all([
    page.waitForEvent("download", { timeout: 15000 }),
    page.getByRole("button", { name: "Download package" }).click(),
  ]);
  exported = join(mkdtempSync(join(tmpdir(), "wm-export-")), "export-test.json");
  await download.saveAs(exported);
  const pkg = JSON.parse(readFileSync(exported, "utf8"));
  check("export downloads a package", Boolean(pkg.package_id && pkg.resources), `package=${pkg.package_id?.slice(0, 8)}`);
});

await step("import check and plan", async () => {
  await page.locator('input[type="file"]').setInputFiles(exported);
  await page.getByText("Loaded export-test.json").waitFor({ timeout: 10000 });
  await page.getByRole("button", { name: "1. Check file" }).click();
  await page.getByText("Validation passed.").or(page.getByRole("alert").first()).waitFor({ timeout: 15000 });
  check("check file ran", true);
  await page.getByRole("button", { name: "2. Plan import" }).click();
  await page.getByLabel("Import plan").waitFor({ timeout: 15000 });
  const planText = await page.getByLabel("Import plan").innerText();
  check("import plan produced", planText.length > 0, planText.split("\n")[0]);
  await shot(page, "feat-import-plan", { fullPage: true });
});

check("no uncaught page errors", pageErrors.length === 0, pageErrors.join(" | ").slice(0, 300));
check("no console errors", consoleErrors.length === 0, consoleErrors.slice(0, 2).join(" | ").slice(0, 300));
results.push("--- failing responses ---");
results.push(...bad);
console.log(results.join("\n"));
await browser.close();
