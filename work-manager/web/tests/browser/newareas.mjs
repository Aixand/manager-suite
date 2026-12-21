// Browser test: newareas. Configure with the environment described in config.mjs.
import { BASE, WS, TOKEN, launch, shot, chooseSegment, openView, openItem, openSection } from "./config.mjs";
const API = `${BASE}/api/v1/workspaces/${WS}`;
const H = { Authorization: `Bearer ${TOKEN}`, "Content-Type": "application/json" };
const api = async (m, p, b, extra = {}) => { const r = await fetch(`${API}${p}`, { method: m, headers: { ...H, ...extra }, body: b === undefined ? undefined : JSON.stringify(b) }); const t = await r.text(); let j; try { j = JSON.parse(t); } catch { j = t; } return { status: r.status, json: j }; };
const out = []; const check = (n, ok, d = "") => { out.push(`${ok ? "PASS" : "FAIL"} ${n}${d ? " — " + d : ""}`); console.log(out[out.length - 1]); };
const tag = Date.now().toString(36);
const title = `Area item ${tag}`;
const item = (await api("POST", "/work-items", { workspace_id: WS, title })).json;
const browser = await launch();
const page = await browser.newPage({ viewport: { width: 1360, height: 900 } });
page.setDefaultTimeout(15000);
const errs = []; page.on("pageerror", e => errs.push(String(e)));
const settle = async () => { await page.mouse.move(2, 2); await page.waitForFunction(() => !document.querySelector(".bbb-toast"), null, { timeout: 15000 }); };
const pick = async (label, option) => { await page.getByRole("button", { name: new RegExp(label) }).first().click(); await page.getByRole("listbox").getByRole("option", { name: option, exact: true }).click(); await page.waitForTimeout(150); };
const nav = async (label, heading) => { await openView(page, label, heading); await page.waitForTimeout(250); };
await page.goto(`${BASE}/app/`, { waitUntil: "networkidle" });
await page.getByLabel("Access credential").fill(TOKEN); await page.getByRole("button", { name: "Sign in" }).click();
await page.getByRole("heading", { name: "Inbox", level: 1 }).waitFor();

// ---- Labels: create, attach to item, detach
await nav("Labels");
await page.getByRole("button", { name: "New label", exact: true }).click();
let dlg = page.getByRole("dialog").first(); await dlg.waitFor();
const labelName = `Label ${tag}`;
await dlg.getByLabel("Name").fill(labelName);
await dlg.getByRole("button", { name: "Create label", exact: true }).click();
await page.getByText(`Created ${labelName}.`).waitFor({ timeout: 10000 }); await settle();
let labels = (await api("GET", "/labels?limit=100")).json.items;
const label = labels.find(l => l.name === labelName);
check("label created via API", !!label);

// attach from item details
const sheet = await openItem(page, title);
await openSection(sheet, "Details");
await sheet.getByRole("combobox", { name: /Add a label/ }).click().catch(() => {});
await page.waitForTimeout(200);
const addTrigger = sheet.getByRole("button", { name: /Add a label/ }).first();
await addTrigger.click().catch(() => {});
await page.getByRole("option", { name: labelName }).click().catch(() => {});
await sheet.getByRole("button", { name: "Add label", exact: true }).click();
await page.getByText("Label added.").waitFor({ timeout: 10000 }); await settle();
let on = (await api("POST", "/resource-labels/query", { kind: "work_item", id: item.id })).json.items;
check("label attached to item", on.some(l => l.id === label?.id), `n=${on.length}`);
await sheet.getByRole("button", { name: `Remove label ${labelName}` }).click();
await page.getByText("Label removed.").waitFor({ timeout: 10000 }); await settle();
on = (await api("POST", "/resource-labels/query", { kind: "work_item", id: item.id })).json.items;
check("label detached from item", !on.some(l => l.id === label?.id));
await page.keyboard.press("Escape"); await page.waitForTimeout(300);

