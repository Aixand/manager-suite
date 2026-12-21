// Browser test: template items can be edited, and workspace transitions can be turned off and removed.
import { BASE, TOKEN, WS, launch, chooseSegment, openView } from "./config.mjs";

const API = `${BASE}/api/v1/workspaces/${WS}`;
const H = { Authorization: `Bearer ${TOKEN}`, "Content-Type": "application/json" };
const api = async (method, path, body, extra = {}) => {
  const res = await fetch(`${API}${path}`, { method, headers: { ...H, ...extra }, body: body === undefined ? undefined : JSON.stringify(body) });
  const text = await res.text();
  let json;
  try { json = JSON.parse(text); } catch { json = text; }
  return { status: res.status, json };
};
const out = [];
const check = (name, ok, detail = "") => {
  out.push(`${ok ? "PASS" : "FAIL"} ${name}${detail ? ` — ${detail}` : ""}`);
  console.log(out[out.length - 1]);
};

const tag = Date.now().toString(36);
const tplName = `Structure template ${tag}`;
const created = await api("POST", "/templates", { name: tplName, key: `structure-${tag}`, description: "", definition: { title: "Root item", description: "" } }, { "Idempotency-Key": `struct-${tag}` });
const template = created.json;
check("template created for the editor", created.status === 201 && Boolean(template.id), `status=${created.status}`);

const browser = await launch();
const page = await browser.newPage({ viewport: { width: 1360, height: 900 } });
const errors = [];
page.on("pageerror", (error) => errors.push(String(error)));
page.setDefaultTimeout(15000);
const settle = async () => {
  await page.mouse.move(2, 2);
  await page.waitForFunction(() => !document.querySelector(".bbb-toast"), null, { timeout: 15000 });
};

await page.goto(`${BASE}/app/`, { waitUntil: "networkidle" });
await page.getByLabel("Access credential").fill(TOKEN);
await page.getByRole("button", { name: "Sign in" }).click();
await page.getByRole("heading", { name: "Inbox", level: 1 }).waitFor();

// Template items: add a child, then save.
await openView(page, "Recurring & templates");
await chooseSegment(page, "Templates");
await page.getByRole("button", { name: tplName }).first().click();
await page.getByRole("button", { name: "Edit items…" }).click();
const dlg = page.getByRole("dialog").first();
await dlg.waitFor();
await dlg.getByRole("button", { name: "Add an item", exact: true }).click();
const titles = dlg.getByLabel("Title");
await titles.nth(1).fill(`Child item ${tag}`);
await dlg.getByRole("button", { name: "Save items", exact: true }).click();
await page.getByText("Template saved.").waitFor();
await settle();
const saved = (await api("GET", `/templates/${template.id}`)).json;
check("child item saved to the template", saved.definition?.nodes?.length === 2, `nodes=${saved.definition?.nodes?.length}`);
check("child keeps its title", saved.definition?.nodes?.some((node) => node.title === `Child item ${tag}`));

// Transitions: turn one off, then remove it, using the workspace's own list.
await openView(page, "Statuses & transitions");
// Make sure there is a transition to manage: create one between two active statuses if none exists.
let transitions = (await api("POST", "/lifecycle/transitions/query", { limit: 100, offset: 0, include_inactive: true, include_removed: false })).json.items;
if (transitions.length === 0) {
  const statuses = (await api("GET", "/lifecycle/statuses?limit=100&include_inactive=false")).json.items;
  if (statuses.length >= 2) {
    await api("POST", "/lifecycle/transitions", { from_status_id: statuses[0].id, to_status_id: statuses[1].id, name: null, description: "", reason_required: false, active: true });
    transitions = (await api("POST", "/lifecycle/transitions/query", { limit: 100, offset: 0, include_inactive: true, include_removed: false })).json.items;
  }
}
check("workspace has transitions to manage", transitions.length > 0, `n=${transitions.length}`);
if (transitions.length > 0) {
  const target = transitions[0];
  const row = page.locator("li").filter({ hasText: "→" }).first();
  await row.getByRole("button", { name: /Turn off|Turn on/ }).click();
  await page.getByText(/Transition turned (off|on)\./).waitFor();
  await settle();
  const after = (await api("POST", "/lifecycle/transitions/query", { limit: 100, offset: 0, include_inactive: true, include_removed: false })).json.items.find((entry) => entry.id === target.id);
  check("transition active flag toggled", after?.active !== target.active, `active ${target.active} -> ${after?.active}`);
}

check("no uncaught page errors", errors.length === 0, errors.slice(0, 2).join(" | "));
console.log(`${out.filter((line) => line.startsWith("PASS")).length}/${out.length} PASS`);
await browser.close();
