// Browser test: the searchable item picker finds an item beyond the first page of titles.
import { BASE, TOKEN, WS, launch, openItem, openSection } from "./config.mjs";

const API = `${BASE}/api/v1/workspaces/${WS}`;
const H = { Authorization: `Bearer ${TOKEN}`, "Content-Type": "application/json" };
const api = async (method, path, body) => {
  const res = await fetch(`${API}${path}`, { method, headers: H, body: body === undefined ? undefined : JSON.stringify(body) });
  return { status: res.status, json: await res.json().catch(() => null) };
};
const out = [];
const check = (name, ok, detail = "") => {
  out.push(`${ok ? "PASS" : "FAIL"} ${name}${detail ? ` — ${detail}` : ""}`);
  console.log(out[out.length - 1]);
};

const tag = Date.now().toString(36);
// "Zz" sorts after every other title, so only search can find it in the picker.
const prereqTitle = `Zz prerequisite ${tag}`;
const item = (await api("POST", "/work-items", { workspace_id: WS, title: `Picker item ${tag}` })).json;
const prereq = (await api("POST", "/work-items", { workspace_id: WS, title: prereqTitle })).json;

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
const sheet = await openItem(page, `Picker item ${tag}`);
await openSection(sheet, "Relations");

await sheet.getByLabel(/Search for must be done first/).fill(`Zz prerequisite ${tag}`);
await page.waitForTimeout(600);
await sheet.getByRole("button", { name: /Must be done first/ }).click();
const option = page.getByRole("listbox").getByRole("option", { name: prereqTitle, exact: true });
check("search finds the item beyond the first page", (await option.count()) === 1);
await option.click();
// Relations shows a disabled Add for structure first, so the dependency Add is the last one.
await sheet.getByRole("button", { name: "Add", exact: true }).last().click();
await page.getByText("Dependency added.").waitFor();
await settle();
const context = (await api("POST", `/work-items/${item.id}/dependencies/context`, {})).json;
const linked = JSON.stringify(context ?? {}).includes(prereq.id);
check("dependency saved with the searched item", linked);
check("no uncaught page errors", errors.length === 0, errors.slice(0, 2).join(" | "));
console.log(`${out.filter((line) => line.startsWith("PASS")).length}/${out.length} PASS`);
await browser.close();
