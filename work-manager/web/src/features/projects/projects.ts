import { queryKeys } from "../../shared/cache";
import { useQuery } from "@tanstack/react-query";
import type { Status, WorkItem, WorkManagerApi, WorkTreeNode } from "../../api";

export interface ProjectSummary {
  item: WorkItem;
  open: number;
  total: number;
  /** The tree was cut short, so the counts cover only part of the project. */
  partial: boolean;
}

/**
 * Projects are items of the Project type, plus any top-level item that has work inside it.
 * Progress counts direct children; cancelled children are left out.
 */
export function useProjects(api: WorkManagerApi, workspaceId: string, statuses: ReadonlyMap<string, Status>) {
  return useQuery({
    queryKey: queryKeys.work(workspaceId, "projects", statuses.size),
    queryFn: async ({ signal }) => {
      const [typed, tree] = await Promise.all([
        api.listWork(workspaceId, "all", { type_key: "project", include_terminal: false, limit: 100, sort: "title", direction: "asc" }, signal),
        api.workTree(workspaceId, signal),
      ]);
      const nodes = new Map<string, WorkTreeNode>();
      const index = (node: WorkTreeNode) => {
        nodes.set(node.item.id, node);
        node.children.forEach(index);
      };
      tree.roots.forEach(index);

      const finished = (item: WorkItem) => statuses.get(item.status_id)?.category === "completed";
      const cancelled = (item: WorkItem) => statuses.get(item.status_id)?.category === "cancelled";
      const roots = tree.roots
        .filter((node) => node.children.length > 0 && !finished(node.item) && !cancelled(node.item))
        .map((node) => node.item);
      const items = new Map([...typed.items, ...roots].map((item) => [item.id, item]));

      const titles = new Map<string, string>();
      for (const [id, node] of nodes) titles.set(id, node.item.title);
      for (const item of items.values()) titles.set(item.id, item.title);

      const projects = [...items.values()]
        .map((item): ProjectSummary => {
          const node = nodes.get(item.id);
          const children = (node?.children ?? []).map((child) => child.item).filter((child) => !cancelled(child));
          return {
            item,
            total: children.length,
            open: children.filter((child) => !finished(child)).length,
            partial: !node || node.has_more_children,
          };
        })
        .sort((a, b) => a.item.title.localeCompare(b.item.title));
      return { projects, titles, hasMore: typed.has_more };
    },
    staleTime: 20_000,
  });
}

export function projectShare({ open, total }: Pick<ProjectSummary, "open" | "total">): number {
  return total ? (total - open) / total : 0;
}
