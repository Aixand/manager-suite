import assert from "node:assert/strict";
import { BASE, WS, TOKEN, launch, openView, openItem, openSection } from "./config.mjs";

const browser = await launch();
try {
  const page = await browser.newPage({ viewport: { width: 1380, height: 900 } });
  const id = Date.now().toString(36);
  const title = "Workload check " + id;
  const actor = "Load " + id;
  const root = BASE + "/api/v1/workspaces/" + WS;
  async function create(path, data) {
    const result = await page.request.post(root + path, {
      headers: { Authorization: "Bearer " + TOKEN }, data
    });
    assert.ok(result.ok(), "Could not prepare " + path + " (" + result.status() + ")");
    return result.json();
  }
  await create("/actors", { name: actor, key: "load-" + id, kind: "human" });
  await create("/work-items", { workspace_id: WS, title });
  await page.goto(BASE + "/app/");
  await page.getByLabel("Access credential").fill(TOKEN);
  await page.getByRole("button", { name: "Sign in" }).click();
  await page.getByRole("heading", { name: "Inbox", level: 1 }).waitFor();
  const workload = () => page.waitForResponse(r => r.url().endsWith("/accountability/workload") && r.ok(), { timeout: 8000 });
  const row = page.getByRole("row").filter({ hasText: actor });
  const warm = workload();
  await openView(page, "Workload");
  await warm;
  for (const assign of [true, false]) {
    const start = Date.now();
    const panel = await openItem(page, title);
    await openSection(panel, "People");
    if (assign) {
      await panel.getByRole("button", { name: /Person or agent/ }).click();
      await page.getByRole("option", { name: actor, exact: true }).click();
      await panel.getByRole("button", { name: "Assign", exact: true }).click();
      await page.getByText("Assigned.", { exact: true }).waitFor();
    } else {
      await panel.getByRole("button", { name: "End", exact: true }).click();
      await page.getByText("Assignment ended.", { exact: true }).waitFor();
    }
    await panel.getByRole("button", { name: "Close item" }).click();
    const refresh = workload();
    await openView(page, "Workload");
    await refresh;
    assert.ok(Date.now() - start < 20000, "Check must run within the cache freshness window");
    if (assign) {
      await row.waitFor({ timeout: 5000 });
      assert.equal(await row.locator("td").first().innerText(), "1");
    } else {
      await row.waitFor({ state: "hidden", timeout: 5000 });
    }
    console.log("PASS workload after " + (assign ? "assign" : "end"));
  }
} finally {
  await browser.close();
}
