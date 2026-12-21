import type { QueryClient } from "@tanstack/react-query";
import type { WorkItem } from "../api";
import { replaceItem } from "../features/work/replace-item";

function scoped<const Name extends string>(name: Name) {
  return (workspaceId: string, ...parts: unknown[]) => [name, workspaceId, ...parts] as const;
}

export const queryKeys = {
  acceptance: scoped("acceptance"),
  access: scoped("access"),
  activity: scoped("activity"),
  actorContext: scoped("actor-context"),
  actorIdentities: scoped("actor-identities"),
  actorImpact: scoped("actor-impact"),
  actors: scoped("actors"),
  actorsAdmin: scoped("actors-admin"),
  assignments: scoped("assignments"),
  blockers: scoped("blockers"),
  candidates: scoped("candidates"),
  children: scoped("children"),
  collections: scoped("collections"),
  criteria: scoped("criteria"),
  criterionAssessment: scoped("criterion-assessment"),
  decision: scoped("decision"),
  decisionRevisions: scoped("decision-revisions"),
  decisions: scoped("decisions"),
  dependencies: scoped("dependencies"),
  dueRecurrences: scoped("due-recurrences"),
  evidence: scoped("evidence"),
  instantiations: scoped("instantiations"),
  item: scoped("item"),
  itemLabels: scoped("item-labels"),
  itemPicker: scoped("item-picker"),
  itemTitle: scoped("item-title"),
  knowledge: scoped("knowledge"),
  knowledgeRecord: scoped("knowledge-record"),
  knowledgeRefs: scoped("knowledge-refs"),
  knowledgeSummary: scoped("knowledge-summary"),
  labelTargets: scoped("label-targets"),
  labels: scoped("labels"),
  labelsAdmin: scoped("labels-admin"),
  latestResult: scoped("latest-result"),
  lifecycle: scoped("lifecycle"),
  lifecycleHistory: scoped("lifecycle-history"),
  members: scoped("members"),
  occurrences: scoped("occurrences"),
  organization: scoped("organization"),
  owner: scoped("owner"),
  queryCapabilities: scoped("query-capabilities"),
  recurrences: scoped("recurrences"),
  restorePreview: scoped("restore-preview"),
  revisions: scoped("revisions"),
  savedViews: scoped("saved-views"),
  search: scoped("search"),
  statuses: scoped("statuses"),
  statusesAdmin: scoped("statuses-admin"),
  subscriptions: scoped("subscriptions"),
  templates: scoped("templates"),
  transitions: scoped("transitions"),
  transitionsAdmin: scoped("transitions-admin"),
  tree: scoped("tree"),
  upcoming: scoped("upcoming"),
  verification: scoped("verification"),
  work: scoped("work"),
  workload: scoped("workload"),
  workspaceDefaults: scoped("workspace-defaults"),
};

// Every list, count and project summary is under the work prefix.
const lists = ["work", "search", "workload", "candidates", "itemPicker"] as const;
const work = [...lists, "tree", "children", "organization", "itemTitle", "members", "revisions"] as const;
const outcomes = ["verification", "acceptance", "latestResult", "evidence", "criteria"] as const;
const effects = {
  work,
  assignments: [...lists, "assignments", "owner", "actorContext", "actorImpact", "activity"],
  actors: ["actorsAdmin", "actors", "actorContext", "actorIdentities", "actorImpact", "workload"],
  workspaceDefaults: ["workspaceDefaults"],
  children: work,
  membership: ["members", "organization", "collections", ...lists],
  collections: ["collections", "members", "search"],
  dependencies: [...lists, "dependencies", "blockers", "activity"],
  blockers: ["item", "blockers", "dependencies", "activity", ...lists],
  outcomes: [...lists, ...outcomes, "criterionAssessment", "activity"],
  criteria: ["item", ...outcomes, "criterionAssessment", "activity", ...lists],
  lifecycle: [...lists, "lifecycle", "statusesAdmin", "transitionsAdmin", "statuses", "transitions"],
  labels: ["labels", "labelsAdmin", "itemLabels", "labelTargets", "search"],
  knowledge: ["decisions", "decisionRevisions", "knowledge", "knowledgeSummary", "search", "revisions"],
  references: ["knowledgeRefs", "knowledgeRecord", "knowledgeSummary", "search"],
  recurrences: ["recurrences", "dueRecurrences"],
  occurrences: [...work, "recurrences", "occurrences", "upcoming", "dueRecurrences"],
  templates: ["templates"],
  instantiation: [...work, "instantiations"],
  savedViews: ["savedViews"],
  subscriptions: ["subscriptions"],
  restoration: [...work, "restorePreview", "actors", "knowledge", "decisions", "labels", "templates",
    "recurrences", "collections", "savedViews", "knowledgeRecord", "decision"],
} as const satisfies Record<string, readonly (keyof typeof queryKeys)[]>;

const itemScoped = new Set<keyof typeof queryKeys>([
  "assignments", "owner", "activity", "blockers", "item", ...outcomes,
]);

export function refreshAfter(
  client: QueryClient, workspaceId: string, change: keyof typeof effects, itemId?: string,
) {
  for (const key of effects[change]) {
    const suffix = itemId && itemScoped.has(key) ? [itemId] : [];
    void client.invalidateQueries({ queryKey: queryKeys[key](workspaceId, ...suffix) });
  }
}

export function refreshWork(
  client: QueryClient, workspaceId: string, item: WorkItem | undefined, hasUnsavedEdits: boolean,
) {
  if (item) {
    client.setQueriesData({ queryKey: queryKeys.work(workspaceId) }, (data: unknown) => replaceItem(data, item));
    // Preserve dirty editors until they save or explicitly reload after a conflict.
    if (!hasUnsavedEdits) void client.invalidateQueries({ queryKey: queryKeys.item(workspaceId, item.id) });
  }
  refreshAfter(client, workspaceId, "work");
}
