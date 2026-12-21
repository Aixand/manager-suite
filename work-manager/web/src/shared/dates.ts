/** Local calendar helpers. Days are `YYYY-MM-DD` strings in the viewer's time zone. */

export function startOfDay(date = new Date()): Date {
  return new Date(date.getFullYear(), date.getMonth(), date.getDate());
}

export function addDays(date: Date, days: number): Date {
  return new Date(date.getFullYear(), date.getMonth(), date.getDate() + days, date.getHours(), date.getMinutes());
}

/** The last millisecond of a day, for inclusive range queries. */
export function endOfDay(date = new Date()): Date {
  return new Date(addDays(startOfDay(date), 1).getTime() - 1);
}

export function dayKey(value: Date | string): string {
  const date = typeof value === "string" ? new Date(value) : value;
  return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, "0")}-${String(date.getDate()).padStart(2, "0")}`;
}

export function daysFromToday(value: Date | string): number {
  const date = startOfDay(typeof value === "string" ? new Date(value) : value);
  return Math.round((date.getTime() - startOfDay().getTime()) / 86_400_000);
}

/** "Today", "Tomorrow", a weekday within the week, or a short date. */
export function relativeDay(value: Date | string): string {
  const date = typeof value === "string" ? new Date(value) : value;
  const days = daysFromToday(date);
  if (days === 0) return "Today";
  if (days === 1) return "Tomorrow";
  if (days === -1) return "Yesterday";
  if (days > 1 && days < 7) return date.toLocaleDateString(undefined, { weekday: "long" });
  return date.toLocaleDateString(undefined, {
    month: "short",
    day: "numeric",
    year: date.getFullYear() === new Date().getFullYear() ? undefined : "numeric",
  });
}

export function timeOfDay(value: Date | string): string {
  const date = typeof value === "string" ? new Date(value) : value;
  return date.toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" });
}

/** The time given to a due date that names only a day. */
export const DEFAULT_DUE_HOUR = 17;

export function dueOn(day: Date): string {
  const date = startOfDay(day);
  date.setHours(DEFAULT_DUE_HOUR);
  return date.toISOString();
}
