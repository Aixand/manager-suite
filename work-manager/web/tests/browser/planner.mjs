// Browser test: the sidebar shell, quick add, the day planner, project pages, undo, and unsaved edits.
import { BASE, TOKEN, WS, chooseSegment, launch, itemPanel, openItem, openSection, openView, pageLink, shot } from "./config.mjs";

const API = `${BASE}/api/v1/workspaces/${WS}`;
const H = { Authorization: `Bearer ${TOKEN}`, "Content-Type": "application/json" };
const api = async (method, path, body, extra = {}) => {
  const res = await fetch(`${API}${path}`, { method, headers: { ...H, ...extra }, body: body === undefined ? undefined : JSON.stringify(body) });
  const json = await res.json().catch(() => null);
  if (!res.ok) throw new Error(`${method} ${path} ${res.status} ${JSON.stringify(json)}`);
  return json;
};
const item = (id) => api("GET", `/work-items/${id}`);
const byTitle = async (title) => (await api("POST", "/work-items/query", { title, limit: 10 })).items.find((entry) => entry.title === title);
const statuses = (await api("GET", "/lifecycle/statuses?limit=100")).items;
const category = (entry) => statuses.find((status) => status.id === entry.status_id)?.category;
const at = (days, hour) => {
  const date = new Date();
  date.setDate(date.getDate() + days);
  date.setHours(hour, 0, 0, 0);
  return date;
};
/** Reads until the value passes, because the page saves in the background. */
async function eventually(read, passes) {
  let value;
  for (let attempt = 0; attempt < 50; attempt += 1) {
    value = await read();
    if (passes(value)) break;
    await new Promise((resolve) => setTimeout(resolve, 100));
  }
  return value;
}
const out = [];
const check = (name, ok, detail = "") => {
  out.push(`${ok ? "PASS" : "FAIL"} ${name}${detail ? ` — ${detail}` : ""}`);
  console.log(out[out.length - 1]);
};

const tag = Date.now().toString(36);
const projectName = `Planner ${tag}`;
const types = await api("GET", "/work-types");
const project = await api("POST", "/work-items", { workspace_id: WS, title: projectName, type_id: types.find((type) => type.key === "project").id });
const labelName = `planner-${tag}`;
const label = await api("POST", "/labels", { name: labelName, description: "", color: null });

const browser = await launch();
const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
page.setDefaultTimeout(15000);
const errors = [];
page.on("pageerror", (error) => errors.push(String(error)));
await page.goto(`${BASE}/app/`, { waitUntil: "networkidle" });
await page.getByLabel("Access credential").fill(TOKEN);
await page.getByRole("button", { name: "Sign in" }).click();
await page.getByRole("heading", { name: "Inbox", level: 1 }).waitFor();
await pageLink(page, projectName).waitFor();

// Quick add reads the project, due date, priority, label and estimate from the title.
await page.keyboard.press("q");
const dialog = page.getByRole("dialog", { name: "New work item" });
const quickTitle = `Quick ${tag}`;
await dialog.getByLabel("Title").fill(`${quickTitle} tomorrow 3pm p1 #Planner${tag} @${labelName} ~1h30m`);
const chips = dialog.getByRole("list", { name: "Read from the title" }).getByRole("listitem");
const chipCount = await eventually(() => chips.count(), (count) => count === 5);
check("title phrases become chips", chipCount === 5, `chips=${chipCount}`);
await dialog.getByRole("button", { name: "Create item" }).click();
await itemPanel(page).getByRole("heading", { level: 2, name: quickTitle, exact: true }).waitFor();
const quick = await byTitle(quickTitle);
check("quick add sets the project", quick?.parent_id === project.id);
check("quick add sets the due date", new Date(quick?.planning?.due_at).getTime() === at(1, 15).getTime(), quick?.planning?.due_at);
check("quick add sets priority and estimate", quick?.planning?.priority === "critical" && quick?.planning?.estimated_minutes === 90);
const attached = (await api("POST", "/resource-labels/query", { kind: "work_item", id: quick.id })).items;
check("quick add attaches the label", attached.some((entry) => entry.id === label.id));

