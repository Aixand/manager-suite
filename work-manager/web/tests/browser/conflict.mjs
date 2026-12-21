// Browser test: conflict. Configure with the environment described in config.mjs.
import { BASE, WS, TOKEN, launch, itemPanel } from "./config.mjs";
const H = { Authorization: `Bearer ${TOKEN}`, "Content-Type": "application/json" };
const browser = await launch();
const page = await browser.newPage({ viewport: { width: 1360, height: 900 } });
await page.goto(`${BASE}/app/`, { waitUntil: "networkidle" });
await page.getByLabel("Access credential").fill(TOKEN);
await page.getByRole("button", { name: "Sign in" }).click();
await page.getByRole("heading", { name: "Inbox", level: 1 }).waitFor();
await page.getByRole("list", { name: "Inbox work items" }).locator(".bbb-task-row__open").first().click();
const sheet = itemPanel(page);
await sheet.waitFor();
// Find the item id from the list query instead: the first inbox row title.
const title = (await sheet.getByLabel("Title").inputValue()).trim();
const q = await (await fetch(`${BASE}/api/v1/workspaces/${WS}/work-items/query`, { method: "POST", headers: H, body: JSON.stringify({ title, limit: 5 }) })).json();
const item = q.items[0];
// Someone else edits the item while the sheet is open.
const other = await fetch(`${BASE}/api/v1/workspaces/${WS}/work-items/${item.id}`, { method: "PATCH", headers: { ...H, "If-Match": `"${item.version}"` }, body: JSON.stringify({ patch: { description: "changed elsewhere" } }) });
console.log("external edit status", other.status);
// Now save a local edit from the stale sheet.
await sheet.getByLabel("Description").fill("local edit that should conflict");
await sheet.getByRole("button", { name: "Save changes" }).click();
await sheet.getByText("This item changed while you were editing").waitFor({ timeout: 10000 }).then(() => console.log("PASS conflict notice shown")).catch(() => console.log("FAIL conflict notice not shown"));
const after = await (await fetch(`${BASE}/api/v1/workspaces/${WS}/work-items/${item.id}`, { headers: H })).json();
console.log(after.description === "changed elsewhere" ? "PASS server kept the external edit (no silent overwrite)" : `FAIL server description=${after.description}`);
// Reload latest, then save should succeed.
await sheet.getByRole("button", { name: "Load latest version" }).click();
await page.waitForTimeout(800);
await sheet.getByLabel("Description").fill("resolved edit");
await sheet.getByRole("button", { name: "Save changes" }).click();
await page.getByText("Changes saved.").waitFor({ timeout: 10000 }).then(() => console.log("PASS save after reload")).catch(() => console.log("FAIL save after reload"));
await browser.close();
