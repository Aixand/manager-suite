// Browser test: mutate. Configure with the environment described in config.mjs.
import { BASE, WS, TOKEN, launch, shot, openView, itemPanel, openItem, openSection } from "./config.mjs";
// Performs real edits through the UI and verifies each one against the REST API.

const API = `${BASE}/api/v1/workspaces/${WS}`;
const headers = { Authorization: `Bearer ${TOKEN}`, "Content-Type": "application/json" };

async function api(method, path, body) {
  const res = await fetch(`${API}${path}`, {
    method,
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const text = await res.text();
  let json;
  try { json = JSON.parse(text); } catch { json = text; }
  return { status: res.status, json };
}

const browser = await launch();
const page = await browser.newPage({ viewport: { width: 1360, height: 900 } });
const pageErrors = [];
page.on("pageerror", (err) => pageErrors.push(String(err)));
const consoleErrors = [];
page.on("console", (m) => { if (m.type() === "error") consoleErrors.push(m.text()); });
const results = [];
const check = (name, ok, detail = "") => results.push(`${ok ? "PASS" : "FAIL"} ${name}${detail ? " — " + detail : ""}`);
const TITLE = `E2E item ${Date.now().toString(36)}`;

await page.goto(`${BASE}/app/`, { waitUntil: "networkidle" });
await page.getByLabel("Access credential").fill(TOKEN);
await page.getByRole("button", { name: "Sign in" }).click();
await page.getByRole("heading", { name: "Inbox", level: 1 }).waitFor({ timeout: 15000 });

// 1. Create an item from the header button.
await page.getByRole("button", { name: /New work item/ }).first().click();
const create = page.getByRole("dialog", { name: "New work item" });
await create.getByLabel("Title").fill(TITLE);
await create.getByRole("button", { name: "Create item" }).click();
const sheet = itemPanel(page);
await sheet.getByRole("heading", { level: 2, name: TITLE, exact: true }).waitFor({ timeout: 10000 });
const created = (await api("POST", "/work-items/query", { title: TITLE, limit: 5 })).json;
check("create item via dialog", created.total === 1, `total=${created.total}`);
const itemId = created.items[0]?.id;

// 2. Details: edit the description and expected outcome.
await openSection(sheet, "Details");
await sheet.getByLabel("Expected outcome").fill("Search results return in under 200 ms");
await sheet.getByRole("button", { name: "Save changes" }).click();
await page.getByText("Changes saved.").waitFor({ timeout: 10000 });
let item = (await api("GET", `/work-items/${itemId}`)).json;
check("details saved", item.expected_outcome === "Search results return in under 200 ms", `outcome=${item.expected_outcome}`);

// 3. Queue: move the item to the backlog.
await openSection(sheet, "Plan");
await sheet.getByRole("button", { name: "Backlog", exact: true }).click();
await page.getByText("Moved to Backlog.").waitFor({ timeout: 10000 });
item = (await api("GET", `/work-items/${itemId}`)).json;
check("queue move to backlog", item.disposition === "backlog", `disposition=${item.disposition}`);

// 4. Planning: priority, estimate and due date.
await openSection(sheet, "Plan");
await sheet.getByRole("button", { name: /Priority/ }).click();
await page.getByRole("listbox").getByRole("option", { name: "High", exact: true }).click();
await sheet.getByLabel("Estimate").fill("1h 30m");
await sheet.getByLabel("Due", { exact: true }).fill("2026-12-20T09:00");
await sheet.getByRole("button", { name: "Save planning" }).click();
await page.getByText("Planning saved.").waitFor({ timeout: 10000 });
item = (await api("GET", `/work-items/${itemId}`)).json;
check("planning priority", item.planning?.priority === "high", `priority=${item.planning?.priority}`);
check("planning estimate 1h30m", item.planning?.estimated_minutes === 90, `estimate=${item.planning?.estimated_minutes}`);
check("planning due date set", Boolean(item.planning?.due_at), `due=${item.planning?.due_at}`);
await sheet.getByLabel("Time spent").fill("45");
await sheet.getByRole("button", { name: "Log time" }).click();
await page.getByText("Logged 45 minutes.").waitFor({ timeout: 10000 });
item = (await api("GET", `/work-items/${itemId}`)).json;
check("effort logged", item.planning?.actual_minutes === 45, `actual=${item.planning?.actual_minutes}`);

// 5. Structure: add a child item.
await openSection(sheet, "Relations");
await sheet.getByLabel("New child item").fill(`${TITLE} child`);
await sheet.getByRole("button", { name: "Add child" }).click();
await page.getByText("Child item added.").waitFor({ timeout: 10000 });
const children = (await api("GET", `/work-items/${itemId}/children`)).json;
check("child item added", children.items.some((c) => c.title === `${TITLE} child`), `children=${children.items.length}`);

// 6. People: assign the workspace actor as owner.
await openSection(sheet, "People");
await sheet.getByRole("button", { name: /Person or agent/ }).click();
const firstActor = page.getByRole("listbox").getByRole("option").first();
await firstActor.click();
await sheet.getByRole("button", { name: "Assign", exact: true }).click();
await page.getByText("Assigned.").waitFor({ timeout: 10000 });
const assignments = (await api("GET", `/work-items/${itemId}/assignments`)).json;
check("assignment created", assignments.items.length >= 1, `assignments=${assignments.items.length}`);

// 7. Dependencies: add a prerequisite (another item).
// The dependency picker lists the first 100 items by title, and it caches that list, so pick an
// existing item from the same list rather than one created during this run.
const prereq = (await api("POST", "/work-items/query", { limit: 100, sort: "title", direction: "asc" })).json.items.find((entry) => entry.id !== itemId);
const prereqTitle = prereq.title;
await openSection(sheet, "Relations");
await sheet.getByRole("button", { name: /Must be done first/ }).click();
await page.getByRole("listbox").getByRole("option", { name: prereqTitle, exact: true }).click();
// Relations shows a disabled Add for structure first, so the dependency Add is the last one.
await sheet.getByRole("button", { name: "Add", exact: true }).last().click();
await page.getByText("Dependency added.").waitFor({ timeout: 10000 });
const depCtx = (await api("POST", `/work-items/${itemId}/dependencies/context`, {})).json;
check("dependency added", depCtx.prerequisites?.length >= 1 && prereq?.id !== undefined, `prereqs=${depCtx.prerequisites?.length}`);

// 8. Activity shows recorded events for the item.
await openSection(sheet, "Activity");
await page.waitForTimeout(800);
const timelineItems = await sheet.getByRole("listitem").count();
check("activity lists events", timelineItems > 0, `items=${timelineItems}`);

// 9. Close the sheet and create a collection.
await page.keyboard.press("Escape");
await openView(page, "Collections");
await page.getByRole("button", { name: "New collection" }).click();
const dialog = page.getByRole("dialog", { name: "New collection" });
await dialog.getByLabel("Name").fill(`E2E release ${Date.now().toString(36)}`);
await dialog.getByRole("button", { name: "Create collection" }).click();
await page.getByText(/Created E2E release/).waitFor({ timeout: 10000 });
const collections = (await api("GET", "/collections?limit=100")).json;
check("collection created", collections.items.some((c) => c.name.startsWith("E2E release")));

// 10. Bulk: select two inbox rows and move them to Selected.
// Seed a second backlog item through the API so the bulk move has two rows.
const second = (await api("POST", "/work-items", { workspace_id: WS, title: `${TITLE} bulk` })).json;
await fetch(`${API}/work-items/${second.id}/actions/set-disposition`, { method: "POST", headers: { ...headers, "If-Match": `"${second.version}"` }, body: JSON.stringify({ disposition: "backlog" }) });
await openView(page, "Backlog");
const backlog = page.getByRole("list", { name: "Backlog work items" });
await backlog.getByText(second.title, { exact: true }).waitFor({ timeout: 10000 });
await page.getByRole("button", { name: "Select", exact: true }).click();
const rowChecks = backlog.locator(".selectable-row > label.bbb-checkbox");
const count = await rowChecks.count();
if (count >= 2) {
  await rowChecks.nth(0).click();
  await rowChecks.nth(1).click();
  await page.getByRole("button", { name: "Move to Selected" }).click();
  await page.getByText(/moved to selected/).waitFor({ timeout: 10000 });
  const selected = (await api("POST", "/intake/queues/selected/query", { limit: 50 })).json;
  check("bulk move to selected", selected.total >= 2, `selected=${selected.total}`);
} else {
  check("bulk move to selected", false, `only ${count} selectable rows`);
}

// 11. Status change through the editor, on a fresh item so the earlier edits do not interfere.
const statusTitle = `${TITLE} status`;
const statusId = (await api("POST", "/work-items", { workspace_id: WS, title: statusTitle })).json.id;
const sheet2 = await openItem(page, statusTitle);
await openSection(sheet2, "Plan");
await page.waitForTimeout(800);
await sheet2.getByRole("button", { name: /New status/ }).last().click();
const firstOption = page.getByRole("listbox").getByRole("option", { name: "In Progress", exact: true });
const optionName = await firstOption.textContent();
await firstOption.click();
// The status form asks for a reason once a target is chosen; some transitions require one.
await sheet2.locator("textarea[name=\"reason\"]").fill("E2E status change");
await sheet2.getByRole("button", { name: /^(Change status|Reopen item)$/ }).first().click();
await page.waitForTimeout(800);
item = (await api("GET", `/work-items/${statusId}`)).json;
const statuses = (await api("GET", "/lifecycle/statuses?limit=100")).json.items;
const current = statuses.find((s) => s.id === item.status_id)?.name;
check("status changed", Boolean(optionName) && current === optionName?.trim(), `now=${current} wanted=${optionName?.trim()}`);

check("no uncaught page errors", pageErrors.length === 0, pageErrors.join(" | ").slice(0, 300));
check("no console errors", consoleErrors.length === 0, consoleErrors.slice(0, 2).join(" | ").slice(0, 300));
await shot(page, "mutate-final", { fullPage: true });
console.log(results.join("\n"));
await browser.close();
