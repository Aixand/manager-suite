import type {
  Disposition,
  Maturity,
  Priority,
  Status,
  WorkItem,
} from "../api";

const dateFormatter = new Intl.DateTimeFormat(undefined, {
  dateStyle: "medium",
});
const dateTimeFormatter = new Intl.DateTimeFormat(undefined, {
  dateStyle: "medium",
  timeStyle: "short",
});

export function formatDate(timestamp: string): string {
  return dateFormatter.format(new Date(timestamp));
}

export function formatDateTime(timestamp: string): string {
  return dateTimeFormatter.format(new Date(timestamp));
}

/** Converts an ISO timestamp to the local value expected by datetime-local inputs. */
export function toLocalInput(timestamp: string | null | undefined): string {
  if (!timestamp) return "";
  const date = new Date(timestamp);
  if (Number.isNaN(date.getTime())) return "";
  const offset = date.getTimezoneOffset() * 60_000;
  return new Date(date.getTime() - offset).toISOString().slice(0, 16);
}

/** Converts a datetime-local value to an ISO timestamp, or null when empty. */
export function fromLocalInput(value: string): string | null {
  if (!value) return null;
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? null : date.toISOString();
}

export const priorityLabels: Record<Priority, string> = {
  none: "No priority",
  low: "Low",
  normal: "Normal",
  high: "High",
  critical: "Critical",
};

export const dispositionLabels: Record<Disposition, string> = {
  inbox: "Inbox",
  backlog: "Backlog",
  selected: "Selected",
  deferred: "Deferred",
};

export const maturityLabels: Record<Maturity, string> = {
  captured: "Captured",
  classified: "Classified",
  defined: "Defined",
  prepared: "Prepared",
};

export const roleLabels = {
  owner: "Owner",
  assignee: "Assignee",
  contributor: "Contributor",
  reviewer: "Reviewer",
  approver: "Approver",
  watcher: "Watcher",
} as const;

export const collectionKindLabels = {
  list: "List",
  portfolio: "Portfolio",
  iteration: "Iteration",
  release: "Release",
  category: "Category",
} as const;

export const actorKindLabels = {
  human: "Person",
  agent: "Agent",
  system: "System",
  group: "Group",
} as const;

export function statusLabel(status: Status | undefined): string {
  return status?.name ?? "Unknown status";
}

export function minutesLabel(minutes: number | null | undefined): string {
  if (minutes === null || minutes === undefined) return "—";
  if (minutes < 60) return `${minutes} min`;
  const hours = Math.floor(minutes / 60);
  const rest = minutes % 60;
  return rest ? `${hours} h ${rest} min` : `${hours} h`;
}

/** Parses a free-text estimate such as "90", "1h 30m" or "2h" into whole minutes. */
export function parseMinutes(value: string): number | null | "invalid" {
  const text = value.trim().toLowerCase();
  if (!text) return null;
  const plain = Number(text);
  if (Number.isInteger(plain) && plain >= 0) return plain;
  const match = text.match(/^(?:(\d+)\s*h)?\s*(?:(\d+)\s*m)?$/);
  if (!match || (!match[1] && !match[2])) return "invalid";
  return Number(match[1] ?? 0) * 60 + Number(match[2] ?? 0);
}

export function minutesInput(minutes: number | null | undefined): string {
  return minutes === null || minutes === undefined ? "" : String(minutes);
}

/** Shortest human description of an item's place in the planning calendar. */
export function scheduleLabel(item: WorkItem): string | null {
  const due = item.planning?.due_at;
  if (due) return `Due ${formatDate(due)}`;
  const start = item.planning?.planned_start_at;
  if (start) return `Starts ${formatDate(start)}`;
  return null;
}
