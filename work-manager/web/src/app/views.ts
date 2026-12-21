import type { IconName } from "../bbb/components/Icon/Icon";
import type {
  WorkItemPage,
  WorkManagerApi,
  WorkQuery,
} from "../api";

/** Work-item list views. Each maps to one REST query endpoint. */
export type ListViewId =
  | "inbox"
  | "backlog"
  | "selected"
  | "deferred"
  | "all"
  | "completed"
  | "review"
  | "overdue"
  | "due-soon"
  | "this-week"
  | "unplanned"
  | "unassigned"
  | "unowned"
  | "outcome-completed"
  | "outcome-verify"
  | "outcome-accept"
  | "outcome-rejected"
  | "outcome-reassess";

/** Every view the app can show. The URL hash holds a view ID. */
export type ViewId =
  | ListViewId
  | "today"
  | "upcoming"
  | "projects"
  | "collections"
  | "knowledge"
  | "workload"
  | "actors"
  | "saved-views"
  | "labels"
  | "recurrences"
  | "reports"
  | "events"
  | "history"
  | "lifecycle"
  | "portability";

export interface ListViewDefinition {
  id: ListViewId;
  title: string;
  description: string;
  empty: string;
  /** Whether the view offers queue moves and priority changes in bulk. */
  bulk: boolean;
  /** Queue the new item lands in when created from this view. */
  load: (
    api: WorkManagerApi,
    workspaceId: string,
    query: WorkQuery,
    signal?: AbortSignal,
  ) => Promise<WorkItemPage>;
}

export const listViews: Record<ListViewId, ListViewDefinition> = {
  inbox: {
    id: "inbox",
    title: "Inbox",
    description: "New work waiting for triage. Move it to the backlog when you plan to take it on.",
    empty: "Nothing in the inbox. New work lands here first.",
    bulk: true,
    load: (api, ws, query, signal) => api.listWork(ws, "inbox", query, signal),
  },
  backlog: {
    id: "backlog",
    title: "Backlog",
    description: "Work you intend to do, ready to be selected for planning.",
    empty: "The backlog is empty. Move items from the inbox when you plan them.",
    bulk: true,
    load: (api, ws, query, signal) => api.listWork(ws, "backlog", query, signal),
  },
  selected: {
    id: "selected",
    title: "Selected",
    description: "Work you have committed to doing next.",
    empty: "Nothing selected. Pick items from the backlog to focus on them.",
    bulk: true,
    load: (api, ws, query, signal) => api.listWork(ws, "selected", query, signal),
  },
  deferred: {
    id: "deferred",
    title: "Deferred",
    description: "Work you have set aside, optionally with a date to review it again.",
    empty: "No deferred work.",
    bulk: true,
    load: (api, ws, query, signal) => api.listWork(ws, "deferred", query, signal),
  },
  all: {
    id: "all",
    title: "All work",
    description: "Every work item in this workspace.",
    empty: "Create your first work item to get started.",
    bulk: true,
    load: (api, ws, query, signal) => api.listWork(ws, "all", query, signal),
  },
  completed: {
    id: "completed",
    title: "Completed",
    description: "Finished work, most recent first.",
    empty: "Nothing has been completed yet.",
    bulk: false,
    load: (api, ws, query, signal) =>
      api.listWork(ws, "all", { ...query, lifecycle_category: "completed" }, signal),
  },
  review: {
    id: "review",
    title: "Review due",
    description: "Deferred work whose review date has arrived.",
    empty: "Nothing is due for review.",
    bulk: false,
    load: (api, ws, query, signal) => api.listDeferredDue(ws, query, signal),
  },
  overdue: {
    id: "overdue",
    title: "Overdue",
    description: "Open work past its due date.",
    empty: "Nothing is overdue.",
    bulk: false,
    load: (api, ws, query, signal) => api.listOverdue(ws, query, signal),
  },
  "due-soon": {
    id: "due-soon",
    title: "Due soon",
    description: "Open work due within the next seven days.",
    empty: "Nothing is due in the next seven days.",
    bulk: false,
    load: (api, ws, query, signal) => api.listDueSoon(ws, query, signal),
  },
  "this-week": {
    id: "this-week",
    title: "This week",
    description: "Work planned to start or finish in the next seven days.",
    empty: "No work is planned for the next seven days.",
    bulk: false,
    load: (api, ws, query, signal) => api.listThisWeek(ws, query, signal),
  },
  unplanned: {
    id: "unplanned",
    title: "Unplanned",
    description: "Open work without a due date, planned window or priority.",
    empty: "All open work has some planning information.",
    bulk: false,
    load: (api, ws, query, signal) => api.listUnplanned(ws, query, signal),
  },
  unassigned: {
    id: "unassigned",
    title: "Unassigned",
    description: "Work nobody has been assigned to do yet.",
    empty: "Every item has an assignee.",
    bulk: false,
    load: (api, ws, query, signal) => api.listUnassigned(ws, query, signal),
  },
  unowned: {
    id: "unowned",
    title: "Unowned",
    description: "Work without an accountable owner.",
    empty: "Every item has an owner.",
    bulk: false,
    load: (api, ws, query, signal) => api.listUnowned(ws, query, signal),
  },
  "outcome-completed": {
    id: "outcome-completed",
    title: "Completed, unverified",
    description: "Finished work that has no outcome assessment yet.",
    empty: "All completed work has been verified or is still in progress.",
    bulk: false,
    load: (api, ws, query, signal) =>
      api.listOutcomeWork(ws, "completed-unverified", query, signal),
  },
  "outcome-verify": {
    id: "outcome-verify",
    title: "Needs verification",
    description: "Work whose acceptance criteria have not been assessed.",
    empty: "Nothing is waiting for verification.",
    bulk: false,
    load: (api, ws, query, signal) =>
      api.listOutcomeWork(ws, "requires-verification", query, signal),
  },
  "outcome-accept": {
    id: "outcome-accept",
    title: "Needs acceptance",
    description: "Verified work that still needs an acceptance decision.",
    empty: "No verified work is waiting for acceptance.",
    bulk: false,
    load: (api, ws, query, signal) =>
      api.listOutcomeWork(ws, "requires-acceptance", query, signal),
  },
  "outcome-rejected": {
    id: "outcome-rejected",
    title: "Rejected",
    description: "Work whose outcome was rejected at acceptance.",
    empty: "No outcomes have been rejected.",
    bulk: false,
    load: (api, ws, query, signal) => api.listOutcomeWork(ws, "rejected", query, signal),
  },
  "outcome-reassess": {
    id: "outcome-reassess",
    title: "Needs reassessment",
    description: "Assessments made stale by a change to the definition or evidence.",
    empty: "No assessments need to be redone.",
    bulk: false,
    load: (api, ws, query, signal) =>
      api.listOutcomeWork(ws, "requires-reassessment", query, signal),
  },
};