// A phrase can be kept as plain words.
await page.keyboard.press("Escape");
await itemPanel(page).waitFor({ state: "detached" });
await page.keyboard.press("q");
await dialog.getByLabel("Title").fill(`Plan monday review ${tag}`);
await dialog.getByRole("button", { name: /Keep “monday”/ }).click();
await dialog.getByRole("button", { name: "Create item" }).click();
await itemPanel(page).waitFor();
const plain = await byTitle(`Plan monday review ${tag}`);
check("a dismissed phrase stays in the title", plain !== undefined && !plain.planning?.due_at);

// Unsaved edits are not lost without asking.
const panel = itemPanel(page);
await panel.getByLabel("Description").fill("half-typed");
await panel.getByRole("button", { name: "Close item" }).click();
const discard = page.getByRole("alertdialog", { name: "Discard unsaved changes?" });
await discard.getByRole("button", { name: "Keep editing" }).click();
check("keeping the edit leaves the text", (await panel.getByLabel("Description").inputValue()) === "half-typed");
await panel.getByRole("button", { name: /^Change priority/ }).click();
await page.getByRole("menuitem", { name: "Low", exact: true }).click();
await panel.getByRole("button", { name: "Change priority: Low" }).waitFor();
check("changing another field keeps the unsaved text", (await panel.getByLabel("Description").inputValue()) === "half-typed");
await panel.getByRole("button", { name: "Save changes" }).click();
await page.getByText("Changes saved.").waitFor();
check("the edit saves after another change", (await item(plain.id)).description === "half-typed");
await panel.getByRole("button", { name: "Close item" }).click();
await panel.waitFor({ state: "detached" });
check("a saved item closes without asking", (await discard.count()) === 0);

// Completing from a list can be undone, back to the same status and queue.
const undoTitle = `Undo ${tag}`;
const undo = await api("POST", "/work-items", { workspace_id: WS, title: undoTitle });
await api("POST", `/work-items/${undo.id}/actions/set-disposition`, { disposition: "selected" }, { "If-Match": `"${undo.version}"` });
const before = await item(undo.id);
await openView(page, "Selected");
const selected = page.getByRole("list", { name: "Selected work items" });
const undoRow = selected.locator("li", { hasText: undoTitle });
await undoRow.locator("label.bbb-checkbox").click();
await undoRow.locator(".bbb-task-row[data-completed]").waitFor();
check("the checkbox completes the item", category(await item(undo.id)) === "completed");
await page.getByRole("button", { name: "Undo", exact: true }).click();
const restored = await eventually(() => item(undo.id), (entry) => category(entry) !== "completed");
check("undo restores the status and queue", restored.status_id === before.status_id && restored.disposition === "selected", `${category(restored)} ${restored.disposition}`);

// Finished work leaves the queue. Reopening it later, from Completed, asks for the reason the server requires.
await undoRow.locator(".bbb-task-row:not([data-completed])").waitFor();
await undoRow.locator("label.bbb-checkbox").click();
await undoRow.waitFor({ state: "detached" });
check("finished work leaves the queue", category(await item(undo.id)) === "completed");
await openView(page, "Completed");
await page.getByRole("list", { name: "Completed work items" }).locator("li", { hasText: undoTitle }).locator("label.bbb-checkbox").click();
const reopenDialog = page.getByRole("dialog", { name: "Reopen this item?" });
check("reopening needs a reason", await reopenDialog.getByRole("button", { name: "Reopen", exact: true }).isDisabled());
await reopenDialog.getByLabel("Reason").fill("Found another case");
await reopenDialog.getByRole("button", { name: "Reopen", exact: true }).click();
await reopenDialog.waitFor({ state: "detached" });
check("the item reopens", category(await item(undo.id)) !== "completed");

// Inline add puts the item in the list it was added from.
await openView(page, "Selected");
await page.getByRole("button", { name: "Add item", exact: true }).click();
await page.getByRole("textbox", { name: "Add item" }).fill(`Inline ${tag}`);
await page.keyboard.press("Enter");
await selected.getByText(`Inline ${tag}`, { exact: true }).waitFor();
check("inline add uses the list's queue", (await byTitle(`Inline ${tag}`))?.disposition === "selected");
await page.keyboard.press("Escape");