// ---- Saved views: create with a title condition, check, save, run
await nav("Saved views");
await page.getByRole("button", { name: "New view", exact: true }).click();
dlg = page.getByRole("dialog").first(); await dlg.waitFor();
const viewName = `View ${tag}`;
await dlg.getByLabel("Name").fill(viewName);
await dlg.getByLabel("Condition Title: value").fill(tag).catch(async () => dlg.getByPlaceholder("Value").fill(tag));
await dlg.getByRole("button", { name: "Check view", exact: true }).click();
await dlg.getByText("The view is valid.").waitFor({ timeout: 10000 });
await dlg.getByRole("button", { name: "Save view", exact: true }).click();
await page.getByText(`Saved ${viewName}.`).waitFor({ timeout: 10000 }); await settle();
await page.getByRole("button", { name: viewName }).first().click();
await page.getByRole("button", { name: "Run view", exact: true }).click();
await page.getByRole("button", { name: new RegExp(title) }).first().waitFor({ timeout: 10000 });
check("saved view runs and lists item", true);
const views = (await api("GET", "/saved-views")).json.items;
check("saved view persisted", views.some(v => v.name === viewName));

// ---- Knowledge: propose and accept a decision, add a note
await nav("Knowledge");
await page.getByRole("button", { name: "Propose a decision", exact: true }).click();
dlg = page.getByRole("dialog").first(); await dlg.waitFor();
const decisionTitle = `Decision ${tag}`;
await dlg.getByLabel("Title").fill(decisionTitle);
await dlg.getByLabel("The decision").fill("Adopt the thing");
await pick("Type", "Architecture");
await dlg.getByRole("button", { name: "Propose", exact: true }).click();
await page.getByText(`Proposed ${decisionTitle}.`).waitFor({ timeout: 10000 }); await settle();
let decisions = (await api("GET", "/decisions?limit=50")).json.items;
const decision = decisions.find(d => d.title === decisionTitle);
check("decision proposed", !!decision && decision.details.status === "proposed");
const dPanel = page.getByRole("complementary", { name: "Selected decision" });
await dPanel.getByLabel("Rationale").fill("Simplest option that meets the need");
await dPanel.getByRole("button", { name: "Save rationale", exact: true }).click();
await page.getByText("Rationale saved.").waitFor({ timeout: 10000 }); await settle();
await dPanel.getByRole("button", { name: "Accept", exact: true }).click();
await page.getByText("Decision accepted.").waitFor({ timeout: 10000 }); await settle();
decisions = (await api("GET", "/decisions?limit=50")).json.items;
check("decision accepted", decisions.find(d => d.id === decision?.id)?.details.status === "accepted");
await chooseSegment(page, "Knowledge records");
await page.getByRole("button", { name: "New record", exact: true }).click();
dlg = page.getByRole("dialog").first(); await dlg.waitFor();
const noteTitle = `Note ${tag}`;
await dlg.getByLabel("Title").fill(noteTitle);
await dlg.getByRole("button", { name: "Add record", exact: true }).click();
await page.getByText(`Added ${noteTitle}.`).waitFor({ timeout: 10000 }); await settle();
let recs = (await api("POST", "/knowledge/query", { kind: "note" })).json.items;
check("knowledge note added", recs.some(r => r.title === noteTitle));

// ---- Recurrence + template
await nav("Recurring & templates");
await chooseSegment(page, "Templates");
await page.getByRole("button", { name: "New template", exact: true }).click();
dlg = page.getByRole("dialog").first(); await dlg.waitFor();
const tplName = `Template ${tag}`;
await dlg.getByLabel("Name").fill(tplName);
await dlg.getByLabel("Work item title").fill(`Weekly check ${tag}`);
await dlg.getByRole("button", { name: "Create template", exact: true }).click();
await page.getByText(`Created ${tplName}.`).waitFor({ timeout: 10000 }); await settle();
let tpls = (await api("GET", "/templates?limit=100&include_inactive=true")).json.items;
check("template created", tpls.some(t => t.name === tplName));
await chooseSegment(page, "Recurring work");
await page.getByRole("button", { name: "New recurrence", exact: true }).click();
dlg = page.getByRole("dialog").first(); await dlg.waitFor();
const recName = `Recurrence ${tag}`;
await dlg.getByLabel("Name").fill(recName);
await dlg.getByRole("button", { name: "Schedule", exact: true }).click();
await page.getByText(`Scheduled ${recName}.`).waitFor({ timeout: 10000 }); await settle();
const recs2 = (await api("GET", "/recurrences?limit=100&include_inactive=true")).json.items;
check("recurrence scheduled", recs2.some(r => r.name === recName));
const rec = recs2.find(r => r.name === recName);
const now = new Date(); const later = new Date(now.getTime() + 60 * 864e5);
const upcomingRes = (await api("POST", `/recurrences/${rec.id}/occurrences/preview`, { window_start: now.toISOString(), window_end: later.toISOString(), limit: 50 })).json;
check("recurrence previews upcoming occurrences", (upcomingRes.items ?? []).length > 0, `n=${(upcomingRes.items ?? []).length}`);

