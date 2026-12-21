import { type ApiClient, itemParams, collectPages } from "./client";
import { unwrap } from "./errors";
import type {
  Disposition,
  Maturity,
  PlanningPatch,
  WorkItem,
  WorkItemPatch,
} from "./types";

export function workApi(client: ApiClient) {
  return {
    async getWork(workspaceId: string, itemId: string, signal?: AbortSignal) {
      return unwrap(
        await client.GET(
          "/api/v1/workspaces/{workspace_id}/work-items/{work_item_id}",
          {
            params: {
              path: { workspace_id: workspaceId, work_item_id: itemId },
            },
            signal,
          },
        ),
      );
    },

    async createWork(
      workspaceId: string,
      input: {
        title: string;
        description: string;
        intent?: string;
        expected_outcome?: string;
        type_id?: string;
        parent_id?: string | null;
      },
      key: string,
    ) {
      return unwrap(
        await client.POST("/api/v1/workspaces/{workspace_id}/work-items", {
          params: {
            path: { workspace_id: workspaceId },
            header: { "Idempotency-Key": key },
          },
          body: { workspace_id: workspaceId, ...input },
        }),
      );
    },

    async createChild(
      item: Pick<WorkItem, "workspace_id" | "id">,
      input: { title: string; description: string; intent?: string },
      key: string,
    ) {
      return unwrap(
        await client.POST(
          "/api/v1/workspaces/{workspace_id}/work-items/{work_item_id}/children",
          {
            params: {
              path: { workspace_id: item.workspace_id, work_item_id: item.id },
              header: { "Idempotency-Key": key },
            },
            body: { workspace_id: item.workspace_id, ...input },
          },
        ),
      );
    },

    async listChildren(
      workspaceId: string,
      itemId: string,
      signal?: AbortSignal,
    ) {
      return collectPages<WorkItem>(async (offset) =>
        unwrap(
          await client.GET(
            "/api/v1/workspaces/{workspace_id}/work-items/{work_item_id}/children",
            {
              params: {
                path: { workspace_id: workspaceId, work_item_id: itemId },
                query: { offset, limit: 100 },
              },
              signal,
            },
          ),
        ),
      );
    },

    async getOrganization(
      workspaceId: string,
      itemId: string,
      signal?: AbortSignal,
    ) {
      return unwrap(
        await client.GET(
          "/api/v1/workspaces/{workspace_id}/work-items/{work_item_id}/organization",
          {
            params: {
              path: { workspace_id: workspaceId, work_item_id: itemId },
            },
            signal,
          },
        ),
      );
    },

    async workTree(workspaceId: string, signal?: AbortSignal) {
      return unwrap(
        await client.GET("/api/v1/workspaces/{workspace_id}/organization/work-tree", {
          params: {
            path: { workspace_id: workspaceId },
            query: { max_depth: 6, max_nodes: 100 },
          },
          signal,
        }),
      );
    },

    async updateWork(item: WorkItem, patch: WorkItemPatch) {
      return unwrap(
        await client.PATCH(
          "/api/v1/workspaces/{workspace_id}/work-items/{work_item_id}",
          {
            params: itemParams(item),
            body: { patch },
          },
        ),
      );
    },

    async updatePlanning(item: WorkItem, patch: PlanningPatch) {
      return unwrap(
        await client.PATCH(
          "/api/v1/workspaces/{workspace_id}/work-items/{work_item_id}/planning",
          {
            params: itemParams(item),
            body: { patch },
          },
        ),
      );
    },

    /** Moves an item between the inbox, backlog and selected queues. */
    async setDisposition(item: WorkItem, disposition: Disposition) {
      return unwrap(
        await client.POST(
          "/api/v1/workspaces/{workspace_id}/work-items/{work_item_id}/actions/set-disposition",
          { params: itemParams(item), body: { disposition } },
        ),
      );
    },

    async defer(item: WorkItem, reviewAt: string | null) {
      return unwrap(
        await client.POST(
          "/api/v1/workspaces/{workspace_id}/work-items/{work_item_id}/actions/defer",
          { params: itemParams(item), body: { review_at: reviewAt } },
        ),
      );
    },

    async resumeDeferred(
      item: WorkItem,
      destination: Exclude<Disposition, "deferred">,
    ) {
      return unwrap(
        await client.POST(
          "/api/v1/workspaces/{workspace_id}/work-items/{work_item_id}/actions/resume-deferred",
          { params: itemParams(item), body: { destination } },
        ),
      );
    },

    async select(item: WorkItem) {
      return unwrap(
        await client.POST(
          "/api/v1/workspaces/{workspace_id}/work-items/{work_item_id}/actions/select",
          { params: itemParams(item) },
        ),
      );
    },

    async unselect(
      item: WorkItem,
      destination: Exclude<Disposition, "selected">,
    ) {
      return unwrap(
        await client.POST(
          "/api/v1/workspaces/{workspace_id}/work-items/{work_item_id}/actions/unselect",
          { params: itemParams(item), body: { destination } },
        ),
      );
    },

    async setMaturity(item: WorkItem, maturity: Maturity) {
      return unwrap(
        await client.POST(
          "/api/v1/workspaces/{workspace_id}/work-items/{work_item_id}/actions/set-maturity",
          { params: itemParams(item), body: { maturity } },
        ),
      );
    },

    async markDuplicate(item: WorkItem, targetId: string) {
      return unwrap(
        await client.POST(
          "/api/v1/workspaces/{workspace_id}/work-items/{work_item_id}/actions/mark-duplicate",
          {
            params: itemParams(item),
            body: { target_work_item_id: targetId },
          },
        ),
      );
    },

    async unmarkDuplicate(item: WorkItem) {
      return unwrap(
        await client.POST(
          "/api/v1/workspaces/{workspace_id}/work-items/{work_item_id}/actions/unmark-duplicate",
          { params: itemParams(item) },
        ),
      );
    },

    /** Moves an item under another parent, or to the top level when parentId is null. */
    async moveParent(item: WorkItem, parentId: string | null) {
      return unwrap(
        await client.POST(
          "/api/v1/workspaces/{workspace_id}/work-items/{work_item_id}/actions/move",
          { params: itemParams(item), body: { new_parent_id: parentId } },
        ),
      );
    },

    async changeType(item: WorkItem, typeId: string) {
      return unwrap(
        await client.POST(
          "/api/v1/workspaces/{workspace_id}/work-items/{work_item_id}/actions/change-type",
          { params: itemParams(item), body: { type_id: typeId } },
        ),
      );
    },

    /** Adds minutes of actual effort to the item. */
    async addEffort(item: WorkItem, minutes: number) {
      return unwrap(
        await client.POST(
          "/api/v1/workspaces/{workspace_id}/work-items/{work_item_id}/effort/actions/add",
          { params: itemParams(item), body: { minutes } },
        ),
      );
    },

    async reportProgress(item: WorkItem, percent: number, note: string) {
      return unwrap(
        await client.POST(
          "/api/v1/workspaces/{workspace_id}/work-items/{work_item_id}/progress/actions/report",
          { params: itemParams(item), body: { percent, note: note || null } },
        ),
      );
    },

    async clearProgress(item: WorkItem) {
      return unwrap(
        await client.POST(
          "/api/v1/workspaces/{workspace_id}/work-items/{work_item_id}/progress/actions/clear",
          { params: itemParams(item) },
        ),
      );
    },

    // ---------------------------------------------------------------- Owner
  };
}
