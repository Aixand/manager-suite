import { useState } from "react";

/** A display preference kept in this browser. Storage can be unavailable, so failures are ignored. */
export function usePreference<T extends string>(key: string, allowed: readonly T[], fallback: T) {
  const [value, setValue] = useState<T>(() => {
    try {
      const saved = window.localStorage.getItem(`work-manager.${key}`) as T | null;
      return saved && allowed.includes(saved) ? saved : fallback;
    } catch {
      return fallback;
    }
  });
  function change(next: T) {
    setValue(next);
    try {
      window.localStorage.setItem(`work-manager.${key}`, next);
    } catch {
      // The choice still applies until the page is reloaded.
    }
  }
  return [value, change] as const;
}
