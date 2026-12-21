import type { Status } from "../../api";

export type LifecycleAction = "start" | "pause" | "resume" | "complete" | "cancel" | "reopen";

export const actionLabels: Record<LifecycleAction, string> = {
  start: "Start",
  pause: "Pause",
  resume: "Resume",
  complete: "Complete",
  cancel: "Cancel",
  reopen: "Reopen",
};

/**
 * Lifecycle actions that make sense for the current status. Status categories
 * decide most of it; a status whose name or key mentions "paused" can be resumed.
 */
export function availableActions(status: Status | undefined): LifecycleAction[] {
  if (!status) return [];
  const paused = /paus/i.test(`${status.key} ${status.name}`);
  switch (status.category) {
    case "pending":
      return ["start", "cancel"];
    case "active":
      return paused ? ["resume", "cancel"] : ["pause", "complete", "cancel"];
    case "completed":
    case "cancelled":
      return ["reopen"];
  }
}
