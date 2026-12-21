import type { Priority } from "../../api";
import { addDays, DEFAULT_DUE_HOUR, startOfDay } from "../../shared/dates";

export type TokenKind = "date" | "priority" | "project" | "label" | "estimate";

/** A phrase in the title that sets a field, such as "tomorrow" or "#website". */
export interface QuickToken {
  kind: TokenKind;
  text: string;
  start: number;
  end: number;
}

export interface QuickAddResult {
  title: string;
  tokens: QuickToken[];
  dueAt?: string;
  priority?: Priority;
  estimate?: number;
  projectId?: string;
  labelIds: string[];
}

interface Named {
  id: string;
  name: string;
}

const WEEKDAYS = ["sunday", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday"];
const PRIORITIES: Record<string, Priority> = { p1: "critical", p2: "high", p3: "normal", p4: "low" };
const DATE =
  /(?<![\w#@-])(today|tomorrow|next week|in (\d{1,3}) days?|(?:next )?(sunday|monday|tuesday|wednesday|thursday|friday|saturday)|(\d{4})-(\d{2})-(\d{2}))(?:(?: at)? (\d{1,2})(?::(\d{2}))? ?(am|pm)|(?: at)? (\d{1,2}):(\d{2}))?(?![\w-])/gi;

const slug = (name: string) => name.toLowerCase().replace(/[^\p{L}\p{N}]+/gu, "");

function resolveDate(match: RegExpMatchArray): Date | null {
  const phrase = (match[1] ?? "").toLowerCase();
  const today = startOfDay();
  let day: Date;
  if (phrase === "today") day = today;
  else if (phrase === "tomorrow") day = addDays(today, 1);
  else if (phrase === "next week") day = addDays(today, 7);
  else if (match[2]) day = addDays(today, Number(match[2]));
  else if (match[3]) {
    const ahead = (WEEKDAYS.indexOf(match[3].toLowerCase()) - today.getDay() + 7) % 7 || 7;
    day = addDays(today, ahead);
  } else {
    day = new Date(Number(match[4]), Number(match[5]) - 1, Number(match[6]));
    // Reject impossible dates such as 2026-02-31, which Date would roll over.
    if (day.getMonth() !== Number(match[5]) - 1 || day.getDate() !== Number(match[6])) return null;
  }
  let hour = DEFAULT_DUE_HOUR;
  let minute = 0;
  if (match[9]) {
    const clock = Number(match[7]);
    if (clock < 1 || clock > 12) return null;
    hour = (clock % 12) + (match[9].toLowerCase() === "pm" ? 12 : 0);
    minute = Number(match[8] ?? 0);
  } else if (match[10]) {
    hour = Number(match[10]);
    minute = Number(match[11]);
  }
  if (hour > 23 || minute > 59) return null;
  day.setHours(hour, minute);
  return day;
}

/**
 * Reads fields out of a title: "Pay rent tomorrow 3pm p1 #home @bills ~30m".
 * Phrases listed in `ignored` stay in the title as ordinary words.
 */
export function parseQuickAdd(
  text: string,
  context: { projects: readonly Named[]; labels: readonly Named[] },
  ignored: ReadonlySet<string> = new Set(),
): QuickAddResult {
  const tokens: QuickToken[] = [];
  const result: QuickAddResult = { title: text, tokens, labelIds: [] };
  const add = (kind: TokenKind, match: RegExpMatchArray) => {
    const start = match.index ?? 0;
    const value = match[0];
    if (ignored.has(value.toLowerCase())) return false;
    tokens.push({ kind, text: value, start, end: start + value.length });
    return true;
  };

  // One value per field: the first phrase wins, and later ones stay in the title.
  for (const match of text.matchAll(DATE)) {
    if (result.dueAt) break;
    const date = resolveDate(match);
    if (date && add("date", match)) result.dueAt = date.toISOString();
  }
  for (const match of text.matchAll(/(?<![\w#@-])p[1-4](?![\w-])/gi)) {
    if (result.priority) break;
    if (add("priority", match)) result.priority = PRIORITIES[match[0].toLowerCase()];
  }
  for (const match of text.matchAll(/(?<!\S)~(?=\d)(?:(\d{1,3})h)?(?:(\d{1,4})m?)?(?!\S)/gi)) {
    if (result.estimate) break;
    const minutes = Number(match[1] ?? 0) * 60 + Number(match[2] ?? 0);
    if (minutes > 0 && add("estimate", match)) result.estimate = minutes;
  }
  for (const match of text.matchAll(/(?<!\S)#([\p{L}\p{N}_-]+)/gu)) {
    if (result.projectId) break;
    const wanted = slug(match[1] ?? "");
    const project =
      context.projects.find((entry) => slug(entry.name) === wanted) ??
      context.projects.find((entry) => wanted && slug(entry.name).startsWith(wanted));
    if (project && add("project", match)) result.projectId = project.id;
  }
  for (const match of text.matchAll(/(?<!\S)@([\p{L}\p{N}_-]+)/gu)) {
    const wanted = slug(match[1] ?? "");
    const label =
      context.labels.find((entry) => slug(entry.name) === wanted) ??
      context.labels.find((entry) => wanted && slug(entry.name).startsWith(wanted));
    if (label && !result.labelIds.includes(label.id) && add("label", match)) result.labelIds.push(label.id);
  }

  tokens.sort((a, b) => a.start - b.start);
  let title = text;
  for (const token of [...tokens].reverse()) title = title.slice(0, token.start) + title.slice(token.end);
  result.title = title.replace(/\s+/g, " ").trim();
  return result;
}
