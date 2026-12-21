import { type ApiClient, itemParams, collectPages } from "./client";
import { unwrap } from "./errors";
import type {
  Disposition,
  Status,
  StatusCategory,
  StatusTransition,
  Transition,
  WorkItem,
} from "./types";

export function lifecycleApi(client: ApiClient) {
  return {
    listStatuses(workspaceId: string, signal?: AbortSignal) {
      return collectPages<Status>(async (offset) =>
        unwrap(
          await client.GET(
            "/api/v1/workspaces/{workspace_id}/lifecycle/statuses",
            {
              params: {
                path: { workspace_id: workspaceId },
                query: { offset, limit: 100 },
              },
              signal,
            },
          ),
        ),
      );
    },

    async allowedTransitions(item: WorkItem, signal?: AbortSignal) {
      return collectPages<Transition>(async (offset) =>
        unwrap(
          await client.GET(
            "/api/v1/workspaces/{workspace_id}/work-items/{work_item_id}/lifecycle/transitions",
            {
              params: {
                path: itemParams(item).path,
                query: { offset, limit: 100 },
              },
              signal,
            },
          ),
        ),
      );
    },

    async transition(item: WorkItem, target: Transition, reason?: string) {
      const body = { target_status_id: target.destination.id, reason };
      if (target.reopening_required) {
        return unwrap(
          await client.POST(
            "/api/v1/workspaces/{workspace_id}/work-items/{work_item_id}/actions/reopen",
            {
              params: itemParams(item),
              body,
            },
          ),
        );
      }
      return unwrap(
        await client.POST(
          "/api/v1/workspaces/{workspace_id}/work-items/{work_item_id}/actions/transition",
          {
            params: itemParams(item),
            body,
          },
        ),
      );
    },

    async lifecycleAction(
      item: WorkItem,
      action: "start" | "pause" | "resume" | "complete" | "cancel",
      reason?: string,
    ) {
      const params = itemParams(item);
      const body = { reason: reason || null };
      switch (action) {
        case "start":
          return unwrap(await client.POST("/api/v1/workspaces/{workspace_id}/work-items/{work_item_id}/actions/start", { params, body }));
        case "pause":
          return unwrap(await client.POST("/api/v1/workspaces/{workspace_id}/work-items/{work_item_id}/actions/pause", { params, body }));
        case "resume":
          return unwrap(await client.POST("/api/v1/workspaces/{workspace_id}/work-items/{work_item_id}/actions/resume", { params, body }));
        case "complete":
          return unwrap(await client.POST("/api/v1/workspaces/{workspace_id}/work-items/{work_item_id}/actions/complete", { params, body }));
        case "cancel":
          return unwrap(await client.POST("/api/v1/workspaces/{workspace_id}/work-items/{work_item_id}/actions/cancel", { params, body }));
      }
    },

    /** Reopens finished work, which always needs a reason. Without a target, the server picks the status and the Backlog queue. */
    async reopenItem(
      item: WorkItem,
      reason: string,
      target: { target_status_id?: string; disposition?: Exclude<Disposition, "deferred"> } = {},
    ) {
      return unwrap(
        await client.POST(
          "/api/v1/workspaces/{workspace_id}/work-items/{work_item_id}/actions/reopen",
          { params: itemParams(item), body: { reason, ...target } },
        ),
      );
    },

    async lifecycleHistory(workspaceId: string, itemId: string, signal?: AbortSignal) {
      return unwrap(
        await client.GET(
          "/api/v1/workspaces/{workspace_id}/work-items/{work_item_id}/lifecycle/history",
          {
            params: { path: { workspace_id: workspaceId, work_item_id: itemId }, query: { limit: 50 } },
            signal,
          },
        ),
      );
    },

    // ---------------------------------------------------------------- Progress

    async getLifecycle(workspaceId: string, signal?: AbortSignal) {
      return unwrap(
        await client.GET("/api/v1/workspaces/{workspace_id}/lifecycle", {
          params: { path: { workspace_id: workspaceId } },
          signal,
        }),
      );
    },

    async setTransitionMode(workspaceId: string, mode: "flexible" | "restricted", expectedVersion: number) {
      return unwrap(
        await client.POST("/api/v1/workspaces/{workspace_id}/lifecycle/actions/set-mode", {
          params: { path: { workspace_id: workspaceId } },
          body: { mode, expected_version: expectedVersion },
        }),
      );
    },

    /** Every status, including inactive ones, so the admin page can show and reactivate them. */
    listAllStatuses(workspaceId: string, signal?: AbortSignal) {
      return collectPages<Status>(async (offset) =>
        unwrap(
          await client.GET("/api/v1/workspaces/{workspace_id}/lifecycle/statuses", {
            params: { path: { workspace_id: workspaceId }, query: { offset, limit: 100, include_inactive: true } },
            signal,
          }),
        ),
      );
    },

    async createStatus(
      workspaceId: string,
      input: { key: string; name: string; category: StatusCategory; color: string | null; description: string },
    ) {
      return unwrap(
        await client.POST("/api/v1/workspaces/{workspace_id}/lifecycle/statuses", {
          params: { path: { workspace_id: workspaceId } },
          body: { ...input, color: input.color || null, metadata: {} },
        }),
      );
    },

    async updateStatus(status: Status, patch: { name?: string; description?: string; color?: string | null; position?: number }) {
      return unwrap(
        await client.PATCH("/api/v1/workspaces/{workspace_id}/lifecycle/statuses/{status_id}", {
          params: {
            path: { workspace_id: status.workspace_id, status_id: status.id },
            header: { "If-Match": `"${status.version}"` },
          },
          body: { patch, expected_version: status.version },
        }),
      );
    },

    async setStatusActive(status: Status, active: boolean) {
      const params = {
        path: { workspace_id: status.workspace_id, status_id: status.id },
        header: { "If-Match": `"${status.version}"` },
      };
      if (active)
        return unwrap(
          await client.POST("/api/v1/workspaces/{workspace_id}/lifecycle/statuses/{status_id}/actions/reactivate", {
            params,
            body: { expected_version: status.version },
          }),
        );
      return unwrap(
        await client.POST("/api/v1/workspaces/{workspace_id}/lifecycle/statuses/{status_id}/actions/deactivate", {
          params,
          body: { expected_version: status.version },
        }),
      );
    },

    /** Transitions that have not been removed, optionally including inactive ones. */
    listTransitions(workspaceId: string, includeInactive: boolean, signal?: AbortSignal) {
      return collectPages<StatusTransition>(async (offset) =>
        unwrap(
          await client.POST("/api/v1/workspaces/{workspace_id}/lifecycle/transitions/query", {
            params: { path: { workspace_id: workspaceId } },
            body: { limit: 100, offset, include_inactive: includeInactive, include_removed: false },
            signal,
          }),
        ),
      );
    },

    async createTransition(
      workspaceId: string,
      input: { from: string; to: string; name: string | null; description: string; reasonRequired: boolean },
    ) {
      return unwrap(
        await client.POST("/api/v1/workspaces/{workspace_id}/lifecycle/transitions", {
          params: { path: { workspace_id: workspaceId } },
          body: {
            from_status_id: input.from,
            to_status_id: input.to,
            name: input.name,
            description: input.description,
            reason_required: input.reasonRequired,
            active: true,
          },
        }),
      );
    },

    async updateTransition(transition: StatusTransition, patch: { active?: boolean; reason_required?: boolean }) {
      return unwrap(
        await client.PATCH("/api/v1/workspaces/{workspace_id}/lifecycle/transitions/{transition_id}", {
          params: {
            path: { workspace_id: transition.workspace_id, transition_id: transition.id },
            header: { "If-Match": `"${transition.version}"` },
          },
          body: { patch, expected_version: transition.version },
        }),
      );
    },

    async removeTransition(transition: StatusTransition) {
      return unwrap(
        await client.DELETE("/api/v1/workspaces/{workspace_id}/lifecycle/transitions/{transition_id}", {
          params: {
            path: { workspace_id: transition.workspace_id, transition_id: transition.id },
            header: { "If-Match": `"${transition.version}"` },
          },
        }),
      );
    },

    // ---- Labels ----
  };
}
