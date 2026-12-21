import { createContext, useContext } from "react";
import type { Actor, Disposition, Status, WorkItem, WorkManagerApi } from "../../api";

/** Values a new item starts with, taken from where it was added. */
export interface NewWorkDefaults {
  parentId?: string;
  dueAt?: string;
  disposition?: Exclude<Disposition, "deferred">;
  typeKey?: string;
}

export interface WorkContextValue {
  api: WorkManagerApi;
  workspaceId: string;
  statuses: Status[];
  statusById: ReadonlyMap<string, Status>;
  actorById: ReadonlyMap<string, Actor>;
  /** Open projects, by title. */
  projects: readonly { id: string; name: string }[];
  /** Titles of known parent items, for showing where a row belongs. */
  projectTitles: ReadonlyMap<string, string>;
  canWrite: boolean;
  openId: string | null;
  open: (id: string) => void;
  openProject: (id: string) => void;
  create: (defaults?: NewWorkDefaults) => void;
  /** Asks for the reason, then reopens finished work. */
  reopen: (item: WorkItem) => void;
  /** Reloads every list, and the open item when it is the one that changed. */
  changed: (item?: WorkItem) => void;
}

const WorkContext = createContext<WorkContextValue | null>(null);
export const WorkProvider = WorkContext.Provider;

export function useWork(): WorkContextValue {
  const value = useContext(WorkContext);
  if (!value) throw new Error("useWork needs a WorkProvider.");
  return value;
}