/** A labelled group of pages in the sidebar. Every view is its own page. */
export interface NavGroup {
  id: string;
  label?: string;
  icon?: IconName;
  /** Collapsible groups start closed, unless they hold the current page. */
  collapsible?: boolean;
  views: ViewId[];
}

export const navGroups: NavGroup[] = [
  { id: "plan", views: ["inbox", "today", "upcoming"] },
  { id: "queues", views: ["selected", "backlog", "deferred", "all", "completed"] },
  { id: "projects", label: "Projects", views: ["projects", "collections"] },
  {
    id: "filters",
    label: "Filters",
    icon: "sliders-horizontal",
    collapsible: true,
    views: ["saved-views", "overdue", "due-soon", "this-week", "unplanned", "unassigned", "unowned"],
  },
  {
    id: "review",
    label: "Review",
    icon: "circle-check",
    collapsible: true,
    views: ["review", "outcome-completed", "outcome-verify", "outcome-accept", "outcome-rejected", "outcome-reassess"],
  },
  { id: "library", label: "Library", icon: "file-text", collapsible: true, views: ["knowledge", "reports", "history"] },
  {
    id: "workspace",
    label: "Workspace",
    icon: "settings",
    collapsible: true,
    views: ["actors", "workload", "labels", "recurrences", "lifecycle", "events", "portability"],
  },
];

export const viewIcons: Record<ViewId, IconName> = {
  inbox: "inbox",
  today: "sun",
  upcoming: "calendar",
  selected: "star",
  backlog: "layers",
  deferred: "clock",
  all: "list-checks",
  completed: "square-check",
  projects: "folder",
  collections: "box",
  "saved-views": "bookmark",
  overdue: "triangle-alert",
  "due-soon": "bell",
  "this-week": "calendar",
  unplanned: "scan",
  unassigned: "user-round",
  unowned: "flag",
  review: "rotate-ccw-clock",
  "outcome-completed": "circle-check",
  "outcome-verify": "eye",
  "outcome-accept": "check",
  "outcome-rejected": "x",
  "outcome-reassess": "refresh-cw",
  knowledge: "file-text",
  reports: "scroll-text",
  history: "rotate-ccw-clock",
  actors: "user-round",
  workload: "rows-2",
  labels: "tag",
  recurrences: "repeat",
  lifecycle: "workflow",
  events: "plug",
  portability: "download",
};

