// Browser test: e2e. Configure with the environment described in config.mjs.
import { BASE, WS, TOKEN, launch, shot, pageLink, openView, itemPanel, searchFor, openSection } from "./config.mjs";
// Drives the built Work Manager web app in headless Chromium against a local scratch backend.


const browser = await launch();
const page = await browser.newPage({ viewport: { width: 1360, height: 900 } });
const consoleErrors = [];
const pageErrors = [];
page.on("console", (msg) => {
  if (msg.type() === "error") consoleErrors.push(msg.text());
});
page.on("pageerror", (err) => pageErrors.push(String(err)));
const badResponses = [];
page.on("response", async (res) => { if (res.status() >= 400) { let body = ""; try { body = (await res.text()).slice(0, 220); } catch {} badResponses.push(`${res.status()} ${res.request().method()} ${res.url().replace(/^https?:\/\/[^/]+/, "")} ${body}`); } });

const report = [];
function check(name, ok, detail = "") {
  report.push(`${ok ? "PASS" : "FAIL"} ${name}${detail ? " — " + detail : ""}`);
}

await page.goto(BASE, { waitUntil: "networkidle" });
await shot(page, "01-sign-in");
check("sign-in renders", await page.getByRole("heading", { name: "Work Manager" }).isVisible());

await page.getByLabel("Access credential").fill(TOKEN);
await page.getByRole("button", { name: "Sign in" }).click();
await page.getByRole("navigation", { name: "Pages" }).waitFor({ timeout: 15000 });
check("signed in and sidebar visible", true);

// Inbox list loads with the seeded items.
await page.getByRole("heading", { name: "Inbox", level: 1 }).waitFor({ timeout: 15000 });
await page.getByRole("list", { name: "Inbox work items" }).waitFor({ timeout: 15000 });
const inboxRows = await page.getByRole("list", { name: "Inbox work items" }).getByRole("listitem").count();
check("inbox list has rows", inboxRows > 0, `rows=${inboxRows}`);
await shot(page, `02-inbox`, { fullPage: true });

// Walk every list page and make sure each renders without an error notice.
const views = [
  "Backlog", "Selected", "Deferred", "All work", "Completed", "Today", "Upcoming",
  "Overdue", "Due soon", "This week", "Unplanned", "Unassigned", "Unowned", "Review due",
];
for (const name of views) {
  await openView(page, name);
  await page.waitForTimeout(400);
  const alerts = await page.getByRole("alert").allTextContents();
  check(`view ${name}`, alerts.length === 0, alerts.length ? alerts.join(" | ").slice(0, 200) : "");
  await shot(page, `view-${name.replace(/\s+/g, "-").toLowerCase()}`, { fullPage: true });
}

// Projects and workload.
await openView(page, "All projects", "Projects");
await page.waitForTimeout(600);
await shot(page, `view-projects`, { fullPage: true });
check("projects render", (await page.getByRole("alert").count()) === 0);
check("projects show cards and work tree", (await page.locator(".project-cards li").count()) > 0 && (await page.getByRole("heading", { name: "Work tree", level: 2 }).count()) === 1);
await openView(page, "Collections");
await page.getByRole("table", { name: "Collections" }).waitFor();
check("collections render", (await page.getByRole("alert").count()) === 0);

await openView(page, "Workload");
await page.waitForTimeout(600);
await shot(page, `view-workload`, { fullPage: true });
check("workload renders", (await page.getByRole("alert").count()) === 0);

// Item editor: open the first inbox item, walk every tab, screenshot each.
await pageLink(page, "Inbox").click();
await page.getByRole("heading", { name: "Inbox", level: 1 }).waitFor();
await page.getByRole("list", { name: "Inbox work items" }).locator(".bbb-task-row__open").first().click();
const sheet = itemPanel(page);
await sheet.waitFor({ timeout: 10000 });
await page.waitForTimeout(500);
await shot(page, `item-details`);
check("item panel opens", await sheet.isVisible());
for (const tab of ["Plan", "Outcome", "Relations", "People", "Activity"]) {
  await openSection(sheet, tab);
  await page.waitForTimeout(700);
  const alerts = await sheet.getByRole("alert").allTextContents();
  check(`item section ${tab}`, alerts.length === 0, alerts.length ? "alert: " + alerts.join(" | ").slice(0, 160) : "");
  await shot(page, `item-${tab.toLowerCase()}`);
}

// Escape closes the item. Then search from the command palette.
await page.keyboard.press("Escape");
await sheet.waitFor({ state: "detached" });
await searchFor(page, "profile");
await page.waitForTimeout(800);
await shot(page, `search`);
check("search returns results", (await page.locator(".search-results li").count()) > 0);

await page.setViewportSize({ width: 390, height: 844 });
await page.locator(".search-results button").first().click();
await sheet.waitFor();
await sheet.getByRole("button", { name: "Close item" }).click();
await sheet.waitFor({ state: "detached" });
check("phone layout fits the viewport", await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
check("no uncaught page errors", pageErrors.length === 0, pageErrors.join(" | ").slice(0, 300));
check("no console errors", consoleErrors.length === 0, consoleErrors.slice(0, 3).join(" | ").slice(0, 400));

console.log(report.join("\n"));
console.log("--- failing responses ---");
console.log(badResponses.join("\n"));
await browser.close();
