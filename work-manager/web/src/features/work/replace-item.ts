import type { WorkItem } from "../../api";

/**
 * Puts a newer copy of an item wherever an older one appears in cached page data, so rows show a
 * change, and send the right version, before their list has reloaded. Returns the same object when
 * nothing changed.
 */
export function replaceItem<T>(data: T, item: WorkItem): T {
  if (Array.isArray(data)) {
    let changed = false;
    const next = data.map((entry: unknown) => {
      const replaced = replaceItem(entry, item);
      if (replaced !== entry) changed = true;
      return replaced;
    });
    return changed ? (next as T) : data;
  }
  // Maps and other class instances in the cache hold no items.
  if (typeof data !== "object" || data === null || Object.getPrototypeOf(data) !== Object.prototype) return data;
  const record = data as Record<string, unknown>;
  if (record.id === item.id && typeof record.version === "number" && "disposition" in record)
    return record.version < item.version ? (item as T) : data;
  let next: Record<string, unknown> | undefined;
  for (const [key, value] of Object.entries(record)) {
    const replaced = replaceItem(value, item);
    if (replaced !== value) next = { ...(next ?? record), [key]: replaced };
  }
  return (next as T | undefined) ?? data;
}
