// Browser test: actors. Configure with the environment described in config.mjs.
import { BASE, WS, TOKEN, launch, shot, openView } from "./config.mjs";
const API = `${BASE}/api/v1/workspaces/${WS}`;
const H = { Authorization: `Bearer ${TOKEN}`, "Content-Type": "application/json" };
const api = async (m, p, b) => { const r = await fetch(`${API}${p}`, { method: m, headers: H, body: b === undefined ? undefined : JSON.stringify(b) }); const t = await r.text(); let j; try { j = JSON.parse(t); } catch { j = t; } return { status: r.status, json: j }; };
const settle = async () => { await page.mouse.move(2, 2); await page.waitForFunction(() => !document.querySelector(".bbb-toast"), null, { timeout: 15000 }); };
const out = []; const check = (n, ok, d = "") => out.push(`${ok ? "PASS" : "FAIL"} ${n}${d ? " — " + d : ""}`);
const tag = Date.now().toString(36);
const name = `Actor ${tag}`, key = `actor-${tag}`;
const browser = await launch();
const page = await browser.newPage({ viewport: { width: 1360, height: 900 } });
const errs = []; page.on("pageerror", e => errs.push(String(e)));
await page.goto(`${BASE}/app/`, { waitUntil: "networkidle" });
await page.getByLabel("Access credential").fill(TOKEN); await page.getByRole("button", { name: "Sign in" }).click();
await page.getByRole("heading", { name: "Inbox", level: 1 }).waitFor();
await openView(page, "Actors");

// Create
await page.getByRole("button", { name: "New actor", exact: true }).click();
const dlg = page.getByRole("dialog").first(); await dlg.waitFor();
await dlg.getByLabel("Name").fill(name);
await dlg.getByLabel("Key").fill(key);
await dlg.getByRole("button", { name: "Add actor", exact: true }).click();
await page.getByText(`Added ${name}.`).waitFor({ timeout: 10000 }); await settle();
let list = (await api("GET", "/actors?limit=100")).json.items;
let created = list.find(a => a.key === key);
check("actor created via API", !!created, created ? `kind=${created.kind}` : "missing");

// Edit details
await page.getByRole("button", { name: name }).first().click();
const aside = page.getByRole("complementary", { name: "Selected actor" });
await aside.getByRole("heading", { name, level: 2 }).waitFor();
await aside.getByLabel("Description").fill("Platform on-call");
await aside.getByRole("button", { name: "Save details", exact: true }).click();
await page.getByText("Actor saved.").waitFor({ timeout: 10000 }); await settle();
created = (await api("GET", `/actors/${created.id}`)).json;
check("details saved", created.description === "Platform on-call", `desc=${created.description}`);

// Identities
await aside.getByRole("form", { name: "Add identity" }).getByLabel("Namespace").fill("github");
await aside.getByRole("form", { name: "Add identity" }).getByLabel("External ID").fill(`gh-${tag}`);
await aside.getByRole("button", { name: "Add identity", exact: true }).click();
await page.getByText("Identity added.").waitFor({ timeout: 10000 }); await settle();
let ids = (await api("GET", `/actors/${created.id}/identities`)).json.items;
check("identity added", ids.some(i => i.external_id === `gh-${tag}`));

// Find by identity
await page.getByText("Find an actor by external identity").click();
const finder = page.locator("details.finder");
await finder.getByLabel("Namespace").fill("github");
await finder.getByLabel("External ID").fill(`gh-${tag}`);
await finder.getByRole("button", { name: "Find", exact: true }).click();
await page.getByText(`${name} uses that identity.`).waitFor({ timeout: 10000 }); await settle();
check("find by identity resolves", true);
await finder.getByLabel("External ID").fill(`missing-${tag}`);
await finder.getByRole("button", { name: "Find", exact: true }).click();
await page.getByText("No actor uses that identity.").waitFor({ timeout: 10000 }); await settle();
check("unknown identity reports not found", true);

// Remove identity
await aside.getByRole("listitem").filter({ hasText: `gh-${tag}` }).getByRole("button", { name: "Remove" }).click();
await page.getByText("Identity removed.").waitFor({ timeout: 10000 }); await settle();
ids = (await api("GET", `/actors/${created.id}/identities`)).json.items;
check("identity removed", !ids.some(i => i.external_id === `gh-${tag}`));

// Deactivate with impact preview
await aside.getByRole("button", { name: "Deactivate…" }).click();
const confirm = page.getByRole("dialog").filter({ hasText: `Deactivate ${name}?` });
await confirm.waitFor();
await confirm.getByText("Owned work still open").waitFor();
await confirm.getByRole("button", { name: "Deactivate actor", exact: true }).click();
await page.getByText(`${name} is deactivated.`).waitFor({ timeout: 10000 }); await settle();
created = (await api("GET", `/actors/${created.id}`)).json;
check("actor deactivated via API", created.active === false);
// Hidden by default, visible with Show inactive
await page.getByText("Actor saved.").count();
const hiddenByDefault = (await page.getByRole("button", { name }).count()) === 0;
check("inactive actor hidden by default", hiddenByDefault);
await page.getByRole("checkbox", { name: "Show inactive" }).check({ force: true }).catch(async () => page.getByText("Show inactive").click());
await page.getByRole("button", { name }).first().waitFor({ timeout: 10000 }); await settle();
await page.getByRole("button", { name }).first().click();
await aside.getByRole("button", { name: "Reactivate", exact: true }).click();
await page.getByText(`${name} is active again.`).waitFor({ timeout: 10000 }); await settle();
created = (await api("GET", `/actors/${created.id}`)).json;
check("actor reactivated via API", created.active === true);

check("no uncaught page errors", errs.length === 0, errs.slice(0, 2).join(" | "));
console.log(out.join("\n"));
console.log(`${out.filter(l => l.startsWith("PASS")).length}/${out.length} PASS`);
await browser.close();
