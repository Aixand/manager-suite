import { type ApiClient, collectPages } from "./client";
import { unwrap } from "./errors";
import type {
  Assignment,
  AssignmentRole,
  WorkItem,
} from "./types";

export function assignmentsApi(client: ApiClient) {
  return {
    async workload(workspaceId: string, signal?: AbortSignal) {
      return unwrap(
        await client.POST(
          "/api/v1/workspaces/{workspace_id}/accountability/workload",
          {
            params: { path: { workspace_id: workspaceId } },
            body: { query: { limit: 100 } },
            signal,
          },
        ),
      );
    },

    async assignments(
      workspaceId: string,
      itemId: string,
      signal?: AbortSignal,
    ) {
      return collectPages<Assignment>(async (offset) =>
        unwrap(
          await client.GET(
            "/api/v1/workspaces/{workspace_id}/work-items/{work_item_id}/assignments",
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

    async assign(
      workspaceId: string,
      input: {
        work_item_id: string;
        actor_id: string;
        role: AssignmentRole;
        reason?: string;
      },
    ) {
      return unwrap(
        await client.POST("/api/v1/workspaces/{workspace_id}/assignments", {
          params: { path: { workspace_id: workspaceId } },
          body: { workspace_id: workspaceId, ...input },
        }),
      );
    },

    /** Active owners and assignees for a page of items, read in as few requests as the server allows. */
    async responsibilities(workspaceId: string, itemIds: string[], signal?: AbortSignal) {
      const byItem = new Map<string, string[]>();
      for (let start = 0; start < itemIds.length; start += 50) {
        const ids = itemIds.slice(start, start + 50);
        let cursor: string | undefined;
        do {
          const page = unwrap(
            await client.POST("/api/v1/workspaces/{workspace_id}/query", {
              params: { path: { workspace_id: workspaceId } },
              body: {
                page_size: 100,
                cursor,
                query: {
                  grammar_version: 1,
                  family: "assignment",
                  where: {
                    all: [
                      { field: "work_item_id", op: "in", value: ids },
                      { field: "role", op: "in", value: ["owner", "assignee"] },
                      { field: "state", op: "eq", value: "active" },
                    ],
                  },
                },
              },
              signal,
            }),
          );
          for (const { document } of page.items) {
            const item = String(document.work_item_id);
            const actor = String(document.actor_id);
            const known = byItem.get(item) ?? [];
            if (!known.includes(actor)) byItem.set(item, [...known, actor]);
          }
          cursor = page.next_cursor ?? undefined;
        } while (cursor);
      }
      return byItem;
    },

    async endAssignment(assignment: Assignment) {
      return unwrap(
        await client.POST(
          "/api/v1/workspaces/{workspace_id}/assignments/{assignment_id}/actions/end",
          {
            params: {
              path: {
                workspace_id: assignment.workspace_id,
                assignment_id: assignment.id,
              },
            },
            body: { expected_version: assignment.version },
          },
        ),
      );
    },

    async owner(workspaceId: string, itemId: string, signal?: AbortSignal) {
      return unwrap(
        await client.GET("/api/v1/workspaces/{workspace_id}/work-items/{work_item_id}/owner", {
          params: { path: { workspace_id: workspaceId, work_item_id: itemId } },
          signal,
        }),
      );
    },

    async setOwner(item: WorkItem, actorId: string, expectedOwnerAssignmentId: string | null) {
      return unwrap(
        await client.POST(
          "/api/v1/workspaces/{workspace_id}/work-items/{work_item_id}/owner/actions/set",
          {
            params: { path: { workspace_id: item.workspace_id, work_item_id: item.id } },
            body: { actor_id: actorId, expected_owner_assignment_id: expectedOwnerAssignmentId },
          },
        ),
      );
    },

    async transferOwner(
      item: WorkItem,
      newActorId: string,
      current: { id: string; version: number },
    ) {
      return unwrap(
        await client.POST(
          "/api/v1/workspaces/{workspace_id}/work-items/{work_item_id}/owner/actions/transfer",
          {
            params: { path: { workspace_id: item.workspace_id, work_item_id: item.id } },
            body: {
              new_actor_id: newActorId,
              expected_owner_assignment_id: current.id,
              expected_owner_assignment_version: current.version,
            },
          },
        ),
      );
    },

    async clearOwner(
      item: WorkItem,
      current: { id: string; version: number } | null,
    ) {
      return unwrap(
        await client.POST(
          "/api/v1/workspaces/{workspace_id}/work-items/{work_item_id}/owner/actions/clear",
          {
            params: { path: { workspace_id: item.workspace_id, work_item_id: item.id } },
            body: {
              expected_owner_assignment_id: current?.id ?? null,
              expected_owner_assignment_version: current?.version ?? null,
            },
          },
        ),
      );
    },

    // ---------------------------------------------------------------- Blockers
  };
}