// The same list as a table.
await chooseSegment(page, "Table");
await page.getByRole("table", { name: "Selected work items" }).waitFor();
check("lists can be shown as a table", true);
await chooseSegment(page, "List");
await selected.waitFor();

// Today: overdue work moves to today and back.
const lateTitle = `Late ${tag}`;
const late = await api("POST", "/work-items", { workspace_id: WS, title: lateTitle });
const lateDue = at(-40, 9).toISOString();
await api("PATCH", `/work-items/${late.id}/planning`, { patch: { due_at: lateDue } }, { "If-Match": `"${late.version}"` });
const planned = await api("POST", "/work-items", { workspace_id: WS, title: `Planned ${tag}` });
await api(
  "PATCH",
  `/work-items/${planned.id}/planning`,
  { patch: { planned_start_at: at(0, 10).toISOString(), planned_end_at: at(0, 11).toISOString() } },
  { "If-Match": `"${planned.version}"` },
);
await openView(page, "Today");
await page.locator(".late-work").getByText(lateTitle).waitFor();
check("planned work is on the schedule", (await page.getByRole("complementary", { name: "Schedule" }).getByRole("button", { name: new RegExp(`Planned ${tag}`) }).count()) === 1);
await shot(page, "planner-today");
await page.locator(".late-work").getByRole("button", { name: /to today/ }).click();
const moved = await eventually(() => item(late.id), (entry) => new Date(entry.planning.due_at).getTime() !== new Date(lateDue).getTime());
check("overdue work moves to today", new Date(moved.planning.due_at).getTime() === at(0, 9).getTime(), moved.planning.due_at);
// Earlier messages may still be showing, so use the undo of this one.
const movedToast = page.locator(".bbb-toast", { hasText: "now due today" });
await movedToast.getByRole("button", { name: "Undo", exact: true }).click();
await movedToast.waitFor({ state: "detached" });
const back = await eventually(() => item(late.id), (entry) => new Date(entry.planning.due_at).getTime() === new Date(lateDue).getTime());
check("moving to today can be undone", new Date(back.planning.due_at).getTime() === new Date(lateDue).getTime(), back.planning.due_at);

// Project page: list, then a board with a column per status.
await pageLink(page, projectName).click();
await page.getByRole("heading", { name: projectName, level: 1 }).waitFor();
await page.getByRole("list", { name: "To do" }).getByText(quickTitle, { exact: true }).waitFor();
check("the project lists its work", true);
await chooseSegment(page, "Board");
const board = page.getByRole("group", { name: "Board" });
const card = board.locator("li", { hasText: quickTitle });
await card.hover();
await card.getByRole("button", { name: `Actions for ${quickTitle}` }).click();
await page.getByRole("menuitem", { name: "Start", exact: true }).click();
const active = statuses.find((status) => status.category === "active");
await board.getByRole("region", { name: active.name, exact: true }).getByText(quickTitle, { exact: true }).waitFor();
check("starting an item moves its card", category(await item(quick.id)) === "active");
await shot(page, "planner-board");

// Reload keeps the page; back returns to the one before.
check("the address names the project", page.url().endsWith(`#project/${project.id}`));
await page.goBack();
await page.getByRole("heading", { name: "Today", level: 1 }).waitFor();
check("back returns to the previous page", true);

// Quick fields in the panel.
const open = await openItem(page, quickTitle);
await openSection(open, "Plan");
await open.getByRole("button", { name: /^Change queue/ }).click();
await page.getByRole("menuitem", { name: "Deferred", exact: true }).click();
await open.getByRole("button", { name: "Change queue: Deferred" }).waitFor();
check("the queue menu defers an item", (await item(quick.id)).disposition === "deferred");

check("no uncaught page errors", errors.length === 0, errors.slice(0, 2).join(" | "));
const passed = out.filter((line) => line.startsWith("PASS")).length;
console.log(`${passed}/${out.length} PASS`);
process.exitCode = passed === out.length ? 0 : 1;
await browser.close();
