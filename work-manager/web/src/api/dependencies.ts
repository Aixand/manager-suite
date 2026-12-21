import { type ApiClient } from "./client";
import { unwrap } from "./errors";
import type {
  WorkBlocker,
  WorkItem,
} from "./types";

export function dependenciesApi(client: ApiClient) {
  return {
    async dependencyContext(
      workspaceId: string,
      itemId: string,
      signal?: AbortSignal,
    ) {
      return unwrap(
        await client.POST(
          "/api/v1/workspaces/{workspace_id}/work-items/{work_item_id}/dependencies/context",
          {
            params: {
              path: { workspace_id: workspaceId, work_item_id: itemId },
            },
            body: {},
            signal,
          },
        ),
      );
    },

    async addDependency(
      workspaceId: string,
      dependentId: string,
      prerequisiteId: string,
    ) {
      return unwrap(
        await client.POST("/api/v1/workspaces/{workspace_id}/dependencies", {
          params: { path: { workspace_id: workspaceId } },
          body: {
            dependent_id: dependentId,
            prerequisite_id: prerequisiteId,
          },
        }),
      );
    },

    async removeDependency(workspaceId: string, dependencyId: string) {
      return unwrap(
        await client.DELETE(
          "/api/v1/workspaces/{workspace_id}/dependencies/{dependency_id}",
          {
            params: {
              path: { workspace_id: workspaceId, dependency_id: dependencyId },
            },
          },
        ),
      );
    },

    /** Blockers on one item. `resolution` filters active, resolved, or any. */
    async blockers(
      workspaceId: string,
      itemId: string,
      resolution: "active" | "any" | "only",
      signal?: AbortSignal,
    ) {
      return unwrap(
        await client.GET("/api/v1/workspaces/{workspace_id}/work-blockers", {
          params: {
            path: { workspace_id: workspaceId },
            query: { work_item_id: itemId, resolution_state: resolution, limit: 100 },
          },
          signal,
        }),
      );
    },

    async createBlocker(item: WorkItem, title: string, description: string) {
      return unwrap(
        await client.POST(
          "/api/v1/workspaces/{workspace_id}/work-items/{work_item_id}/blockers",
          {
            params: { path: { workspace_id: item.workspace_id, work_item_id: item.id } },
            body: { title, description },
          },
        ),
      );
    },

    async resolveBlocker(workspaceId: string, blocker: WorkBlocker, reason: string) {
      return unwrap(
        await client.POST(
          "/api/v1/workspaces/{workspace_id}/work-blockers/{blocker_id}/actions/resolve",
          {
            params: { path: { workspace_id: workspaceId, blocker_id: blocker.id } },
            body: { expected_version: blocker.version, reason: reason || null },
          },
        ),
      );
    },

    async reopenBlocker(workspaceId: string, blocker: WorkBlocker, reason: string) {
      return unwrap(
        await client.POST(
          "/api/v1/workspaces/{workspace_id}/work-blockers/{blocker_id}/actions/reopen",
          {
            params: { path: { workspace_id: workspaceId, blocker_id: blocker.id } },
            body: { expected_version: blocker.version, reason: reason || null },
          },
        ),
      );
    },

    // ---------------------------------------------------------------- Outcomes
  };
}
