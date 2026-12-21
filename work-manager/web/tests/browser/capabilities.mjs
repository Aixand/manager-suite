// Browser test: a credential with read-only access sees only the pages it can open.
// Set WORK_MANAGER_READER_TOKEN_FILE to a credential that holds workspace.read and nothing else.
import { readFileSync } from "node:fs";
import { BASE, WS, launch, expandSidebar, pageLink } from "./config.mjs";

const readerFile = process.env.WORK_MANAGER_READER_TOKEN_FILE;
if (!readerFile) {
  console.log("SKIP capabilities: set WORK_MANAGER_READER_TOKEN_FILE to run it.");
  process.exit(0);
}
const TOKEN = readFileSync(readerFile, "utf8").trim();

const out = [];
const check = (name, ok, detail = "") => {
  out.push(`${ok ? "PASS" : "FAIL"} ${name}${detail ? ` — ${detail}` : ""}`);
  console.log(out[out.length - 1]);
};

const browser = await launch();
const page = await browser.newPage({ viewport: { width: 1360, height: 900 } });
const errors = [];
page.on("pageerror", (error) => errors.push(String(error)));
page.setDefaultTimeout(15000);

await page.goto(`${BASE}/app/`, { waitUntil: "networkidle" });
await page.getByLabel("Access credential").fill(TOKEN);
await page.getByRole("button", { name: "Sign in" }).click();
await page.getByRole("heading", { name: "Inbox", level: 1 }).waitFor();
await page.waitForTimeout(500);

// Pages whose capability the reader lacks are hidden: the outcome queues, reports and history need
// history access, and events, statuses and import need their own capabilities.
await expandSidebar(page);
for (const name of ["Inbox", "All projects", "Collections", "Saved views", "Labels", "Actors", "Review due"])
  check(`${name} is visible`, (await pageLink(page, name).count()) === 1);
for (const name of [
  "Completed, unverified", "Needs verification", "Needs acceptance", "Rejected", "Needs reassessment",
  "Reports", "History & restore", "Statuses & transitions", "Events & subscriptions", "Import & export",
])
  check(`${name} is hidden without its capability`, (await pageLink(page, name).count()) === 0);

// Without write access nothing offers to create or complete work.
check("no New item button", (await page.getByRole("button", { name: "New work item" }).count()) === 0);
check("no completion checkboxes", (await page.getByRole("checkbox").count()) === 0);
await page.keyboard.press("q");
check("Q does not open the create dialog", (await page.getByRole("dialog").count()) === 0);

check("no uncaught page errors", errors.length === 0, errors.slice(0, 2).join(" | "));
console.log(`${out.filter((line) => line.startsWith("PASS")).length}/${out.length} PASS`);
await browser.close();