/** Titles and one-line descriptions for pages that are not work lists. */
const pageText: Partial<Record<ViewId, { title: string; description?: string }>> = {
  today: { title: "Today" },
  upcoming: { title: "Upcoming" },
  projects: { title: "Projects", description: "Work that has other work inside it, and how far along it is." },
  collections: { title: "Collections", description: "Lists, releases, iterations, portfolios and categories that group work." },
  "saved-views": { title: "Saved views", description: "Queries you keep, built from any field." },
  knowledge: { title: "Knowledge", description: "Decisions, documents, findings, assumptions and risks recorded along the way." },
  reports: { title: "Reports", description: "Summaries you can read or export for review." },
  history: { title: "History & restore", description: "Every change, and restoring an earlier version." },
  actors: { title: "Actors", description: "People, teams and agents that can be assigned work." },
  workload: { title: "Workload", description: "How much open work each person is carrying." },
  labels: { title: "Labels", description: "Tags for grouping work across projects." },
  recurrences: { title: "Recurring & templates", description: "Repeat work on a schedule, and reuse templates." },
  lifecycle: { title: "Statuses & transitions", description: "The statuses work moves through, and which moves are allowed." },
  events: { title: "Events & subscriptions", description: "Subscriptions to changes in this workspace." },
  portability: { title: "Import & export", description: "Import work from files, or export it." },
};

export function viewLabel(view: ViewId): string {
  return isListView(view) ? listViews[view].title : pageText[view]?.title ?? view;
}

export function viewDescription(view: ViewId): string | undefined {
  return isListView(view) ? listViews[view].description : pageText[view]?.description;
}

export const defaultView: ViewId = "inbox";

/** True when the string names a view. Used to read the view from the URL hash. */
export function isViewId(value: string): value is ViewId {
  return Object.hasOwn(viewIcons, value);
}

export function isListView(view: ViewId): view is ListViewId {
  return Object.hasOwn(listViews, view);
}

/** A place in the app: one of the fixed pages, or one project. */
export type Route = { view: ViewId } | { project: string };

export function parseRoute(hash: string): Route | undefined {
  const id = hash.replace(/^#/, "");
  const project = /^project\/([0-9a-f-]{36})$/i.exec(id)?.[1];
  if (project) return { project };
  return isViewId(id) ? { view: id } : undefined;
}

/** The hash, sidebar ID and React key for a route. */
export function routeId(route: Route): string {
  return "project" in route ? `project/${route.project}` : route.view;
}

/**
 * Capabilities a view needs. A view is listed when the credential holds any one of them.
 * Views not listed here need only read access, which every credential that reaches the
 * workspace has.
 */
const historyRead = ["workspace.history.read"];
export const viewRequirements: Partial<Record<ViewId, readonly string[]>> = {
  "outcome-completed": historyRead,
  "outcome-verify": historyRead,
  "outcome-accept": historyRead,
  "outcome-rejected": historyRead,
  "outcome-reassess": historyRead,
  reports: historyRead,
  history: historyRead,
  events: ["workspace.events.read"],
  portability: ["workspace.export", "workspace.import"],
  lifecycle: ["workspace.write"],
};

/** True when the view can be opened with the given capabilities. Unknown capabilities show every view. */
export function canOpenView(view: ViewId, capabilities: ReadonlySet<string> | undefined): boolean {
  const needed = viewRequirements[view];
  if (!needed || capabilities === undefined) return true;
  return needed.some((capability) => capabilities.has(capability));
}

/** Sidebar groups with the pages the credential can open. Empty groups are left out. */
export function visibleGroups(capabilities: ReadonlySet<string> | undefined): NavGroup[] {
  return navGroups
    .map((group) => ({ ...group, views: group.views.filter((view) => canOpenView(view, capabilities)) }))
    .filter((group) => group.views.length > 0);
}

/** The route to show for a request. A page the credential cannot open falls back to the Inbox. */
export function resolveRoute(route: Route, capabilities: ReadonlySet<string> | undefined): Route {
  if ("project" in route || canOpenView(route.view, capabilities)) return route;
  return { view: defaultView };
}