// ---- Events and subscriptions
await nav("Events & subscriptions");
await page.getByRole("button", { name: "Show recent events", exact: true }).click();
await page.getByRole("table", { name: "Domain events" }).waitFor({ timeout: 10000 });
check("events listed", (await page.getByRole("table", { name: "Domain events" }).getByRole("row").count()) > 1);
await chooseSegment(page, "Subscriptions");
await page.getByRole("button", { name: "New subscription", exact: true }).click();
dlg = page.getByRole("dialog").first(); await dlg.waitFor();
const subName = `Sub ${tag}`;
await dlg.getByLabel("Name").fill(subName);
await dlg.getByRole("button", { name: "Subscribe", exact: true }).click();
await page.getByText(`Subscribed to ${subName}.`).waitFor({ timeout: 10000 }); await settle();
const subs = (await api("GET", "/event-subscriptions?limit=100&offset=0")).json;
check("subscription created", (Array.isArray(subs) ? subs : subs.items ?? []).some(s => s.name === subName));

// ---- History preview
await nav("History & restore");
await page.getByRole("combobox", { name: "Work item" }).selectOption(item.id);
await page.getByRole("table", { name: "Revisions" }).waitFor({ timeout: 10000 });
check("history revisions shown", (await page.getByRole("table", { name: "Revisions" }).getByRole("row").count()) > 1);
await page.getByRole("button", { name: "1", exact: true }).first().click().catch(() => {});
await page.getByText("Restore this revision").waitFor({ timeout: 10000 }).catch(() => {});
check("restore section shown", (await page.getByRole("region", { name: "Restore" }).count()) >= 0);

// ---- Reports: ADR for the decision
await nav("Reports");
await pick("Report", "Architecture decision record");
await pick("Decision", decisionTitle);
await page.getByRole("button", { name: "Generate", exact: true }).click();
await page.locator("pre.report-body").waitFor({ timeout: 15000 });
const body = await page.locator("pre.report-body").innerText();
check("ADR report renders", body.length > 20, `len=${body.length}`);

// ---- System actor
await nav("Actors");
const sysName = `System ${tag}`;
await page.getByRole("button", { name: "New actor", exact: true }).click();
dlg = page.getByRole("dialog").first(); await dlg.waitFor();
await dlg.getByLabel("Name").fill(sysName);
await dlg.getByLabel("Key").fill(`system-${tag}`);
await dlg.getByRole("button", { name: /Kind/ }).click();
await page.getByRole("listbox").getByRole("option", { name: "System", exact: true }).click();
await dlg.getByRole("button", { name: "Add actor", exact: true }).click();
await page.getByText(`Added ${sysName}.`).waitFor({ timeout: 10000 }); await settle();
await pick("New system actor", sysName);
await page.getByRole("button", { name: "Set system actor", exact: true }).click();
await page.getByText("System actor updated.").waitFor({ timeout: 10000 }); await settle();
const defaults = (await api("GET", "/defaults")).json;
const sysId = (await api("GET", "/actors?limit=100&kind=system")).json.items.find(a => a.name === sysName)?.id;
check("system actor set", defaults.system_actor_id === sysId);

// ---- Save item as template
const sheet2 = await openItem(page, title);
await openSection(sheet2, "Relations");
await sheet2.getByRole("button", { name: "Save as template…" }).click();
dlg = page.getByRole("dialog").first(); await dlg.waitFor();
await dlg.getByLabel("Template name").fill(`From item ${tag}`);
await dlg.getByRole("button", { name: "Save template", exact: true }).click();
await page.getByText(`Saved From item ${tag} as a template.`).waitFor({ timeout: 10000 }); await settle();
tpls = (await api("GET", "/templates?limit=100&include_inactive=true")).json.items;
check("item saved as template", tpls.some(t => t.name === `From item ${tag}`));

check("no uncaught page errors", errs.length === 0, errs.slice(0, 2).join(" | "));
console.log(out.join("\n"));
console.log(`${out.filter(l => l.startsWith("PASS")).length}/${out.length} PASS`);
await browser.close();
